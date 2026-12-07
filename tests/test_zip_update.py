"""Updating a copy installed from a release ZIP (no Git): real archives, real folders, no network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from application_autopilot import self_update, zip_update  # noqa: E402

WINDOWS = sys.platform == "win32"


def release_files(version: str, *, install_fails: bool = False) -> dict[str, tuple[str, int]]:
    """A tiny Hirondesk release: {path: (text, unix mode)}."""
    files = {
        "pyproject.toml": (f'version = "{version}"\n', 0o644),
        "VERSION.txt": (version, 0o644),
        "install.sh": (f'#!/bin/bash\necho "install $1" >> log.txt\nexit {1 if install_fails else 0}\n', 0o755),
        "run.sh": ('#!/bin/bash\necho "started $(cat VERSION.txt) no-browser=${HIRONDESK_NO_BROWSER:-} port=${HIRONDESK_PORT:-}" >> log.txt\n', 0o755),
        "install.ps1": ('param([switch]$Update)\nAdd-Content log.txt "install -Update"\n' + ('throw "install failed"\n' if install_fails else ""), 0o644),
        "run.ps1": ('Add-Content log.txt ("started " + (Get-Content VERSION.txt -Raw).Trim() + " no-browser=" + $env:HIRONDESK_NO_BROWSER + " port=" + $env:HIRONDESK_PORT)\n', 0o644),
        "src/app/core.py": (f"VERSION = '{version}'\n", 0o644),
    }
    if version == "0.1.0":
        files["src/app/old_only.py"] = ("gone in 0.2.0\n", 0o644)
    else:
        files["src/app/new_only.py"] = ("new in 0.2.0\n", 0o644)
    return files


def write_zip(path: Path, version: str, files: dict[str, tuple[str, int]]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(zipfile.ZipInfo(f"Hirondesk-{version}/"), "")
        for name, (text, mode) in files.items():
            info = zipfile.ZipInfo(f"Hirondesk-{version}/{name}")
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, text)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.archives, self.root = base / "archives", base / "Hirondesk-0.1.0"
        self.archives.mkdir()
        old = release_files("0.1.0")
        self.old_zip = write_zip(self.archives / "v0.1.0.zip", "0.1.0", old)
        for name, (text, mode) in old.items():  # what a user gets by extracting the ZIP
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())  # exact bytes, as unzipping gives (write_text would add \r on Windows)
            path.chmod(mode)
        self.data = self.root / ".application-autopilot"
        self.data.mkdir()
        (self.data / "answers.json").write_text("my private answers")
        (self.root / ".env").write_text("MY_KEY=secret")
        (self.root / "Hirondesk.command").write_text("launcher")
        (self.root / "my notes.txt").write_text("a file the user added")

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, *, install_fails=False):
        write_zip(self.archives / "v0.2.0.zip", "0.2.0", release_files("0.2.0", install_fails=install_fails))

    def assert_user_files_untouched(self):
        self.assertEqual((self.data / "answers.json").read_text(), "my private answers")
        self.assertEqual((self.root / ".env").read_text(), "MY_KEY=secret")
        self.assertEqual((self.root / "Hirondesk.command").read_text(), "launcher")
        self.assertEqual((self.root / "my notes.txt").read_text(), "a file the user added")


class ApplyRestoreTests(Base):
    def apply(self, keep=None):
        self.publish()
        installed = zip_update.read_archive(self.old_zip)
        new = zip_update.read_archive(self.archives / "v0.2.0.zip")
        return zip_update.apply(self.root, installed, new, self.data / "update-backup", keep)

    def test_update_writes_new_files_removes_old_ones_and_keeps_user_files(self):
        self.apply()
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.2.0")
        self.assertTrue((self.root / "src/app/new_only.py").exists())
        self.assertFalse((self.root / "src/app/old_only.py").exists())
        if not WINDOWS:
            self.assertTrue(os.access(self.root / "install.sh", os.X_OK))
        self.assert_user_files_untouched()

    def test_restore_brings_back_the_previous_version_exactly(self):
        before = {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.root.rglob("*")
                  if path.is_file() and ".application-autopilot" not in path.parts}
        self.apply()
        zip_update.restore(self.root, self.data / "update-backup")
        after = {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.root.rglob("*")
                 if path.is_file() and ".application-autopilot" not in path.parts}
        self.assertEqual(after, before)

    def test_files_changed_by_hand_stop_the_update_before_anything_changes(self):
        (self.root / "src/app/core.py").write_text("edited by hand")
        with self.assertRaises(zip_update.UpdateFailed) as caught:
            self.apply()
        self.assertIn("src/app/core.py", str(caught.exception))
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.1.0")
        self.assertFalse((self.data / "update-backup" / "changes.json").exists())

    def test_files_changed_by_hand_are_kept_aside_then_replaced(self):
        (self.root / "src/app/core.py").write_text("edited by hand")
        (self.root / "src/app/old_only.py").write_text("also edited")
        keep = self.data / "changed-by-hand" / "now"
        self.assertEqual(self.apply(keep), ["src/app/core.py", "src/app/old_only.py"])
        self.assertEqual((keep / "src/app/core.py").read_text(), "edited by hand")
        self.assertEqual((keep / "src/app/old_only.py").read_text(), "also edited")
        self.assertEqual((self.root / "src/app/core.py").read_text(), "VERSION = '0.2.0'\n")
        self.assertFalse((self.root / "src/app/old_only.py").exists())
        zip_update.restore(self.root, self.data / "update-backup")  # a failed install afterwards
        self.assertEqual((self.root / "src/app/core.py").read_text(), "edited by hand")

    def test_line_ending_changes_alone_do_not_count_as_edits(self):
        path = self.root / "src/app/core.py"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.apply()
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.2.0")

    def test_an_old_backup_is_never_reused(self):
        stale = self.data / "update-backup"
        stale.mkdir()
        (stale / "changes.json").write_text(json.dumps({"saved": [], "added": ["VERSION.txt"]}))
        (self.root / "src/app/core.py").write_text("edited by hand")
        with self.assertRaises(zip_update.UpdateFailed):
            self.apply()
        self.assertFalse((stale / "changes.json").exists())

    def test_unsafe_or_foreign_archives_are_refused(self):
        bad = self.archives / "bad.zip"
        with zipfile.ZipFile(bad, "w") as archive:
            archive.writestr("Hirondesk-x/../../evil.txt", "x")
        with self.assertRaises(zip_update.UpdateFailed):
            zip_update.read_archive(bad)
        other = self.archives / "other.zip"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("Other-1/readme.md", "x")
        with self.assertRaises(zip_update.UpdateFailed):
            zip_update.read_archive(other)
        not_zip = self.archives / "not.zip"
        not_zip.write_text("not a zip")
        with self.assertRaises(zip_update.UpdateFailed):
            zip_update.read_archive(not_zip)


class EndToEndTests(Base):
    """The script the Update button writes, run for real with a fake running dashboard."""

    def setUp(self):
        super().setUp()
        if WINDOWS:  # python.exe alone can't run without its DLLs: make a real environment
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(self.root / ".venv")], check=True, timeout=120)
        else:
            python = self.root / ".venv/bin/python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)

    def run_update(self):
        dashboard = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        threading.Thread(target=dashboard.wait, daemon=True).start()
        try:
            script = self_update.write_script(self.data, self.root, "v0.2.0", dashboard.pid, installed="v0.1.0", port=8765)
            command = (["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] if WINDOWS
                       else ["bash", str(script)])
            environment = {**os.environ, "HIRONDESK_UPDATE_NO_PAUSE": "1", "HIRONDESK_UPDATE_DELAY": "0",
                           zip_update.LOCAL_ARCHIVES_VARIABLE: str(self.archives)}
            finished = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=120, env=environment, stdin=subprocess.DEVNULL)
            dashboard.wait(timeout=10)
            return finished
        finally:
            if dashboard.poll() is None:
                dashboard.kill()

    def log(self):
        path = self.root / "log.txt"
        return path.read_text() if path.exists() else ""

    def test_update_from_zip_installs_and_restarts(self):
        self.publish()
        finished = self.run_update()
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.2.0")
        self.assertIn("install", self.log())
        self.assertIn("started 0.2.0 no-browser=1 port=8765", self.log())
        self.assertFalse((self.data / "update-backup").exists())
        self.assert_user_files_untouched()

    def test_failed_install_restores_the_previous_version(self):
        self.publish(install_fails=True)
        finished = self.run_update()
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("did not complete", finished.stdout)
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.1.0")
        self.assertTrue((self.root / "src/app/old_only.py").exists())
        self.assertFalse((self.root / "src/app/new_only.py").exists())
        self.assertNotIn("started", self.log())
        self.assert_user_files_untouched()

    def test_files_changed_by_hand_are_kept_and_the_update_goes_on(self):
        self.publish()
        (self.root / "src/app/core.py").write_text("edited by hand")
        finished = self.run_update()
        self.assertEqual(finished.returncode, 0, finished.stdout + finished.stderr)
        self.assertIn("changed by hand", finished.stdout)
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.2.0")
        kept = list((self.data / "changed-by-hand").rglob("core.py"))
        self.assertEqual([path.read_text() for path in kept], ["edited by hand"])
        self.assert_user_files_untouched()

    def test_missing_release_leaves_everything_as_it_was(self):
        finished = self.run_update()  # v0.2.0 was never published
        self.assertNotEqual(finished.returncode, 0)
        self.assertEqual((self.root / "VERSION.txt").read_text(), "0.1.0")
        self.assert_user_files_untouched()


if __name__ == "__main__":
    unittest.main()
