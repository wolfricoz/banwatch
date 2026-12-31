"""Tests for scripts/check_env.py, which update.sh runs to find settings that are missing in main.env.

Everything happens in temporary folders. The real main.env is never opened, and no database is needed.
"""
import ast
import contextlib
import io
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values

from scripts import check_env

ROOT = Path(__file__).resolve().parents[2]
# Read by the code, but not a setting for main.env: RPSECSECRET is the old name of API_TOKEN.
NOT_SETTINGS = {"RPSECSECRET"}
# These read a key whose name is in a variable, so the scan can't see it there. UNSEEN has the ones it sees nowhere.
READS_ANY_KEY = {"api/auth/auth.py", "classes/settings.py", "classes/support/subject_export.py", "modules/Support.py"}
UNSEEN = {"API_TOKEN", "SUPPORT_FORUM", "SUGGESTION_FORUM"}

SETTINGS = """# How this file works.

# [required] The login token.
# Example: abc
TOKEN=
# [required] The port.
PORT="5432"

# Heading

# Where notices go,
# on two lines.
# Example: 123
CHANNEL=
# On or off.
DEBUG=FALSE
# [secret] Opens the door.
OPENER=
# Shared by two keys.
FEED_ID=
FEED_SECRET=
"""
COMPLETE = "TOKEN=t\nPORT=1\nCHANNEL=2\nDEBUG=TRUE\nOPENER=o\nFEED_ID=3\nFEED_SECRET=s\n"


class Case(unittest.TestCase) :
	"""A folder with its own main.env and .env.example."""

	def setUp(self) :
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		self.folder = Path(folder.name)
		self.env = self.folder / "main.env"
		self.example = self.folder / ".env.example"
		self.example.write_text(SETTINGS, encoding="utf-8")

	def run_check(self, answers: dict | None = None, terminal: bool = True) -> int :
		"""Runs the check. `answers` has what is typed per prompt; a list is typed in turn, an exception is raised."""
		self.typed, self.hidden = [], []
		left = {key : list(value) if isinstance(value, list) else [value] for key, value in (answers or {}).items()}

		def answer(asked: list) :
			def reply(prompt: str = "") -> str :
				key = prompt.split(":")[0]
				asked.append(key)
				value = left[key].pop(0) if left.get(key) else ""
				if isinstance(value, type) :
					raise value
				return value
			return reply

		self.output = io.StringIO()
		with patch("builtins.input", answer(self.typed)), patch.object(check_env, "getpass", answer(self.hidden)), \
				patch.object(sys, "stdin") as stdin, contextlib.redirect_stdout(self.output) :
			stdin.isatty.return_value = terminal
			code = check_env.main(self.env, self.example)
		self.assertEqual(sorted(p.name for p in self.folder.iterdir() if p.name.startswith(".env.part")), [])
		return code

	def text(self) -> str :
		return self.env.read_text(encoding="utf-8")


class TestReadSettings(Case) :

	def setUp(self) :
		super().setUp()
		self.settings = {setting.name : setting for setting in check_env.read_settings(self.example)}

	def test_reads_the_comment_above_a_key(self) :
		self.assertEqual(self.settings["TOKEN"], check_env.Setting("TOKEN", "The login token.", "abc", "", True, True))
		self.assertEqual(self.settings["CHANNEL"], check_env.Setting("CHANNEL", "Where notices go, on two lines.", "123", "", False, False))
		self.assertEqual(self.settings["PORT"].default, "5432")

	def test_keys_below_each_other_share_a_comment(self) :
		self.assertEqual(self.settings["FEED_ID"].description, "Shared by two keys.")
		self.assertEqual(self.settings["FEED_SECRET"].description, "Shared by two keys.")

	def test_secret_by_name_or_by_tag(self) :
		self.assertEqual({name for name, setting in self.settings.items() if setting.secret}, {"TOKEN", "OPENER", "FEED_SECRET"})


