from __future__ import annotations

import csv
import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import re
import tempfile
import uuid
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

from application_autopilot.db import database_path
from application_autopilot.language_detection import detect_text_language


APPLICATION_ANSWER_CATEGORIES = (
    "Personal introduction",
    "Motivation and role fit",
    "Experience and achievements",
    "Skills and tools",
    "Languages",
    "Salary and compensation",
    "Availability and notice",
    "Work authorization",
    "Location and work model",
    "Personal details and screening",
    "Other",
)


def answer_catalog_path(data_dir: str | Path | None = None) -> Path:
    directory = Path(data_dir).expanduser() if data_dir else database_path().parent
    return directory / "application_answers.json"


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_question(value: object) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(value or "").casefold()).split())


def normalize_answer_language(value: object) -> str:
    language = str(value or "").strip().casefold()
    if language.startswith(("de", "german")) or language == "deutsch":
        return "german"
    if language.startswith(("en", "english")):
        return "english"
    return language


def parse_question_phrasings(value: object) -> list[str]:
    """Parse comma-separated or one-per-line equivalent question phrasings."""
    phrases: list[str] = []
    lines = [str(item) for item in value if str(item).strip()] if isinstance(value, (list, tuple)) else str(value or "").splitlines()
    for line in lines:
        try:
            row = next(csv.reader(StringIO(line), skipinitialspace=True))
        except (csv.Error, StopIteration):
            row = [line]
        for phrase in row:
            cleaned = " ".join(str(phrase or "").split())[:500]
            if cleaned and normalize_question(cleaned) not in {normalize_question(item) for item in phrases}:
                phrases.append(cleaned)
    return phrases


def _entry_phrasings(item: dict) -> list[str]:
    raw_aliases = item.get("aliases") if isinstance(item.get("aliases"), list) else []
    phrases: list[str] = []
    seen: set[str] = set()
    for phrase in [str(item.get("question") or ""), *[str(alias) for alias in raw_aliases]]:
        cleaned = " ".join(phrase.split())[:500]
        normalized = normalize_question(cleaned)
        if cleaned and normalized and normalized not in seen:
            phrases.append(cleaned)
            seen.add(normalized)
    return phrases


