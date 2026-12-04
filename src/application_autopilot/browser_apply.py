from __future__ import annotations

import re
import sys
import platform
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from application_autopilot.application_answers import is_leave_blank, matching_answer
from application_autopilot.application_profile import PROFILE_FIELDS


SAFE_FIELD_PATTERNS = {
    "full_name": re.compile(r"^(full name|name|your name|vollständiger name|ihr name|vor- und nachname|vor- und zuname|name, vorname|nombre completo)$", re.I),
    "first_name": re.compile(r"\b(first name|given name|forename|vorname|vornamen|rufname)\b", re.I),
    "last_name": re.compile(r"\b(last name|family name|surname|nachname|familienname|zuname|apellido)\b", re.I),
    "email": re.compile(r"\b(e-?mail|email address|e-mail-adresse|mailadresse)\b", re.I),
    "phone": re.compile(r"\b(phone|phone number|telephone|mobile|cell phone|telefon|telefonnummer|mobilnummer|mobilfunknummer|handynummer|handy|mobil|rufnummer|teléfono)\b", re.I),
    "city": re.compile(r"\b(city|town|stadt|ort|wohnort|localidad)\b", re.I),
    "country": re.compile(r"\b(country|country of residence|land|wohnsitzland|país)\b", re.I),
    "postal_code": re.compile(r"\b(postal code|postcode|zip code|zip|postleitzahl|plz)\b", re.I),
    "linkedin_url": re.compile(r"linkedin", re.I),
    "portfolio_url": re.compile(r"portfolio", re.I),
    "website_url": re.compile(r"(personal website|website|web site|homepage|webseite|internetseite|persönliche website)", re.I),
    "github_url": re.compile(r"github", re.I),
    # Exact labels only, so questions such as "Preferred region" are never prefilled.
    "street_address": re.compile(r"^(street|street address|address|address line 1|stra(ß|ss)e(\s*(,|und|/|&|\+)?\s*(hausnummer|hausnr\.?|nr\.?))?|anschrift|adresse|adresszeile 1)\s*\*?$", re.I),
    "region": re.compile(r"^(state|province|state/province|state / province|bundesland|bundesland/kanton|kanton)\s*\*?$", re.I),
}

FIELD_LABELS = dict(PROFILE_FIELDS)


class BrowserApplyError(RuntimeError):
    def __init__(self, message: str, *, attempted: bool = False):
        super().__init__(message)
        self.attempted = attempted


ACTIVE_SESSION = None  # the open session, so the dashboard bridge can take screenshots

APPLY_ACTION_PATTERN = re.compile(
    r"(apply( now| for| on (the )?(company|employer)('s)? (site|website))?|easy apply|bewerben|jetzt bewerben|zur bewerbung|"
    r"bewerbung starten|zum bewerbungsformular|apply here|i'?m interested|i am interested|ich bin interessiert|ich habe interesse|postularme|postular)", re.I)


# The form's final "send" button (English and German). Also used to keep Next from ever pressing it.
SUBMIT_LABELS = re.compile(
    r"(submit|send application|complete application|finish application|bewerbung (absenden|senden|abschicken|einreichen|abschließen)|"
    r"^absenden$|^abschicken$|^einreichen$|jetzt (absenden|einreichen))", re.I)

# Multi-page forms: the button that moves to the next step (English, German, Spanish).
NEXT_LABELS = re.compile(
    r"^\W*(next([:\s-]+[\w\s-]{0,30})?|go to next step|continue|continue to [\w\s-]{1,40}|save (and|&) continue|save (and|&) next|proceed|"
    r"review( application| my application)?|weiter|weiter zu[\w\s-]{0,40}|nächste[rs]? (schritt|seite)|zum nächsten schritt|fortfahren|"
    r"speichern (und|&) weiter|überprüfen|bewerbung prüfen|siguiente|continuar)\W*$", re.I)


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def browser_support_status() -> dict[str, str | bool]:
    """Describe whether the local Playwright and browser combination can launch."""
    if not playwright_available():
        return {
            "available": False,
            "label": "Browser support is not installed",
            "detail": "From the ApplyPath folder, run `./install.sh`, then restart the dashboard.",
        }
    try:
        from application_autopilot.autopilot_chrome import chrome_executable

        if chrome_executable():
            return {
                "available": True,
                "label": "Google Chrome detected",
                "detail": "ApplyPath can use Google Chrome with its separate local browser profile.",
            }
    except Exception:
        pass
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            bundled_browser = Path(playwright.chromium.executable_path)
            if bundled_browser.is_file():
                return {
                    "available": True,
                    "label": "Playwright Chromium ready",
                    "detail": "The bundled browser is installed and ready.",
                }
    except Exception:
        pass
    if sys.platform == "darwin" and platform.mac_ver()[0].startswith("13."):
        return {
            "available": False,
            "label": "Browser-assisted applications unavailable on macOS 13",
            "detail": "Playwright no longer provides a compatible bundled Chromium for macOS 13. Install Google Chrome or upgrade macOS, then restart ApplyPath. Job search, tracking, and document preparation still work.",
        }
    return {
        "available": False,
        "label": "No supported browser found",
        "detail": "Run `./install.sh` again, or install Google Chrome, then restart ApplyPath.",
    }


def _safe_user_data_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass


