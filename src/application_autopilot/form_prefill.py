"""Prefill employer application forms the way a person reads them.

* Finds every field in the page and its iframes and reads its label like a person
  would: <label for>, a wrapping label, aria-label(ledby), or the nearest text in
  front of it (many ATS such as Zoho Recruit put labels in plain <div>s).
* Fills empty fields from your contact details (text fields and Country / State
  dropdowns), your custom contact fields (exact label match), and answers you
  approved in the Answer library. Never overwrites what is already there.
* Attaches the reviewed CV (and letter) to the right upload slot, including the
  hidden <input type=file> behind "Browse" buttons. A separate "autofill /
  drag and drop" resume parser is used only when it is the only CV slot.
* Everything it does not know is returned as a new question so it can go to the
  Answer library; what you type there in the browser can be captured before
  submit so the next form fills itself.

It never touches CAPTCHAs, passwords, one-time codes, consent/terms checkboxes
or submit buttons.
"""

from __future__ import annotations

import re
from pathlib import Path

FIELD_SCRIPT = r"""(prefix) => {
  const CONTROL = 'input, textarea, select';
  const SKIP_TYPES = new Set(['hidden', 'submit', 'button', 'reset', 'image', 'password']);
  const shown = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
  const clean = (text) => {
    const lines = String(text || '').split(/\n+/).map((line) => line.replace(/\s+/g, ' ').trim()).filter(Boolean);
    let first = lines.find((line) => !/^(\*|:|clear|browse|optional|\(optional\)|freiwillig|\(freiwillig\)|pflichtfeld|entfernen|löschen|durchsuchen)$/i.test(line)) || '';
    first = first.replace(/\s*[*:]+\s*$/, '').replace(/^\*\s*/, '').trim();
    return first.slice(0, 180);
  };
  const isButtonish = (el) => el.matches && (el.matches('button, a, [role=button]') || /^(browse|upload|upload file|choose file|choose files|select file|attach|attach file|durchsuchen|datei auswählen|dateien auswählen|datei hinzufügen|datei hochladen|hochladen|auswählen|anhängen|entfernen|clear|add|hinzufügen|\+)$/i.test((el.innerText || '').trim()));
  const textOf = (el) => (el.innerText || el.textContent || '').trim();
  const labelFor = (el) => {
    const own = Array.from(el.labels || []).map(textOf).join(' ').trim();
    if (own) return clean(own);
    const wrap = el.closest('label');
    if (wrap && clean(textOf(wrap))) return clean(textOf(wrap));
    const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
    const byIds = ids.map((id) => document.getElementById(id)).filter(Boolean).map(textOf).join(' ');
    if (clean(byIds)) return clean(byIds);
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    // nearest text in front of the control, walking up a few levels
    let node = el;
    for (let depth = 0; depth < 5 && node && node !== document.body; depth++) {
      let sibling = node.previousElementSibling;
      while (sibling) {
        if (!isButtonish(sibling) && !sibling.matches(CONTROL) && !sibling.querySelector(CONTROL)) {
          const text = clean(textOf(sibling));
          // a label has letters: skip decorations such as "(+34)", "@", "€"
          if (text && /\p{L}/u.test(text) && !/^-+\s*none\s*-+$/i.test(text)) return text;
        }
        sibling = sibling.previousElementSibling;
      }
      node = node.parentElement;
      if (node && node.querySelectorAll(CONTROL).length > 3) break;  // left the field's own row
    }
    const legend = el.closest('fieldset')?.querySelector('legend');
    if (legend && clean(textOf(legend))) return clean(textOf(legend));
    return clean(el.getAttribute('placeholder') || el.getAttribute('title') || '');
  };
  // the question a group of choice buttons / tick boxes answers (fieldset legend, ARIA group, or the text in front of the group)
  const groupQuestionFor = (el) => {
    const type = (el.type || '').toLowerCase();
    const scope = el.form || document;
    const peers = el.name ? Array.from(scope.querySelectorAll('input[type="' + type + '"]')).filter((x) => x.name === el.name && shown(x.closest('label') || x.parentElement || x)) : [el];
    const group = el.closest('[role=radiogroup], [role=group], fieldset');
    if (group) {
      const legend = group.matches('fieldset') ? group.querySelector('legend') : null;
      if (legend && clean(textOf(legend))) return clean(textOf(legend));
      const ids = (group.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
      const byIds = ids.map((id) => document.getElementById(id)).filter(Boolean).map(textOf).join(' ');
      if (clean(byIds)) return clean(byIds);
      if (group.getAttribute('aria-label')) return clean(group.getAttribute('aria-label'));
    }
    if (peers.length < 2) return '';
    let box = el.parentElement;
    while (box && box !== document.body && !peers.every((peer) => box.contains(peer))) box = box.parentElement;
    if (!box) return '';
    const optionTexts = new Set(peers.map((peer) => labelFor(peer)));
    // text inside the group's box before its first option, e.g. <div><div>Question</div><label><input> Yes</label>…
    let candidate = '';
    for (const child of box.children) {
      if (child.matches(CONTROL) || child.querySelector(CONTROL)) break;
      const text = clean(textOf(child));
      if (text && /\p{L}/u.test(text) && !optionTexts.has(text)) candidate = text;
    }
    if (candidate) return candidate;
    let node = box;
    for (let depth = 0; depth < 4 && node && node !== document.body; depth++) {
      let sibling = node.previousElementSibling;
      while (sibling) {
        if (!isButtonish(sibling) && !sibling.matches(CONTROL) && !sibling.querySelector(CONTROL)) {
          const text = clean(textOf(sibling));
          if (text && /\p{L}/u.test(text) && !optionTexts.has(text)) return text;
        }
        sibling = sibling.previousElementSibling;
      }
      node = node.parentElement;
      if (node && node.querySelectorAll(CONTROL).length > peers.length + 3) break;
    }
    return '';
  };
  const context = (el) => {
    let node = el.parentElement, text = '';
    for (let depth = 0; depth < 3 && node && node !== document.body; depth++, node = node.parentElement) text = textOf(node);
    return text.replace(/\s+/g, ' ').slice(0, 300);
  };
  const dialSelectFor = (el) => {
    let node = el.parentElement;
    for (let depth = 0; depth < 3 && node; depth++, node = node.parentElement) {
      for (const select of node.querySelectorAll('select')) {
        const options = Array.from(select.options || []);
        if (options.length > 5 && options.filter((o) => /\+\s?\d{1,4}/.test(o.textContent || o.value)).length > options.length / 2) return select;
      }
    }
    return null;
  };
  const out = [];
  let counter = 0;
  for (const el of document.querySelectorAll(CONTROL)) {
    const tag = el.tagName.toLowerCase();
    const type = (el.type || tag).toLowerCase();
    if (SKIP_TYPES.has(type)) continue;
    const visible = type === 'file' ? true : (shown(el) || (tag === 'select' && shown(el.parentElement))
      || ((type === 'checkbox' || type === 'radio') && shown(el.closest('label') || el.parentElement)));
    if (!visible) continue;
    if (!el.dataset.autopilotField) el.dataset.autopilotField = prefix + (counter++) + '_' + Math.random().toString(36).slice(2, 7);
    const field = {
      token: el.dataset.autopilotField, tag, type,
      label: labelFor(el), context: context(el),
      name: el.name || '', id: el.id || '', placeholder: el.placeholder || '', autocomplete: el.autocomplete || '',
      required: !!el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(textOf(el.closest('div') || el).split('\n')[0] || ''),
      disabled: !!el.disabled || !!el.readOnly,
      hasValue: type === 'checkbox' || type === 'radio' ? el.checked : (type === 'file' ? !!(el.files && el.files.length) : !!String(el.value || '').trim()),
      value: type === 'file' || type === 'checkbox' || type === 'radio' ? '' : String(el.value || '').slice(0, 2000),
      accept: el.accept || '', multiple: !!el.multiple,
      options: tag === 'select' ? Array.from(el.options || []).map((o) => ({value: o.value, label: (o.label || o.textContent || '').trim()})) : [],
      checked: (type === 'checkbox' || type === 'radio') ? !!el.checked : false,
      groupQuestion: (type === 'checkbox' || type === 'radio') ? groupQuestionFor(el) : '',
      selectedLabel: tag === 'select' && el.selectedIndex >= 0 ? (el.options[el.selectedIndex]?.textContent || '').trim() : '',
    };
    if (tag === 'select') field.hasValue = !!field.value && !/^-*\s*(none|select|choose|select one|please choose|bitte wählen|bitte auswählen|auswählen|keine auswahl|please select)?\s*[.…]*\s*-*$/i.test(field.selectedLabel || '');
    field.bits = [field.label, field.name, field.id, field.placeholder, field.autocomplete].filter(Boolean).join(' ').slice(0, 360);
    if (type === 'tel' || /phone|mobile|telefon|handy/i.test(field.bits)) {
      const dial = dialSelectFor(el);
      if (dial) {
        if (!dial.dataset.autopilotField) dial.dataset.autopilotField = prefix + (counter++) + '_dial';
        field.dialToken = dial.dataset.autopilotField;
        field.dialOptions = Array.from(dial.options).map((o) => ({value: o.value, label: (o.textContent || '').trim()}));
      }
      const code = (field.context.match(/\(\s*\+\s?(\d{1,4})\s*\)/) || [])[1];
      if (code) field.shownDialCode = '+' + code;
    }
    out.push(field);
  }
  return out;
}"""

