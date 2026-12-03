from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 20_000_000
FORMATS = ("pdf", "docx", "odt", "md", "json")


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler)


class RxResumeError(RuntimeError):
    pass


class RxResumeClient:
    """Read-only client for the hosted Reactive Resume API."""

    def __init__(self, api_key: str, base_url: str = "https://rxresu.me") -> None:
        if not api_key.strip():
            raise RxResumeError("RXRESUME_API_KEY is not set. Put a read-only key in the local .env file.")
        parsed = urlsplit(base_url.strip().rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise RxResumeError("Reactive Resume base URL must be an https URL without embedded credentials.")
        self._api_key = api_key.strip()
        self._api_base = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/api/openapi"
        self.key_scope = "read-only API key"

    @classmethod
    def from_environment(cls) -> "RxResumeClient":
        return cls(
            api_key=os.environ.get("RXRESUME_API_KEY", ""),
            base_url=os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"),
        )

    @classmethod
    def for_application_history_from_environment(cls) -> "RxResumeClient":
        """Use the read-only key when available, otherwise use the tracker key for GET requests only."""
        read_key = os.environ.get("RXRESUME_API_KEY", "").strip()
        tracking_key = os.environ.get("RXRESUME_WRITE_API_KEY", "").strip()
        if read_key:
            client = cls(read_key, os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"))
        elif tracking_key:
            client = cls(tracking_key, os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"))
            client.key_scope = "full-access tracker key used for GET requests only"
        else:
            raise RxResumeError(
                "Set RXRESUME_API_KEY or the local `Autopilot job tracking` key to read the Reactive Resume Applications list."
            )
        return client

    def _get_bytes(self, path: str, params: dict[str, str | int] | None = None) -> bytes:
        query = "?" + urlencode(params) if params else ""
        url = f"{self._api_base}/{path.lstrip('/')}{query}"
        request = Request(
            url,
            headers={"Accept": "application/json, application/octet-stream, */*", "User-Agent": "ApplicationAutopilot/0.1", "x-api-key": self._api_key},
            method="GET",
        )
        try:
            with _NO_REDIRECT_OPENER.open(request, timeout=30) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            raise RxResumeError(f"Reactive Resume returned HTTP {exc.code} for a read-only request.") from None
        except URLError as exc:
            raise RxResumeError(f"Could not reach Reactive Resume: {exc.reason}") from None
        except TimeoutError:
            raise RxResumeError("Reactive Resume request timed out.") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RxResumeError("Reactive Resume response exceeded the 20 MB safety limit.")
        return raw

    def _get_json(self, path: str, params: dict[str, str | int] | None = None) -> object:
        raw = self._get_bytes(path, params)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RxResumeError("Reactive Resume returned invalid JSON.") from None
        if isinstance(payload, dict) and payload.get("defined") is True:
            status = payload.get("status")
            if isinstance(status, int) and status >= 400:
                raise RxResumeError(f"Reactive Resume rejected the read-only request (HTTP {status}).")
        return payload

    def list_resumes(self) -> list[dict]:
        payload = self._get_json("resumes")
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            items = payload["items"]
        elif isinstance(payload, list):
            items = payload
        else:
            raise RxResumeError("Reactive Resume returned an unexpected resume-list format.")
        if any(not isinstance(item, dict) for item in items):
            raise RxResumeError("Reactive Resume returned an invalid resume-list entry.")
        return items

    def list_cover_letters(self) -> list[dict]:
        items: list[dict] = []
        offset = 0
        for _ in range(100):
            payload = self._get_json("cover-letters", {"limit": 100, "offset": offset})
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise RxResumeError("Reactive Resume returned an unexpected cover-letter list format.")
            page = payload["items"]
            if any(not isinstance(item, dict) for item in page):
                raise RxResumeError("Reactive Resume returned an invalid cover-letter entry.")
            items.extend(page)
            total = payload.get("total")
            offset += len(page)
            if isinstance(total, int) and offset >= total:
                return items
            if not page or len(page) < 100:
                return items
        raise RxResumeError("Stopped after 100 cover-letter pages to avoid an unbounded inventory request.")

    def list_applications(self) -> list[dict]:
        """Read application records for local statistics and duplicate detection."""
        applications: list[dict] = []
        offset = 0
        limit = 100
        for _ in range(100):
            payload = self._get_json("applications", {"limit": limit, "offset": offset})
            if isinstance(payload, dict) and isinstance(payload.get("items"), list):
                page = payload["items"]
                total = payload.get("total")
            elif isinstance(payload, list):
                page = payload
                total = None
            else:
                raise RxResumeError("Reactive Resume returned an unexpected application-list format.")
            if any(not isinstance(item, dict) for item in page):
                raise RxResumeError("Reactive Resume returned an invalid application-list entry.")
            if not page:
                return applications
            applications.extend(page)
            offset += len(page)
            if isinstance(total, int):
                if offset >= total:
                    return applications
            elif len(page) < limit:
                return applications
        raise RxResumeError("Stopped after 100 application pages to avoid an unbounded inventory request.")

    def get_application(self, application_id: str) -> dict:
        """One application with its timeline (``activity``: stage changes, notes and interviews). GET only."""
        from urllib.parse import quote

        payload = self._get_json(f"applications/{quote(str(application_id), safe='')}")
        if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
            raise RxResumeError("Reactive Resume returned an unexpected application detail.")
        return payload

    def export_resume(self, resume_id: str, export_format: str = "json") -> bytes:
        return self._export("resumes", resume_id, export_format)

    def export_cover_letter(self, letter_id: str, export_format: str = "json") -> bytes:
        return self._export("cover-letters", letter_id, export_format)

    def _export(self, collection: str, document_id: str, export_format: str) -> bytes:
        if export_format not in FORMATS:
            raise RxResumeError("Export format must be one of: " + ", ".join(FORMATS))
        document_id = document_id.strip()
        if not document_id:
            raise RxResumeError("A document ID is required.")
        path = f"{collection}/{quote(document_id, safe='')}/exports/{export_format}"
        return self._get_bytes(path)


def auth_rejected(error: Exception) -> bool:
    text = str(error)
    return "HTTP 401" in text or "HTTP 403" in text


def list_applications_with_fallback() -> tuple[list[dict], str]:
    """Read the Applications list with the read-only key; if Reactive Resume rejects it
    (HTTP 401/403), retry once with the full-access tracker key using GET only.
    Returns (applications, key_scope)."""
    client = RxResumeClient.for_application_history_from_environment()
    try:
        return client.list_applications(), client.key_scope
    except RxResumeError as read_error:
        tracking_key = os.environ.get("RXRESUME_WRITE_API_KEY", "").strip()
        if client.key_scope != "read-only API key" or not tracking_key or not auth_rejected(read_error):
            if auth_rejected(read_error):
                raise RxResumeError(
                    f"{read_error} Reactive Resume rejected the API key. Create a new key in Reactive Resume "
                    "(Settings → Developer → API keys), put it in the project .env, and run `application-autopilot doctor` to check it."
                ) from None
            raise
    fallback = RxResumeClient(tracking_key, os.environ.get("RXRESUME_BASE_URL", "https://rxresu.me"))
    fallback.key_scope = "full-access tracker key used for GET requests only"
    try:
        return fallback.list_applications(), fallback.key_scope
    except RxResumeError as tracker_error:
        if auth_rejected(tracker_error):
            raise RxResumeError(
                "Reactive Resume rejected both the read-only key (RXRESUME_API_KEY) and the tracker key "
                "(RXRESUME_WRITE_API_KEY / `Autopilot job tracking`) with HTTP 401/403. Create new keys in Reactive Resume "
                "(Settings → Developer → API keys), update the project .env, and run `application-autopilot doctor`."
            ) from None
        raise

