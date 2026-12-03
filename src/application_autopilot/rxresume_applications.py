from __future__ import annotations

import html

import json
import os
import secrets
import uuid
from urllib.error import HTTPError, URLError
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from application_autopilot.db import canonicalize_url

MAX_APPLICATIONS = 100
MAX_DESCRIPTION_CHARS = 20_000
TIMEOUT_SECONDS = 30
MAX_APPLICATION_PDF_BYTES = 10_000_000
_CREATE_NAMESPACE = uuid.UUID("7d998682-1170-43d6-a51d-c73aa1339963")


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler)


class RxResumeApplicationError(RuntimeError):
    pass


NOTES_LIMIT = 20_000


class RxResumeApplicationsClient:
    """Manage saved application entries without replacing existing application data."""

    def __init__(self, api_key: str, base_url: str = "https://rxresu.me") -> None:
        if not api_key.strip():
            raise RxResumeApplicationError(
                "RXRESUME_WRITE_API_KEY is not set. A full-access API key is required to create application entries."
            )
        parsed = urlsplit(base_url.strip().rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise RxResumeApplicationError("Reactive Resume base URL must be an https URL without embedded credentials.")
        self._api_key = api_key.strip()
        self._base = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/api/openapi"

    @classmethod
    def from_environment(cls) -> "RxResumeApplicationsClient":
        return cls(
            api_key=os.environ.get("RXRESUME_WRITE_API_KEY", ""),
            base_url=os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"),
        )

    def _decode_response(self, raw: bytes, method: str) -> object:
        if len(raw) > 2_000_000:
            raise RxResumeApplicationError("Reactive Resume returned a response larger than 2 MB.")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RxResumeApplicationError("Reactive Resume returned invalid JSON.") from None
        if isinstance(result, dict) and result.get("defined") is True:
            status = result.get("status")
            if isinstance(status, int) and status >= 400:
                raise RxResumeApplicationError(f"Reactive Resume rejected the application {method.lower()} request (HTTP {status}).")
        return result

    def _send(self, method: str, path: str, data: bytes | None, content_type: str | None) -> object:
        url = f"{self._base}/{path.lstrip('/')}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "ApplicationAutopilot/0.2",
            "x-api-key": self._api_key,
        }
        if content_type:
            headers["Content-Type"] = content_type
        request = Request(url, headers=headers, data=data, method=method)
        try:
            with _NO_REDIRECT_OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
                raw = response.read(2_000_001)
        except HTTPError as exc:
            raise RxResumeApplicationError(
                f"Reactive Resume returned HTTP {exc.code} for the application {method.lower()} request."
            ) from None
        except URLError as exc:
            raise RxResumeApplicationError(f"Could not reach Reactive Resume: {exc.reason}") from None
        except TimeoutError:
            raise RxResumeApplicationError(
                "Reactive Resume timed out, so the result is uncertain. Read the Applications entry before trying another write."
            ) from None
        return self._decode_response(raw, method)

    def _request(self, method: str, path: str, *, params: dict[str, int] | None = None, payload: dict | None = None) -> object:
        query = "?" + urlencode(params) if params else ""
        data = None
        content_type = None
        if payload is not None:
            content_type = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        return self._send(method, f"{path.lstrip('/')}{query}", data, content_type)

    def _multipart_request(self, method: str, path: str, fields: dict[str, str], files: dict[str, Path]) -> object:
        boundary = "----ApplicationAutopilot" + secrets.token_hex(18)
        body = bytearray()
        for name, value in fields.items():
            if value is None:
                continue
            body.extend(f"--{boundary}\r\n".encode("ascii"))
            body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii"))
            body.extend(str(value).encode("utf-8"))
            body.extend(b"\r\n")
        for field, path_value in files.items():
            file_path = Path(path_value).expanduser()
            if not file_path.is_file() or file_path.suffix.casefold() != ".pdf":
                raise RxResumeApplicationError(f"The selected {field} file must be an existing PDF.")
            if file_path.stat().st_size > MAX_APPLICATION_PDF_BYTES:
                raise RxResumeApplicationError("Reactive Resume accepts application PDFs up to 10 MB each.")
            content = file_path.read_bytes()
            if not content.startswith(b"%PDF-"):
                raise RxResumeApplicationError(f"The selected {field} file is not a valid PDF export.")
            filename = file_path.name.replace('"', "'").replace("\r", " ").replace("\n", " ")
            body.extend(f"--{boundary}\r\n".encode("ascii"))
            body.extend(f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode("utf-8"))
            body.extend(b"Content-Type: application/pdf\r\n\r\n")
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("ascii"))
        return self._send(method, path, bytes(body), f"multipart/form-data; boundary={boundary}")

    def list_applications(self) -> list[dict]:
        applications: list[dict] = []
        offset = 0
        for _ in range(100):
            result = self._request("GET", "applications", params={"limit": MAX_APPLICATIONS, "offset": offset})
            if isinstance(result, dict) and isinstance(result.get("items"), list):
                page = result["items"]
                total = result.get("total")
            elif isinstance(result, list):
                page = result
                total = None
            else:
                raise RxResumeApplicationError("Reactive Resume returned an unexpected application-list format.")
            if any(not isinstance(item, dict) for item in page):
                raise RxResumeApplicationError("Reactive Resume returned an invalid application-list entry.")
            if not page:
                return applications
            applications.extend(page)
            offset += len(page)
            if isinstance(total, int):
                if offset >= total:
                    return applications
            elif len(page) < MAX_APPLICATIONS:
                return applications
        raise RxResumeApplicationError("Stopped after 100 application pages to avoid an unbounded inventory request.")

    @staticmethod
    def _stable_id(job: dict, round_number: int = 1) -> str:
        canonical_url = canonicalize_url(str(job.get("canonical_url") or job.get("url") or ""))
        if int(round_number) > 1:
            canonical_url = f"{canonical_url}#application-round-{int(round_number)}"
        return str(uuid.uuid5(_CREATE_NAMESPACE, canonical_url))

    def find_application_for_job(self, job: dict) -> dict | None:
        canonical_url = canonicalize_url(str(job.get("canonical_url") or job.get("url") or ""))
        for application in self.list_applications():
            source_url = str(application.get("sourceUrl") or "").strip()
            if not source_url:
                continue
            try:
                if canonicalize_url(source_url) == canonical_url:
                    return application
            except ValueError:
                continue
        return None

    def create_saved_application(
        self,
        job: dict,
        *,
        resume_id: str | None = None,
        cover_letter_id: str | None = None,
        resume_pdf: str | Path | None = None,
        cover_letter_pdf: str | Path | None = None,
        round_number: int = 1,
    ) -> str:
        company = str(job.get("company") or "").strip()
        role = str(job.get("title") or "").strip()
        url = str(job.get("url") or "").strip()
        if not company or not role or not url:
            raise RxResumeApplicationError("A job needs a company, role, and posting URL before it can be sent.")
        if company.casefold() in {"employer not listed", "company not listed", "unknown company"}:
            raise RxResumeApplicationError("Add the employer name to this job before syncing it to Reactive Resume.")
        description = str(job.get("description_text") or "").strip()[:MAX_DESCRIPTION_CHARS]
        source_rows = job.get("sources") if isinstance(job.get("sources"), list) else []
        source_names = sorted({
            str(item.get("source") or "").strip()
            for item in source_rows if isinstance(item, dict) and item.get("source")
        })
        source = ", ".join(source_names) or "ApplyPath"
        fields = {
            "newId": self._stable_id(job, round_number),
            "company": company,
            "role": role,
            "location": str(job.get("location") or "").strip() or None,
            "source": source[:200],
            "sourceUrl": url,
            "jobDescription": description or None,
            "status": "saved",
            "resumeId": resume_id or None,
            "coverLetterId": cover_letter_id or None,
        }
        if resume_pdf or cover_letter_pdf:
            files = {}
            if resume_pdf:
                files["resumeFile"] = Path(resume_pdf)
            if cover_letter_pdf:
                files["coverLetterFile"] = Path(cover_letter_pdf)
            response = self._multipart_request(
                "POST", "applications", {key: str(value) for key, value in fields.items() if value is not None}, files
            )
        else:
            response = self._request("POST", "applications", payload=fields)
        if isinstance(response, str) and response.strip():
            return response.strip()
        if isinstance(response, dict):
            identifier = response.get("id") or response.get("applicationId")
            if isinstance(identifier, str) and identifier.strip():
                return identifier.strip()
        raise RxResumeApplicationError("Reactive Resume did not return a saved application ID.")

    def get_application(self, application_id: str) -> dict:
        result = self._request("GET", f"applications/{quote(application_id, safe='')}")
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise RxResumeApplicationError("Reactive Resume returned an unexpected application detail.")
        return result

    def mark_application_rejected(self, application_id: str) -> str:
        """Close one application with Reactive Resume's Not selected outcome."""
        identifier = str(application_id or "").strip()
        if not identifier:
            raise RxResumeApplicationError("The Reactive Resume application ID is missing.")
        current = self.get_application(identifier)
        status = str(current.get("status") or "").casefold()
        reason = str(current.get("closedReason") or "").casefold()
        if status == "rejected" or (status == "closed" and reason == "not-selected"):
            return "already_rejected"

        self._request(
            "PATCH",
            f"applications/{quote(identifier, safe='')}",
            payload={"status": "closed", "closedReason": "not-selected"},
        )
        latest = self.get_application(identifier)
        latest_status = str(latest.get("status") or "").casefold()
        latest_reason = str(latest.get("closedReason") or "").casefold()
        if latest_status != "rejected" and not (latest_status == "closed" and latest_reason == "not-selected"):
            raise RxResumeApplicationError(
                "Reactive Resume did not confirm the Not selected outcome. Check that application before retrying."
            )
        return "rejected"

    def mark_application_no_response(self, application_id: str) -> str:
        """Close one application as "No response" (ghosted). Leaves an already closed application alone."""
        identifier = str(application_id or "").strip()
        if not identifier:
            raise RxResumeApplicationError("The Reactive Resume application ID is missing.")
        current = self.get_application(identifier)
        if str(current.get("status") or "").casefold() == "closed":
            return "already_closed"
        self._request("PATCH", f"applications/{quote(identifier, safe='')}", payload={"status": "closed", "closedReason": "no-response"})
        latest = self.get_application(identifier)
        if str(latest.get("status") or "").casefold() != "closed":
            raise RxResumeApplicationError("Reactive Resume did not confirm the No response outcome. Check that application before retrying.")
        return "closed_no_response"

    def reject_job(self, job: dict, *, application_id: str = "") -> tuple[str, str]:
        """Reject the matching RxResume entry, creating a Saved entry only if none exists."""
        identifier = str(application_id or "").strip()
        if not identifier:
            existing = self.find_application_for_job(job)
            identifier = str((existing or {}).get("id") or "").strip()
        if not identifier:
            identifier = self.create_saved_application(job)
        return identifier, self.mark_application_rejected(identifier)

    def get_workspace(self, application_id: str) -> dict:
        result = self._request("GET", f"career/workspace/{quote(application_id, safe='')}")
        if not isinstance(result, dict) or not isinstance(result.get("answers"), list):
            raise RxResumeApplicationError("Reactive Resume returned an unexpected application workspace.")
        return result

    def add_documents_to_saved_application(
        self,
        application_id: str,
        *,
        resume_id: str,
        cover_letter_id: str | None,
        resume_pdf: str | Path,
        cover_letter_pdf: str | Path | None,
    ) -> None:
        """Add selected docs only to an empty Saved record; never replace an existing attachment."""
        application = self.get_application(application_id)
        if application.get("status") != "saved":
            raise RxResumeApplicationError("Only a Saved Reactive Resume entry can receive application documents.")
        for key, desired in (("resumeId", resume_id), ("coverLetterId", cover_letter_id)):
            current = application.get(key)
            if current and current != desired:
                raise RxResumeApplicationError("This Saved entry already links a different document. Choose those same documents or review the entry in Reactive Resume.")
        file_values = {
            "resumeFileUrl": resume_pdf,
            "coverLetterUrl": cover_letter_pdf,
        }
        for key, local_file in file_values.items():
            if application.get(key) and local_file:
                raise RxResumeApplicationError("This Saved entry already has an attached PDF. Autopilot will not replace an existing attachment.")

        fields: dict[str, str] = {}
        files: dict[str, Path] = {}
        if not application.get("resumeId"):
            fields["resumeId"] = resume_id
        if cover_letter_id and not application.get("coverLetterId"):
            fields["coverLetterId"] = cover_letter_id
        if not application.get("resumeFileUrl"):
            files["resumeFile"] = Path(resume_pdf)
        if cover_letter_pdf and not application.get("coverLetterUrl"):
            files["coverLetterFile"] = Path(cover_letter_pdf)
        if not fields and not files:
            return
        self._multipart_request("PATCH", f"applications/{quote(application_id, safe='')}", fields, files)

    def attach_missing_documents(self, application_id: str, resume_pdf: str | Path | None, cover_letter_pdf: str | Path | None) -> list[str]:
        """Attach the tailored PDFs only to empty attachment slots (any stage). Never replaces a file.
        Returns the slots that were filled."""
        application = self.get_application(application_id)
        files: dict[str, Path] = {}
        if resume_pdf and not application.get("resumeFileUrl"):
            files["resumeFile"] = Path(resume_pdf)
        if cover_letter_pdf and not application.get("coverLetterUrl"):
            files["coverLetterFile"] = Path(cover_letter_pdf)
        if not files:
            return []
        self._multipart_request("PATCH", f"applications/{quote(application_id, safe='')}", {}, files)
        latest = self.get_application(application_id)
        filled = []
        if "resumeFile" in files and latest.get("resumeFileUrl"):
            filled.append("resume")
        if "coverLetterFile" in files and latest.get("coverLetterUrl"):
            filled.append("motivation letter")
        return filled

    def append_notes(self, application_id: str, text: str) -> bool:
        """Add a dated note block below any existing notes. Returns False when the API does not keep it."""
        application = self.get_application(application_id)
        current = str(application.get("notes") or "")
        first = text.strip().splitlines()[0] if text.strip() else ""
        marker = "Job posting as scraped"
        if text.strip() and (text.strip() in current or (first and (first in current or html.escape(first) in current))):
            if marker not in text or marker in current:
                return True  # this note is already there; do not add it (or the posting) twice
            text = text[text.index(marker) - 2:]  # the note exists without the posting: add just the posting
            first = text.strip().splitlines()[0]

        def combine(body: str) -> str:
            if current.lstrip().startswith("<"):
                return current + "".join(f"<p>{html.escape(line)}</p>" for line in body.splitlines() if line.strip())
            return (current.rstrip() + "\n\n" + body.strip()) if current.strip() else body.strip()

        combined = combine(text)
        body = text
        for _ in range(4):  # too long: shorten the end of the new note (the posting), never older notes or the header
            if len(combined) <= NOTES_LIMIT:
                break
            keep = max(400, len(body) - int((len(combined) - NOTES_LIMIT) * 1.25) - 80)
            body = body[:keep].rstrip() + "\n… (shortened to fit the Reactive Resume notes; the full posting is in the local database)"
            combined = combine(body)
        try:
            self._request("PATCH", f"applications/{quote(application_id, safe='')}", payload={"notes": combined[:NOTES_LIMIT]})
        except RxResumeApplicationError:
            return False
        latest = self.get_application(application_id)
        first_line = text.strip().splitlines()[0][:60] if text.strip() else ""
        saved = str(latest.get("notes") or "")
        return bool(first_line) and (first_line in saved or html.escape(first_line) in saved)

    def mark_application_submitted(self, application_id: str, *, answers_sent: bool = False) -> str:
        """Move only a verified Saved application to Applied through RxResume's career submit route."""
        application = self.get_application(application_id)
        status = str(application.get("status") or "")
        if status == "applied":
            return "already_applied"
        if status != "saved":
            raise RxResumeApplicationError("The Reactive Resume entry is not Saved; Autopilot will not move an existing later-stage application.")
        workspace = self.get_workspace(application_id)
        answers = workspace.get("answers")
        if not isinstance(answers, list):
            raise RxResumeApplicationError("Reactive Resume returned an invalid saved-answer list.")
        if any(isinstance(item, dict) and str(item.get("answer") or "").strip() for item in answers) and not answers_sent:
            raise RxResumeApplicationError(
                "Reactive Resume has saved answer drafts for this role. Confirm they were sent exactly as shown or use Reactive Resume's Mark as applied flow."
            )
        answers_to_record = answers
        payload = {
            "answers": answers_to_record,
            "expectedAnswers": answers,
            "expectedDocuments": {
                "resumeId": application.get("resumeId"),
                "coverLetterId": application.get("coverLetterId"),
            },
        }
        try:
            result = self._request(
                "POST", f"career/workspace/{quote(application_id, safe='')}/submit", payload=payload
            )
        except RxResumeApplicationError:
            # A timeout can happen after the server committed. Read the stage before considering another write.
            try:
                latest = self.get_application(application_id)
            except RxResumeApplicationError:
                raise
            if latest.get("status") == "applied":
                return "applied"
            raise
        if isinstance(result, dict) and isinstance(result.get("stages"), list):
            if any(isinstance(item, dict) and item.get("id") == application_id and item.get("status") == "applied" for item in result["stages"]):
                return "applied"
        latest = self.get_application(application_id)
        if latest.get("status") == "applied":
            return "applied"
        raise RxResumeApplicationError("Reactive Resume did not confirm the application stage. Check its Applications list before retrying.")