LEGAL = re.compile(
    r"\b(consent|agree|terms|privacy|policy|gdpr|dsgvo|electronic signature|declaration|einverstanden|zustimm\w*|stimme\b.{0,80}\bzu|"
    r"akzeptier\w*|datenschutz\w*|\w*bedingungen|agb|einwillig\w*|\w*erklärung|consentimiento|acepto|privacidad|declaración)\b", re.I)
NEVER_TOUCH = re.compile(r"(captcha|security code|verification code|one[- ]time|otp\b|password|passwort|kennwort|sms code|sms-code|sicherheitscode|bestätigungscode|verifizierungscode|einmalcode|einmalpasswort|prüfcode)", re.I)
AUTOFILL_UPLOAD = re.compile(r"(autofill|auto-fill|parse|drag and drop|drag & drop|in seconds|import (your )?(resume|cv)|automatisch (ausfüllen|befüllen|übernehmen)|lebenslauf importieren|cv importieren|daten (aus|vom) lebenslauf|per drag|hierher ziehen|ziehen sie|in sekunden|schnellbewerbung)", re.I)
LETTER = re.compile(r"(cover(ing)?\s*letter|motivation|anschreiben|bewerbungsschreiben|begleitschreiben|carta de motivaci[oó]n|letter of motivation)", re.I)
RESUME = re.compile(r"(resume|résumé|curriculum\s*vitae|\bcv\b|lebenslauf|werdegang)", re.I)
# a general documents slot ("Bewerbungsunterlagen", "Attachments") takes the CV when no slot names it
GENERAL_DOCS = re.compile(r"(bewerbungsunterlagen|unterlagen|anlagen?\b|anhang|anhänge|dokumente?\b|documents?\b|attachments?\b|application (files|documents)|upload (your )?(files|documents))", re.I)
# never put the CV into these slots
NOT_CV = re.compile(r"(photo|foto|picture|bild|lichtbild|avatar|zeugnis|zeugnisse|certificate|zertifikat|transcript|diploma|portfolio|arbeitsprobe|work sample)", re.I)
GENERIC_LABEL = re.compile(r"^(-+\s*none\s*-+|search|suche|suchen|select|choose|bitte wählen|bitte auswählen|auswählen|\+|@|https?://)?$", re.I)
COUNTRY_SYNONYMS = {
    "germany": {"germany", "deutschland", "de", "deu", "federal republic of germany", "alemania", "allemagne"},
    "deutschland": {"germany", "deutschland", "de", "deu"},
    "spain": {"spain", "españa", "es", "esp", "spanien"},
    "españa": {"spain", "españa", "es", "spanien"},
}
DIAL_CODES = {"germany": "49", "deutschland": "49", "spain": "34", "españa": "34", "united kingdom": "44", "france": "33",
              "netherlands": "31", "austria": "43", "switzerland": "41", "united states": "1", "czech republic": "420", "czechia": "420"}


