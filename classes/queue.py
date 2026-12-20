"""The bot's task queue: AgeVerifier's classes/support/queue.py, kept the same so fixes move between the bots.

Differences from AgeVerifier's file:
- imports: Singleton from classes.singleton, KeyNotFound from classes.configdata;
- a NoChannelException is logged as a warning, not an error: a queued message whose target channel is unset or
  deleted in that server's config (BANWATCH-A5);
- ``queue = Queue`` at the bottom, so the many ``queue().add(...)`` callers keep working.

The permission notice call is AgeVerifier's as is: Banwatch's PermissionNotice.notify takes the same arguments.
fastlane() is shared by all three bots (overhaul item 01-8).
"""
import asyncio
import inspect
import logging
import math
import time

import discord
from discord_py_utilities.exceptions import NoChannelException, NoPermissionException

from classes.configdata import KeyNotFound
from classes.singleton import Singleton

TASK_TIMEOUT = 600
# Most fastlane tasks running at once; more wait for a free slot (still ahead of the queue).
FASTLANE_LIMIT = 3


def describe_task(task, include_args: bool = False) -> str:
    """Best-effort, human-readable description of a queued task for logging.

    For coroutines this digs into the object so a queue error points back to the real
    call site instead of just "send_message": the qualified name, the source
    file:line where the coroutine was created, its run state, and — when
    ``include_args`` is set — the arguments still held in the (not-yet-started)
    frame. Capture this BEFORE awaiting: once the coroutine finishes, cr_frame is
    gone and the arguments with it. Everything is wrapped defensively so describing a
    task can never raise inside the error handler.
    """
    try:
        name = getattr(task, "__qualname__", None) or getattr(task, "__name__", None) or repr(task)
        if not inspect.iscoroutine(task):
            return name

        parts = [name]
        code = getattr(task, "cr_code", None)
        if code is not None:
            parts.append(f"({code.co_filename}:{code.co_firstlineno})")
        try:
            parts.append(f"[{inspect.getcoroutinestate(task)}]")
        except Exception:
            pass

        if include_args:
            frame = getattr(task, "cr_frame", None)
            f_locals = getattr(frame, "f_locals", None) if frame is not None else None
            if f_locals:
                rendered_args = []
                for key, value in f_locals.items():
                    if key == "self":
                        continue
                    try:
                        rendered = repr(value)
                    except Exception:
                        rendered = f"<unrepresentable {type(value).__name__}>"
                    if len(rendered) > 200:
                        rendered = rendered[:200] + "…"
                    rendered_args.append(f"{key}={rendered}")
                if rendered_args:
                    parts.append("args(" + ", ".join(rendered_args) + ")")

        return " ".join(parts)
    except Exception as e:
        return f"{getattr(task, '__name__', repr(task))} <describe failed: {e}>"


def _extract_task_channel(task):
    """Best-effort pull of the `channel` argument from a not-yet-started coroutine.

    Used so a permission failure in a queued send can be reported against the actual
    channel. Returns None for non-coroutines, started/finished coroutines, or tasks
    with no `channel` argument.

    """
    try:
        if not inspect.iscoroutine(task):
            return None
        frame = getattr(task, "cr_frame", None)
        f_locals = getattr(frame, "f_locals", None) if frame is not None else None
        if not f_locals:
            return None
        return f_locals.get("channel")
    except Exception:
        return None


