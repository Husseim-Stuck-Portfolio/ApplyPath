from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from application_autopilot.rxresume import FORMATS, RxResumeError

EXTENSIONS = {"pdf": ".pdf", "docx": ".docx", "odt": ".odt", "md": ".md", "json": ".json"}


def _validate_export(data: bytes, export_format: str) -> None:
    if not data:
        raise RxResumeError("Reactive Resume returned an empty export; nothing was archived.")
    if export_format == "pdf" and not data.startswith(b"%PDF-"):
        raise RxResumeError("The PDF export did not have a valid PDF header.")
    if export_format in {"docx", "odt"}:
        try:
            with zipfile.ZipFile(BytesIO(data)) as bundle:
                names = set(bundle.namelist())
                required = {"[Content_Types].xml", "word/document.xml"} if export_format == "docx" else {"mimetype", "content.xml"}
                if not required.issubset(names) or bundle.testzip() is not None:
                    raise RxResumeError(f"The {export_format.upper()} export is incomplete or invalid.")
        except zipfile.BadZipFile:
            raise RxResumeError(f"The {export_format.upper()} export is not a valid document archive.") from None
    if export_format == "json":
        try:
            json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RxResumeError("The JSON export is invalid.") from None
    if export_format == "md":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise RxResumeError("The Markdown export is not valid UTF-8.") from None


def _create_private_file(path: Path, content: bytes | str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    if isinstance(content, bytes):
        stream_context = os.fdopen(descriptor, "wb")
    else:
        stream_context = os.fdopen(descriptor, "w", encoding="utf-8")
    with stream_context as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def archive_export(
    data: bytes,
    document_type: str,
    document_id: str,
    export_format: str,
    data_directory: str | Path,
) -> tuple[Path, str]:
    if document_type not in {"resume", "cover-letter"}:
        raise ValueError("Unsupported archive document type.")
    if export_format not in FORMATS:
        raise ValueError("Unsupported export format.")
    _validate_export(data, export_format)

    data_dir = Path(data_directory).expanduser()
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive_dir = data_dir / "rxresume_archive"
    archive_dir.mkdir(mode=0o700, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", document_id).strip("._")[:80] or "document"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    digest = hashlib.sha256(data).hexdigest()
    stem = f"{document_type}-{safe_id}-{timestamp}-{digest[:12]}"
    target = archive_dir / (stem + EXTENSIONS[export_format])
    suffix = 2
    while True:
        try:
            _create_private_file(target, data)
            break
        except FileExistsError:
            target = archive_dir / (stem + f"-{suffix}" + EXTENSIONS[export_format])
            suffix += 1

    exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    manifest_entry = {
        "document_type": document_type,
        "rxresume_document_id": document_id,
        "export_format": export_format,
        "export_timestamp": exported_at,
        "local_path": str(target),
        "bytes": len(data),
        "sha256": digest,
    }
    manifest = archive_dir / "manifest.jsonl"
    descriptor = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(manifest_entry, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return target, digest