YES_WORDS = {"yes", "ja", "si", "sí", "oui", "true", "y"}
NO_WORDS = {"no", "nein", "non", "false", "n"}
CHOICE_SEPARATOR = " | "


def choice_values(answer: object) -> list[str]:
    """Labels from a stored choice answer ("Option A | Option B")."""
    return [part.strip() for part in str(answer or "").split("|") if part.strip()]


def choice_groups(fields: list[dict]) -> tuple[list[dict], int]:
    """Tick boxes and choice buttons as questions: [{question, kind (single|multi|toggle), options, checked, required}], plus
    how many groups had no readable question. Consent/terms boxes, CAPTCHAs and disabled controls are left out."""
    grouped: dict[tuple, dict] = {}
    for field in fields:
        if field["type"] not in {"checkbox", "radio"} or field.get("disabled"):
            continue
        option = " ".join(str(field.get("label") or "").split())[:200]
        question = " ".join(str(field.get("groupQuestion") or "").split())[:360]
        if NEVER_TOUCH.search(f"{option} {question} {field.get('bits')}"):
            continue
        if field["type"] == "radio":
            key = ("radio", field.get("frame_url"), field.get("name") or question or field["token"])
        elif question:
            key = ("checkbox", field.get("frame_url"), question)
        else:
            key = ("toggle", field["token"])
        group = grouped.setdefault(key, {"question": question, "kind": "single" if field["type"] == "radio" else "multi",
                                         "options": [], "checked": [], "required": False})
        group["options"].append({"label": option, "field": field})
        group["required"] = group["required"] or bool(field.get("required"))
        if field.get("checked"):
            group["checked"].append(option)
    groups, unnamed = [], 0
    for key, group in grouped.items():
        if key[0] == "toggle" or (group["kind"] == "multi" and len(group["options"]) == 1):
            # one tick box on its own: its own text is the question ("I am willing to relocate"), the answer is Yes or No
            group = {**group, "kind": "toggle", "question": group["options"][0]["label"] or group["question"]}
        if not group["question"] or GENERIC_LABEL.match(_norm(group["question"])):
            unnamed += 1
            continue
        if LEGAL.search(group["question"]) or (group["kind"] == "toggle" and LEGAL.search(group["options"][0]["label"])):
            continue  # consent, terms, privacy: always yours
        groups.append(group)
    return groups, unnamed