class Queue(metaclass=Singleton):
    high_priority_queue = []
    normal_priority_queue = []
    low_priority_queue = []
    task_finished = True
    # monotonic timestamp of when the task currently being awaited started, or None when
    # idle. The watchdog in modules/queuetask.py uses it to spot a wedged queue.
    task_started_at = None
    # Fastlane state: (loop, semaphore), the asyncio tasks not yet finished, and how many are running now.
    _fastlane_gate = None
    fastlane_running = set()
    fastlane_active = 0

    def clear(self) :
        self.high_priority_queue = []
        self.normal_priority_queue = []
        self.low_priority_queue = []
        self.task_finished = True
        self.task_started_at = None

    def status(self) :
        return f"Remaining queue: High: {len(self.high_priority_queue)} Normal: {len(self.normal_priority_queue)} Low: {len(self.low_priority_queue)} Estimated time: {round(math.ceil(self.get_queue_time()) / 60, 2)} minutes"

    def empty(self):
        return len(self.high_priority_queue) == 0 and len(self.normal_priority_queue) == 0 and len(self.low_priority_queue) == 0

    def add(self, task, priority: int = 1) -> float:
        """Adds a task to the queue with a priority of high(2), normal(1), or low(0)"""
        # noinspection PyUnreachableCode
        match priority:
            case 2:
                self.high_priority_queue.append(task)
            case 1:
                self.normal_priority_queue.append(task)
            case 0:
                self.low_priority_queue.append(task)
            case _:
                self.normal_priority_queue.append(task)
        return round(self.get_queue_time() / 60, 2)

    def remove(self, task):
        if task in self.high_priority_queue:
            self.high_priority_queue.remove(task)
        if task in self.normal_priority_queue:
            self.normal_priority_queue.remove(task)
        if task in self.low_priority_queue:
            self.low_priority_queue.remove(task)

    def process(self):
        if len(self.high_priority_queue) > 0:
            return self.high_priority_queue.pop(0)
        if len(self.normal_priority_queue) > 0:
            return self.normal_priority_queue.pop(0)
        if len(self.low_priority_queue) > 0:
            return self.low_priority_queue.pop(0)
        return None

    async def start(self):
        if not self.task_finished or self.empty() :
            return
        self.task_finished = False
        self.task_started_at = time.monotonic()
        try:
            await self._run_next()
        finally:
            # Always hand the queue back, whatever happened. `except Exception` below
            # cannot see CancelledError (or any other BaseException), and a single one
            # escaping used to leave task_finished False forever - every later task then
            # sat in the queue untouched, which looks exactly like the bot dying halfway
            # through a verification.
            self.task_finished = True
            self.task_started_at = None
            logging.info(self.status())

    async def _run_next(self):
        await self._run_task(self.process())

    def fastlane(self, task) -> asyncio.Task:
        """Starts an urgent task now, beside the queue.

        It skips the tick and whatever the queue is running, and gets the same error handling as a
        queued task. At most FASTLANE_LIMIT run at once; more wait for a free slot. Only for anti-nuke
        responses, staff-mode revoke, panic/raid lockdown and channel restore: everything else goes
        through add(), so Discord's rate limits stay shared fairly.
        Must be called from the bot's event loop. Returns the asyncio task, which callers may await.
        """
        loop = asyncio.get_running_loop()
        # A Semaphore belongs to the loop that first uses it, so a new loop (tests) gets a new one.
        if self._fastlane_gate is None or self._fastlane_gate[0] is not loop:
            self._fastlane_gate = (loop, asyncio.Semaphore(FASTLANE_LIMIT))
        gate = self._fastlane_gate[1]

        async def run():
            async with gate:
                self.fastlane_active += 1
                try:
                    await self._run_task(task)
                finally:
                    self.fastlane_active -= 1

        running = loop.create_task(run())
        # Keep a reference until it finishes: the loop only holds weak references to tasks.
        self.fastlane_running.add(running)
        running.add_done_callback(self.fastlane_running.discard)
        return running

    async def _run_task(self, task):
        # Describe the task now, while a coroutine still holds its original arguments in
        # cr_frame.f_locals; after it errors the frame (and the args) are gone. The short
        # form (name + source location) goes in the routine "Processing" log; the full
        # form (with argument values) is held back and only emitted if the task fails, to
        # keep user data out of the info-level logs.
        task_desc = describe_task(task)
        task_error_desc = describe_task(task, include_args=True)
        # Grab the target channel now (if this is a send_message-style task) so a permission
        # failure below can be turned into a user-facing notice pointing at the right channel.
        captured_channel = _extract_task_channel(task)

        try:


            if not task:
                self.low_priority_queue = [i for i in self.low_priority_queue if i is not None]
                self.normal_priority_queue = [i for i in self.normal_priority_queue if i is not None]
                self.high_priority_queue = [i for i in self.high_priority_queue if i is not None]
                return
            if not inspect.iscoroutine(task):
                logging.info(f"Processing task: {task_desc}")
                task()
                return
            logging.info(f"Processing task: {task_desc}")
            if task.__name__.lower() in ["delete"]:
                await asyncio.sleep(1)
            # Bounded so one unresponsive await cannot hold up the whole queue.
            await asyncio.wait_for(task, timeout=TASK_TIMEOUT)

        except KeyNotFound as e:
            logging.warning(f"Key not found: {task_desc}: {e}")

        except NoChannelException:
            # A queued message whose target channel is unset or deleted in that guild's config (BANWATCH-A5).
            logging.warning(f"No channel for queued task {task_desc}, skipped")

        except NoPermissionException as e:
            logging.warning(f"Not enough permissions to perform task: {task_desc}: {e}")
            await self._notify_permission_issue(captured_channel)
        except discord.Forbidden as e:
            logging.warning(f"Discord Forbidden: {task_desc}: {e}")
            await self._notify_permission_issue(captured_channel)

        except discord.NotFound:
          logging.warning(f"Discord NotFound: {task_desc}")
        except asyncio.TimeoutError:
          logging.error(f"Queue task exceeded {TASK_TIMEOUT}s and was cancelled: {task_error_desc}")
        except Exception as e:
          logging.error(f"Error in queue while processing {task_error_desc}: {e}", exc_info=True)



    async def _notify_permission_issue(self, channel):
        """Turn a queued permission failure into a user-facing notice, when the guild is known."""
        try:
            guild = getattr(channel, "guild", None)
            # A Member has a guild too, but a failed DM is the member's own settings, not a server permission (AGEVERIFIER-E6).
            if guild is None or isinstance(channel, (discord.Member, discord.User)):
                # DMs and unresolved channels have no guild; nothing actionable to report.
                return
            # Lazy import to avoid a circular import at module load.
            from classes.permissions_notice import PermissionNotice
            await PermissionNotice.notify(guild, channel=channel, purpose="post an automated message")
        except Exception as e:
            logging.debug(f"Could not send queued permission notice: {e}")

    def get_queue_time(self) -> float:
        return (len(self.high_priority_queue) + len(self.normal_priority_queue) + len(self.low_priority_queue)) * 0.3

    def get_queue_items(self) -> list :
        return self.high_priority_queue + self.normal_priority_queue + self.low_priority_queue

    def export_queue(self) -> dict :
        total = {

        }

        for i in self.high_priority_queue :
            i = i.__name__ + " (high)"
            if i in total :
                total[i] += 1
            else :
                total[i] = 1
        for i in self.normal_priority_queue :
            i = i.__name__ + " (normal)"
            if i in total :
                total[i] += 1
            else :
                total[i] = 1
        for i in self.low_priority_queue :
            i = i.__name__ + " (low)"
            if i in total :
                total[i] += 1
            else :
                total[i] = 1

        return total


# Banwatch's callers use the old lowercase name.
queue = Queue