def sync_saved_jobs_to_rxresume(jobs: list[dict]) -> dict[str, object]:
    """Create missing RxResume entries in the Saved stage without changing existing records."""
    client = RxResumeApplicationsClient.from_environment()
    existing = client.list_applications()
    by_url: dict[str, dict] = {}
    for application in existing:
        source_url = str(application.get("sourceUrl") or "").strip()
        if source_url:
            try:
                by_url[canonicalize_url(source_url)] = application
            except ValueError:
                continue
    results = []
    for job in jobs:
        job_id = int(job.get("id") or 0)
        try:
            canonical_url = canonicalize_url(str(job.get("canonical_url") or job.get("url") or ""))
            company = str(job.get("company") or "").strip()
            if company.casefold() in {"employer not listed", "company not listed", "unknown company"}:
                raise RxResumeApplicationError("Add the employer name to this job before syncing it to Reactive Resume.")
            duplicate = by_url.get(canonical_url)
            if duplicate:
                results.append({
                    "job_id": job_id,
                    "status": "already_exists",
                    "application_id": str(duplicate.get("id") or ""),
                })
                continue
            application_id = client.create_saved_application(job)
            by_url[canonical_url] = {"id": application_id, "sourceUrl": job.get("url", "")}
            results.append({"job_id": job_id, "status": "created", "application_id": application_id})
        except (RxResumeApplicationError, ValueError) as exc:
            results.append({"job_id": job_id, "status": "failed", "error": str(exc)})
    return {
        "created": sum(item["status"] == "created" for item in results),
        "already_exists": sum(item["status"] == "already_exists" for item in results),
        "failed": sum(item["status"] == "failed" for item in results),
        "results": results,
    }
