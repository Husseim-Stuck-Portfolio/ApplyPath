"""The Update button's script, run for real against temporary Git repositories (no network, no real install)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import self_update, update  # noqa: E402

GIT = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "init.defaultBranch=main"]


class ScriptTextTests(unittest.TestCase):
    def test_only_release_tags_are_written_into_a_script(self):
        for tag in ("main", "v1.2", "v1.2.3; rm -rf ~", "$(whoami)"):
            with self.assertRaises(self_update.UpdateError):
                self_update.bash_script(Path("/tmp/x"), tag, 1)
            with self.assertRaises(self_update.UpdateError):
                self_update.powershell_script(Path("C:/x"), tag, 1)

    def test_folder_names_with_spaces_and_quotes_are_quoted(self):
        bash = self_update.bash_script(PurePosixPath("/Users/a b/it's here"), "v0.2.0", 42)
        self.assertIn("ROOT='/Users/a b/it'\"'\"'s here'", bash)
        powershell = self_update.powershell_script(PureWindowsPath("C:/Users/a b/it's here"), "v0.2.0", 42)
        self.assertIn("$Root = 'C:\\Users\\a b\\it''s here'", powershell)

    @unittest.skipIf(sys.platform == "win32" or not shutil.which("bash"), "the bash script is for macOS and Linux")
    def test_bash_script_syntax(self):
        script = self_update.bash_script(PurePosixPath("/tmp/a b"), "v0.2.0", 42)
        checked = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_script_file_per_system(self):
        with tempfile.TemporaryDirectory() as folder:
            mac = self_update.write_script(Path(folder), Path(folder), "v0.2.0", 1, platform="darwin")
            linux = self_update.write_script(Path(folder), Path(folder), "v0.2.0", 1, platform="linux")
            windows = self_update.write_script(Path(folder), Path(folder), "v0.2.0", 1, platform="win32")
            self.assertEqual([mac.name, linux.name, windows.name], ["update.command", "update.sh", "update.ps1"])
            if sys.platform != "win32":
                self.assertTrue(os.access(mac, os.X_OK))
            self.assertTrue(windows.read_bytes().startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM for Windows PowerShell

    def test_no_terminal_on_linux_is_reported(self):
        with mock.patch.object(self_update.shutil, "which", return_value=None):
            with self.assertRaises(self_update.UpdateError):
                self_update.open_in_terminal(Path("/tmp/update.sh"), platform="linux")

    def test_powershell_scripts_have_no_drive_style_variables(self):
        # "$Tag: text" makes PowerShell read a drive-qualified variable and refuse the whole script.
        import re

        scripts = [self_update.powershell_script(PureWindowsPath("C:/x"), "v0.2.0", 42),
                   self_update.powershell_zip_script(PureWindowsPath("C:/x"), "v0.2.0", "v0.1.0", 42, PureWindowsPath("C:/x/data"))]
        for script in scripts:
            self.assertEqual(re.findall(r"\$(?!env:)[A-Za-z_]\w*:", script), [])

    def test_relaunch_reuses_the_open_page(self):
        bash = self_update.bash_script(PurePosixPath("/tmp/x"), "v0.2.0", 42, port=8502)
        self.assertIn("HIRONDESK_NO_BROWSER=1 HIRONDESK_PORT=8502 exec ./run.sh", bash)
        powershell = self_update.powershell_script(PureWindowsPath("C:/x"), "v0.2.0", 42, port=8502)
        self.assertIn("$env:HIRONDESK_NO_BROWSER = '1'\n$env:HIRONDESK_PORT = '8502'\n& .\\run.ps1", powershell)
        self.assertIn("HIRONDESK_NO_BROWSER=1 exec ./run.sh", self_update.bash_script(PurePosixPath("/tmp/x"), "v0.2.0", 42))

    def test_launchers_honour_the_relaunch_settings(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("run.sh", "run.ps1"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertIn("HIRONDESK_NO_BROWSER", text)
            self.assertIn("--server.headless=true", text)
            self.assertIn("HIRONDESK_PORT", text)

    def test_overlay_names_the_version_and_cannot_break_out_of_its_script(self):
        page = self_update.overlay_html("v0.2.1")
        self.assertIn("Updating Hirondesk to v0.2.1", page)
        self.assertIn("/_stcore/health", page)
        self.assertEqual(page.count("</script>"), 1)
        self.assertTrue(page.rstrip().endswith("</script>"))

    def test_manual_steps(self):
        self.assertIn("git checkout v0.2.0", self_update.manual_steps("v0.2.0", platform="darwin"))
        self.assertIn(".\\install.ps1 -Update", self_update.manual_steps("v0.2.0", platform="win32"))


class CanUpdateTests(unittest.TestCase):
    def test_fake_version_cannot_update(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {update.FAKE_VERSION_VARIABLE: "v0.0.1"}):
                self.assertFalse(self_update.can_update(Path(folder))[0])

    def test_zip_copy_needs_its_python_environment_and_known_version(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {update.FAKE_VERSION_VARIABLE: ""}):
            allowed, reason = self_update.can_update(Path(folder))
            self.assertFalse(allowed)
            self.assertIn("Python environment", reason)
            python = Path(folder) / (".venv/Scripts/python.exe" if sys.platform == "win32" else ".venv/bin/python")
            python.parent.mkdir(parents=True)
            python.write_text("")
            self.assertTrue(self_update.can_update(Path(folder))[0])
            with self.assertRaises(self_update.UpdateError):
                self_update.start(Path(folder), Path(folder), "v0.2.0", installed=None, dashboard_pid=1)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class EndToEndTests(unittest.TestCase):
    """A published repository with v0.1.0 and v0.2.0, a user's clone on v0.1.0, and a fake dashboard."""

    WINDOWS = sys.platform == "win32"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.origin, self.clone, self.data = base / "origin.git", base / "user copy", base / "user copy" / ".application-autopilot"
        work = base / "work"
        self.git(base, "init", "-q", "--bare", str(self.origin))
        self.git(base, "init", "-q", str(work))
        self.release(work, "v0.1.0", install_fails=False)
        self.git(work, "remote", "add", "origin", str(self.origin))
        self.git(work, "push", "-q", "origin", "main", "--tags")
        self.git(base, "clone", "-q", str(self.origin), str(self.clone))
        self.git(self.clone, "-c", "advice.detachedHead=false", "checkout", "-q", "v0.1.0")
        self.data.mkdir()
        (self.data / "answers.json").write_text("my private answers")  # user data: ignored by Git, must survive
        self.work = work

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, folder, *args):
        subprocess.run([*GIT, *args], cwd=folder, check=True, capture_output=True)

    def release(self, work, tag, *, install_fails):
        (work / ".gitignore").write_text(".application-autopilot/\nlog.txt\n")
        (work / "VERSION.txt").write_text(tag)
        code = 1 if install_fails else 0
        (work / "install.sh").write_text(f'#!/bin/bash\necho "install $1" >> log.txt\nexit {code}\n')
        (work / "run.sh").write_text('#!/bin/bash\necho "started $(cat VERSION.txt) no-browser=${HIRONDESK_NO_BROWSER:-} port=${HIRONDESK_PORT:-}" >> log.txt\n')
        (work / "install.ps1").write_text('param([switch]$Update)\nAdd-Content log.txt "install -Update"\n' + ('throw "install failed"\n' if install_fails else ""))
        (work / "run.ps1").write_text('Add-Content log.txt ("started " + (Get-Content VERSION.txt -Raw).Trim() + " no-browser=" + $env:HIRONDESK_NO_BROWSER + " port=" + $env:HIRONDESK_PORT)\n')
        for name in ("install.sh", "run.sh"):
            (work / name).chmod(0o755)
        self.git(work, "add", ".")
        self.git(work, "update-index", "--chmod=+x", "install.sh", "run.sh")
        self.git(work, "commit", "-q", "-m", tag)
        self.git(work, "tag", tag)

    def publish(self, tag, *, install_fails=False):
        self.release(self.work, tag, install_fails=install_fails)
        self.git(self.work, "push", "-q", "origin", "main", "--tags")

    def run_update(self, tag):
        dashboard = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        threading.Thread(target=dashboard.wait, daemon=True).start()  # reap it as soon as it stops
        try:
            script = self_update.write_script(self.data, self.clone, tag, dashboard.pid, port=8765)
            command = (["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] if self.WINDOWS
                       else ["bash", str(script)])
            environment = {**os.environ, "HIRONDESK_UPDATE_NO_PAUSE": "1", "HIRONDESK_UPDATE_DELAY": "0"}
            finished = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=120, env=environment, stdin=subprocess.DEVNULL)
            dashboard.wait(timeout=10)  # the script stopped the dashboard
            return finished
        finally:
            if dashboard.poll() is None:
                dashboard.kill()

    def version(self):
        return (self.clone / "VERSION.txt").read_text()

    def log(self):
        path = self.clone / "log.txt"
        return path.read_text() if path.exists() else ""

    def test_update_switches_version_reinstalls_restarts_and_keeps_data(self):
        self.publish("v0.2.0")
        finished = self.run_update("v0.2.0")
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)
        self.assertEqual(self.version(), "v0.2.0")
        self.assertIn("install", self.log())
        self.assertIn("started v0.2.0 no-browser=1 port=8765", self.log())  # no new tab, same port
        self.assertEqual((self.data / "answers.json").read_text(), "my private answers")
        self.assertFalse((self.data / self_update.KEPT_FOLDER).exists())

    def test_failed_install_goes_back_to_the_previous_version(self):
        self.publish("v0.2.0", install_fails=True)
        finished = self.run_update("v0.2.0")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("did not complete", finished.stdout)
        self.assertEqual(self.version(), "v0.1.0")
        self.assertNotIn("started", self.log())
        self.assertEqual((self.data / "answers.json").read_text(), "my private answers")

    def kept_copies(self):
        """{path: text} of the copies in changed-by-hand/<time>/ (one update, so one <time> folder)."""
        folders = list((self.data / self_update.KEPT_FOLDER).iterdir())
        self.assertEqual(len(folders), 1)
        return {path.relative_to(folders[0]).as_posix(): path.read_text() for path in folders[0].rglob("*") if path.is_file()}

    def test_files_changed_by_hand_are_kept_aside_then_replaced(self):
        self.publish("v0.2.0")
        (self.clone / "VERSION.txt").write_text("edited by hand")
        finished = self.run_update("v0.2.0")
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)
        self.assertIn("changed by hand", finished.stdout)
        self.assertEqual(self.version(), "v0.2.0")
        self.assertEqual(self.kept_copies(), {"VERSION.txt": "edited by hand"})
        stashes = subprocess.run([*GIT, "stash", "list"], cwd=self.clone, capture_output=True, text=True).stdout
        self.assertEqual(stashes.strip(), "")  # the copy is kept; Git's own note of it is cleaned up

    def test_a_failed_update_puts_changes_made_by_hand_back(self):
        self.publish("v0.2.0", install_fails=True)
        (self.clone / "VERSION.txt").write_text("edited by hand")
        finished = self.run_update("v0.2.0")
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("back in place", finished.stdout)
        self.assertEqual(self.version(), "edited by hand")

    def test_unknown_tag_leaves_everything_as_it_was(self):
        finished = self.run_update("v9.9.9")
        self.assertNotEqual(finished.returncode, 0)
        self.assertEqual(self.version(), "v0.1.0")


if __name__ == "__main__":
    unittest.main()
