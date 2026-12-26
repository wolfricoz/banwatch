"""Tests for the API token: the API_TOKEN rename with its legacy fallback, and rotate_api_token.py.

The rotation script edits live env files with a secret in them (BanWatch's, AgeVerifier's and optionally Forum
Manager's and the dashboard's), so the tests cover what must never go wrong: other lines survive (above all the
dashboard's BANWATCH_TOKEN, a different secret), every file ends up with the same token, the legacy key is
removed, owners are kept, nothing is written when a file is missing or can't be replaced, and the token never
appears in the output.
"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import rotate_api_token as rotation
from api.auth.auth import load_api_token


def _value(path: Path, key: str) -> str | None :
	for line in path.read_text(encoding="utf-8").splitlines() :
		if line.startswith(f"{key}=") :
			return line.split("=", 1)[1]
	return None


class LoadApiToken(unittest.TestCase) :
	def test_api_token_wins(self) :
		with patch.dict(os.environ, {"API_TOKEN" : "new", "RPSECSECRET" : "old"}) :
			self.assertEqual(load_api_token(), "new")

	def test_legacy_name_still_works_with_a_warning(self) :
		with patch.dict(os.environ, {"RPSECSECRET" : "old"}) :
			os.environ.pop("API_TOKEN", None)
			with self.assertLogs(level="WARNING") as logs :
				self.assertEqual(load_api_token(), "old")
		self.assertTrue(any("API_TOKEN" in line for line in logs.output))

	def test_no_token_means_none(self) :
		with patch.dict(os.environ, {}, clear=True) :
			self.assertIsNone(load_api_token())


class SetEnvValue(unittest.TestCase) :
	def test_replaces_in_place_and_keeps_everything_else(self) :
		text = "# comment\nDB=postgres://x\nexport API_TOKEN='old'\n\nDEBUG=FALSE\n"
		result = rotation.set_env_value(text, "API_TOKEN", "new")
		self.assertEqual(result, "# comment\nDB=postgres://x\nAPI_TOKEN=new\n\nDEBUG=FALSE\n")

	def test_appends_when_missing_and_removes_legacy_keys(self) :
		result = rotation.set_env_value("DB=x\nRPSECSECRET=old\n", "API_TOKEN", "new", remove=("RPSECSECRET",))
		self.assertEqual(result, "DB=x\nAPI_TOKEN=new\n")

	def test_duplicate_assignments_collapse_to_one(self) :
		result = rotation.set_env_value("A=1\nA=2\n", "A", "3")
		self.assertEqual(result, "A=3\n")

	def test_similar_key_names_are_left_alone(self) :
		result = rotation.set_env_value("API_TOKEN_OLD=keep\nMY_API_TOKEN=keep\n", "API_TOKEN", "new")
		self.assertIn("API_TOKEN_OLD=keep", result)
		self.assertIn("MY_API_TOKEN=keep", result)

	def test_windows_line_endings_are_kept(self) :
		self.assertEqual(rotation.set_env_value("A=1\r\nB=2\r\n", "A", "3"), "A=3\r\nB=2\r\n")


class Rotate(unittest.TestCase) :
	def setUp(self) :
		temp = tempfile.TemporaryDirectory()
		self.addCleanup(temp.cleanup)
		self.folder = Path(temp.name)
		self.banwatch = self.folder / "main.env"
		self.ageverifier = self.folder / ".env"
		self.banwatch.write_text("DISCORD_TOKEN=abc\nRPSECSECRET=old\n", encoding="utf-8")
		self.ageverifier.write_text("BANWATCH_URL=https://bw\nBANWATCH_TOKEN=old\n", encoding="utf-8")

	def test_both_files_get_the_same_new_token(self) :
		token = rotation.rotate(self.banwatch, self.ageverifier)
		self.assertNotEqual(token, "old")
		self.assertGreaterEqual(len(token), 48)
		self.assertEqual(_value(self.banwatch, "API_TOKEN"), token)
		self.assertEqual(_value(self.ageverifier, "BANWATCH_TOKEN"), token)
		self.assertIsNone(_value(self.banwatch, "RPSECSECRET"))
		self.assertEqual(_value(self.banwatch, "DISCORD_TOKEN"), "abc")
		self.assertEqual(_value(self.ageverifier, "BANWATCH_URL"), "https://bw")
		self.assertEqual(sorted(p.name for p in self.folder.iterdir()), [".env", "main.env"], "no temp files left")

	def test_each_rotation_is_different(self) :
		self.assertNotEqual(rotation.rotate(self.banwatch, self.ageverifier),
		                    rotation.rotate(self.banwatch, self.ageverifier))

	def test_a_missing_file_changes_nothing(self) :
		before = self.banwatch.read_text(encoding="utf-8")
		with self.assertRaises(FileNotFoundError) :
			rotation.rotate(self.banwatch, self.folder / "missing.env")
		self.assertEqual(self.banwatch.read_text(encoding="utf-8"), before)

	def _forummanager(self) -> Path :
		path = self.folder / "forummanager.env"
		path.write_text("# forum\nDISCORD_TOKEN=fm\nBANWATCH_TOKEN=old\nDEBUG=FALSE\n", encoding="utf-8")
		return path

	def _dashboard(self, key_line: str = "BANWATCH_KEY=old\n") -> Path :
		path = self.folder / "dashboard.env"
		path.write_text(f"APP_KEY=base64:x\nBANWATCH_TOKEN=discord-bot-token\n{key_line}APP_DEBUG=false\n",
		                encoding="utf-8")
		return path

	def _contents(self) -> dict[str, bytes] :
		return {path.name : path.read_bytes() for path in self.folder.iterdir()}

	def _main(self, *extra: str) -> tuple[int, str] :
		output = io.StringIO()
		with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output) :
			code = rotation.main(["--banwatch-env", str(self.banwatch), "--ageverifier-env", str(self.ageverifier),
			                      *extra])
		return code, output.getvalue()

	def test_three_files_get_the_same_new_token(self) :
		forummanager = self._forummanager()
		token = rotation.rotate(self.banwatch, self.ageverifier, forummanager_env=forummanager)
		self.assertNotEqual(token, "old")
		self.assertEqual(_value(self.banwatch, "API_TOKEN"), token)
		self.assertEqual(_value(self.ageverifier, "BANWATCH_TOKEN"), token)
		self.assertEqual(forummanager.read_text(encoding="utf-8"),
		                 f"# forum\nDISCORD_TOKEN=fm\nBANWATCH_TOKEN={token}\nDEBUG=FALSE\n")
		self.assertEqual(sorted(self._contents()), [".env", "forummanager.env", "main.env"], "no temp files left")

	def test_a_missing_third_file_changes_nothing(self) :
		before = self._contents()
		code, output = self._main("--forummanager-env", str(self.folder / "missing.env"))
		self.assertEqual(code, 1)
		self.assertIn("Not rotated", output)
		self.assertEqual(self._contents(), before)

	def test_a_failure_while_preparing_the_third_file_changes_nothing(self) :
		forummanager = self._forummanager()
		before = self._contents()
		prepare = rotation._prepare

		def fail_on_third(path: Path, content: str) -> Path :
			if path == forummanager :
				raise PermissionError("no write access")
			return prepare(path, content)

		with patch.object(rotation, "_prepare", side_effect=fail_on_third), self.assertRaises(PermissionError) :
			rotation.rotate(self.banwatch, self.ageverifier, forummanager_env=forummanager)
		self.assertEqual(self._contents(), before, "files unchanged and no temp files left")

	def test_main_with_forummanager_lists_the_file_without_a_reminder(self) :
		forummanager = self._forummanager()
		code, output = self._main("--forummanager-env", str(forummanager))
		self.assertEqual(code, 0)
		token = _value(self.banwatch, "API_TOKEN")
		self.assertEqual(_value(forummanager, "BANWATCH_TOKEN"), token)
		self.assertNotIn(token, output)
		self.assertIn(rotation.fingerprint(token), output)
		self.assertIn(str(forummanager), output)
		self.assertNotIn("Community Weaver was not updated", output)

	def test_main_without_forummanager_leaves_it_alone_and_prints_a_reminder(self) :
		forummanager = self._forummanager()
		before = forummanager.read_bytes()
		code, output = self._main()
		self.assertEqual(code, 0)
		self.assertEqual(forummanager.read_bytes(), before)
		token = _value(self.banwatch, "API_TOKEN")
		self.assertEqual(_value(self.ageverifier, "BANWATCH_TOKEN"), token)
		self.assertNotIn(token, output)
		self.assertIn("Community Weaver was not updated", output)
		self.assertIn("--forummanager-env", output)

	def test_restart_takes_all_three_programs(self) :
		with patch.object(rotation.subprocess, "run") as run :
			run.return_value.returncode = 0
			code, _ = self._main("--forummanager-env", str(self._forummanager()),
			                     "--restart", "banwatch", "ageverifier", "forummanager")
		self.assertEqual(code, 0)
		self.assertEqual([call.args[0][-1] for call in run.call_args_list],
		                 ["banwatch", "ageverifier", "forummanager"])

	def test_main_never_prints_the_token(self) :
		output = io.StringIO()
		with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output) :
			code = rotation.main(["--banwatch-env", str(self.banwatch), "--ageverifier-env", str(self.ageverifier)])
		self.assertEqual(code, 0)
		token = _value(self.banwatch, "API_TOKEN")
		self.assertNotIn(token, output.getvalue())
		self.assertIn(rotation.fingerprint(token), output.getvalue())

	def test_main_requires_the_ageverifier_env(self) :
		with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) :
			rotation.main(["--banwatch-env", str(self.banwatch)])
		self.assertEqual(_value(self.banwatch, "RPSECSECRET"), "old", "nothing rotated")

	def test_the_dashboard_gets_the_token_and_keeps_its_discord_token(self) :
		dashboard = self._dashboard()
		code, output = self._main("--dashboard-env", str(dashboard))
		self.assertEqual(code, 0)
		token = _value(self.banwatch, "API_TOKEN")
		self.assertEqual(_value(self.ageverifier, "BANWATCH_TOKEN"), token)
		self.assertEqual(dashboard.read_text(encoding="utf-8"),
		                 f"APP_KEY=base64:x\nBANWATCH_TOKEN=discord-bot-token\nBANWATCH_KEY={token}\nAPP_DEBUG=false\n")
		self.assertNotIn(token, output)
		self.assertNotIn("discord-bot-token", output)
		self.assertIn(str(dashboard), output)
		self.assertNotIn("Dashboard was not updated", output)
		self.assertIn("php artisan config:cache", output)
		self.assertIn("queue and schedule workers", output)

	def test_the_discord_token_survives_when_the_dashboard_has_no_key_yet(self) :
		dashboard = self._dashboard(key_line="")
		token = rotation.rotate(self.banwatch, self.ageverifier, dashboard_env=dashboard)
		self.assertEqual(_value(dashboard, "BANWATCH_TOKEN"), "discord-bot-token")
		self.assertEqual(_value(dashboard, "BANWATCH_KEY"), token)

	def test_the_same_file_for_two_apps_is_refused(self) :
		dashboard = self._dashboard()
		before = self._contents()
		code, output = self._main("--forummanager-env", str(dashboard), "--dashboard-env", str(dashboard))
		self.assertEqual(code, 1)
		self.assertIn("more than one app", output)
		self.assertEqual(self._contents(), before)

	def test_a_missing_dashboard_file_changes_nothing(self) :
		before = self._contents()
		code, _ = self._main("--dashboard-env", str(self.folder / "missing.env"))
		self.assertEqual(code, 1)
		self.assertEqual(self._contents(), before)

	def test_main_without_the_dashboard_leaves_it_alone_and_prints_a_reminder(self) :
		dashboard = self._dashboard()
		before = dashboard.read_bytes()
		code, output = self._main()
		self.assertEqual(code, 0)
		self.assertEqual(dashboard.read_bytes(), before)
		self.assertIn("Dashboard was not updated", output)
		self.assertIn("--dashboard-env", output)
		self.assertIn("php artisan config:cache", output)

	def test_a_file_whose_owner_cannot_be_kept_changes_nothing(self) :
		dashboard = self._dashboard()
		before = self._contents()
		stat = os.stat

		def owned_by_the_web_server(path, *args, **kwargs) :
			if Path(path) == dashboard.resolve() :
				return SimpleNamespace(st_uid=33, st_gid=33, st_mode=stat(path).st_mode)
			return stat(path, *args, **kwargs)

		with patch.object(rotation.os, "stat", side_effect=owned_by_the_web_server), \
				patch.object(rotation.os, "chown", create=True, side_effect=PermissionError("not permitted")) as chown :
			code, output = self._main("--dashboard-env", str(dashboard))
		self.assertEqual(code, 1)
		self.assertEqual(chown.call_args.args[1:], (33, 33))
		self.assertIn("sudo", output)
		self.assertEqual(self._contents(), before, "files unchanged and no temp files left")

	def test_a_symlinked_env_file_stays_a_symlink(self) :
		dashboard = self._dashboard()
		link = self.folder / "link.env"
		try :
			link.symlink_to(dashboard)
		except OSError :
			self.skipTest("symlinks need extra rights on Windows")
		token = rotation.rotate(self.banwatch, self.ageverifier, dashboard_env=link)
		self.assertTrue(link.is_symlink())
		self.assertEqual(_value(dashboard, "BANWATCH_KEY"), token)

	@unittest.skipIf(os.name == "nt", "Windows has no Unix permissions")
	def test_permissions_are_kept(self) :
		dashboard = self._dashboard()
		dashboard.chmod(0o640)
		rotation.rotate(self.banwatch, self.ageverifier, dashboard_env=dashboard)
		self.assertEqual(dashboard.stat().st_mode & 0o777, 0o640)

	def test_check_reports_each_file_without_changing_or_printing_anything_secret(self) :
		self.banwatch.write_text("API_TOKEN=shared-secret\n", encoding="utf-8")
		self.ageverifier.write_text("BANWATCH_TOKEN='shared-secret'\n", encoding="utf-8")
		dashboard = self._dashboard(key_line="BANWATCH_KEY=stale-secret\n")
		forummanager = self.folder / "forummanager.env"
		forummanager.write_text("DEBUG=FALSE\n", encoding="utf-8")
		before = self._contents()
		code, output = self._main("--check", "--forummanager-env", str(forummanager), "--dashboard-env", str(dashboard))
		self.assertEqual(code, 1)
		self.assertIn(f"{self.ageverifier} (BANWATCH_TOKEN): match", output)
		self.assertIn(f"{forummanager} (BANWATCH_TOKEN): not set", output)
		self.assertIn(f"{dashboard} (BANWATCH_KEY): differs", output)
		for secret in ("shared-secret", "stale-secret", "discord-bot-token", rotation.fingerprint("shared-secret")) :
			self.assertNotIn(secret, output)
		self.assertEqual(self._contents(), before)

	def test_check_matches_after_a_rotation(self) :
		dashboard = self._dashboard()
		self._main("--dashboard-env", str(dashboard))
		code, output = self._main("--check", "--dashboard-env", str(dashboard))
		self.assertEqual(code, 0)
		self.assertEqual(output.count(": match"), 2)

	def test_check_uses_the_legacy_token_like_banwatch_does(self) :
		self.assertEqual(rotation.check(self.banwatch, [(self.ageverifier, "BANWATCH_TOKEN")]),
		                 [(self.ageverifier, "BANWATCH_TOKEN", "match")])

	def test_check_says_when_banwatch_has_no_token(self) :
		self.banwatch.write_text("DEBUG=FALSE\n", encoding="utf-8")
		code, output = self._main("--check")
		self.assertEqual(code, 1)
		self.assertIn(f"{self.banwatch} (API_TOKEN): not set", output)
		self.assertIn(f"{self.ageverifier} (BANWATCH_TOKEN): differs", output)

	def test_check_only_needs_the_files_you_want_to_compare(self) :
		output = io.StringIO()
		with contextlib.redirect_stdout(output) :
			code = rotation.main(["--check", "--banwatch-env", str(self.banwatch),
			                      "--dashboard-env", str(self._dashboard())])
		self.assertEqual(code, 0)

	def test_check_refuses_restart_and_a_call_without_files(self) :
		with contextlib.redirect_stderr(io.StringIO()), patch.object(rotation.subprocess, "run") as run :
			with self.assertRaises(SystemExit) :
				rotation.main(["--check", "--dashboard-env", str(self._dashboard()), "--restart", "banwatch"])
			with self.assertRaises(SystemExit) :
				rotation.main(["--check", "--banwatch-env", str(self.banwatch)])
		run.assert_not_called()


if __name__ == "__main__" :
	unittest.main()