def load_answer_catalog(data_dir: str | Path | None = None) -> dict:
    try:
        value = json.loads(answer_catalog_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        value = {}
    entries = value.get("answers") if isinstance(value, dict) and isinstance(value.get("answers"), list) else []
    cleaned = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        phrases = _entry_phrasings(item)
        if not phrases:
            continue
        answer = str(item.get("answer") or "").strip()[:5000]
        approved = bool(item.get("approved_for_reuse")) and bool(answer)
        pair_key = str(item.get("pair_key") or "")
        seed_key = str(item.get("seed_key") or "")
        if not pair_key and seed_key:
            pair_key = seed_key.removesuffix("_en").removesuffix("_de")
        translation_state = str(item.get("translation_state") or "")
        review_state = "approved" if approved else ("needs_translation" if translation_state == "needs_translation" and not answer else ("needs_review" if answer else "needs_answer"))
        cleaned.append({
            "id": str(item.get("id") or uuid.uuid4().hex),
            "seed_key": seed_key,
            "pair_key": pair_key,
            "question": phrases[0],
            "aliases": phrases[1:],
            "answer": answer,
            "category": str(item.get("category") or "Other").strip()[:100],
            "language": str(item.get("language") or "Not selected").strip()[:40],
            "approved_for_reuse": approved,
            "review_state": review_state,
            "source": str(item.get("source") or "user").strip()[:60],
            "source_note": str(item.get("source_note") or "").strip()[:1000],
            "translation_state": translation_state,
            "translation_source_question": str(item.get("translation_source_question") or "")[:500],
            "translation_source_aliases": [str(value)[:500] for value in item.get("translation_source_aliases", []) if str(value).strip()][:20] if isinstance(item.get("translation_source_aliases"), list) else [],
            "translation_source_answer": str(item.get("translation_source_answer") or "")[:5000],
            **_choice_fields(item),
            "updated_at": str(item.get("updated_at") or ""),
        })
    seeded_keys = value.get("seeded_keys") if isinstance(value, dict) and isinstance(value.get("seeded_keys"), list) else []
    deleted = value.get("deleted_questions") if isinstance(value, dict) and isinstance(value.get("deleted_questions"), list) else []
    return {
        "schema_version": 2,
        "answers": cleaned,
        "seeded_keys": list(dict.fromkeys(str(item) for item in seeded_keys if str(item))),
        "deleted_questions": sorted({normalize_question(item) for item in deleted if normalize_question(item)}),
    }


CHOICE_TYPES = {"single": "Choose one", "multi": "Tick all that apply", "toggle": "Tick box (Yes = tick it)"}


def _choice_fields(item: dict) -> dict:
    """Options of a tick-box / choice-button question, as seen on employer forms (empty for free-text questions)."""
    choices = item.get("choices") if isinstance(item.get("choices"), list) else []
    choices = list(dict.fromkeys(" ".join(str(value).split())[:200] for value in choices if str(value).strip()))[:40]
    choice_type = str(item.get("choice_type") or "")
    return {"choices": choices, "choice_type": choice_type if choice_type in CHOICE_TYPES and choices else ""}


def _validate_unambiguous_approved_phrasings(entries: list[dict]) -> None:
    mapping: dict[tuple[str, str], tuple[str, str]] = {}
    for item in entries:
        if not item.get("approved_for_reuse") or not str(item.get("answer") or "").strip():
            continue
        answer = " ".join(str(item["answer"]).casefold().split())
        entry_id = str(item.get("id") or "")
        language = normalize_answer_language(item.get("language"))
        for phrase in _entry_phrasings(item):
            normalized = normalize_question(phrase)
            if not normalized:
                continue
            key = (language, normalized)
            previous = mapping.get(key)
            if previous and previous[0] != answer and previous[1] != entry_id:
                raise ValueError(
                    "Two approved answers use the same exact question wording. Give each answer its own distinct wording before approving reuse."
                )
            mapping[key] = (answer, entry_id)


def save_answer_catalog(catalog: dict, data_dir: str | Path | None = None) -> Path:
    target = answer_catalog_path(data_dir)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        target.parent.chmod(0o700)
    except OSError:
        pass
    normalized_catalog = load_answer_catalog(data_dir)
    incoming = catalog.get("answers") if isinstance(catalog.get("answers"), list) else []
    cleaned = []
    for item in incoming:
        if not isinstance(item, dict):
            continue
        phrases = _entry_phrasings(item)
        if not phrases:
            continue
        answer = str(item.get("answer") or "").strip()[:5000]
        approved = bool(item.get("approved_for_reuse")) and bool(answer)
        translation_state = str(item.get("translation_state") or "")
        review_state = "approved" if approved else ("needs_translation" if translation_state == "needs_translation" and not answer else ("needs_review" if answer else "needs_answer"))
        cleaned.append({
            "id": str(item.get("id") or uuid.uuid4().hex),
            "seed_key": str(item.get("seed_key") or ""),
            "pair_key": str(item.get("pair_key") or str(item.get("seed_key") or "").removesuffix("_en").removesuffix("_de")),
            "question": phrases[0],
            "aliases": phrases[1:],
            "answer": answer,
            "category": str(item.get("category") or "Other").strip()[:100],
            "language": str(item.get("language") or "Not selected").strip()[:40],
            "approved_for_reuse": approved,
            "review_state": review_state,
            "source": str(item.get("source") or "user").strip()[:60],
            "source_note": str(item.get("source_note") or "").strip()[:1000],
            "translation_state": translation_state,
            "translation_source_question": str(item.get("translation_source_question") or "")[:500],
            "translation_source_aliases": [str(value)[:500] for value in item.get("translation_source_aliases", []) if str(value).strip()][:20] if isinstance(item.get("translation_source_aliases"), list) else [],
            "translation_source_answer": str(item.get("translation_source_answer") or "")[:5000],
            **_choice_fields(item),
            "updated_at": str(item.get("updated_at") or _stamp()),
        })
    _validate_unambiguous_approved_phrasings(cleaned)
    seeded = catalog.get("seeded_keys", normalized_catalog.get("seeded_keys", []))
    deleted = catalog.get("deleted_questions", normalized_catalog.get("deleted_questions", []))
    payload = {
        "schema_version": 2,
        "updated_at": _stamp(),
        "seeded_keys": list(dict.fromkeys(str(item) for item in seeded if str(item))),
        "deleted_questions": sorted({normalize_question(item) for item in deleted if normalize_question(item)}),
        "answers": cleaned,
    }
    descriptor, temp_name = tempfile.mkstemp(prefix=".application-answers-", dir=target.parent)
    try:
        restrict_file_descriptor(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        target.chmod(0o600)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
    return target


def _question_templates(candidate_profile: dict, german_profile: dict, skill_terms: list[str]) -> list[dict]:
    experience = candidate_profile.get("experience") if isinstance(candidate_profile.get("experience"), list) else []
    first_experience = next((item for item in experience if isinstance(item, dict)), {})
    employer = str(first_experience.get("employer_display") or first_experience.get("employer") or first_experience.get("company") or "your recent experience")
    confirmed_languages = candidate_profile.get("languages") if isinstance(candidate_profile.get("languages"), dict) else {}
    language_values = [
        f"{language} {item.get('level')}"
        for language, item in confirmed_languages.items()
        if isinstance(item, dict) and item.get("verification_state") == "user_confirmed" and item.get("level")
    ]
    languages_answer = ", ".join(language_values)
    german_languages = german_profile.get("languages") if isinstance(german_profile.get("languages"), list) else []
    german_language_answer = ", ".join(
        f"{item.get('language')} {item.get('level')}"
        for item in german_languages
        if isinstance(item, dict) and item.get("language") and item.get("level")
    )
    german_source_note = "Review every language and proficiency level against your own records before approving reuse."

    safe_tools = [str(term).strip() for term in skill_terms if str(term).strip()]
    tools_en = "My CV lists these tools and technologies: " + ", ".join(dict.fromkeys(safe_tools)) + ". This list describes CV evidence, not a claim that I am expert in every tool."
    tools_de = "In meinem Lebenslauf sind folgende Werkzeuge und Technologien aufgeführt: " + ", ".join(dict.fromkeys(safe_tools)) + ". Die Liste bedeutet nicht, dass ich in jedem dieser Bereiche Experte bin."

    metrics = candidate_profile.get("metrics") if isinstance(candidate_profile.get("metrics"), dict) else {}
    metrics_confirmed = metrics.get("verification_state") == "user_confirmed"
    claims = metrics.get("claims") if isinstance(metrics.get("claims"), list) else []
    metric_text = ""
    if metrics_confirmed:
        verified_claims = [
            f"{str(item.get('claim') or '').strip()}: {str(item.get('value') or '').strip()}"
            for item in claims if isinstance(item, dict) and str(item.get("claim") or "").strip() and str(item.get("value") or "").strip()
        ]
        if verified_claims:
            metric_text = " Verified outcomes include: " + "; ".join(verified_claims) + "."
    profile_summary_en = str(candidate_profile.get("profile_summary_en") or "").strip()
    intro_en = profile_summary_en or (f"My experience includes work with {employer}.{metric_text}" if first_experience else "")
    intro_de = str(german_profile.get("profile_summary_de") or "")
    experience_rows = [item for item in experience if isinstance(item, dict)]
    first_summary = str(first_experience.get("summary") or first_experience.get("description") or "").strip()
    first_title = str(first_experience.get("title") or first_experience.get("position") or "").strip()
    experience_en = " ".join(value for value in (first_title, f"at {employer}" if first_experience else "", first_summary) if value).strip()
    german_experience = german_profile.get("experience") if isinstance(german_profile.get("experience"), list) else []
    first_german = german_experience[0] if german_experience and isinstance(german_experience[0], dict) else {}
    experience_de = " ".join(str(value).strip() for value in (first_german.get("title_de"), first_german.get("company"), first_german.get("description_de")) if str(value or "").strip())
    quality_en = metric_text.strip()
    quality_de = ""
    common: list[dict] = []
    def add(seed_key: str, category: str, language: str, question: str, aliases: list[str], answer: str = "", note: str = "") -> None:
        common.append({
            "seed_key": seed_key,
            "pair_key": seed_key.removesuffix("_en").removesuffix("_de"),
            "category": category,
            "language": language,
            "question": question,
            "aliases": aliases,
            "answer": answer,
            "source_note": note or ("Draft assembled from the local candidate profile. Review before approving." if answer else "Add your personal answer here; Autopilot will not guess it."),
        })

    add("intro_en", "Personal introduction", "English", "Tell us about yourself.", ["Please introduce yourself.", "Give us a brief introduction.", "Could you briefly describe your background?"], intro_en)
    add("intro_de", "Personal introduction", "German", "Erzählen Sie uns etwas über sich.", ["Stellen Sie sich bitte kurz vor.", "Wie würden Sie Ihren beruflichen Hintergrund kurz beschreiben?"], intro_de, "Review the wording and every factual claim before approving.")
    add("experience_en", "Experience and achievements", "English", "Describe relevant experience related to this role.", ["Please summarize your relevant background.", "What experience would you bring to this position?"], experience_en)
    add("experience_de", "Experience and achievements", "German", "Beschreiben Sie Ihre relevante Erfahrung für diese Stelle.", ["Fassen Sie bitte Ihren passenden beruflichen Hintergrund zusammen.", "Welche Erfahrung bringen Sie für diese Position mit?"], experience_de)
    add("quality_en", "Experience and achievements", "English", "Describe a measurable improvement you contributed to.", ["Give an example of a result you helped achieve.", "Describe an achievement you can support with evidence."], quality_en, "Review role attribution, source evidence, and wording before approval.")
    add("quality_de", "Experience and achievements", "German", "Beschreiben Sie eine messbare Verbesserung, zu der Sie beigetragen haben.", ["Nennen Sie ein Ergebnis, das Sie unterstützt haben.", "Beschreiben Sie einen belegbaren beruflichen Erfolg."], quality_de, "Prüfen Sie Zuordnung, Quelle und Wortlaut vor der Freigabe.")
    add("tools_en", "Skills and tools", "English", "Which data tools and technologies have you used?", ["What tools are listed in your technical background?", "Which technologies appear in your CV?"], tools_en, "Generated from CV skill phrases; it does not claim a proficiency level. Review before approving.")
    add("tools_de", "Skills and tools", "German", "Mit welchen Datenwerkzeugen und Technologien haben Sie gearbeitet?", ["Welche Werkzeuge sind in Ihrem technischen Profil aufgeführt?", "Welche Technologien stehen in Ihrem Lebenslauf?"], tools_de, "Aus CV-Fähigkeitsbegriffen zusammengestellt; keine Kompetenzstufe wird behauptet.")
    add("languages_en", "Languages", "English", "Which languages do you speak and at what level?", ["What are your language skills?", "Please list your languages and proficiency levels."], languages_answer, "Review every language and proficiency level before approving reuse.")
    add("languages_de", "Languages", "German", "Welche Sprachen sprechen Sie und auf welchem Niveau?", ["Wie sind Ihre Sprachkenntnisse?", "Bitte nennen Sie Ihre Sprachen und Sprachstufen."], german_language_answer, german_source_note)

    blank_templates = [
        ("salary_en", "Salary and compensation", "English", "What are your salary expectations?", ["What salary range are you looking for?", "What compensation are you seeking?", "What is your desired annual salary?", "What base salary do you expect?"]),
        ("salary_de", "Salary and compensation", "German", "Wie hoch sind Ihre Gehaltsvorstellungen?", ["Welche Gehaltsspanne streben Sie an?", "Welche Vergütung erwarten Sie?", "Was ist Ihre jährliche Gehaltsvorstellung?"]),
        ("salary_flex_en", "Salary and compensation", "English", "Is your salary expectation negotiable?", ["Are your compensation expectations flexible?", "Would you be open to discussing the salary range?"]),
        ("salary_flex_de", "Salary and compensation", "German", "Sind Ihre Gehaltsvorstellungen verhandelbar?", ["Sind Ihre Gehaltsvorstellungen flexibel?", "Wären Sie bereit, über die Gehaltsspanne zu sprechen?"]),
        ("salary_current_en", "Salary and compensation", "English", "What is your current salary?", ["What do you currently earn?", "Please provide your current compensation."]),
        ("salary_current_de", "Salary and compensation", "German", "Wie hoch ist Ihr aktuelles Gehalt?", ["Was verdienen Sie derzeit?", "Bitte nennen Sie Ihre aktuelle Vergütung."]),
        ("notice_en", "Availability and notice", "English", "What is your notice period?", ["How long is your notice period?", "What notice must you give your current employer?"]),
        ("notice_de", "Availability and notice", "German", "Wie lang ist Ihre Kündigungsfrist?", ["Wie lange beträgt Ihre Kündigungsfrist?", "Welche Kündigungsfrist müssen Sie bei Ihrem derzeitigen Arbeitgeber einhalten?"]),
        ("availability_date_en", "Availability and notice", "English", "What is your earliest possible start date?", ["When can you start?", "What date could you begin work?", "How soon could you start?", "When would you be available to begin?"]),
        ("availability_date_de", "Availability and notice", "German", "Wann ist Ihr frühestmöglicher Eintrittstermin?", ["Ab wann könnten Sie anfangen?", "Zu welchem Datum könnten Sie die Arbeit aufnehmen?", "Wann könnten Sie eine neue Stelle antreten?", "Ab wann wären Sie verfügbar?", "Wann wäre Ihr frühestmöglicher Eintrittstermin?"]),
        ("work_auth_en", "Work authorization", "English", "Are you legally authorized to work where this role is based?", ["What is your work authorization status for this location?"]),
        ("sponsorship_en", "Work authorization", "English", "Will you now or in the future require visa or work-permit sponsorship?", ["Would you need the employer to sponsor your work authorization?"]),
        ("work_auth_de", "Work authorization", "German", "Sind Sie berechtigt, am Standort dieser Stelle zu arbeiten?", ["Wie ist Ihre Arbeitserlaubnis für diesen Standort?"]),
        ("sponsorship_de", "Work authorization", "German", "Benötigen Sie jetzt oder künftig ein Visum oder Unterstützung bei der Arbeitserlaubnis?", ["Benötigen Sie Unterstützung durch den Arbeitgeber für Ihre Arbeitserlaubnis?"]),
        ("work_auth_without_sponsor", "Work authorization", "English", "Can you work at this location without employer sponsorship?", ["Do you have an unrestricted right to work at this location?"]),
        ("work_auth_without_sponsor_de", "Work authorization", "German", "Dürfen Sie ohne Unterstützung des Arbeitgebers an diesem Standort arbeiten?", ["Haben Sie eine uneingeschränkte Arbeitserlaubnis für diesen Standort?"]),
        ("motivation_en", "Motivation and role fit", "English", "Why are you interested in this position?", ["What interests you about this role?", "Why would you like to work for us?"]),
        ("motivation_de", "Motivation and role fit", "German", "Warum interessieren Sie sich für diese Stelle?", ["Was reizt Sie an dieser Position?", "Warum möchten Sie bei uns arbeiten?"]),
        ("why_company_en", "Motivation and role fit", "English", "Why do you want to work at our company?", ["What attracts you to our organization?", "Why have you applied to us?"]),
        ("why_company_de", "Motivation and role fit", "German", "Warum möchten Sie bei unserem Unternehmen arbeiten?", ["Was spricht Sie an unserem Unternehmen an?", "Warum haben Sie sich bei uns beworben?"]),
        ("fit_en", "Motivation and role fit", "English", "Why are you a good fit for this role?", ["What makes you suitable for this position?", "Why should we hire you?"]),
        ("fit_de", "Motivation and role fit", "German", "Warum passen Sie gut zu dieser Stelle?", ["Was macht Sie für diese Position geeignet?", "Warum sollten wir Sie einstellen?"]),
        ("leaving_en", "Motivation and role fit", "English", "Why are you leaving your current or most recent role?", ["Why did you leave your last position?"]),
        ("leaving_de", "Motivation and role fit", "German", "Warum möchten Sie Ihre aktuelle oder letzte Stelle verlassen?", ["Warum haben Sie Ihre letzte Position verlassen?", "Was ist Ihr Wechselgrund?"]),
        ("strength_en", "Personal introduction", "English", "What are your greatest strengths?", ["What would you say are your key strengths?", "What strengths would you bring to this team?"]),
        ("strength_de", "Personal introduction", "German", "Was sind Ihre größten Stärken?", ["Was sind Ihre wichtigsten Stärken?", "Welche Stärken bringen Sie in unser Team ein?"]),
        ("development_en", "Personal introduction", "English", "What is an area you are working to develop?", ["What is one of your weaknesses?", "Which skills are you currently improving?"]),
        ("development_de", "Personal introduction", "German", "In welchem Bereich möchten Sie sich weiterentwickeln?", ["Was ist eine Ihrer Schwächen?", "Welche Fähigkeiten bauen Sie derzeit aus?"]),
        ("challenge_en", "Experience and achievements", "English", "Tell us about a challenging project you worked on.", ["Describe a difficult problem you solved at work.", "What is a complex project you have contributed to?"]),
        ("challenge_de", "Experience and achievements", "German", "Berichten Sie von einem anspruchsvollen Projekt, an dem Sie gearbeitet haben.", ["Beschreiben Sie ein schwieriges Problem, das Sie bei der Arbeit gelöst haben.", "An welchem komplexen Projekt haben Sie mitgewirkt?"]),
        ("teamwork_en", "Experience and achievements", "English", "How do you work with cross-functional teams?", ["Describe your approach to teamwork.", "How do you collaborate with colleagues from other disciplines?"]),
        ("teamwork_de", "Experience and achievements", "German", "Wie arbeiten Sie mit funktionsübergreifenden Teams zusammen?", ["Wie gehen Sie bei der Teamarbeit vor?", "Wie arbeiten Sie mit Kolleginnen und Kollegen aus anderen Fachbereichen zusammen?"]),
        ("conflict_en", "Experience and achievements", "English", "How do you handle disagreement at work?", ["Tell us about a conflict with a colleague.", "How do you resolve differences of opinion on a team?"]),
        ("conflict_de", "Experience and achievements", "German", "Wie gehen Sie mit Meinungsverschiedenheiten bei der Arbeit um?", ["Berichten Sie von einem Konflikt mit einem Kollegen oder einer Kollegin.", "Wie lösen Sie unterschiedliche Auffassungen im Team?"]),
        ("relocation_en", "Location and work model", "English", "Would you be willing to relocate for this role?", ["Are you open to relocation?"]),
        ("relocation_de", "Location and work model", "German", "Wären Sie bereit, für diese Stelle umzuziehen?", ["Können Sie sich einen Umzug vorstellen?", "Sind Sie umzugsbereit?"]),
        ("work_model_en", "Location and work model", "English", "Are you comfortable with the advertised on-site or hybrid work model?", ["Can you work on-site or in a hybrid arrangement?"]),
        ("work_model_de", "Location and work model", "German", "Passt das ausgeschriebene Büro- oder Hybridmodell für Sie?", ["Können Sie vor Ort oder hybrid arbeiten?", "Sind Sie mit dem vorgesehenen Arbeitsmodell einverstanden?"]),
        ("travel_en", "Location and work model", "English", "Are you willing to travel for work?", ["What is your availability for business travel?", "Can you travel when the role requires it?"]),
        ("travel_de", "Location and work model", "German", "Sind Sie bereit, beruflich zu reisen?", ["In welchem Umfang können Sie dienstlich reisen?", "Können Sie reisen, wenn es die Stelle erfordert?"]),
        ("remote_en", "Location and work model", "English", "Are you able to work remotely from your current location?", ["Can you work from home in your country of residence?"]),
        ("remote_de", "Location and work model", "German", "Können Sie von Ihrem derzeitigen Wohnort aus remote arbeiten?", ["Können Sie in Ihrem Wohnsitzland von zu Hause arbeiten?"]),
        ("personal_screening_en", "Personal details and screening", "English", "Is there anything else you would like us to know?", ["Do you have any additional information to share?"]),
        ("personal_screening_de", "Personal details and screening", "German", "Gibt es noch etwas, das Sie uns mitteilen möchten?", ["Möchten Sie uns noch weitere Informationen mitteilen?"]),
        ("contact_employer_en", "Personal details and screening", "English", "May we contact your current or previous employer?", []),
        ("contact_employer_de", "Personal details and screening", "German", "Dürfen wir Ihren aktuellen oder früheren Arbeitgeber kontaktieren?", []),
        ("contact_references_en", "Personal details and screening", "English", "May we contact your references?", ["Can we contact your references?", "Do you consent to reference checks?"]),
        ("contact_references_de", "Personal details and screening", "German", "Dürfen wir Ihre Referenzen kontaktieren?", ["Können wir Ihre Referenzen kontaktieren?", "Stimmen Sie einer Referenzprüfung zu?"]),
        ("remote_eligibility_en", "Location and work model", "English", "Are you eligible for this role's remote work location?", ["Do you meet the location requirements for this remote role?"]),
        ("remote_eligibility_de", "Location and work model", "German", "Erfüllen Sie die standortbezogenen Voraussetzungen für diese Remote-Stelle?", ["Entsprechen Sie den geografischen Anforderungen dieser Remote-Stelle?"]),
        ("heard_about_en", "Personal details and screening", "English", "How did you hear about this position?", ["Where did you find this job posting?", "How did you learn about our opening?"]),
        ("heard_about_de", "Personal details and screening", "German", "Wie sind Sie auf diese Stelle aufmerksam geworden?", ["Wo haben Sie diese Stellenanzeige gefunden?", "Wie haben Sie von unserer offenen Stelle erfahren?"]),
    ]
    for key, category, language, question, aliases in blank_templates:
        add(key, category, language, question, aliases)
    return common


def seed_default_questions(
    data_dir: str | Path | None = None,
    *,
    candidate_profile: dict | None = None,
    german_profile: dict | None = None,
    skill_terms: list[str] | None = None,
) -> int:
    """Add private review-only question templates and factual draft answers once."""
    catalog = load_answer_catalog(data_dir)
    seeded_keys = set(catalog.get("seeded_keys", []))
    candidate_profile = candidate_profile or {}
    german_profile = german_profile or {}
    templates = _question_templates(candidate_profile, german_profile, skill_terms or [])
    changed_phrasings = _apply_safe_phrasing_splits(catalog, templates)
    existing_phrases = {
        normalize_question(phrase)
        for entry in catalog["answers"]
        for phrase in _entry_phrasings(entry)
    }
    added = 0
    migrated_pair_keys = False
    for entry in catalog["answers"]:
        if normalize_answer_language(entry.get("language")) not in {"english", "german"} or entry.get("pair_key"):
            continue
        entry["pair_key"] = uuid.uuid4().hex
        _ensure_translation_companion(
            catalog,
            entry,
            "German" if normalize_answer_language(entry.get("language")) == "english" else "English",
        )
        migrated_pair_keys = True
        added += 1
    for template in templates:
        seed_key = template["seed_key"]
        if seed_key in seeded_keys:
            continue
        phrases = [template["question"], *template["aliases"]]
        if any(normalize_question(phrase) in existing_phrases for phrase in phrases):
            seeded_keys.add(seed_key)
            continue
        answer = str(template.get("answer") or "").strip()
        catalog["answers"].append({
            "id": uuid.uuid4().hex,
            **template,
            "approved_for_reuse": False,
            "review_state": "needs_review" if answer else "needs_answer",
            "source": "seeded_draft",
            "updated_at": _stamp(),
        })
        existing_phrases.update(normalize_question(phrase) for phrase in phrases)
        seeded_keys.add(seed_key)
        added += 1
    if added or migrated_pair_keys or changed_phrasings or seeded_keys != set(catalog.get("seeded_keys", [])):
        catalog["seeded_keys"] = sorted(seeded_keys)
        save_answer_catalog(catalog, data_dir)
    return added


def _apply_safe_phrasing_splits(catalog: dict, templates: list[dict]) -> bool:
    """Remove question phrasings whose meaning or answer polarity differs."""
    by_seed = {str(item.get("seed_key") or ""): item for item in catalog.get("answers", []) if isinstance(item, dict)}
    template_by_seed = {str(item.get("seed_key") or ""): item for item in templates}
    remove_aliases = {
        "notice_en": {"How soon could you start?", "When would you be available to begin?"},
        "notice_de": {"Wann könnten Sie eine neue Stelle antreten?", "Ab wann wären Sie verfügbar?", "Wann wäre Ihr frühestmöglicher Eintrittstermin?"},
        "contact_employer_en": {"Can we contact your references?", "Do you consent to reference checks?"},
        "contact_employer_de": {"Dürfen wir Ihre Referenzen kontaktieren?", "Stimmen Sie einer Referenzprüfung zu?"},
        "remote_en": {"Are you eligible for this role's remote work location?"},
        "remote_de": {"Erfüllen Sie die geografischen Voraussetzungen für diese Remote-Stelle?"},
        "work_auth_without_sponsor": {"Would you need the employer to sponsor your work permit?"},
        "work_auth_without_sponsor_de": {"Benötigen Sie eine Unterstützung des Arbeitgebers für Ihre Arbeitserlaubnis?"},
    }
    changed = False
    for seed_key, entry in by_seed.items():
        removals = {normalize_question(value) for value in remove_aliases.get(seed_key, set())}
        if not removals:
            continue
        original = list(entry.get("aliases") or [])
        filtered = [value for value in original if normalize_question(value) not in removals]
        if filtered != original:
            entry["aliases"] = filtered
            changed = True
    for seed_key in ("availability_date_en", "availability_date_de"):
        entry = by_seed.get(seed_key)
        template = template_by_seed.get(seed_key)
        if not entry or not template:
            continue
        current = _entry_phrasings(entry)
        known = {normalize_question(value) for value in current}
        for phrase in template.get("aliases", []):
            normalized = normalize_question(phrase)
            if normalized and normalized not in known:
                current.append(phrase)
                known.add(normalized)
                changed = True
        if changed:
            entry["question"] = current[0]
            entry["aliases"] = current[1:]
    for seed_key in ("sponsorship_en", "sponsorship_de"):
        entry = by_seed.get(seed_key)
        template = template_by_seed.get(seed_key)
        if not entry or not template:
            continue
        current = _entry_phrasings(entry)
        known = {normalize_question(value) for value in current}
        for phrase in template.get("aliases", []):
            normalized = normalize_question(phrase)
            if normalized and normalized not in known:
                current.append(phrase)
                known.add(normalized)
                changed = True
        if changed:
            entry["question"] = current[0]
            entry["aliases"] = current[1:]
    return changed


def _ensure_translation_companion(catalog: dict, entry: dict, target_language: str) -> dict:
    normalized_target = normalize_answer_language(target_language)
    if normalized_target not in {"english", "german"}:
        return entry
    pair_key = str(entry.get("pair_key") or uuid.uuid4().hex)
    entry["pair_key"] = pair_key
    target = next((
        item for item in catalog.get("answers", [])
        if item.get("id") != entry.get("id")
        and str(item.get("pair_key") or "") == pair_key
        and normalize_answer_language(item.get("language")) == normalized_target
    ), None)
    source_question = str(entry.get("question") or "")
    source_aliases = list(entry.get("aliases") or [])
    source_answer = str(entry.get("answer") or "")
    if target is None:
        target = {
            "id": uuid.uuid4().hex,
            "seed_key": "",
            "pair_key": pair_key,
            "question": source_question,
            "aliases": source_aliases,
            "answer": "",
            "category": str(entry.get("category") or "Other"),
            "language": "German" if normalized_target == "german" else "English",
            "approved_for_reuse": False,
            "review_state": "needs_translation",
            "source": "paired_translation",
            "source_note": "The source wording was copied from its paired language. Translate the question and answer, then review and approve this version separately.",
            "translation_state": "needs_translation",
            "translation_source_question": source_question,
            "translation_source_aliases": source_aliases,
            "translation_source_answer": source_answer,
            "updated_at": _stamp(),
        }
        catalog["answers"].append(target)
        return target

    source_answer_changed = str(target.get("translation_source_answer") or "") != source_answer
    target["pair_key"] = pair_key
    target["translation_source_answer"] = source_answer
    if normalize_question(target.get("question")) == normalize_question(source_question):
        target["translation_source_question"] = source_question
        target["translation_source_aliases"] = source_aliases
    else:
        target["translation_source_question"] = ""
        target["translation_source_aliases"] = []
    if not source_answer_changed:
        target["updated_at"] = _stamp()
        return target
    target["answer"] = ""
    target["approved_for_reuse"] = False
    target["review_state"] = "needs_translation"
    target["translation_state"] = "needs_translation"
    target["source_note"] = "The answer in the paired language has been copied here. Generate or enter a faithful translation, review it, and approve this language separately."
    target["updated_at"] = _stamp()
    return target


def ensure_translation_companion(entry_id: str, data_dir: str | Path | None = None) -> dict:
    catalog = load_answer_catalog(data_dir)
    entry = next((item for item in catalog["answers"] if item.get("id") == entry_id), None)
    if entry is None:
        raise ValueError("The question group could not be found in the local answer library.")
    language = normalize_answer_language(entry.get("language") or "English")
    target = "German" if language == "english" else "English"
    companion = _ensure_translation_companion(catalog, entry, target)
    save_answer_catalog(catalog, data_dir)
    return companion


def synchronize_translation_companions(catalog: dict, changed_entry_ids: set[str]) -> None:
    """Copy changed source answers into paired translation rows and invalidate stale drafts."""
    if not changed_entry_ids:
        return
    entries = catalog.get("answers") if isinstance(catalog.get("answers"), list) else []
    by_id = {str(item.get("id") or ""): item for item in entries if isinstance(item, dict)}
    changed = [by_id[item_id] for item_id in changed_entry_ids if item_id in by_id]
    handled_pairs: set[str] = set()
    for entry in changed:
        language = normalize_answer_language(entry.get("language"))
        pair_key = str(entry.get("pair_key") or "")
        if language not in {"english", "german"} or not pair_key or pair_key in handled_pairs:
            continue
        handled_pairs.add(pair_key)
        peer_language = "german" if language == "english" else "english"
        peer = next((
            item for item in entries
            if isinstance(item, dict) and str(item.get("pair_key") or "") == pair_key
            and normalize_answer_language(item.get("language")) == peer_language
        ), None)
        if peer is None:
            entry["translation_state"] = (
                "approved" if entry.get("approved_for_reuse")
                else ("translated_needs_review" if entry.get("translation_source_answer") and entry.get("answer") else "")
            )
            _ensure_translation_companion(catalog, entry, peer_language)
            continue
        if str(peer.get("id") or "") not in changed_entry_ids:
            entry["translation_state"] = (
                "approved" if entry.get("approved_for_reuse")
                else ("translated_needs_review" if entry.get("translation_source_answer") and entry.get("answer") else "")
            )
            _ensure_translation_companion(catalog, entry, peer_language)
            continue
        # Both language rows were edited in the same table save. Preserve both edits
        # and connect each draft to the other so the user can review them together.
        entry["translation_source_answer"] = str(peer.get("answer") or "")
        peer["translation_source_answer"] = str(entry.get("answer") or "")
        for target in (entry, peer):
            target["approved_for_reuse"] = bool(target.get("approved_for_reuse") and target.get("answer"))
            target["translation_state"] = (
                "approved" if target["approved_for_reuse"]
                else ("translated_needs_review" if target.get("answer") else "needs_translation")
            )


def save_translation_drafts(
    translations: dict[str, dict],
    *,
    data_dir: str | Path | None = None,
) -> list[dict]:
    """Store AI translations together as unapproved drafts."""
    if not translations:
        return []
    catalog = load_answer_catalog(data_dir)
    saved: list[dict] = []
    entries_by_id = {str(item.get("id") or ""): item for item in catalog["answers"]}
    for entry_id, translation in translations.items():
        entry = entries_by_id.get(str(entry_id))
        if entry is None:
            raise ValueError("A paired question group could not be found in the local answer library. No drafts were saved.")
        if normalize_answer_language(entry.get("language")) not in {"english", "german"}:
            raise ValueError("Automatic translation is available for English and German companion rows. No drafts were saved.")
        source_question = str(entry.get("translation_source_question") or "")
        if source_question and str(translation.get("question") or "").strip():
            entry["question"] = str(translation["question"]).strip()[:500]
            translated_aliases = translation.get("aliases") if isinstance(translation.get("aliases"), list) else []
            entry["aliases"] = parse_question_phrasings(translated_aliases)[:20]
        answer = str(translation.get("answer") or "").strip()[:5000]
        entry["answer"] = answer
        entry["approved_for_reuse"] = False
        entry["review_state"] = "needs_review" if answer else "needs_answer"
        entry["translation_state"] = "translated_needs_review" if answer else "question_translated"
        entry["source"] = "ai_translation_draft"
        entry["source_note"] = "AI translation draft. Compare it with the source-language question and answer, then confirm the wording before approving exact-match reuse."
        entry["updated_at"] = _stamp()
        saved.append(entry)
    save_answer_catalog(catalog, data_dir)
    return saved


def save_translation_draft(
    entry_id: str,
    translation: dict,
    *,
    data_dir: str | Path | None = None,
) -> dict:
    """Store one AI translation only as an unapproved draft."""
    return save_translation_drafts({entry_id: translation}, data_dir=data_dir)[0]


def save_answer(
    question: str,
    answer: str,
    *,
    category: str = "Other",
    language: str = "English",
    approved_for_reuse: bool = False,
    aliases: list[str] | None = None,
    data_dir: str | Path | None = None,
) -> dict:
    cleaned_question = " ".join(question.split())[:500]
    cleaned_answer = answer.strip()[:5000]
    if not cleaned_question or not cleaned_answer:
        raise ValueError("A question and a definite answer are both required.")
    catalog = load_answer_catalog(data_dir)
    phrase_set = {normalize_question(item) for item in [cleaned_question, *(aliases or [])] if normalize_question(item)}
    entry = next((
        item for item in catalog["answers"]
        if phrase_set.intersection(normalize_question(phrase) for phrase in _entry_phrasings(item))
    ), None)
    if entry is None:
        entry = {"id": uuid.uuid4().hex, "source": "user"}
        catalog["answers"].append(entry)
    prior_phrases = [phrase for phrase in _entry_phrasings(entry) if normalize_question(phrase) != normalize_question(cleaned_question)]
    combined = parse_question_phrasings([cleaned_question, *prior_phrases, *(aliases or [])])
    entry.update({
        "question": combined[0],
        "aliases": combined[1:],
        "answer": cleaned_answer,
        "category": str(category or entry.get("category") or "Other").strip()[:100],
        "language": str(language or "English").strip()[:40],
        "approved_for_reuse": bool(approved_for_reuse),
        "review_state": "approved" if approved_for_reuse else "needs_review",
        "source": "user",
        "source_note": "Answer written or confirmed by the user. Approve exact-match reuse only after checking it is accurate.",
        "updated_at": _stamp(),
    })
    language_key = normalize_answer_language(language or "English")
    if language_key in {"english", "german"}:
        _ensure_translation_companion(catalog, entry, "German" if language_key == "english" else "English")
    save_answer_catalog(catalog, data_dir)
    return entry


MIN_QUESTION_LENGTH = 5


def is_short_question(question: object) -> bool:
    """Shorter than 5 characters ("Ort", "PLZ", "?"): too short to be a question worth keeping or sharing."""
    return len(" ".join(str(question or "").split())) < MIN_QUESTION_LENGTH


def _short_entry(item: dict) -> bool:
    return all(is_short_question(phrase) for phrase in _entry_phrasings(item))


def is_blocked_question(question: object, catalog: dict | None = None, data_dir: str | Path | None = None) -> bool:
    """True for a question that must not be added to the library: too short, or deleted permanently."""
    if is_short_question(question):
        return True
    catalog = catalog if catalog is not None else load_answer_catalog(data_dir)
    return normalize_question(question) in set(catalog.get("deleted_questions") or [])


def delete_questions_permanently(entry_ids: list[str] | set[str], data_dir: str | Path | None = None) -> int:
    """Delete question groups and their translations for good: their wordings are remembered so
    application forms, the community and the starter questions never add them again. Returns how many rows went."""
    catalog = load_answer_catalog(data_dir)
    wanted = {str(item) for item in entry_ids if str(item)}
    pair_keys = {item.get("pair_key") for item in catalog["answers"] if item["id"] in wanted and item.get("pair_key")}
    doomed = [item for item in catalog["answers"] if item["id"] in wanted or (item.get("pair_key") and item.get("pair_key") in pair_keys)]
    if not doomed:
        return 0
    gone = {item["id"] for item in doomed}
    catalog["deleted_questions"] = sorted(set(catalog.get("deleted_questions") or [])
                                          | {normalize_question(phrase) for item in doomed for phrase in _entry_phrasings(item)})
    catalog["answers"] = [item for item in catalog["answers"] if item["id"] not in gone]
    save_answer_catalog(catalog, data_dir)
    return len(doomed)


def restore_deleted_questions(data_dir: str | Path | None = None) -> int:
    """Forget the permanently deleted wordings, so they can be added again. Returns how many were forgotten."""
    catalog = load_answer_catalog(data_dir)
    count = len(catalog.get("deleted_questions") or [])
    if count:
        catalog["deleted_questions"] = []
        save_answer_catalog(catalog, data_dir)
    return count


def remove_short_questions(data_dir: str | Path | None = None) -> int:
    """Delete questions shorter than 5 characters. An approved answer is kept, because autofill uses it
    (it is still never shared). Returns how many rows were deleted."""
    catalog = load_answer_catalog(data_dir)
    keep = [item for item in catalog["answers"] if not _short_entry(item) or (item.get("approved_for_reuse") and item.get("answer"))]
    removed = len(catalog["answers"]) - len(keep)
    if removed:
        catalog["answers"] = keep
        save_answer_catalog(catalog, data_dir)
    return removed


def save_pending_question(
    question: str,
    *,
    category: str = "Other",
    source: str = "application_form",
    language: str = "",
    data_dir: str | Path | None = None,
    choices: list[str] | None = None,
    choice_type: str = "",
) -> dict:
    """Record a newly encountered question without inventing or approving an answer.

    ``choices``/``choice_type`` (single, multi, toggle) keep the options of a tick-box or
    choice-button question so you can preselect your answer in the Answer library.
    """
    cleaned_question = " ".join(question.split())[:500]
    if not cleaned_question:
        raise ValueError("The application question is empty and cannot be added to the catalogue.")
    catalog = load_answer_catalog(data_dir)
    normalized = normalize_question(cleaned_question)
    entry = next((item for item in catalog["answers"] if normalized in {normalize_question(phrase) for phrase in _entry_phrasings(item)}), None)
    changed = False
    if entry is None and is_blocked_question(cleaned_question, catalog):
        # too short to be a real question, or you deleted it for good: never added again
        return {"id": "", "question": cleaned_question, "aliases": [], "answer": "", "blocked": True}
    if entry is None:
        detected_language = str(language or detect_text_language(cleaned_question)[0])
        entry = {
            "id": uuid.uuid4().hex,
            "pair_key": uuid.uuid4().hex,
            "question": cleaned_question,
            "aliases": [],
            "answer": "",
            "category": str(category or "Other").strip()[:100],
            "language": detected_language,
            "approved_for_reuse": False,
            "review_state": "needs_answer",
            "source": str(source or "application_form").strip()[:60],
            "source_note": "Captured from an application question. Choose a category, answer it, and approve reuse only after review.",
            "updated_at": _stamp(),
        }
        catalog["answers"].append(entry)
        changed = True
    if choices and choice_type in CHOICE_TYPES:
        merged = list(dict.fromkeys([*(entry.get("choices") or []), *[" ".join(str(value).split())[:200] for value in choices if str(value).strip()]]))[:40]
        if merged != (entry.get("choices") or []) or entry.get("choice_type") != choice_type:
            entry["choices"], entry["choice_type"] = merged, choice_type
            if entry.get("source_note", "").startswith("Captured from an application question"):
                entry["source_note"] = "Tick-box / choice question from an application form. Pick your answer from its options and approve it: autofill then ticks it for you."
            changed = True
    if normalize_answer_language(entry.get("language")) in {"english", "german"} and not any(
        item.get("pair_key") == entry.get("pair_key") and item.get("id") != entry.get("id")
        for item in catalog["answers"]
    ):
        _ensure_translation_companion(catalog, entry, "German" if normalize_answer_language(entry["language"]) == "english" else "English")
        changed = True
    if changed:
        save_answer_catalog(catalog, data_dir)
    return entry


# An approved answer that means "type nothing here" (no middle name, no second address line, no website).
LEAVE_BLANK = "[leave blank]"
_LEAVE_BLANK_FORMS = {"[leave blank]", "(leave blank)", "[leer lassen]", "(leer lassen)", "[blank]", "(blank)"}


def is_leave_blank(answer: object) -> bool:
    return " ".join(str(answer or "").casefold().split()) in _LEAVE_BLANK_FORMS


def set_answer(entry_id: str, answer: str, *, approve: bool = False, leave_blank: bool = False, note: str = "",
               data_dir: str | Path | None = None) -> dict:
    """Your own answer for one question (or "leave this field blank"), optionally approved for exact-match reuse."""
    catalog = load_answer_catalog(data_dir)
    target = next((item for item in catalog["answers"] if item.get("id") == entry_id), None)
    if target is None:
        raise ValueError("That question no longer exists.")
    text = LEAVE_BLANK if leave_blank else str(answer or "").strip()[:5000]
    if approve and not text:
        raise ValueError("Write an answer, or tick “leave this field blank”, before approving it.")
    target["answer"] = text
    target["approved_for_reuse"] = bool(approve and text)
    target["review_state"] = "approved" if target["approved_for_reuse"] else ("needs_review" if text else "needs_answer")
    if target.get("translation_state") in {"needs_translation", "translated_needs_review"} and text:
        target["translation_state"] = "approved" if approve else "translated_needs_review"
    target["source"] = "user"
    if note:
        target["source_note"] = note[:1000]
    target["updated_at"] = _stamp()
    save_answer_catalog(catalog, data_dir)
    return target


def matching_answer(question: object, catalog: dict, *, language: str | None = None) -> dict | None:
    normalized = normalize_question(question)
    if not normalized:
        return None
    language_key = normalize_answer_language(language)
    matches = [
        item for item in catalog.get("answers", [])
        if item.get("approved_for_reuse") and item.get("answer")
        and (not language_key or normalize_answer_language(item.get("language")) == language_key)
        and normalized in {normalize_question(phrase) for phrase in _entry_phrasings(item)}
    ]
    distinct_answers = {" ".join(str(item.get("answer") or "").casefold().split()) for item in matches}
    if len(distinct_answers) > 1:
        return None
    return matches[0] if matches else None


def save_answer_drafts(drafts: dict[str, dict], *, data_dir: str | Path | None = None) -> list[dict]:
    """Store AI-drafted answers as unapproved drafts for the user to edit and verify.

    Each value: ``{"answer": str, "basis": str, "needs_user_input": bool, "reason": str}``.
    An existing approved answer is never overwritten.
    """
    if not drafts:
        return []
    catalog = load_answer_catalog(data_dir)
    entries_by_id = {str(item.get("id") or ""): item for item in catalog["answers"]}
    saved: list[dict] = []
    for entry_id, draft in drafts.items():
        entry = entries_by_id.get(str(entry_id))
        if entry is None or entry.get("approved_for_reuse"):
            continue
        answer = str(draft.get("answer") or "").strip()[:5000]
        basis = " ".join(str(draft.get("basis") or "").split())[:600]
        if answer and not draft.get("needs_user_input"):
            entry["answer"] = answer
            entry["review_state"] = "needs_review"
            entry["source"] = "ai_answer_draft"
            entry["source_note"] = (
                "AI draft based on your master CV" + (f" ({basis})" if basis else "")
                + ". Edit it so every statement is true for you, then tick approval."
            )[:1000]
        else:
            reason = " ".join(str(draft.get("reason") or "This answer needs facts only you can give.").split())[:400]
            entry["source_note"] = f"AI left this for you to answer: {reason} Please check it yourself."
        entry["approved_for_reuse"] = False
        entry["updated_at"] = _stamp()
        saved.append(entry)
    save_answer_catalog(catalog, data_dir)
    return saved


def save_observed_answers(answers: dict[str, str], *, site: str = "", language: str = "", approve: bool = False,
                          data_dir: str | Path | None = None, choice_meta: dict[str, dict] | None = None) -> list[dict]:
    """Remember what you typed in an employer form for questions Autopilot did not know.

    Each question goes to the Answer library with your text as its answer. With
    ``approve=True`` (you chose "use these next time") it is approved for exact-match
    reuse; otherwise it waits for your review. An approved answer is never overwritten.
    """
    saved: list[dict] = []
    for question, answer in answers.items():
        answer = str(answer or "").strip()
        if not answer:
            continue
        entry = save_pending_question(question, language=language, source="application_form", data_dir=data_dir,
                                      **(choice_meta or {}).get(question, {}))
        catalog = load_answer_catalog(data_dir)
        target = next((item for item in catalog["answers"] if item.get("id") == entry.get("id")), None)
        if target is None or (target.get("approved_for_reuse") and target.get("answer")):
            continue
        target["answer"] = answer[:5000]
        target["approved_for_reuse"] = bool(approve)
        target["review_state"] = "approved" if approve else "needs_review"
        target["source"] = "typed_in_application"
        target["source_note"] = (f"You entered this on {site or 'an employer form'} on {_stamp()[:10]}. "
                                 + ("Approved for reuse when you submitted." if approve else "Check it and approve reuse if it fits other employers too."))[:1000]
        target["updated_at"] = _stamp()
        try:
            save_answer_catalog(catalog, data_dir)
        except ValueError:  # an approved answer with the same wording already disagrees: keep it for review
            target["approved_for_reuse"] = False
            target["review_state"] = "needs_review"
            save_answer_catalog(catalog, data_dir)
        saved.append(target)
    return saved


def save_form_drafts(drafts: list[dict], *, language: str = "", site: str = "", data_dir: str | Path | None = None) -> list[dict]:
    """Keep AI suggestions for an employer form as unapproved drafts (AI check & complete).

    Each item: ``{"question", "answer", "basis", "category"}``. A question you already
    answered yourself (approved or waiting for review) keeps your answer.
    """
    saved: list[dict] = []
    for draft in drafts:
        answer = str(draft.get("answer") or "").strip()[:5000]
        question = str(draft.get("question") or "")
        if not answer or not question.strip():
            continue
        category = str(draft.get("category") or "")
        entry = save_pending_question(question, language=language, source="ai_form_fill",
                                      category=category if category in APPLICATION_ANSWER_CATEGORIES else "Other", data_dir=data_dir)
        catalog = load_answer_catalog(data_dir)
        target = next((item for item in catalog["answers"] if item.get("id") == entry.get("id")), None)
        if target is None or (target.get("answer") and target.get("source") not in {"ai_form_fill", "ai_answer_draft", "claude_answer_draft", "application_form"}):
            continue
        if target.get("approved_for_reuse"):
            continue
        basis = " ".join(str(draft.get("basis") or "").split())[:400]
        target["answer"] = answer
        target["approved_for_reuse"] = False
        target["review_state"] = "needs_review"
        target["source"] = "ai_form_fill"
        target["source_note"] = (f"AI suggested this on {site or 'an employer form'} on {_stamp()[:10]}"
                                 + (f" ({basis})" if basis else "") + ". Edit it until it is true for you, then approve it: the next form can fill it without another AI request.")[:1000]
        target["updated_at"] = _stamp()
        save_answer_catalog(catalog, data_dir)
        saved.append(target)
    return saved


def replace_answer_text(entry_id: str, text: str, *, note: str = "", data_dir: str | Path | None = None) -> dict:
    """Store a rewritten answer (e.g. after the Humanizer). It always goes back to review: approval is yours."""
    catalog = load_answer_catalog(data_dir)
    entry = next((item for item in catalog["answers"] if str(item.get("id")) == str(entry_id)), None)
    if entry is None:
        raise ValueError("That answer no longer exists.")
    entry["answer"] = str(text or "").strip()[:5000]
    entry["approved_for_reuse"] = False
    entry["review_state"] = "needs_review"
    if note:
        entry["source_note"] = (str(entry.get("source_note") or "") + " " + note).strip()[:1000]
    entry["updated_at"] = _stamp()
    save_answer_catalog(catalog, data_dir)
    return entry