class TestAutomaticRun(Case) :
	"""Without a terminal, as from cron."""

	def test_complete(self) :
		self.env.write_text(COMPLETE)
		self.assertEqual(self.run_check(terminal=False), 0)
		self.assertEqual(self.output.getvalue(), "No settings are missing in main.env.\n")

	def test_missing_optional_is_a_notice(self) :
		self.env.write_text("TOKEN=t\nPORT=1\n")
		self.assertEqual(self.run_check(terminal=False), 0)
		self.assertIn("CHANNEL (optional)", self.output.getvalue())
		self.assertIn("Where notices go, on two lines.", self.output.getvalue())
		self.assertEqual(self.text(), "TOKEN=t\nPORT=1\n")

	def test_missing_or_empty_required_stops(self) :
		for text in (COMPLETE.replace("TOKEN=t\n", ""), COMPLETE.replace("TOKEN=t\n", "TOKEN=\n"),
		             COMPLETE.replace("TOKEN=t\n", "#TOKEN=\n"), COMPLETE.replace("TOKEN=t\n", "TOKEN\n")) :
			with self.subTest(text) :
				self.env.write_text(text)
				self.assertEqual(self.run_check(terminal=False), 1)
				self.assertIn("The bot can't run without: TOKEN\n", self.output.getvalue())
				self.assertEqual(self.text(), text)

	def test_never_asks_also_without_a_file(self) :
		self.assertEqual(self.run_check(terminal=False), 1)
		self.assertEqual(self.typed + self.hidden, [])
		self.assertFalse(self.env.exists())

	def test_really_without_a_terminal(self) :
		"""The command as update.sh runs it, with nothing to read from."""
		done = subprocess.run([sys.executable, "-m", "scripts.check_env"], cwd=self.folder, input="",
		                      capture_output=True, text=True, timeout=60, env=os.environ | {"PYTHONPATH" : str(ROOT)})
		self.assertEqual((done.returncode, done.stderr), (1, ""))
		self.assertIn("The bot can't run without: TOKEN, PORT", done.stdout)