def _choice_labels(group: dict) -> list[str]:
    return ["Yes", "No"] if group["kind"] == "toggle" else [option["label"] for option in group["options"] if option["label"]]


def _tick(field: dict) -> bool:
    locator = _locator(field)
    if locator.evaluate("el => { if (!el.checked) { el.click(); } return el.checked; }"):
        return True
    locator.check(timeout=3_000, force=True)
    return bool(locator.evaluate("el => el.checked"))


def _pick_option(group: dict, wanted: str) -> dict | None:
    target = _norm(wanted)
    synonyms = YES_WORDS if target in YES_WORDS else NO_WORDS if target in NO_WORDS else {target}
    for option in group["options"]:
        if _norm(option["label"]) == target:
            return option
    return next((option for option in group["options"] if _norm(option["label"]) in synonyms), None)


def apply_choice(group: dict, answer: str) -> list[str]:
    """Tick what the approved answer says; returns what was ticked. Never unticks anything."""
    if group["kind"] == "toggle":
        if _norm(answer) in YES_WORDS and not group["checked"]:
            return ["Yes"] if _tick(group["options"][0]["field"]) else []
        return []
    wanted = choice_values(answer) if group["kind"] == "multi" else [answer]
    ticked = []
    for value in wanted:
        option = _pick_option(group, value)
        if option is None:
            raise ValueError(f"no option “{value}”")
        if option["label"] not in group["checked"] and _tick(option["field"]):
            ticked.append(option["label"])
    return ticked


def choice_state(group: dict) -> str:
    """What is ticked now, as an answer ("Yes"/"No" for one tick box, labels joined by " | " for several)."""
    checked = []
    for option in group["options"]:
        try:
            if _locator(option["field"]).evaluate("el => el.checked"):
                checked.append(option["label"])
        except Exception:
            continue
    if group["kind"] == "toggle":
        return "Yes" if checked else "No"
    return CHOICE_SEPARATOR.join(checked)


def slot_kind(slot: dict) -> str | None:
    """What an upload slot is for: "resume", "letter", "combined" (several documents), "other" (photo, certificates) or None (unnamed)."""
    text = f"{slot.get('label') or ''} {slot.get('bits') or ''}"
    resume, letter, general = bool(RESUME.search(text)), bool(LETTER.search(text)), bool(GENERAL_DOCS.search(text))
    if general or (resume and letter):
        return "combined"
    if resume:
        return "resume"
    if letter:
        return "letter"
    if NOT_CV.search(text):
        return "other"
    return None


