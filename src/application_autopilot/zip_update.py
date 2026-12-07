"""Update a copy installed from a release ZIP (no Git), keeping the user's data.

The Update button copies this file to the data folder and runs it from there with the copy's own Python,
so replacing the code does not touch the script that is doing it. Standard library only, no package imports.

How it knows what to change without Git: it downloads the ZIP of the installed release *and* of the new one.
- The installed release's ZIP tells which files belong to the code. Anything else in the folder (data,
  .venv, the browser, the launcher, .env, the user's own files) is left alone.
- A code file whose content differs from the installed release was changed by hand: it is copied to the
  `--keep` folder (in the data folder) before the new release replaces it, so the user's version is not lost.
- Files of the new release are written; code files the new release no longer has are removed.
Every file it overwrites or removes is first copied to a backup folder, so `restore` puts the previous
version back exactly (used when the installer fails afterwards).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

ARCHIVE_URL = "https://github.com/{repository}/archive/refs/tags/{tag}.zip"
LOCAL_ARCHIVES_VARIABLE = "HIRONDESK_UPDATE_ARCHIVES"  # tests: a folder holding <tag>.zip files instead of GitHub
NEVER_TOUCHED = {".git", ".venv", ".application-autopilot", ".playwright-browsers", ".env"}


class UpdateFailed(RuntimeError):
    pass


def download(repository: str, tag: str, folder: Path) -> Path:
    local = os.environ.get(LOCAL_ARCHIVES_VARIABLE, "").strip()
    if local:
        path = Path(local) / f"{tag}.zip"
        if not path.is_file():
            raise UpdateFailed(f"version {tag} could not be downloaded.")
        return path
    target = Path(folder) / f"{tag}.zip"
    request = Request(ARCHIVE_URL.format(repository=repository, tag=tag), headers={"User-Agent": "Hirondesk-update"})
    try:
        with urlopen(request, timeout=60) as response, open(target, "wb") as handle:  # noqa: S310 - fixed https URL
            shutil.copyfileobj(response, handle)
    except OSError as exc:
        raise UpdateFailed(f"version {tag} could not be downloaded from GitHub ({type(exc).__name__}).") from exc
    return target


def read_archive(path: Path) -> dict[str, tuple[bytes, int]]:
    """{relative path: (content, unix mode)} for the files of a GitHub release ZIP, without its top folder."""
    files: dict[str, tuple[bytes, int]] = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                parts = PurePosixPath(info.filename).parts[1:]  # GitHub puts everything in "<repo>-<version>/"
                if not parts or any(part in {"", ".", ".."} for part in parts) or info.filename.startswith("/"):
                    raise UpdateFailed(f"unexpected file in the download: {info.filename}")
                if parts[0] in NEVER_TOUCHED:
                    continue
                files["/".join(parts)] = (archive.read(info), (info.external_attr >> 16) & 0o777)
    except zipfile.BadZipFile as exc:
        raise UpdateFailed("the download is not a valid ZIP file.") from exc
    if "pyproject.toml" not in files:
        raise UpdateFailed("the download does not look like Hirondesk.")
    return files


def _same_text(left: bytes, right: bytes) -> bool:
    """Equal, ignoring Windows/Unix line endings (some unzip tools and editors convert them)."""
    return left == right or left.replace(b"\r\n", b"\n") == right.replace(b"\r\n", b"\n")


def changed_by_hand(root: Path, installed: dict[str, tuple[bytes, int]]) -> list[str]:
    changed = []
    for name, (content, _mode) in installed.items():
        path = root / name
        if path.is_file() and not _same_text(path.read_bytes(), content):
            changed.append(name)
    return sorted(changed)


def apply(root: Path, installed: dict[str, tuple[bytes, int]], new: dict[str, tuple[bytes, int]], backup: Path,
          keep: Path | None = None) -> list[str]:
    """Switch the code from `installed` to `new`, saving what it replaces in `backup`.

    Files changed by hand are copied to `keep` first and then replaced; they are returned. Without `keep`,
    such files stop the update before anything changes.
    """
    root, backup = Path(root), Path(backup)
    if backup.exists():
        shutil.rmtree(backup)  # a backup left by an earlier update must never be restored for this one
    edited = changed_by_hand(root, installed)
    if edited and keep is None:
        shown = ", ".join(edited[:5]) + (" and more" if len(edited) > 5 else "")
        raise UpdateFailed(f"files in the Hirondesk folder were changed by hand ({shown}). Keep or undo those changes first.")
    for name in edited:
        destination = Path(keep) / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, destination)
    to_remove = [name for name in installed if name not in new and (root / name).exists()]
    to_write = [name for name, (content, _mode) in new.items() if not ((root / name).is_file() and (root / name).read_bytes() == content)]
    saved, added = [], []
    (backup / "files").mkdir(parents=True)
    for name in [*to_write, *to_remove]:
        source = root / name
        if source.is_file():
            destination = backup / "files" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            saved.append(name)
        else:
            added.append(name)
    (backup / "changes.json").write_text(json.dumps({"saved": saved, "added": added}), encoding="utf-8")
    for name in to_write:
        content, mode = new[name]
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        if mode & 0o111 and os.name != "nt":
            path.chmod(mode)
    for name in to_remove:
        (root / name).unlink()
        _remove_empty_parents(root, root / name)
    return edited


def restore(root: Path, backup: Path) -> None:
    """Undo `apply`: remove the files it added and put back the ones it saved."""
    root, backup = Path(root), Path(backup)
    changes = json.loads((backup / "changes.json").read_text(encoding="utf-8"))
    for name in changes["added"]:
        path = root / name
        if path.is_file():
            path.unlink()
            _remove_empty_parents(root, path)
    for name in changes["saved"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup / "files" / name, path)


def _remove_empty_parents(root: Path, path: Path) -> None:
    folder = path.parent
    while folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update Hirondesk installed from a release ZIP.")
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("apply")
    run.add_argument("--root", required=True)
    run.add_argument("--repository", required=True)
    run.add_argument("--installed", required=True)
    run.add_argument("--target", required=True)
    run.add_argument("--backup", required=True)
    run.add_argument("--keep", help="folder for copies of files changed by hand (without it, they stop the update)")
    back = sub.add_parser("restore")
    back.add_argument("--root", required=True)
    back.add_argument("--backup", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "restore":
            restore(Path(args.root), Path(args.backup))
            return 0
        with tempfile.TemporaryDirectory() as folder:
            print(f"Downloading {args.installed} and {args.target}...", flush=True)
            installed = read_archive(download(args.repository, args.installed, Path(folder)))
            new = read_archive(download(args.repository, args.target, Path(folder)))
            kept = apply(Path(args.root), installed, new, Path(args.backup), Path(args.keep) if args.keep else None)
        if kept:
            print("Some Hirondesk files were changed by hand. The new version replaces them; your versions are kept in:", flush=True)
            print(f"  {args.keep}", flush=True)
            for name in kept:
                print(f"  - {name}", flush=True)
        return 0
    except (UpdateFailed, OSError) as exc:
        print(f"UPDATE FAILED: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
