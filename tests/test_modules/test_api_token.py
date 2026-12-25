"""Tests for the API token: the API_TOKEN rename with its legacy fallback, and rotate_api_token.py.

The rotation script edits live env files with a secret in them (BanWatch's, AgeVerifier's and optionally Forum
Manager's), so the tests cover what must never go wrong: other lines survive, every file ends up with the same
token, the legacy key is removed, nothing is written when a file is missing, and the token never appears in the
output.
"""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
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
		self.assertNotIn("Forum Manager was not updated", output)

	def test_main_without_forummanager_leaves_it_alone_and_prints_a_reminder(self) :
		forummanager = self._forummanager()
		before = forummanager.read_bytes()
		code, output = self._main()
		self.assertEqual(code, 0)
		self.assertEqual(forummanager.read_bytes(), before)
		token = _value(self.banwatch, "API_TOKEN")
		self.assertEqual(_value(self.ageverifier, "BANWATCH_TOKEN"), token)
		self.assertNotIn(token, output)
		self.assertIn("Forum Manager was not updated", output)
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


if __name__ == "__main__" :
	unittest.main()