def _norm(value: object) -> str:
    return " ".join(str(value or "").casefold().replace("*", " ").split())


def scan(browser) -> list[dict]:
    """All fields in the current tab and its frames, each with a `_frame` handle."""
    fields: list[dict] = []
    page = browser.page
    for index, frame in enumerate(page.frames):
        try:
            found = frame.evaluate(FIELD_SCRIPT, f"ap{index}_")
        except Exception:
            continue
        for item in found:
            item["_frame"] = frame
            item["frame_url"] = frame.url
            fields.append(item)
    return fields


def _locator(field: dict, token_key: str = "token"):
    return field["_frame"].locator(f'[data-autopilot-field="{field[token_key]}"]')


def question_of(field: dict) -> str:
    return " ".join(str(field.get("label") or field.get("placeholder") or "").split())[:360]


def _option_for(field: dict, wanted: str, synonyms: set[str] | None = None) -> dict | None:
    targets = {_norm(wanted)} | {_norm(item) for item in (synonyms or set())}
    for option in field.get("options") or []:
        if _norm(option.get("label")) in targets or _norm(option.get("value")) in targets:
            return option
    return None


def _select(field: dict, option: dict, token_key: str = "token") -> None:
    _locator(field, token_key).select_option(value=str(option.get("value") or ""), timeout=4_000, force=True)


def _split_phone(phone: str, country: str) -> tuple[str, str]:
    """('+49', '15112345678') from '+49 151 1234 5678'; ('', original) when no code is present."""
    compact = re.sub(r"[^\d+]", "", phone)
    if compact.startswith("00"):
        compact = "+" + compact[2:]
    if compact.startswith("+"):
        digits = compact[1:]
        preferred = DIAL_CODES.get(_norm(country))
        known = set(DIAL_CODES.values())
        if preferred and digits.startswith(preferred):
            return "+" + preferred, digits[len(preferred):]
        for size in (2, 3, 1):
            if digits[:size] in known:
                return "+" + digits[:size], digits[size:]
        return "+" + digits[:2], digits[2:]
    return "", phone.strip()


def profile_key_for(browser, field: dict) -> str | None:
    if NEVER_TOUCH.search(f"{field.get('label')} {field.get('bits')}"):
        return None
    return browser._profile_field(field)