class ApplicationBrowserSession:
    """One visible, user-driven employer application session."""

    def __init__(self, job: dict, data_dir: str | Path):
        self.job = job
        self.data_dir = Path(data_dir).expanduser()
        self.user_data_dir = self.data_dir / "browser-profile"
        self._playwright = None
        self._context = None
        self._page = None
        self._known_pages: set[int] = set()
        self._attached = False  # True when driving your own Google Chrome (Autopilot profile)
        self._own_pages: list = []
        self.close_tabs_on_exit = False  # set after a verified submission; otherwise tabs stay open for you

    # -- live tab tracking -------------------------------------------------
    # Job sites often open the application form in a new tab and close the posting
    # tab. Every helper call goes through `page`, which follows the newest open tab
    # instead of failing with "Target page, context or browser has been closed".
    @property
    def page(self):
        if self._context is None:
            return self._page
        current = self._page
        if current is not None and not current.is_closed():
            return current
        pool = self._own_pages if self._attached else self._context.pages  # never wander into your other tabs
        open_pages = [item for item in pool if not item.is_closed()]
        if not open_pages:
            raise BrowserApplyError("The browser window was closed. Nothing was submitted; start this application again when ready.")
        self._page = open_pages[-1]
        print(f"Following the open browser tab: {urlsplit(self._page.url).hostname or self._page.url}")
        return self._page

    @page.setter
    def page(self, value) -> None:
        self._page = value

    def follow_newest_tab(self) -> bool:
        """Switch to a tab the site opened since the last check (e.g. 'Apply on company site')."""
        if self._context is None:
            return False
        newest = [item for item in self._context.pages if not item.is_closed() and id(item) not in self._known_pages]
        self._known_pages.update(id(item) for item in self._context.pages)
        if newest:
            self._own_pages.extend(newest)
            self._page = newest[-1]
            try:
                self._page.bring_to_front()
            except Exception:
                pass
            print(f"Switched to the new tab: {urlsplit(self._page.url).hostname or self._page.url}")
            return True
        return False

    def screenshot(self, path: str | Path) -> bool:
        try:
            self.page.screenshot(path=str(path), timeout=5_000)
            return True
        except Exception:
            return False

    def __enter__(self) -> "ApplicationBrowserSession":
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise BrowserApplyError(
                "Browser support is not installed. From the ApplyPath folder run `./install.sh`, then restart the dashboard."
            ) from None

        start_url = str(self.job.get("application_url") or self.job.get("url") or "")  # your direct company link wins
        parsed = urlsplit(start_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise BrowserApplyError("The saved job must have a public https posting URL before an application can be prepared.")

        _safe_user_data_directory(self.user_data_dir)
        from application_autopilot import autopilot_chrome

        if autopilot_chrome.browser_mode(self.data_dir) == "chrome":
            try:
                endpoint = autopilot_chrome.ensure_running(self.data_dir)
            except autopilot_chrome.AutopilotChromeError as exc:
                raise BrowserApplyError(str(exc)) from None
            self._playwright = sync_playwright().start()
            try:
                browser = self._playwright.chromium.connect_over_cdp(endpoint, timeout=20_000)
            except PlaywrightError as exc:
                self._playwright.stop()
                self._playwright = None
                raise BrowserApplyError("Could not connect to the Autopilot Chrome window. Quit it and press Apply again.") from exc
            self._attached = True
            self._context = browser.contexts[0] if browser.contexts else browser.new_context()
            self._known_pages.update(id(item) for item in self._context.pages)
            self.page = self._context.new_page()
            self._own_pages.append(self.page)
            self._known_pages.add(id(self.page))
            try:
                self.page.bring_to_front()
            except Exception:
                pass
        else:
            self._launch_bundled(PlaywrightError, sync_playwright)
        global ACTIVE_SESSION
        ACTIVE_SESSION = self
        try:
            self.page.goto(start_url, wait_until="domcontentloaded", timeout=45_000)
        except PlaywrightError as exc:
            self.close_tabs_on_exit = True
            self.close()
            raise BrowserApplyError("The employer posting did not finish loading in the visible browser.") from exc
        return self

    def _launch_bundled(self, PlaywrightError, sync_playwright) -> None:
        """Playwright-launched browser (fallback / tests). It uses its own profile folder: Playwright stores
        sign-ins with a different key than normal Chrome, so sharing one folder would lose them."""
        self.user_data_dir = self.data_dir / "browser-profile-test"
        _safe_user_data_directory(self.user_data_dir)
        self._playwright = sync_playwright().start()
        chromium = self._playwright.chromium
        launch_error = None
        try:
            self._context = chromium.launch_persistent_context(str(self.user_data_dir), channel="chrome", headless=False, accept_downloads=False)
        except PlaywrightError as exc:
            launch_error = exc
            try:
                self._context = chromium.launch_persistent_context(str(self.user_data_dir), headless=False, accept_downloads=False)
            except PlaywrightError:
                self._playwright.stop()
                self._playwright = None
                status = browser_support_status()
                raise BrowserApplyError(
                    f"{status['label']}. {status['detail']} "
                    "If the ApplyPath Chrome window is already open, quit it first and try again."
                ) from launch_error
        pages = list(self._context.pages)
        self.page = pages[0] if pages else self._context.new_page()
        self._known_pages.update(id(item) for item in self._context.pages)

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def close(self) -> None:
        global ACTIVE_SESSION
        if ACTIVE_SESSION is self:
            ACTIVE_SESSION = None
        if self._context is not None and self._attached:
            # Your Chrome stays open. Tabs of this application close only after a verified submission.
            if self.close_tabs_on_exit:
                for item in self._own_pages:
                    try:
                        if not item.is_closed():
                            item.close()
                    except Exception:
                        pass
            self._context = None
        elif self._context is not None:
            try:
                self._context.close()
            except Exception:
                pass
            self._context = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def current_site(self) -> str:
        try:
            parsed = urlsplit(self.page.url if self.page else "")
        except BrowserApplyError:
            return "closed browser"
        return parsed.hostname or "unknown employer site"

    def apply_action_candidates(self) -> list[dict]:
        """Return visible, user-facing Apply links and non-submit buttons on the current page."""
        if not self.page:
            return []
        candidates: list[dict] = []
        for role in ("link", "button"):
            try:
                locator = self.page.get_by_role(role, name=APPLY_ACTION_PATTERN)
                for index in range(locator.count()):
                    item = locator.nth(index)
                    if not item.is_visible() or not item.is_enabled():
                        continue
                    button_type = str(item.get_attribute("type") or "").casefold()
                    if role == "button" and button_type == "submit":
                        continue
                    name = str(item.get_attribute("aria-label") or item.get_attribute("title") or item.inner_text() or "").strip()
                    href = item.get_attribute("href") if role == "link" else None
                    target_url = urljoin(self.page.url, href) if href else ""
                    target_host = urlsplit(target_url).hostname if target_url else self.current_site()
                    if target_url and (urlsplit(target_url).scheme != "https" or not target_host):
                        continue
                    candidate = {"role": role, "name": name[:160], "href": target_url, "host": target_host or self.current_site()}
                    if not any(item["role"] == role and item["name"] == candidate["name"] and item["href"] == target_url for item in candidates):
                        candidates.append(candidate)  # the same Apply button at the top and bottom counts once
            except Exception:
                continue
        return candidates

    def click_apply_action(self, role: str, name: str) -> None:
        if role not in {"link", "button"} or not name:
            raise BrowserApplyError("The Apply control could not be identified safely.")
        try:
            matches = self.page.get_by_role(role, name=name, exact=True)
            visible = [matches.nth(index) for index in range(matches.count()) if matches.nth(index).is_visible() and matches.nth(index).is_enabled()]
            targets = {str(item.get_attribute("href") or "") for item in visible} if role == "link" else {""}
            if not visible or len(targets) != 1:
                raise BrowserApplyError("The Apply control changed or is no longer unique. Navigate manually in the visible browser.")
            visible[0].click(timeout=10_000, no_wait_after=True)
            try:
                self.page.wait_for_timeout(1_500)
            except Exception:
                pass
            self.follow_newest_tab()
        except BrowserApplyError:
            raise
        except Exception as exc:
            raise BrowserApplyError("Could not open the selected Apply control. Continue manually in the visible browser.") from exc

    def challenge_detected(self) -> str:
        if not self.page:
            return ""
        try:
            state = self.page.evaluate(
                """() => {
                  const visible = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
                  const selectors = [
                    'iframe[src*="captcha" i]', 'iframe[title*="captcha" i]',
                    '.g-recaptcha', '[data-sitekey]', '[id*="captcha" i]',
                    'input[autocomplete="one-time-code"]'
                  ];
                  const element = selectors.some((selector) => Array.from(document.querySelectorAll(selector)).some(visible));
                  const text = (document.body?.innerText || '').toLowerCase();
                  const phrase = /(verify you are human|verify that you are human|security challenge|two[- ]factor|one[- ]time code|identity verification)/i.test(text);
                  return { element, phrase };
                }"""
            )
        except Exception:
            return ""
        if state.get("element"):
            return "A CAPTCHA, one-time-code, or verification control is present. Complete it yourself in the browser."
        if state.get("phrase"):
            return "The page appears to be asking for an identity or security verification. Complete it yourself in the browser."
        return ""

    def inspect_form_fields(self) -> list[dict]:
        if not self.page:
            return []
        return self.page.evaluate(
            """() => {
              const all = Array.from(document.querySelectorAll('input, textarea, select'));
              const cssString = (value) => JSON.stringify(value);
              return all.map((el, index) => {
                const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
                if (!visible || el.type === 'hidden' || el.type === 'file') return null;
                const labels = Array.from(el.labels || []).map((label) => label.innerText || label.textContent || '').join(' ').trim();
                const parentLabel = el.closest('label');
                const label = labels || (parentLabel ? (parentLabel.innerText || parentLabel.textContent || '').trim() : '') || el.getAttribute('aria-label') || '';
                const type = el.type || el.tagName.toLowerCase();
                const bits = [label, el.name || '', el.id || '', el.placeholder || '', el.autocomplete || ''].filter(Boolean).join(' ');
                let selector = '';
                if (el.id) selector = '#' + CSS.escape(el.id);
                else if (el.name) selector = `${el.tagName.toLowerCase()}[name=${cssString(el.name)}]`;
                else if (el.autocomplete) selector = `${el.tagName.toLowerCase()}[autocomplete=${cssString(el.autocomplete)}]`;
                return {
                  index, selector, label: label.slice(0, 180), bits: bits.slice(0, 360),
                  tag: el.tagName.toLowerCase(), type,
                  name: el.name || '', id: el.id || '', placeholder: el.placeholder || '',
                  autocomplete: el.autocomplete || '',
                  required: !!el.required || el.getAttribute('aria-required') === 'true',
                  hasValue: el.type === 'checkbox' || el.type === 'radio' ? el.checked : !!String(el.value || '').trim(),
                  valid: typeof el.checkValidity === 'function' ? el.checkValidity() : true,
                  disabled: !!el.disabled,
                  options: el.tagName.toLowerCase() === 'select' ? Array.from(el.options || []).map((option) => ({value: option.value, label: (option.label || option.textContent || '').trim()})) : []
                };
              }).filter(Boolean);
            }"""
        )

    @staticmethod
    def _profile_field(field: dict) -> str | None:
        autocomplete = str(field.get("autocomplete") or "").casefold()
        autocomplete_map = {
            "name": "full_name",
            "given-name": "first_name",
            "family-name": "last_name",
            "email": "email",
            "tel": "phone",
            "address-level2": "city",
            "address-level1": "region",
            "street-address": "street_address",
            "address-line1": "street_address",
            "country-name": "country",
            "postal-code": "postal_code",
        }
        if autocomplete in autocomplete_map:
            return autocomplete_map[autocomplete]
        label = str(field.get("label") or "").strip().casefold()
        name = str(field.get("name") or "").strip().casefold()
        field_id = str(field.get("id") or "").strip().casefold()
        searchable = f"{label} {field.get('bits') or ''}".strip()
        if re.search(r"\b(company|employer|organization|referrer|recruiter)\b", label):
            return None
        if re.search(r"(middle name|middle initial|second name|zweiter vorname|weitere vornamen|zweitname|segundo nombre|maiden name|geburtsname)", searchable, re.I):
            return None  # not your first or last name: answered from the Answer library (or left blank)
        if label in {"name", "full name", "your name", "vollständiger name", "ihr name", "vor- und nachname", "vor- und zuname", "name, vorname", "nombre completo"} or (not label and name in {"name", "full_name", "full-name"}) or (not label and field_id in {"name", "full_name", "full-name"}):
            return "full_name"
        if str(field.get("type") or "").casefold() == "email":
            return "email"
        if str(field.get("type") or "").casefold() == "tel":
            return "phone"
        for key in ("first_name", "last_name", "email", "phone", "city", "country", "postal_code", "linkedin_url", "portfolio_url", "website_url", "github_url", "street_address", "region"):
            pattern = SAFE_FIELD_PATTERNS[key]
            # exact-label patterns (street, state) look at the visible label only
            if pattern.search(label if key in {"street_address", "region"} else searchable):
                return key
        return None

    def planned_profile_fields(self, profile: dict[str, str]) -> list[dict]:
        planned = []
        for field in self.inspect_form_fields():
            profile_key = self._profile_field(field)
            if not profile_key or profile_key not in profile or field.get("hasValue") or field.get("disabled"):
                continue
            if field.get("tag") != "input" or field.get("type") not in {"text", "email", "tel", "url", "search"}:
                continue
            selector = str(field.get("selector") or "")
            if not selector:
                continue
            try:
                locator = self.page.locator(selector)
                if locator.count() == 1:
                    planned.append({**field, "profile_key": profile_key})
            except Exception:
                continue
        return planned

    def fill_profile_fields(self, profile: dict[str, str]) -> list[str]:
        filled = []
        for field in self.planned_profile_fields(profile):
            try:
                locator = self.page.locator(str(field["selector"]))
                locator.fill(profile[str(field["profile_key"])], timeout=5_000)
                filled.append(FIELD_LABELS[str(field["profile_key"])])
            except Exception:
                continue
        return filled

    @staticmethod
    def _question_text(field: dict) -> str:
        return " ".join(str(field.get("label") or field.get("bits") or "").split())[:360]

    def fill_catalogued_answers(self, profile: dict[str, str], catalog: dict, *, language: str | None = None) -> tuple[list[str], list[str]]:
        """Fill only exact, user-approved question matches; leave consent controls for the user."""
        filled: list[str] = []
        unknown: list[str] = []
        for field in self.inspect_form_fields():
            if field.get("disabled") or field.get("hasValue") or self._profile_field(field):
                continue
            field_type = str(field.get("type") or "").casefold()
            tag = str(field.get("tag") or "").casefold()
            if field_type in {"hidden", "submit", "button", "reset", "checkbox", "radio", "file"}:
                continue
            question = self._question_text(field)
            if not question or question.casefold() in {"submit", "next", "continue", "back", "search"}:
                continue
            # Legal agreements remain an explicit human action even when the catalogue contains notes.
            if re.search(
                r"\b(consent|agree|terms and conditions|privacy policy|electronic signature|declaration|"
                r"einverstanden|zustimmung|datenschutz|datenschutzerklärung|bedingungen|"
                r"elektronische unterschrift|erklärung|einwilligung|"
                r"consentimiento|acepto|privacidad|declaración|"
                r"souhlas|souhlasím|ochrana osobních údajů|prohlášení)\b",
                question,
                re.I,
            ):
                continue
            entry = matching_answer(question, catalog, language=language)
            if entry is None:
                if question not in unknown:
                    unknown.append(question)
                continue
            if is_leave_blank(entry["answer"]):
                continue  # approved: leave this field empty
            selector = str(field.get("selector") or "")
            if not selector:
                unknown.append(question)
                continue
            try:
                locator = self.page.locator(selector)
                if locator.count() != 1:
                    unknown.append(question)
                    continue
                if tag == "select":
                    answer_norm = " ".join(str(entry["answer"]).casefold().split())
                    option = next((
                        item for item in field.get("options", [])
                        if " ".join(str(item.get("label") or "").casefold().split()) == answer_norm
                        or " ".join(str(item.get("value") or "").casefold().split()) == answer_norm
                    ), None)
                    if option is None:
                        unknown.append(question)
                        continue
                    locator.select_option(value=str(option.get("value") or ""), timeout=5_000)
                elif tag in {"input", "textarea"} and field_type in {"text", "email", "tel", "url", "search", "number", "date", "textarea"}:
                    locator.fill(str(entry["answer"]), timeout=5_000)
                else:
                    unknown.append(question)
                    continue
                filled.append(question)
            except Exception:
                if question not in unknown:
                    unknown.append(question)
        return filled, unknown

    def file_input_choices(self) -> list[dict]:
        if not self.page:
            return []
        return self.page.locator('input[type="file"]').evaluate_all(
            """els => els.map((el, index) => {
              const labels = Array.from(el.labels || []).map((label) => label.innerText || label.textContent || '').join(' ').trim();
              const parentLabel = el.closest('label');
              const label = labels || (parentLabel ? (parentLabel.innerText || parentLabel.textContent || '').trim() : '') || el.getAttribute('aria-label') || '';
              let selector = '';
              if (el.id) selector = '#' + CSS.escape(el.id);
              else if (el.name) selector = `input[type="file"][name=${JSON.stringify(el.name)}]`;
              return { index, selector, label: label.slice(0,180), bits: [label, el.name || '', el.id || '', el.accept || ''].join(' ').slice(0,360), accept: el.accept || '', disabled: !!el.disabled, hasFile: !!(el.files && el.files.length) };
            })"""
        )

    @staticmethod
    def _document_category(item: dict) -> str | None:
        label = str(item.get("bits") or "")
        if re.search(r"(cover(ing)?\s*letter|motivation|anschreiben|bewerbungsschreiben|begleitschreiben|carta de motivaci[oó]n)", label, re.I):
            return "letter"
        if re.search(r"(resume|résumé|curriculum\s*vitae|\bcv\b|lebenslauf)", label, re.I):
            return "resume"
        return None

    def upload_documents(self, resume_path: str | Path, letter_path: str | Path | None = None) -> tuple[list[str], list[str]]:
        paths = {"resume": Path(resume_path).expanduser()}
        if letter_path:
            paths["letter"] = Path(letter_path).expanduser()
        choices = self.file_input_choices()
        uploaded: list[str] = []
        unresolved: list[str] = []
        for category, path in paths.items():
            candidates = [item for item in choices if self._document_category(item) == category]
            candidates = [item for item in candidates if not item.get("hasFile") and not item.get("disabled")]
            if len(candidates) != 1:
                unresolved.append(f"{FIELD_LABELS.get(category, category)} upload field" if category == "resume" else "Cover letter upload field")
                continue
            item = candidates[0]
            accept = str(item.get("accept") or "").casefold()
            if accept and ".pdf" not in accept and "application/pdf" not in accept:
                unresolved.append(f"{category} field does not accept PDF; upload manually")
                continue
            selector = str(item.get("selector") or "")
            if not selector or not path.is_file() or path.suffix.casefold() != ".pdf":
                unresolved.append(f"{category} PDF is unavailable")
                continue
            try:
                self.page.locator(selector).set_input_files(str(path), timeout=10_000)
                uploaded.append(path.name)
            except Exception:
                unresolved.append(f"Could not attach the {category} PDF")
        return uploaded, unresolved

    def missing_required_fields(self) -> list[str]:
        if not self.page:
            return []
        return self.page.evaluate(
            """() => {
              const labelFor = (el) => {
                const labels = Array.from(el.labels || []).map((label) => label.innerText || label.textContent || '').join(' ').trim();
                const parentLabel = el.closest('label');
                return labels || (parentLabel ? (parentLabel.innerText || parentLabel.textContent || '').trim() : '') || el.getAttribute('aria-label') || el.name || el.id || el.type || 'Required field';
              };
              return Array.from(document.querySelectorAll('input, textarea, select'))
                .filter((el) => ((el.offsetWidth || el.offsetHeight || el.getClientRects().length) || el.type === 'file') && !el.disabled && (el.required || el.getAttribute('aria-required') === 'true'))
                .filter((el) => typeof el.checkValidity === 'function' ? !el.checkValidity() : (el.type === 'checkbox' ? !el.checked : !String(el.value || '').trim()))
                .map(labelFor).filter(Boolean).map((label) => label.slice(0,180));
            }"""
        )

    def submit_button_count(self) -> int:
        if not self.page:
            return 0
        labels = SUBMIT_LABELS
        candidates = []
        for role in ("button",):
            try:
                locator = self.page.get_by_role(role, name=labels)
                for index in range(locator.count()):
                    item = locator.nth(index)
                    if item.is_visible() and item.is_enabled():
                        candidates.append(item)
            except Exception:
                continue
        if not candidates:
            try:
                locator = self.page.locator('input[type="submit"]')
                for index in range(locator.count()):
                    item = locator.nth(index)
                    if item.is_visible() and item.is_enabled():
                        candidates.append(item)
            except Exception:
                pass
        self._submit_candidates = candidates
        return len(candidates)

    def next_button_candidates(self) -> list[dict]:
        """Visible, enabled Next / Continue / Weiter buttons (never one that looks like the final Submit)."""
        if not self.page:
            return []
        found: list[dict] = []
        for role in ("button", "link"):
            try:
                locator = self.page.get_by_role(role, name=NEXT_LABELS)
                for index in range(locator.count()):
                    item = locator.nth(index)
                    if not item.is_visible() or not item.is_enabled():
                        continue
                    name = " ".join(str(item.get_attribute("aria-label") or item.inner_text() or item.get_attribute("value") or "").split())[:120]
                    if not name or SUBMIT_LABELS.search(name) or APPLY_ACTION_PATTERN.search(name):
                        continue
                    found.append({"role": role, "name": name, "item": item})
            except Exception:
                continue
        return found

    def click_next(self) -> dict:
        """Press the page's one Next/Continue/Weiter button. Refuses when there is none or several different ones."""
        candidates = self.next_button_candidates()
        names = list(dict.fromkeys(item["name"].casefold() for item in candidates))
        if not candidates:
            hint = " This looks like the last page: check everything, then use Submit." if self.submit_button_count() == 1 else ""
            raise BrowserApplyError("No clear Next / Continue / Weiter button on this page." + hint + " Move on in the browser yourself if needed.")
        if len(names) > 1:
            raise BrowserApplyError("Several different next-step buttons on this page (" + ", ".join(item["name"] for item in candidates[:4])
                                    + "). Click the right one in the browser yourself.")
        try:
            before_url = self.page.url
            before_body = self.page.locator("body").inner_text(timeout=2_000)[:4000]
        except Exception:
            before_url, before_body = "", ""
        name = candidates[0]["name"]
        try:
            candidates[0]["item"].click(timeout=10_000, no_wait_after=True)
        except Exception as exc:
            raise BrowserApplyError(f"Could not press “{name}”. Press it in the browser yourself.") from exc
        try:
            self.page.wait_for_timeout(1_500)
        except Exception:
            pass
        self.follow_newest_tab()
        try:
            moved = self.page.url != before_url or self.page.locator("body").inner_text(timeout=2_000)[:4000] != before_body
        except Exception:
            moved = True
        return {"clicked": name, "moved": moved}

    def click_submit_and_confirm(self) -> tuple[bool, str]:
        # A CAPTCHA you completed may stay visible (Zoho text CAPTCHA, ticked reCAPTCHA),
        # so it is not a blocker here: you confirmed SUBMIT after your final review.
        missing = self.missing_required_fields()
        if missing:
            raise BrowserApplyError("Required fields still need attention: " + "; ".join(missing[:12]))
        if self.submit_button_count() != 1:
            raise BrowserApplyError("Could not identify one clear, enabled submit button. Please submit manually and record the confirmation afterward.")
        success_pattern = re.compile(
            r"(application (has been |was )?(successfully )?(submitted|received)|thank you for applying|thanks for applying|thank you for your application|we('ve| have) received your application|your application has been sent|application complete|"
            r"bewerbung (wurde|ist) (bei uns )?(erfolgreich )?(gesendet|eingereicht|eingegangen|übermittelt|versendet|abgeschickt)|"
            r"(vielen )?dank für ihre bewerbung|danke für deine bewerbung|ihre bewerbung ist (bei uns )?eingegangen|eingangsbestätigung|confirmation number|bestätigungsnummer)",
            re.I,
        )
        try:
            before_url = self.page.url
            before_body = self.page.locator("body").inner_text(timeout=2_000)
        except Exception:
            before_url = ""
            before_body = ""
        try:
            self._submit_candidates[0].click(timeout=12_000, no_wait_after=True)
        except Exception as exc:
            raise BrowserApplyError(
                "The submit click did not complete cleanly. Check the employer page before trying again.",
                attempted=True,
            ) from exc

        for _ in range(20):
            try:
                body = self.page.locator("body").inner_text(timeout=2_000)
            except Exception:
                body = ""
            if success_pattern.search(body) and (not success_pattern.search(before_body) or self.page.url != before_url):
                parsed = urlsplit(self.page.url)
                reference = f"employer-confirmation:{parsed.hostname or 'employer'}{parsed.path[:180]}"
                return True, reference
            try:
                self.page.wait_for_timeout(1_000)
            except Exception:
                break
        return False, ""


def _guard(method):
    """Turn low-level Playwright failures (closed tab, navigation mid-call) into a friendly BrowserApplyError."""
    import functools

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except BrowserApplyError:
            raise
        except Exception as exc:
            name = type(exc).__name__
            if "TargetClosed" in name or "closed" in str(exc).casefold():
                raise BrowserApplyError("The page changed or the tab was closed while Autopilot was reading it. Check the browser, then continue.") from exc
            if "Timeout" in name:
                raise BrowserApplyError("The page took too long to respond. Check the browser, then continue.") from exc
            raise BrowserApplyError(f"The browser helper could not read this page ({name}). Check the browser, then continue.") from exc
    return wrapper


for _name in ("inspect_form_fields", "planned_profile_fields", "fill_profile_fields", "fill_catalogued_answers", "file_input_choices",
              "upload_documents", "missing_required_fields", "submit_button_count", "apply_action_candidates", "next_button_candidates"):
    setattr(ApplicationBrowserSession, _name, _guard(getattr(ApplicationBrowserSession, _name)))


OBSTACLE_SCRIPT = r"""() => {
  const visible = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length)) && getComputedStyle(el).visibility !== 'hidden';
  const label = (el) => ((el.getAttribute('aria-label') || el.innerText || el.value || el.title || '') + '').replace(/\s+/g, ' ').trim().slice(0, 80);
  document.querySelectorAll('[data-autopilot-btn]').forEach((el) => el.removeAttribute('data-autopilot-btn'));
  let counter = 0;
  const buttonsIn = (root) => Array.from(root.querySelectorAll('button, [role="button"], a[href], input[type="button"], input[type="submit"]'))
    .filter(visible).map((el) => { const token = 'b' + (counter++); el.setAttribute('data-autopilot-btn', token); return { token, label: label(el) }; })
    .filter((item) => item.label).slice(0, 10);
  const out = [];
  const cmpSelectors = ['#onetrust-banner-sdk', '#onetrust-consent-sdk', '#CybotCookiebotDialog', '#usercentrics-root', '#didomi-notice', '#cmpbox', '.cc-window', '#cookie-banner', '#cookieBanner', '[id*="cookie" i]', '[class*="cookie" i]', '[id*="consent" i]', '[class*="consent" i]'];
  const seen = new Set();
  for (const sel of cmpSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (!visible(el) || seen.has(el)) continue;
      const text = (el.innerText || '').toLowerCase();
      if (!/(cookie|consent|datenschutz|privacy|privatsph|tracking)/.test(text)) continue;
      const buttons = buttonsIn(el);
      if (!buttons.length) continue;
      seen.add(el);
      out.push({ kind: 'cookies', text: (el.innerText || '').replace(/\s+/g, ' ').slice(0, 300), buttons });
      break;
    }
    if (out.length) break;
  }
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], dialog[open]')).filter(visible);
  for (const el of dialogs.slice(0, 3)) {
    if (Array.from(seen).some((other) => other.contains(el) || el.contains(other))) continue;
    const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
    const kind = /(cookie|consent|tracking)/i.test(text) ? 'cookies' : 'dialog';
    const buttons = buttonsIn(el);
    if (buttons.length) out.push({ kind, text: text.slice(0, 300), buttons });
  }
  const password = Array.from(document.querySelectorAll('input[type="password"]')).some(visible);
  const bodyText = (document.body?.innerText || '').slice(0, 6000);
  const loginWords = /(sign in|log in|login|anmelden|einloggen|create (an )?account|register|registrieren|konto erstellen|create your profile)/i.test(bodyText);
  const sso = Array.from(document.querySelectorAll('button, a, [role="button"], div[role="button"]')).filter(visible)
    .filter((el) => /google/i.test(label(el)) && /(sign|log|continue|weiter|anmelden|mit|with|fortfahren)/i.test(label(el)))
    .slice(0, 3).map((el) => { const token = 'g' + (counter++); el.setAttribute('data-autopilot-btn', token); return { token, label: label(el) }; });
  if (password || (loginWords && sso.length)) out.push({ kind: 'login', text: bodyText.replace(/\s+/g, ' ').slice(0, 200), buttons: [], sso, password });
  return out;
}"""


def _form_control_count(self) -> int:
    try:
        return int(self.page.evaluate("""() => Array.from(document.querySelectorAll('input, textarea, select')).filter((el) =>
            !['hidden', 'submit', 'button', 'reset', 'image'].includes((el.type || '').toLowerCase()) &&
            (el.offsetWidth || el.offsetHeight || el.getClientRects().length)).length"""))
    except Exception:
        return 0


ApplicationBrowserSession._form_control_count = _form_control_count


def _obstacles(self) -> list[dict]:
    try:
        return self.page.evaluate(OBSTACLE_SCRIPT) or []
    except BrowserApplyError:
        raise
    except Exception:
        return []


def _click_token(self, token: str) -> bool:
    try:
        locator = self.page.locator(f'[data-autopilot-btn="{token}"]')
        if locator.count() != 1:
            return False
        locator.click(timeout=8_000, no_wait_after=True)
        self.page.wait_for_timeout(1_200)
        self.follow_newest_tab()
        return True
    except BrowserApplyError:
        raise
    except Exception:
        return False


def _google_sign_in(self, email: str) -> str:
    """Pick the user's Google account in Google's account chooser. Passwords and codes are never typed."""
    from application_autopilot.interaction import ask_choice

    try:
        self.page.wait_for_timeout(2_500)
    except Exception:
        pass
    self.follow_newest_tab()
    for _ in range(3):
        host = urlsplit(self.page.url).hostname or ""
        if "accounts.google." not in host:
            return "left Google sign-in"
        if email:
            try:
                tile = self.page.locator(f'[data-identifier="{email}"], [data-email="{email}"]')
                if tile.count() == 0:
                    tile = self.page.get_by_text(email, exact=True)
                if tile.count() >= 1 and tile.first.is_visible():
                    tile.first.click(timeout=8_000)
                    self.page.wait_for_timeout(3_000)
                    self.follow_newest_tab()
                    continue
            except Exception:
                pass
        choice, _ = ask_choice(
            f"Google needs you to finish signing in as {email or 'your account'} (password, 2-step code or a security check are yours to enter).",
            [("done", "I finished signing in · continue"), ("skip", "Skip this application")],
        )
        if choice == "skip":
            from application_autopilot.interaction import ApplicationSkipped

            raise ApplicationSkipped("Skipped at Google sign-in.")
        self.follow_newest_tab()
    return "Google sign-in handed to the user"


def handle_obstacles(self, data_dir: str | Path, profile: dict | None = None) -> list[str]:
    """Deal with cookie banners, sign-in walls, CAPTCHAs and unexpected dialogs.

    Uses remembered website rules first; otherwise asks the user with one button per
    option and stores the answer when they tick "remember". Never solves CAPTCHAs,
    never types passwords or codes, never clicks submit/terms buttons from a rule.
    """
    from application_autopilot import site_playbooks as books
    from application_autopilot.interaction import ApplicationSkipped, ask_choice

    handled: list[str] = []
    asked_dialogs: set[str] = set()
    for _ in range(6):
        self.follow_newest_tab()
        host = self.current_site()
        rules = books.site_rules(host, data_dir)
        defaults = rules["defaults"]
        challenge = self.challenge_detected()
        acknowledged = self.__dict__.setdefault("_captcha_ack", set())
        if challenge and (host in acknowledged or self._form_control_count() >= 3):
            # A CAPTCHA inside the application form: Autopilot prefills first and you fill
            # the CAPTCHA last, just before submitting. Nothing to ask now.
            if host not in acknowledged:
                acknowledged.add(host)
                books.record_event(host, "captcha", "CAPTCHA inside the application form", "left for you to fill before submit", data_dir)
            challenge = ""
        if challenge:
            acknowledged.add(host)
            books.record_event(host, "captcha", challenge, "handed to user", data_dir)
            choice, _ = ask_choice(
                f"{host}: {challenge} Autopilot does not solve CAPTCHAs or security checks; please complete it in the browser window.",
                [("done", "I completed it · continue"), ("skip", "Skip this application")],
            )
            if choice == "skip":
                raise ApplicationSkipped(f"Skipped at a security check on {host}.")
            handled.append("security check completed by you")
            continue
        obstacles = self._obstacles()
        if not obstacles:
            break
        progressed = False
        for item in obstacles:
            buttons = item.get("buttons") or []
            labels = [button["label"] for button in buttons]
            if item["kind"] == "cookies":
                rule = rules.get("cookies") or defaults.get("cookies") or "reject"
                classes = {button["token"]: books.classify_cookie_button(button["label"]) for button in buttons}
                wanted = [token for token, kind in classes.items() if kind == rule] if rule in {"reject", "accept"} else []
                if not wanted and rule == "reject":
                    books.record_event(host, "cookies", "No 'reject / only necessary' button: " + ", ".join(labels), "asked user", data_dir)
                if wanted and self._click_token(wanted[0]):
                    label = next(button["label"] for button in buttons if button["token"] == wanted[0])
                    books.record_event(host, "cookies", ", ".join(labels), f"clicked '{label}' ({rule} rule)", data_dir)
                    handled.append(f"cookie banner: {label}")
                    progressed = True
                    continue
                options = [(button["token"], button["label"]) for button in buttons] + [("self", "I'll handle it myself"), ("skip", "Skip this application")]
                choice, remember = ask_choice(f"{host} shows a cookie banner. Which button should Autopilot click?", options, allow_remember=True,
                                              context=item.get("text", "")[:240])
                if choice == "skip":
                    raise ApplicationSkipped(f"Skipped at the cookie banner on {host}.")
                if choice == "self":
                    books.record_event(host, "cookies", ", ".join(labels), "handled by user", data_dir)
                    continue
                label = next(button["label"] for button in buttons if button["token"] == choice)
                self._click_token(choice)
                kind = books.classify_cookie_button(label)
                if remember and kind in {"reject", "accept"}:
                    books.set_site_rule(host, "cookies", kind, data_dir)
                elif remember:
                    books.add_dialog_rule(host, item.get("text", ""), label, data_dir)
                books.record_event(host, "cookies", ", ".join(labels), f"user chose '{label}'" + (" (remembered)" if remember else ""), data_dir)
                handled.append(f"cookie banner: {label}")
                progressed = True
            elif item["kind"] == "login":
                done_hosts = self.__dict__.setdefault("_login_handled", set())
                if host in done_hosts:
                    continue  # already signed in (or handed to you) on this website during this run
                done_hosts.add(host)
                rule = rules.get("login") or defaults.get("login") or "ask"
                email = str(defaults.get("google_email") or (profile or {}).get("email") or "").strip()
                sso = item.get("sso") or []
                choice = {"google": "google", "manual": "manual"}.get(rule, "")
                if choice == "google" and not sso:
                    choice = ""
                remember = False
                if not choice:
                    options = []
                    if sso:
                        options.append(("google", f"Sign in with Google as {email or 'my Google account'}"))
                    options += [("manual", "I'll sign in / create the account myself"), ("skip", "Skip this application for now")]
                    choice, remember = ask_choice(
                        f"{host} asks you to sign in or create an account before applying.", options, allow_remember=True,
                        context="Autopilot never types passwords or verification codes. Creating an account and accepting the site's terms stay with you.",
                    )
                if remember and choice in {"google", "manual"}:
                    books.set_site_rule(host, "login", choice, data_dir)
                if choice == "skip":
                    books.record_event(host, "login", "sign-in wall", "skipped", data_dir)
                    raise ApplicationSkipped(f"Skipped: {host} needs a sign-in or account.")
                if choice == "google" and sso:
                    self._click_token(sso[0]["token"])
                    outcome = self._google_sign_in(email)
                    books.record_event(host, "login", f"Sign in with Google ({sso[0]['label']})", outcome, data_dir)
                    handled.append("signed in with Google")
                    progressed = True
                else:
                    books.record_event(host, "login", "sign-in or account creation", "handed to user", data_dir)
                    done, _ = ask_choice(
                        f"Please sign in or create your account on {host} in the browser window, then continue.",
                        [("done", "I'm signed in · continue"), ("skip", "Skip this application for now")],
                    )
                    if done == "skip":
                        raise ApplicationSkipped(f"Skipped: sign-in on {host} not finished.")
                    handled.append("signed in by you")
                    progressed = True
            else:
                text = item.get("text", "")
                remembered = books.match_dialog_rule(host, text, labels, data_dir)
                if remembered:
                    token = next(button["token"] for button in buttons if button["label"] == remembered)
                    if self._click_token(token):
                        books.record_event(host, "dialog", text[:160], f"clicked remembered '{remembered}'", data_dir)
                        handled.append(f"dialog: {remembered}")
                        progressed = True
                        continue
                signature_key = " ".join(books.signature(text))
                if signature_key in asked_dialogs:
                    continue
                asked_dialogs.add(signature_key)
                safe = [(button["token"], button["label"]) for button in buttons if books.clickable_from_rule(button["label"])]
                if not safe:
                    continue
                choice, remember = ask_choice(
                    f"{host} shows a pop-up. What should Autopilot do?",
                    safe + [("leave", "Leave it · I'll handle it myself"), ("skip", "Skip this application")],
                    allow_remember=True, context=text[:300],
                )
                if choice == "skip":
                    raise ApplicationSkipped(f"Skipped at a pop-up on {host}.")
                if choice == "leave":
                    books.record_event(host, "dialog", text[:160], "left to user", data_dir)
                    continue
                label = next(button["label"] for button in buttons if button["token"] == choice)
                self._click_token(choice)
                if remember:
                    books.add_dialog_rule(host, text, label, data_dir)
                books.record_event(host, "dialog", text[:160], f"user chose '{label}'" + (" (remembered)" if remember else ""), data_dir)
                handled.append(f"dialog: {label}")
                progressed = True
        if not progressed:
            break
    return handled


ApplicationBrowserSession._obstacles = _obstacles
ApplicationBrowserSession._click_token = _click_token
ApplicationBrowserSession._google_sign_in = _google_sign_in
ApplicationBrowserSession.handle_obstacles = handle_obstacles


def default_browser_available() -> str:
    status = browser_support_status()
    return "Google Chrome" if status["label"] == "Google Chrome detected" else str(status["label"])