class TestQuestions(Case) :

	def test_asks_only_for_what_is_missing_and_explains_it(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2\n", ""))
		self.assertEqual(self.run_check({"CHANNEL" : "77"}), 0)
		self.assertEqual((self.typed, self.hidden), (["CHANNEL"], []))
		self.assertIn("Where notices go, on two lines.", self.output.getvalue())
		self.assertIn("Example: 123", self.output.getvalue())
		self.assertEqual(dotenv_values(self.env)["CHANNEL"], "77")

	def test_empty_optional_is_a_choice(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2", "CHANNEL="))
		self.assertEqual(self.run_check(), 0)
		self.assertEqual(self.typed, [])

	def test_skipped_optional_stays_missing_and_is_not_asked_again(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2\n", ""))
		self.assertEqual(self.run_check(), 0)
		self.assertNotIn("CHANNEL", dotenv_values(self.env))
		self.assertEqual(self.typed, ["CHANNEL"])
		self.assertEqual(self.run_check(), 0)
		self.assertEqual(self.typed, [])
		self.assertEqual(self.run_check(terminal=False), 0)
		self.assertNotIn("CHANNEL", self.output.getvalue())

	def test_a_sentence_about_a_key_is_not_a_choice(self) :
		self.env.write_text("# CHANNEL=1 would be nice\n" + COMPLETE.replace("CHANNEL=2\n", ""))
		self.run_check()
		self.assertEqual(self.typed, ["CHANNEL"])

	def test_enter_takes_the_default(self) :
		self.env.write_text(COMPLETE.replace("DEBUG=TRUE\n", "").replace("PORT=1\n", ""))
		self.assertEqual(self.run_check(), 0)
		self.assertEqual((dotenv_values(self.env)["DEBUG"], dotenv_values(self.env)["PORT"]), ("FALSE", "5432"))

	def test_skipped_required_stops_and_is_asked_again(self) :
		self.env.write_text(COMPLETE.replace("TOKEN=t\n", ""))
		for _ in range(2) :
			self.assertEqual(self.run_check(), 1)
			self.assertEqual(self.hidden, ["TOKEN"])

	def test_fills_in_an_empty_required_one(self) :
		self.env.write_text(COMPLETE.replace("TOKEN=t", "TOKEN="))
		self.assertEqual(self.run_check({"TOKEN" : "new"}), 0)
		self.assertEqual(dotenv_values(self.env)["TOKEN"], "new")

	def test_secrets_are_hidden_and_no_value_is_printed(self) :
		self.env.write_text("PORT=old-value\n")
		self.assertEqual(self.run_check({"TOKEN" : "typed-token", "OPENER" : "typed-opener", "FEED_SECRET" : "typed-feed"}), 0)
		self.assertEqual(self.hidden, ["TOKEN", "OPENER", "FEED_SECRET"])
		self.assertNotIn("typed-", self.output.getvalue())
		self.assertNotIn("old-value", self.output.getvalue())

	def test_an_arrow_key_is_asked_again(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2\n", ""))
		self.assertEqual(self.run_check({"CHANNEL" : ["12\x1b[D3", "123"]}), 0)
		self.assertEqual(dotenv_values(self.env)["CHANNEL"], "123")

	def test_stopping_keeps_the_answers_so_far(self) :
		for stop in (KeyboardInterrupt, EOFError) :
			with self.subTest(stop) :
				self.env.write_text(COMPLETE.replace("CHANNEL=2\n", "").replace("FEED_ID=3\n", ""))
				self.assertEqual(self.run_check({"CHANNEL" : "77", "FEED_ID" : stop}), 1)
				self.assertEqual(dotenv_values(self.env)["CHANNEL"], "77")
				self.assertNotIn("FEED_ID", dotenv_values(self.env))

	def test_offers_to_make_the_file(self) :
		question = "There is no main.env yet. Make one now? [Y/n] "
		self.assertEqual(self.run_check({question : "n"}), 1)
		self.assertFalse(self.env.exists())
		self.assertEqual(self.run_check({"TOKEN" : "t"}), 0)
		self.assertEqual(dotenv_values(self.env), {"TOKEN" : "t", "PORT" : "5432", "DEBUG" : "FALSE"})


class TestWriting(Case) :

	def test_reads_back_what_was_typed(self) :
		self.env.write_text("FIRST=1\n")
		for value in ("plain", " two words ", "a#b #c", "it's", 'say "hi"', "back\\slash\\", "\\'", "$HOME", "${FIRST}", "$${FIRST}}",
		              "${FIRST:-x}", "${", "a=b", "`id`", "é€🙂", "'", "\\n", "\\", "\\\\", "$\\", "${\\", "a", "'\\") :
			with self.subTest(value) :
				check_env.append(self.env, f"KEY={check_env.quote(value)}", {"KEY" : value})
				self.assertEqual(dotenv_values(self.env), {"FIRST" : "1", "KEY" : value})

	def test_existing_text_stays_as_it_was(self) :
		for old in (b"# mine\r\nB = 'x' # why\r\n\r\nA=\"y\"\r\n", b"B=x\n# end\n\n", "# é\nA=1\n".encode()) :
			with self.subTest(old) :
				self.env.write_bytes(old)
				check_env.append(self.env, "KEY='v'", {"KEY" : "v"})
				self.assertEqual(self.env.read_bytes(), old + b"KEY='v'\n")

	def test_adds_a_final_newline_first(self) :
		self.env.write_bytes(b"A=1")
		check_env.append(self.env, "KEY='v'", {"KEY" : "v"})
		self.assertEqual(self.env.read_bytes(), b"A=1\nKEY='v'\n")

	def test_an_interruption_leaves_the_old_file(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2\n", ""))
		before = self.env.read_bytes()
		for step in ("fsync", "replace") :
			for error, code in ((KeyboardInterrupt, 1), (OSError("disk full"), 1)) :
				with self.subTest(step=step, error=error), patch.object(check_env.os, step, side_effect=error) :
					self.assertEqual(self.run_check({"CHANNEL" : "77"}), code)
					self.assertEqual(self.env.read_bytes(), before)

	def test_refuses_when_an_open_quote_would_swallow_the_line(self) :
		self.env.write_text(COMPLETE.replace("CHANNEL=2\n", "") + "BROKEN='secret-text\n")
		before = self.env.read_bytes()
		with self.assertLogs("dotenv", "WARNING") :
			self.assertEqual(self.run_check({"CHANNEL" : "77"}), 1)
		self.assertIn("a quote that isn't closed", self.output.getvalue())
		self.assertNotIn("secret-text", self.output.getvalue())
		self.assertEqual(self.env.read_bytes(), before)

	def test_a_file_that_is_not_text(self) :
		self.env.write_bytes(b"TOKEN=secret-\xff\n")
		self.assertEqual(self.run_check(), 1)
		self.assertIn("it isn't UTF-8 text", self.output.getvalue())
		self.assertNotIn("secret-", self.output.getvalue())

	@unittest.skipIf(os.name == "nt", "Windows has no such permissions")
	def test_permissions(self) :
		check_env.append(self.env, "A='1'", {"A" : "1"})
		self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), 0o600, "a new file is for its owner only")
		for mode in (0o640, 0o600, 0o664) :
			self.env.chmod(mode)
			check_env.append(self.env, "A='1'", {"A" : "1"})
			self.assertEqual(stat.S_IMODE(self.env.stat().st_mode), mode)

	@unittest.skipIf(os.name == "nt", "Making a link needs extra rights on Windows")
	def test_a_link_stays_a_link(self) :
		real = self.folder / "elsewhere"
		real.write_text("A=1\n")
		self.env.symlink_to(real)
		check_env.append(self.env, "B='2'", {"B" : "2"})
		self.assertTrue(self.env.is_symlink())
		self.assertEqual(real.read_text(), "A=1\nB='2'\n")


def keys_read(code: str) -> tuple[set[str], bool] :
	"""The names in os.getenv("X"), number("X"), os.environ.get("X") and os.environ["X"], and whether one is unknown."""
	found = []
	for node in ast.walk(ast.parse(code)) :
		if isinstance(node, ast.Call) and node.args :
			if ast.unparse(node.func) in ("getenv", "os.getenv", "number", "environ.get", "os.environ.get") :
				found.append(node.args[0])
		elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) :
			if ast.unparse(node.value) in ("environ", "os.environ") :
				found.append(node.slice)
	names = {node.value for node in found if isinstance(node, ast.Constant)}
	return names, any(not isinstance(node, ast.Constant) for node in found)


def numbers_at_start(code: str) -> set[str] :
	"""The keys that int(os.getenv("X")) or float(os.getenv("X")) reads while the file loads, so outside functions."""
	names, todo = set(), [ast.parse(code)]
	while todo :
		node = todo.pop()
		if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) :
			continue
		if isinstance(node, ast.Call) and ast.unparse(node.func) in ("int", "float") :
			names |= keys_read(ast.unparse(node))[0]
		todo += ast.iter_child_nodes(node)
	return names


class TestRealFiles(unittest.TestCase) :
	"""The real .env.example against the real code."""

	def setUp(self) :
		self.settings = {setting.name : setting for setting in check_env.read_settings(ROOT / ".env.example")}
		folders = ("alembic", "api", "classes", "data", "database", "listeners", "modules", "project", "resources", "scripts",
		           "view")
		files = [*ROOT.glob("*.py"), *(file for folder in folders for file in (ROOT / folder).rglob("*.py"))]
		self.code = {file.relative_to(ROOT).as_posix() : file.read_text(encoding="utf-8") for file in files}

	def test_every_setting_the_code_reads_is_described(self) :
		for name, code in self.code.items() :
			with self.subTest(name) :
				keys, unknown = keys_read(code)
				self.assertEqual(keys - NOT_SETTINGS - self.settings.keys(), set(), "describe these in .env.example")
				self.assertTrue(not unknown or name in READS_ANY_KEY, "reads a key whose name this test can't see")
		self.assertLessEqual(UNSEEN, self.settings.keys())

	def test_every_described_setting_is_read(self) :
		read = set().union(*(keys_read(code)[0] for code in self.code.values()))
		self.assertEqual(self.settings.keys() - read - UNSEEN, set())

	def test_the_scan_sees_every_way_to_read_a_key(self) :
		keys, unknown = keys_read("number('A', 0); os.getenv('B', 1); os.environ.get('C'); os.environ['D']; os.environ['SET'] = '1'")
		self.assertEqual((keys, unknown), ({"A", "B", "C", "D"}, False))
		self.assertTrue(keys_read("os.getenv(name)")[1])

	def test_an_optional_number_does_not_stop_the_start_up(self) :
		"""int(os.getenv("X")) fails on an empty or wrong value. Optional ones go through classes/settings.py."""
		self.assertEqual(numbers_at_start("A = int(os.getenv('A'))\ndef f() : return int(os.getenv('B'))"), {"A"})
		optional = {name for name, setting in self.settings.items() if not setting.required}
		for name, code in self.code.items() :
			with self.subTest(name) :
				self.assertEqual(numbers_at_start(code) & optional, set())

	def test_every_setting_has_a_description(self) :
		for setting in self.settings.values() :
			with self.subTest(setting.name) :
				self.assertTrue(setting.description)
				self.assertNotRegex(setting.description, r"\[(required|secret)\]", "a tag belongs at the start of the comment")
				self.assertFalse(setting.secret and setting.default, "a secret has no default")

	def test_what_the_bot_needs(self) :
		self.assertEqual({name for name, setting in self.settings.items() if setting.required},
		                 {"DISCORD_TOKEN", "DB", "OWNER", "GUILD", "BANS", "APPROVED", "DENIED", "DEV"})
		self.assertTrue(self.settings["DB"].secret, "it has the password in it")

	def test_does_not_import_the_bot(self) :
		"""Importing the database connects to it, which needs a complete main.env."""
		code = "import sys, scripts.check_env; print({'database', 'data', 'classes', 'main'} & {m.split('.')[0] for m in sys.modules})"
		done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, check=True)
		self.assertEqual(done.stdout.strip(), "set()")

	def test_update_runs_it_before_the_migration(self) :
		text = (ROOT / "update.sh").read_text(encoding="utf-8")
		steps = [text.index(step) for step in ("pip install -r", "! python -m scripts.check_env", "! alembic upgrade", 'rm "$PENDING"')]
		self.assertEqual(steps, sorted(steps))


if __name__ == "__main__" :
	unittest.main()