def prefill(browser, profile: dict, *, catalog: dict | None = None, language: str | None = None,
            custom_fields: list[dict] | None = None, resume_pdf: Path | None = None, letter_pdf: Path | None = None) -> dict:
    """Fill what is known, attach documents, and list what is not known. Safe to call repeatedly."""
    from application_autopilot.application_answers import is_leave_blank, matching_answer
    from application_autopilot.application_profile import PROFILE_FIELDS

    labels = dict(PROFILE_FIELDS)
    report = {"filled": [], "answers": [], "attached": [], "unknown": [], "notes": [], "fields": 0, "captcha": False, "choices": {}}
    attached = getattr(browser, "_attached_files", set())
    browser._attached_files = attached

    # 1 · documents first: some sites (resume parsers) fill fields from the CV.
    fields = scan(browser)
    files = [field for field in fields if field["type"] == "file" and not field["disabled"]]
    documents = [("resume", resume_pdf), ("letter", letter_pdf)]
    kinds = {slot["token"]: slot_kind(slot) for slot in files}
    for kind, path in documents:
        if not path or kind in attached:
            continue
        path = Path(path)
        # 1 a slot for exactly this document ("Lebenslauf", "Cover letter"), 2 a combined documents slot
        # ("Bewerbungsunterlagen (Lebenslauf, Anschreiben, Zeugnisse)", "Attachments") for the CV,
        # 3 the CV into a single unnamed upload. Photos and certificates never get a CV.
        slots = [slot for slot in files if kinds[slot["token"]] == kind]
        if kind == "resume" and not slots:
            slots = [slot for slot in files if kinds[slot["token"]] == "combined"][:1]
        if kind == "resume" and not slots:
            unnamed = [slot for slot in files if kinds[slot["token"]] is None and not LETTER.search(slot.get("context") or "")]
            slots = unnamed if len(unnamed) == 1 else []
        regular = [slot for slot in slots if not AUTOFILL_UPLOAD.search(f"{slot['label']} {slot['context'][:160]}")]
        choice = regular or slots
        if not choice:
            if kind == "resume":
                report["notes"].append("No CV upload slot found on this page yet.")
            continue
        slot = next((item for item in choice if not item["hasValue"]), None)
        if slot is None:
            attached.add(kind)
            continue
        accept = _norm(slot.get("accept"))
        if accept and ".pdf" not in accept and "pdf" not in accept and "*" not in accept:
            report["notes"].append(f"The {slot['label'] or kind} upload does not accept PDF; attach it yourself.")
            continue
        if not path.is_file():
            report["notes"].append(f"The reviewed {kind} PDF is missing.")
            continue
        bundle = [str(path)]
        letter_slot_exists = any(value == "letter" for value in kinds.values())
        if (kind == "resume" and slot.get("multiple") and letter_pdf and Path(letter_pdf).is_file() and not letter_slot_exists
                and "letter" not in attached and kinds[slot["token"]] == "combined"):
            bundle.append(str(letter_pdf))  # one "Bewerbungsunterlagen" slot that takes several files: CV and letter together
        try:
            _locator(slot).set_input_files(bundle if len(bundle) > 1 else bundle[0], timeout=10_000)
            attached.add(kind)
            if len(bundle) > 1:
                attached.add("letter")
            report["attached"].append(" + ".join(Path(item).name for item in bundle) + f" → {slot['label'] or 'upload'}")
            if slot not in regular:
                report["notes"].append("The CV went into the site's autofill upload; check the fields it filled.")
        except Exception as exc:  # noqa: BLE001
            report["notes"].append(f"Could not attach the {kind}: {str(exc).splitlines()[0][:120]}")
    if report["attached"]:
        try:
            browser.page.wait_for_timeout(2_500)
        except Exception:
            pass
        fields = scan(browser)

    # 2 · contact details, custom contact fields, approved answers
    custom = {_norm(item.get("label")): str(item.get("value") or "") for item in (custom_fields or []) if item.get("label") and item.get("value")}
    country = str(profile.get("country") or "")
    report["fields"] = sum(1 for field in fields if field["type"] != "file")
    for field in fields:
        tag, kind = field["tag"], field["type"]
        text = f"{field.get('label')} {field.get('bits')}"
        if kind == "file":
            continue
        if NEVER_TOUCH.search(text):
            if re.search("captcha", text, re.I):
                report["captcha"] = True
            continue
        if field["disabled"] or field["hasValue"]:
            continue
        if kind in {"checkbox", "radio"}:
            continue  # choices and consent boxes stay with you
        question = question_of(field)
        key = profile_key_for(browser, field)
        try:
            if key:
                value = str(profile.get(key) or "").strip()
                if not value:
                    if field.get("required"):
                        report["notes"].append(f"{labels.get(key, key)} is required but not in your contact details (Apply now → Contact details).")
                    continue
                if tag == "select":
                    if key in {"country", "region"}:
                        option = _option_for(field, value, COUNTRY_SYNONYMS.get(_norm(value)))
                        if option:
                            _select(field, option)
                            report["filled"].append(f"{question or labels[key]}: {option['label']}")
                    continue  # e.g. a salutation dropdown next to "First name" stays with you
                if key == "phone":
                    code, national = _split_phone(value, country)
                    if field.get("dialToken") and code:
                        dial = {**field, "options": field.get("dialOptions") or []}
                        option = next((o for o in dial["options"] if re.search(r"\+\s?" + re.escape(code[1:]) + r"\b", f"{o['label']} {o['value']}")), None)
                        if option:
                            _select(dial, option, "dialToken")
                            value = national
                    elif field.get("shownDialCode") and code:
                        value = national
                        if field["shownDialCode"] != code:
                            report["notes"].append(f"{question or 'Phone'}: the site shows dialling code {field['shownDialCode']}; switch it to {code}.")
                _locator(field).fill(value, timeout=4_000)
                report["filled"].append(question or labels.get(key, key))
                continue
            if not question or GENERIC_LABEL.match(_norm(question)) or LEGAL.search(question):
                continue
            if _norm(question) in custom:
                value = custom[_norm(question)]
                if tag == "select":
                    option = _option_for(field, value)
                    if not option:
                        report["unknown"].append(question)
                        continue
                    _select(field, option)
                else:
                    _locator(field).fill(value, timeout=4_000)
                report["filled"].append(question)
                continue
            entry = matching_answer(question, catalog or {}, language=language) if catalog else None
            if entry and is_leave_blank(entry["answer"]):
                report["answers"].append(question)  # you approved leaving this one empty (e.g. no middle name)
                continue
            if entry:
                answer = str(entry["answer"])
                if tag == "select":
                    option = _option_for(field, answer)
                    if not option:
                        report["unknown"].append(question)
                        continue
                    _select(field, option)
                else:
                    _locator(field).fill(answer, timeout=4_000)
                report["answers"].append(question)
                continue
            report["unknown"].append(question)
            browser._unknown_fields = {**getattr(browser, "_unknown_fields", {}), question: field}
        except Exception as exc:  # noqa: BLE001
            report["notes"].append(f"Could not fill “{question or key}”: {str(exc).splitlines()[0][:100]}")

    # 3 · tick boxes and choice buttons: approved answers are ticked, new ones go to the Answer library with their options
    groups, unnamed = choice_groups(fields)
    for group in groups:
        question = group["question"]
        if group["kind"] != "toggle" and group["checked"]:
            continue  # already answered on the page
        entry = matching_answer(question, catalog or {}, language=language) if catalog else None
        try:
            if entry and is_leave_blank(entry["answer"]):
                report["answers"].append(question)
                continue
            if entry:
                ticked = apply_choice(group, str(entry["answer"]))
                report["answers"].append(question + (f": {', '.join(ticked)}" if ticked else ""))
                continue
        except Exception as exc:  # noqa: BLE001 - the options changed: ask again
            report["notes"].append(f"Could not tick “{question}”: {str(exc).splitlines()[0][:100]}")
        if group["kind"] == "toggle" and group["checked"]:
            continue  # ticked already (by you or the site): nothing to ask
        report["unknown"].append(question)
        report["choices"][question] = {"choices": _choice_labels(group), "choice_type": group["kind"]}
        browser._unknown_choices = {**getattr(browser, "_unknown_choices", {}), question: group}
    if unnamed:
        report["notes"].append(f"{unnamed} tick box / choice group(s) without a readable question were left for you.")
    report["unknown"] = list(dict.fromkeys(report["unknown"]))
    return report


