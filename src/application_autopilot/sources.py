from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from subprocess import TimeoutExpired
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from urllib.robotparser import RobotFileParser

USER_AGENT = "ApplicationAutopilot/0.1 (personal job-search tool)"
MAX_RESPONSE_BYTES = 20_000_000
PAGE_SIZE = 100
MAX_PAGES = 100
HIRINGCAFE_MCP_ENDPOINT = "https://hiringcafe.com/api/chatgpt/mcp"
HIRINGCAFE_MAX_RESPONSE_BYTES = 10_000_000
ARBEITNOW_API_URL = "https://www.arbeitnow.com/api/job-board-api"
ARBEITNOW_CACHE_SECONDS = 900
_ARBEITNOW_CACHE: tuple[float, list[dict]] | None = None
_ENGLISHJOBS_CACHE: dict[str, tuple[float, list[dict]]] = {}
MAX_JOB_PAGE_BYTES = 8_000_000
JOB_PAGE_TIMEOUT_SECONDS = 12


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler)
_ROBOTS_CACHE: dict[str, tuple[float, RobotFileParser]] = {}


class SourceError(RuntimeError):
    pass


class _VisibleText(HTMLParser):
    BLOCKS = {"address", "article", "br", "dd", "div", "dl", "dt", "h1", "h2", "h3", "h4", "li", "ol", "p", "section", "table", "td", "th", "tr", "ul"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


class _JsonLdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_json_ld = False
        self.parts: list[str] = []
        self.documents: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "script":
            return
        attributes = {key.lower(): value for key, value in attrs}
        if "ld+json" in str(attributes.get("type") or "").lower():
            self.in_json_ld = True
            self.parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self.in_json_ld:
            self.documents.append("".join(self.parts))
            self.parts = []
            self.in_json_ld = False

    def handle_data(self, data: str) -> None:
        if self.in_json_ld:
            self.parts.append(data)


class _HtmlNode:
    def __init__(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag = tag.lower()
        self.attrs = {str(key).lower(): value or "" for key, value in attrs}
        self.children: list[_HtmlNode | str] = []

    def text(self) -> str:
        parts = [child if isinstance(child, str) else child.text() for child in self.children]
        return " ".join(" ".join(parts).split())

    def descendants(self, *, tag: str | None = None, class_name: str | None = None, itemprop: str | None = None):
        for child in self.children:
            if not isinstance(child, _HtmlNode):
                continue
            classes = child.attrs.get("class", "").split()
            if (tag is None or child.tag == tag) and (class_name is None or class_name in classes) and (itemprop is None or child.attrs.get("itemprop") == itemprop):
                yield child
            yield from child.descendants(tag=tag, class_name=class_name, itemprop=itemprop)


class _JobCardParser(HTMLParser):
    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _HtmlNode("document", [])
        self.stack = [self.root]
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden_depth:
            if tag.lower() in {"script", "style"}:
                self.hidden_depth += 1
            return
        if tag.lower() in {"script", "style"}:
            self.hidden_depth = 1
            return
        node = _HtmlNode(tag, attrs)
        self.stack[-1].children.append(node)
        if tag.lower() not in self._VOID_TAGS and len(self.stack) < 500:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.hidden_depth or tag.lower() in {"script", "style"}:
            return
        self.stack[-1].children.append(_HtmlNode(tag, attrs))

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if self.hidden_depth:
            if lowered in {"script", "style"}:
                self.hidden_depth = max(0, self.hidden_depth - 1)
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == lowered:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        if data and not self.hidden_depth:
            self.stack[-1].children.append(data)


def html_to_text(value: str) -> str:
    parser = _VisibleText()
    parser.feed(html.unescape(html.unescape(value or "")))
    normalized = "".join(parser.parts)
    normalized = re.sub(r"\n\s*\n+", "\n", normalized)
    return re.sub(r"[ \t]+", " ", normalized).strip()


def _fetch_json(url: str) -> object:
    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=25) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        raise SourceError(f"Job source returned HTTP {exc.code} for {url.split('?')[0]}.") from None
    except URLError as exc:
        raise SourceError(f"Could not reach job source: {exc.reason}") from None
    except TimeoutError:
        raise SourceError("Job source request timed out.") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise SourceError("Job source response exceeded the 20 MB safety limit.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SourceError("Job source returned invalid JSON.") from None


def _public_web_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise SourceError("Enter a public HTTP or HTTPS job-posting URL without embedded credentials.")
    secret_query_names = {"token", "accesstoken", "apikey", "key", "auth", "authorization", "signature", "sig", "password", "secret", "credential", "clientsecret"}
    if any(re.sub(r"[^a-z0-9]", "", name.casefold()) in secret_query_names for name, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        raise SourceError("Remove access tokens or credentials from the URL. Only public job links can be imported.")
    if parsed.port is not None and parsed.port != (443 if parsed.scheme == "https" else 80):
        raise SourceError("Only standard public website ports can be fetched.")
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal")):
        raise SourceError("Local and private network addresses cannot be fetched as job postings.")
    try:
        addresses = {ipaddress.ip_address(host)} if re.fullmatch(r"[0-9a-fA-F:.]+", host) else {
            ipaddress.ip_address(item[4][0])
            for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError):
        raise SourceError("The posting host could not be resolved as a public website.") from None
    if not addresses or any(not address.is_global for address in addresses):
        raise SourceError("Local and private network addresses cannot be fetched as job postings.")
    return value.strip()


def _robots_allows(url: str) -> bool:
    parsed = urlsplit(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    cached = _ROBOTS_CACHE.get(robots_url)
    if cached and time.monotonic() - cached[0] < 3600:
        return cached[1].can_fetch(USER_AGENT, url)
    request = Request(robots_url, headers={"User-Agent": USER_AGENT, "Accept": "text/plain"})
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=JOB_PAGE_TIMEOUT_SECONDS) as response:
            content = response.read(512_000).decode("utf-8", errors="replace")
            parser = RobotFileParser(robots_url)
            parser.parse(content.splitlines())
            _ROBOTS_CACHE[robots_url] = (time.monotonic(), parser)
            return parser.can_fetch(USER_AGENT, url)
    except HTTPError as exc:
        if exc.code == 404:
            parser = RobotFileParser(robots_url)
            parser.parse(["User-agent: *", "Allow: /"])
            _ROBOTS_CACHE[robots_url] = (time.monotonic(), parser)
            return parser.can_fetch(USER_AGENT, url)
        return False
    except (URLError, TimeoutError, OSError):
        return False


def _fetch_public_job_page(url: str) -> tuple[str, str]:
    page_url, _, raw = _fetch_public_job_document(url, allow_pdf=False)
    return page_url, raw.decode("utf-8", errors="replace")


def _fetch_public_job_document(url: str, *, allow_pdf: bool) -> tuple[str, str, bytes]:
    """Read one user-selected public page, honoring robots.txt and refusing redirects."""
    safe_url = _public_web_url(url)
    if not _robots_allows(safe_url):
        raise SourceError("This website does not allow this page to be fetched, or its robots.txt check failed. Open it manually and paste the posting instead.")
    request = Request(safe_url, headers={
        "Accept": "text/html,application/xhtml+xml,application/pdf" if allow_pdf else "text/html,application/xhtml+xml",
        "User-Agent": USER_AGENT,
    })
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=JOB_PAGE_TIMEOUT_SECONDS) as response:
            final_url = _public_web_url(response.geturl())
            content_type = str(response.headers.get("Content-Type") or "").lower()
            content_type = content_type.partition(";")[0].strip()
            if content_type not in {"text/html", "application/xhtml+xml"}:
                if not allow_pdf or content_type != "application/pdf":
                    expected = "an HTML page or PDF" if allow_pdf else "an HTML page"
                    raise SourceError(f"The posting URL did not return {expected}.")
            raw = response.read(MAX_JOB_PAGE_BYTES + 1)
    except HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            location = exc.headers.get("Location", "")
            if location:
                destination = _public_web_url(urljoin(safe_url, location))
                if urlsplit(destination).hostname != urlsplit(safe_url).hostname:
                    raise SourceError("The posting redirected to a different website. Open the destination directly and paste its URL.") from None
            raise SourceError("The posting redirected. Open the final page in your browser and paste its URL.") from None
        raise SourceError(f"Job page returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise SourceError("Could not retrieve the public job page.") from None
    if len(raw) > MAX_JOB_PAGE_BYTES:
        raise SourceError("Job page exceeded the 8 MB safety limit.")
    return final_url, content_type, raw


def _job_posting_nodes(value: object) -> list[dict]:
    found: list[dict] = []
    if isinstance(value, list):
        for item in value:
            found.extend(_job_posting_nodes(item))
    elif isinstance(value, dict):
        kind = value.get("@type", [])
        kinds = [kind] if isinstance(kind, str) else kind if isinstance(kind, list) else []
        if any(str(item).rstrip("/").rsplit("/", 1)[-1].casefold() == "jobposting" for item in kinds):
            found.append(value)
        for key, item in value.items():
            if key in {"@graph", "mainEntity", "itemListElement"}:
                found.extend(_job_posting_nodes(item))
    return found


def _schema_address(job: dict) -> str:
    locations = job.get("jobLocation") or job.get("applicantLocationRequirements") or []
    if not isinstance(locations, list):
        locations = [locations]
    rendered: list[str] = []
    for location in locations:
        if not isinstance(location, dict):
            continue
        address = location.get("address") or location
        if isinstance(address, dict):
            fields = [address.get(key) for key in ("addressLocality", "addressRegion", "addressCountry")]
            value = ", ".join(str(item).strip() for item in fields if isinstance(item, (str, int)) and str(item).strip())
        else:
            value = str(address).strip()
        if value and value not in rendered:
            rendered.append(value)
    return "; ".join(rendered)


def read_public_job_posting_page(url: str) -> dict:
    """Fetch one user-selected public posting and return safe visible text plus structured fields."""
    page_url, content_type, raw = _fetch_public_job_document(url, allow_pdf=True)
    postings: list[dict] = []
    if content_type == "application/pdf":
        from application_autopilot.ats_check import extract_pdf_text

        try:
            page_text, _, _ = extract_pdf_text(raw)
        except (ValueError, OSError, TimeoutError, TimeoutExpired) as exc:
            raise SourceError("Could not read the posting PDF. Open it manually and paste the posting instead.") from exc
        if not page_text.strip():
            raise SourceError("The posting PDF has no extractable text. Paste the posting manually.")
    else:
        page = raw.decode("utf-8", errors="replace")
        page_text = html_to_text(page)
        parser = _JsonLdParser()
        parser.feed(page)
        for document in parser.documents:
            try:
                postings.extend(_job_posting_nodes(json.loads(document)))
            except json.JSONDecodeError:
                continue
    return {
        "url": page_url,
        "page_text": page_text[:100_000],
        "structured_postings": postings,
        "page_host": urlsplit(page_url).hostname or "",
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }


def _structured_posting_record(page: dict) -> dict:
    postings = page.get("structured_postings")
    if not isinstance(postings, list) or not postings:
        raise SourceError("No public JobPosting structured data was found. Use AI extraction or paste the posting manually.")
    posting = postings[0]
    organization = posting.get("hiringOrganization") or {}
    company = str(organization.get("name") or "").strip() if isinstance(organization, dict) else ""
    title = str(posting.get("title") or "").strip()
    if not company or not title:
        raise SourceError("The page's structured job posting is missing its company or title. Use AI extraction or paste the posting manually.")
    description_html = str(posting.get("description") or "")
    workplace = str(posting.get("jobLocationType") or "")
    employment = posting.get("employmentType") or ""
    if isinstance(employment, list):
        employment = ", ".join(str(item) for item in employment)
    try:
        canonical_url = _public_web_url(urljoin(str(page.get("url") or ""), str(posting.get("url") or page.get("url") or "").strip()))
    except SourceError:
        canonical_url = str(page.get("url") or "")
    if urlsplit(canonical_url).hostname != urlsplit(str(page.get("url") or "")).hostname:
        canonical_url = str(page.get("url") or "")
    return {
        "source": "public_job_page",
        "source_key": canonical_url,
        "company": company,
        "title": title,
        "location": _schema_address(posting),
        "workplace_type": workplace,
        "employment_type": str(employment),
        "url": str(page.get("url") or ""),
        "description_html": description_html,
        "description_text": html_to_text(description_html),
        "published_at": str(posting.get("datePosted") or ""),
        "source_payload": {
            "structured_data": "schema.org/JobPosting",
            "page_host": str(page.get("page_host") or ""),
            "retrieved_at": str(page.get("retrieved_at") or ""),
        },
    }


def scrape_job_posting_url(url: str) -> dict:
    """Extract one public Schema.org JobPosting page; this does not crawl search pages."""
    return _structured_posting_record(read_public_job_posting_page(url))


def _englishjobs_search_url(search_query: str, region: str) -> str:
    if region not in {"local", "country", "region_remote", "worldwide_remote"}:
        raise SourceError("Choose a supported location scope for EnglishJobs.de.")
    query = re.sub(r"[^a-z0-9]+", "_", search_query.casefold()).strip("_")
    if not query:
        raise SourceError("Enter a search phrase for EnglishJobs.de.")
    base = f"https://englishjobs.de/jobs/{quote(query, safe='_')}"
    if region in {"region_remote", "worldwide_remote"}:
        return base + "?" + urlencode({"tags": "remote", "sort": "date"})
    return base + "?" + urlencode({"sort": "date"})


def englishjobs_search_jobs(search_query: str, *, region: str = "worldwide_remote", limit: int = 30) -> list[dict]:
    """Read one public EnglishJobs.de results page without following its click-through links."""
    search_url = _public_web_url(_englishjobs_search_url(search_query, region))
    cached = _ENGLISHJOBS_CACHE.get(search_url)
    bounded_limit = max(1, min(int(limit), 100))
    if cached and time.monotonic() - cached[0] < 60:
        return [dict(item) for item in cached[1][:bounded_limit]]
    if not _robots_allows(search_url):
        raise SourceError("EnglishJobs.de does not allow this search page to be fetched, or its robots.txt check failed.")
    request = Request(search_url, headers={
        "Accept": "text/html,application/xhtml+xml",
        "User-Agent": USER_AGENT,
    })
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=JOB_PAGE_TIMEOUT_SECONDS) as response:
            final_url = _public_web_url(response.geturl())
            content_type = str(response.headers.get("Content-Type") or "").lower()
            if "html" not in content_type:
                raise SourceError("EnglishJobs.de search did not return an HTML page.")
            raw = response.read(MAX_JOB_PAGE_BYTES + 1)
    except HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            raise SourceError("EnglishJobs.de redirected this search. Open the search in a browser and try its final URL later.") from None
        raise SourceError(f"EnglishJobs.de returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise SourceError("Could not retrieve the EnglishJobs.de public search page.") from None
    if len(raw) > MAX_JOB_PAGE_BYTES:
        raise SourceError("EnglishJobs.de search page exceeded the 8 MB safety limit.")

    parser = _JobCardParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    records: list[dict] = []
    for card in parser.root.descendants(tag="div"):
        if "js-job" not in card.attrs.get("class", "").split() or not card.attrs.get("id"):
            continue
        links = list(card.descendants(tag="a", class_name="js-joblink"))
        title_nodes = list(card.descendants(tag="h3", itemprop="title"))
        lists = list(card.descendants(tag="ul"))
        list_items = list(lists[0].descendants(tag="li")) if lists else []
        if not links or not title_nodes or len(list_items) < 2:
            continue
        raw_link = str(links[0].attrs.get("href") or "").strip()
        if not raw_link:
            continue
        clickout_url = urljoin(final_url, raw_link)
        if urlsplit(clickout_url).hostname != urlsplit(final_url).hostname or not urlsplit(clickout_url).path.startswith("/clickout/"):
            continue
        title = title_nodes[0].text()
        company = list_items[0].text()
        location = list_items[1].text()
        if not title or not company:
            continue
        extra_labels = [item.text() for item in list_items[2:]]
        remote_label = next((item for item in extra_labels if "remote" in item.casefold() or "home office" in item.casefold()), "")
        description_nodes = list(card.descendants(tag="div", class_name="mr-4"))
        description = description_nodes[0].text() if description_nodes else ""
        posted = extra_labels[0] if extra_labels and not remote_label else ""
        if remote_label and extra_labels and "remote" not in extra_labels[0].casefold():
            posted = extra_labels[0]
        card_id = str(card.attrs["id"]).strip()
        records.append({
            "source": "englishjobs_de",
            "source_key": card_id,
            "company": company,
            "title": title,
            "location": location,
            "workplace_type": "Remote" if remote_label else "",
            "employment_type": "",
            "url": clickout_url,
            "description_html": "",
            "description_text": description,
            "published_at": posted,
            "source_payload": {
                "aggregator": "EnglishJobs.de",
                "job_card_id": card_id,
                "upstream_board": str(links[0].attrs.get("source") or ""),
                "search_query": search_query.strip(),
                "search_url": final_url,
                "click_through_not_fetched": True,
            },
        })
        if len(records) >= 100:
            break
    _ENGLISHJOBS_CACHE[search_url] = (time.monotonic(), records)
    return [dict(item) for item in records[:bounded_limit]]


def public_job_feed(feed_url: str, source_name: str) -> list[dict]:
    """Read one explicitly configured public RSS, Atom, or JSON Feed URL."""
    safe_url = _public_web_url(feed_url)
    if not _robots_allows(safe_url):
        raise SourceError("This website does not allow the configured feed to be fetched, or its robots.txt check failed.")
    request = Request(safe_url, headers={
        "Accept": "application/feed+json, application/json, application/rss+xml, application/atom+xml, application/xml, text/xml",
        "User-Agent": USER_AGENT,
    })
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=JOB_PAGE_TIMEOUT_SECONDS) as response:
            content_type = str(response.headers.get("Content-Type") or "").lower()
            raw = response.read(MAX_JOB_PAGE_BYTES + 1)
    except HTTPError as exc:
        if exc.code in {301, 302, 303, 307, 308}:
            raise SourceError("The configured feed redirected. Open the destination in a browser and save its final feed URL.") from None
        raise SourceError(f"Job feed returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise SourceError("Could not retrieve the configured public job feed.") from None
    if len(raw) > MAX_JOB_PAGE_BYTES:
        raise SourceError("Job feed exceeded the 8 MB safety limit.")
    if "json" in content_type or raw.lstrip().startswith((b"{", b"[")):
        try:
            feed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SourceError("The configured job feed returned invalid JSON.") from None
        items = feed.get("items", []) if isinstance(feed, dict) else feed if isinstance(feed, list) else []
        records = []
        for item in items[:250] if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            link = str(item.get("url") or item.get("external_url") or "").strip()
            title = str(item.get("title") or "").strip()
            if not link or not title:
                continue
            try:
                link = _public_web_url(urljoin(safe_url, link))
            except SourceError:
                continue
            summary = str(item.get("content_text") or item.get("summary") or item.get("content_html") or "")
            employer = item.get("company") or item.get("employer") or item.get("hiringOrganization") or ""
            if isinstance(employer, dict):
                employer = employer.get("name") or ""
            location = item.get("location") or item.get("jobLocation") or ""
            if isinstance(location, dict):
                address = location.get("address") or location
                if isinstance(address, dict):
                    location = ", ".join(str(address.get(field) or "").strip() for field in ("addressLocality", "addressRegion", "addressCountry") if str(address.get(field) or "").strip())
                else:
                    location = str(address)
            records.append({
                "source": "custom_feed",
                "source_key": link,
                "company": str(employer).strip() or "Employer not listed",
                "title": title,
                "location": str(location).strip(),
                "url": link,
                "description_text": html_to_text(summary),
                "workplace_type": str(item.get("workplace_type") or item.get("workplaceType") or ""),
                "published_at": str(item.get("date_published") or item.get("date_modified") or ""),
                "source_payload": {"feed_url": safe_url, "feed_name": source_name.strip(), "feed_format": "json"},
            })
        return records
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise SourceError("The configured public feed is neither valid JSON Feed nor valid RSS/Atom XML.") from None

    def child_text(node: ET.Element, names: set[str]) -> str:
        for child in node.iter():
            if child is node:
                continue
            local = child.tag.rsplit("}", 1)[-1].casefold()
            if local in names:
                return (child.text or "").strip()
        return ""

    records = []
    entries = [
        node for node in root.iter()
        if node.tag.rsplit("}", 1)[-1].casefold() in {"item", "entry"}
    ][:250]
    for entry in entries:
        title = child_text(entry, {"title"})
        description = child_text(entry, {"description", "summary", "content", "encoded"})
        published = child_text(entry, {"pubdate", "published", "updated", "date"})
        link = ""
        for child in entry.iter():
            if child is entry or child.tag.rsplit("}", 1)[-1].casefold() != "link":
                continue
            attributes = {key.rsplit("}", 1)[-1].casefold(): value for key, value in child.attrib.items()}
            link = str(attributes.get("href") or child.text or "").strip()
            if link:
                break
        if not link:
            link = child_text(entry, {"guid", "id"})
        if not title or not link:
            continue
        try:
            link = _public_web_url(urljoin(safe_url, link))
        except SourceError:
            continue
        company = child_text(entry, {"company", "employer", "hiringorganization"}) or "Employer not listed"
        location = child_text(entry, {"location", "joblocation"})
        workplace = child_text(entry, {"workplacetype", "workplace_type"})
        records.append({
            "source": "custom_feed",
            "source_key": link,
            "company": company,
            "title": title,
            "location": location,
            "url": link,
            "description_text": html_to_text(description),
            "workplace_type": workplace,
            "published_at": published,
            "source_payload": {"feed_url": safe_url, "feed_name": source_name.strip(), "feed_format": "xml"},
        })
    return records


def _hiringcafe_tool_call(name: str, arguments: dict) -> dict:
    """Call one public, read-only HiringCafe MCP tool over Streamable HTTP."""
    payload = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }).encode("utf-8")
    request = Request(
        HIRINGCAFE_MCP_ENDPOINT,
        data=payload,
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(HIRINGCAFE_MAX_RESPONSE_BYTES + 1)
            content_type = response.headers.get("Content-Type", "")
    except HTTPError as exc:
        raise SourceError(f"HiringCafe returned HTTP {exc.code}.") from None
    except URLError as exc:
        raise SourceError(f"Could not reach HiringCafe: {exc.reason}") from None
    except TimeoutError:
        raise SourceError("HiringCafe request timed out.") from None

    if len(raw) > HIRINGCAFE_MAX_RESPONSE_BYTES:
        raise SourceError("HiringCafe response exceeded the 10 MB safety limit.")
    try:
        decoded = raw.decode("utf-8")
        if "text/event-stream" in content_type.lower():
            event_data = [line[5:].strip() for line in decoded.splitlines() if line.startswith("data:")]
            if not event_data:
                raise ValueError("No event data")
            response_json = json.loads(event_data[-1])
        else:
            response_json = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise SourceError("HiringCafe returned an invalid MCP response.") from None

    if not isinstance(response_json, dict):
        raise SourceError("HiringCafe returned an unexpected MCP response.")
    if response_json.get("error"):
        error = response_json["error"]
        message = error.get("message") if isinstance(error, dict) else "tool call failed"
        raise SourceError(f"HiringCafe MCP error: {message}")
    result = response_json.get("result")
    if not isinstance(result, dict):
        raise SourceError("HiringCafe returned no tool result.")
    if result.get("isError"):
        raise SourceError("HiringCafe could not complete the read-only request.")

    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for block in result.get("content", []):
        if isinstance(block, dict) and block.get("type") == "text":
            try:
                parsed = json.loads(str(block.get("text") or ""))
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    raise SourceError("HiringCafe returned no structured job data.")


HIRINGCAFE_SEARCH_SCOPES = {
    "local": "Search roles in the user's selected city or metro area: {location}. Include on-site, hybrid, and remote roles only when the posting allows work from that location.",
    "country": "Search roles in the user's selected country or region: {location}. Include on-site, hybrid, and remote roles only when the posting allows work from that location.",
    "region_remote": "Search remote roles that explicitly accept applicants in the user's selected region: {location}. Exclude on-site and hybrid roles.",
    "worldwide_remote": "Search fully remote roles explicitly open to applicants working from anywhere. Exclude country-restricted, hybrid, and on-site roles.",
}


def hiringcafe_search_jobs(query: str, limit: int = 20, region: str = "worldwide_remote", location: str = "") -> list[dict]:
    """Search once when explicitly invoked; this does not save or schedule results."""
    search = query.strip()
    if not search or len(search) > 8000:
        raise SourceError("HiringCafe search text must contain 1 to 8,000 characters.")
    if not 1 <= limit <= 25:
        raise SourceError("HiringCafe result limit must be between 1 and 25.")
    location = " ".join(str(location or "").split())[:200]
    if region in {"local", "country"} and not location:
        raise SourceError("Enter the city or country for this search scope.")
    scope_template = HIRINGCAFE_SEARCH_SCOPES.get(region)
    scope = scope_template.format(location=location) if scope_template else None
    if scope is None:
        raise SourceError(f"Unknown search region '{region}'. Choose: {', '.join(HIRINGCAFE_SEARCH_SCOPES)}.")
    result = _hiringcafe_tool_call(
        "search_hiringcafe_jobs",
        {"prompt": f"Find active public job postings matching the keyword: {search}. Location and work arrangement: {scope}", "limit": limit},
    )
    jobs = result.get("jobs")
    if not isinstance(jobs, list):
        raise SourceError("HiringCafe returned an unexpected search-result format.")
    return [job for job in jobs if isinstance(job, dict) and job.get("id") and job.get("title")]


def _arbeitnow_feed() -> list[dict]:
    """Fetch one public Arbeitnow API page on demand and reuse it briefly in-process."""
    global _ARBEITNOW_CACHE
    now = time.monotonic()
    if _ARBEITNOW_CACHE and now - _ARBEITNOW_CACHE[0] < ARBEITNOW_CACHE_SECONDS:
        return _ARBEITNOW_CACHE[1]
    result = _fetch_json(ARBEITNOW_API_URL)
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise SourceError("Arbeitnow returned an unexpected job-list format.")
    jobs = [job for job in result["data"] if isinstance(job, dict) and job.get("slug") and job.get("title")]
    _ARBEITNOW_CACHE = (now, jobs)
    return jobs


def _arbeitnow_region_matches(job: dict, region: str, location_filter: str = "") -> bool:
    location = str(job.get("location") or "")
    description = html_to_text(str(job.get("description") or ""))
    combined = f"{location}\n{description}"
    is_remote = bool(job.get("remote"))
    location_filters = [
        " ".join(item.split()).casefold()
        for item in str(location_filter or "").split(";")
        if " ".join(item.split())
    ]
    if region in {"local", "country"}:
        if not location_filters:
            return False
        return any(
            item in location.casefold() or (is_remote and item in combined.casefold())
            for item in location_filters
        )
    if region == "region_remote":
        return is_remote and (
            not location_filters
            or any(item in combined.casefold() for item in location_filters)
        )
    if region == "worldwide_remote":
        return is_remote
    raise SourceError(f"Unknown search region '{region}'. Choose: {', '.join(HIRINGCAFE_SEARCH_SCOPES)}.")


def arbeitnow_search_jobs(query: str, region: str = "worldwide_remote", limit: int = 25, location: str = "") -> list[dict]:
    """Search one cached public API page locally; never scrape the job-board website."""
    search = query.strip()
    if not search or len(search) > 500:
        raise SourceError("Arbeitnow search text must contain 1 to 500 characters.")
    if region not in HIRINGCAFE_SEARCH_SCOPES:
        raise SourceError(f"Unknown search region '{region}'. Choose: {', '.join(HIRINGCAFE_SEARCH_SCOPES)}.")
    if not 1 <= limit <= 50:
        raise SourceError("Arbeitnow result limit must be between 1 and 50.")
    tokens = re.findall(r"[a-z0-9]+", search.casefold())
    results: list[dict] = []
    for job in _arbeitnow_feed():
        if not _arbeitnow_region_matches(job, region, location):
            continue
        text = " ".join([
            str(job.get("title") or ""),
            str(job.get("company_name") or ""),
            str(job.get("location") or ""),
            html_to_text(str(job.get("description") or "")),
            " ".join(str(tag) for tag in job.get("tags", []) if tag),
        ]).casefold()
        text_tokens = set(re.findall(r"[a-z0-9]+", text))
        if tokens and not all(token in text_tokens for token in tokens):
            continue
        results.append(job)
        if len(results) >= limit:
            break
    return results


def arbeitnow_job_record(job: dict, search_query: str = "") -> dict:
    """Convert one user-selected public API result to the local job schema."""
    slug = str(job.get("slug") or "").strip()
    title = str(job.get("title") or "").strip()
    company = str(job.get("company_name") or "").strip()
    url = str(job.get("url") or "").strip()
    parsed_url = urlsplit(url)
    if not slug or not title or not company or parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SourceError("Arbeitnow listing is missing its ID, title, company, or secure job URL.")
    created_at = job.get("created_at")
    if isinstance(created_at, (int, float)):
        published_at = datetime.fromtimestamp(created_at, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    else:
        published_at = str(created_at or "")
    source_payload = {
        "slug": slug,
        "remote": bool(job.get("remote")),
        "tags": job.get("tags") if isinstance(job.get("tags"), list) else [],
        "job_types": job.get("job_types") if isinstance(job.get("job_types"), list) else [],
        "source_search": search_query.strip(),
        "api_source": ARBEITNOW_API_URL,
        "attribution_url": "https://www.arbeitnow.com/",
    }
    return {
        "source": "arbeitnow",
        "source_key": slug,
        "company": company,
        "title": title,
        "location": str(job.get("location") or ""),
        "workplace_type": "remote" if job.get("remote") else "",
        "employment_type": ", ".join(str(value) for value in job.get("job_types", []) if value),
        "url": url,
        "description_html": str(job.get("description") or ""),
        "description_text": html_to_text(str(job.get("description") or "")),
        "published_at": published_at,
        "source_payload": source_payload,
    }


def hiringcafe_job_details(job_id: str) -> dict:
    identifier = job_id.strip()
    if not identifier or len(identifier) > 500:
        raise SourceError("HiringCafe job ID must contain 1 to 500 characters.")
    result = _hiringcafe_tool_call("get_hiringcafe_job_details", {"job_id": identifier})
    job = result.get("job")
    if not isinstance(job, dict):
        raise SourceError("HiringCafe could not find an active listing for that ID.")
    return job


def hiringcafe_job_record(job: dict, search_query: str = "") -> dict:
    """Convert one user-selected HiringCafe listing into the local job schema."""
    url = str(job.get("applyUrl") or "").strip()
    parsed_url = urlsplit(url)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise SourceError("HiringCafe listing has no valid application URL.")
    source_key = str(job.get("id") or "").strip()
    title = str(job.get("title") or "").strip()
    company = str(job.get("company") or "").strip()
    if not source_key or not title or not company:
        raise SourceError("HiringCafe listing is missing its ID, title, or company.")
    employment_types = job.get("employmentTypes")
    if not isinstance(employment_types, list):
        employment_types = []
    source_payload = dict(job)
    if search_query.strip():
        source_payload["search_query"] = search_query.strip()
    return {
        "source": "hiringcafe",
        "source_key": source_key,
        "company": company,
        "title": title,
        "location": str(job.get("location") or ""),
        "workplace_type": str(job.get("workplaceType") or ""),
        "employment_type": ", ".join(str(value) for value in employment_types if value),
        "url": url,
        "description_text": str(job.get("description") or ""),
        "published_at": str(job.get("datePosted") or ""),
        "source_payload": source_payload,
    }


def _safe_slug(value: str, label: str) -> str:
    slug = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
        raise SourceError(f"{label} must contain only letters, numbers, underscores, or hyphens.")
    return slug


def _greenhouse_records(board_token: str, company: str | None = None) -> list[dict]:
    board = _safe_slug(board_token, "Greenhouse board token")
    query = urlencode({"content": "true"})
    url = f"https://boards-api.greenhouse.io/v1/boards/{quote(board, safe='')}/jobs?{query}"
    result = _fetch_json(url)
    if not isinstance(result, dict) or not isinstance(result.get("jobs"), list):
        raise SourceError("Greenhouse returned an unexpected job-list format.")
    records = []
    for job in result["jobs"]:
        if not isinstance(job, dict) or not job.get("id") or not job.get("absolute_url") or not job.get("title"):
            continue
        html_description = str(job.get("content") or "")
        location = job.get("location") or {}
        if isinstance(location, dict):
            location = location.get("name") or ""
        records.append({
            "source": "greenhouse",
            "source_key": f"{board}:{job['id']}",
            "company": str(job.get("company_name") or company or board),
            "title": str(job.get("title") or ""),
            "location": str(location),
            "url": str(job["absolute_url"]),
            "description_html": html_description,
            "description_text": html_to_text(html_description),
            "published_at": str(job.get("first_published") or ""),
            "source_payload": job,
        })
    return records


def greenhouse_jobs(board_token: str, company: str | None = None) -> list[dict]:
    return _greenhouse_records(board_token, company)


def _lever_page(site_slug: str, skip: int) -> list[dict]:
    query = urlencode({"mode": "json", "skip": skip, "limit": PAGE_SIZE})
    url = f"https://api.lever.co/v0/postings/{quote(site_slug, safe='')}?{query}"
    result = _fetch_json(url)
    if not isinstance(result, list):
        raise SourceError("Lever returned an unexpected job-list format.")
    return [item for item in result if isinstance(item, dict)]


def lever_jobs(site_slug: str, company: str | None = None) -> list[dict]:
    site = _safe_slug(site_slug, "Lever site slug")
    records: list[dict] = []
    skip = 0
    for _ in range(MAX_PAGES):
        page = _lever_page(site, skip)
        for job in page:
            if not job.get("id") or not job.get("hostedUrl") or not job.get("text"):
                continue
            categories = job.get("categories") if isinstance(job.get("categories"), dict) else {}
            html_description = str(job.get("description") or "")
            created_at = job.get("createdAt")
            if isinstance(created_at, (int, float)):
                published_at = datetime.fromtimestamp(created_at / 1000, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            else:
                published_at = str(created_at or "")
            records.append({
                "source": "lever",
                "source_key": f"{site}:{job['id']}",
                "company": company or site,
                "title": str(job.get("text") or ""),
                "location": str(categories.get("location") or ""),
                "workplace_type": str(job.get("workplaceType") or ""),
                "employment_type": str(categories.get("commitment") or ""),
                "url": str(job["hostedUrl"]),
                "description_html": html_description,
                "description_text": str(job.get("descriptionPlain") or html_to_text(html_description)),
                "published_at": published_at,
                "source_payload": job,
            })
        if len(page) < PAGE_SIZE:
            break
        skip += len(page)
    else:
        raise SourceError(f"Stopped after {MAX_PAGES} pages to avoid an unbounded import.")
    return records


# ---------------------------------------------------------------- TalentGlade company career sites
def talentglade_jobs(company_slug: str, company: str | None = None, *, max_details: int = 40) -> list[dict]:
    """Public jobs of one employer whose careers site runs on TalentGlade (``<slug>.talentglade.com``).

    Uses the careers site's own public listing endpoint (``/__careers?company_slug=…&type=jobs``) and
    reads each job's detail for the description. Closed jobs that return a replacement posting are skipped.
    """
    slug = _safe_slug(company_slug, "TalentGlade company slug").lower()
    host = f"https://{slug}.talentglade.com"
    api = f"{host}/__careers?{urlencode({'company_slug': slug})}"
    listing = _fetch_json(api + "&type=jobs")
    if not isinstance(listing, dict) or not isinstance(listing.get("jobs"), list):
        raise SourceError("TalentGlade returned an unexpected job-list format.")
    company_info = listing.get("company") if isinstance(listing.get("company"), dict) else {}
    display = company or str(company_info.get("brand_name") or company_info.get("name") or slug)
    records: list[dict] = []
    for index, job in enumerate(listing["jobs"][:200]):
        if not isinstance(job, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(job.get("public_id") or "")) or not job.get("title"):
            continue
        public_id = str(job["public_id"])
        detail: dict = {}
        if index < max_details:
            try:
                value = _fetch_json(api + "&" + urlencode({"type": "job", "job_id": public_id}))
                detail = value if isinstance(value, dict) else {}
            except SourceError:
                detail = {}
            if detail.get("closed_title") or (detail.get("public_id") and detail.get("public_id") != public_id):
                continue  # closed job: TalentGlade shows another posting instead
        description_html = str(detail.get("description_html") or "")
        city, country = str(detail.get("city") or job.get("city") or ""), str(detail.get("country_code") or job.get("country_code") or "")
        workplace = str(detail.get("workplace_type") or job.get("workplace_type") or "")
        records.append({
            "source": "talentglade",
            "source_key": f"{slug}:{public_id}",
            "company": display,
            "title": str(detail.get("title") or job.get("title") or "").strip(),
            "location": ", ".join(part for part in (city, country) if part),
            "workplace_type": workplace,
            "employment_type": "",
            "url": f"{host}/apply/{public_id}",
            "description_html": description_html,
            "description_text": html_to_text(description_html),
            "published_at": str(detail.get("published_at") or job.get("published_at") or ""),
            "source_payload": {"provider": "TalentGlade", "company_slug": slug, "public_id": public_id, "department": str(job.get("department") or "")},
        })
    return records


BOARD_PROVIDERS = {"Greenhouse": greenhouse_jobs, "Lever": lever_jobs, "TalentGlade": talentglade_jobs}


# ---------------------------------------------------------------- any job portal: read a search-results page
class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


JOB_LINK_HINT = re.compile(r"(/jobs?/|/stelle|/stellenangebot|/stellenanzeige|/job-|/jobangebot|/karriere/|/career|/vacanc|/position|/anzeige)", re.I)
SKIP_LINK = re.compile(r"(login|anmeld|registr|/suche|/search|filter|[?&](page|seite|sort)=|impressum|datenschutz|privacy|agb|kontakt|contact|/about|ueber-uns|/blog|ratgeber|magazin|/firmen|/arbeitgeber|/employer|/unternehmen/?$|\.(pdf|jpg|png)$)", re.I)


def portal_results_jobs(results_url: str, *, limit: int = 10, link_pattern: str = "", portal: str = "") -> tuple[list[dict], list[str]]:
    """Read one search-results page of a job portal and the postings it links to.

    Uses only public pages, honours robots.txt for every page and never follows redirects
    to other sites. Postings are read from their schema.org JobPosting data (what Google for
    Jobs uses). Returns (records, notes).
    """
    page_url, page = _fetch_public_job_page(results_url)
    host = urlsplit(page_url).hostname or ""
    notes: list[str] = []
    records: list[dict] = []
    seen: set[str] = set()

    parser = _JsonLdParser()
    parser.feed(page)
    for document in parser.documents:
        try:
            nodes = _job_posting_nodes(json.loads(document))
        except json.JSONDecodeError:
            continue
        for node in nodes:
            try:
                record = _structured_posting_record({"url": urljoin(page_url, str(node.get("url") or page_url)), "structured_postings": [node], "page_host": host})
            except SourceError:
                continue
            if record["url"] != page_url and record["source_key"] not in seen:
                seen.add(record["source_key"])
                records.append(record)

    pattern = None
    if link_pattern.strip():
        try:
            pattern = re.compile(link_pattern.strip(), re.I)
        except re.error:
            notes.append("The job-link pattern is not a valid regular expression; used the automatic link detection instead.")
    links = _LinkParser()
    links.feed(page)
    candidates: list[str] = []
    for href in links.links:
        absolute = urljoin(page_url, href.strip()).split("#", 1)[0]
        parts = urlsplit(absolute)
        if parts.scheme not in {"http", "https"} or (parts.hostname or "") != host or absolute.rstrip("/") == page_url.rstrip("/"):
            continue
        target = parts.path + ("?" + parts.query if parts.query else "")
        if pattern is not None:
            if not pattern.search(target):
                continue
        elif not JOB_LINK_HINT.search(parts.path) or SKIP_LINK.search(target) or len(parts.path.strip("/").split("/")) < 2 and not re.search(r"\d{4,}", parts.path):
            continue
        if absolute not in candidates and absolute not in seen:
            candidates.append(absolute)
    bounded = max(1, min(int(limit), 40))
    for link in candidates:
        if len(records) >= bounded:
            break
        try:
            record = scrape_job_posting_url(link)
        except SourceError as exc:
            notes.append(f"{link}: {str(exc)[:120]}")
            continue
        if record["source_key"] in seen:
            continue
        seen.add(record["source_key"])
        records.append(record)
    for record in records:
        record["source"] = "job_portal"
        record["source_payload"] = {**record.get("source_payload", {}), "portal": portal or host, "results_page": page_url}
    if not records:
        notes.append("No postings with structured job data were found on this page or the pages it links to. Open a posting and import its URL instead, "
                     "or add a job-link pattern for this portal.")
    return records[:bounded], notes[:15]