def typed_answers(browser) -> dict[str, str]:
    """What you entered in the browser for questions Autopilot did not know (to learn them)."""
    result: dict[str, str] = {}
    for question, field in (getattr(browser, "_unknown_fields", {}) or {}).items():
        try:
            if field["tag"] == "select":
                value = _locator(field).evaluate("el => el.selectedIndex >= 0 ? (el.options[el.selectedIndex].textContent || '').trim() : ''")
                if GENERIC_LABEL.match(_norm(value)):
                    value = ""
            else:
                value = _locator(field).input_value(timeout=2_000)
        except Exception:
            continue
        value = str(value or "").strip()
        if value:
            result[question] = value[:5000]
    for question, group in (getattr(browser, "_unknown_choices", {}) or {}).items():
        value = choice_state(group)
        if value:
            result[question] = value[:5000]
    return result


def unknown_choice_meta(browser) -> dict[str, dict]:
    """Options of the tick-box / choice questions Autopilot did not know on this form (for the Answer library)."""
    return {question: {"choices": _choice_labels(group), "choice_type": group["kind"]}
            for question, group in (getattr(browser, "_unknown_choices", {}) or {}).items()}


def summary_lines(report: dict) -> list[str]:
    lines = []
    if report["attached"]:
        lines.append("Attached: " + "; ".join(report["attached"]))
    if report["filled"]:
        lines.append("Filled from your details: " + ", ".join(report["filled"]))
    if report["answers"]:
        lines.append("Filled from your approved answers: " + "; ".join(report["answers"]))
    if report.get("choices"):
        lines.append(f"New tick-box / choice questions ({len(report['choices'])}): pick the options in the browser now, or preselect them in Answer library.")
    if report["unknown"]:
        lines.append("New questions (added to Answer library; please answer them in the browser now): " + "; ".join(report["unknown"]))
    for note in report["notes"]:
        lines.append("Note: " + note)
    if report.get("captcha"):
        lines.append("This form has a CAPTCHA: fill it in yourself just before submitting.")
    return lines
