"""Background queue for AI tasks in the Answer library (drafting answers, translating answers into German).

You can queue as many questions as you like, also while a batch is running. A worker thread inside the
dashboard sends them to the AI provider in batches of ten, one batch at a time, and saves every result as
an unapproved draft. The queue is kept in the private data folder, so if the dashboard stops, the remaining
questions continue the next time the Answer library opens.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

from application_autopilot.db import connect, database_path, get_job
from application_autopilot.private_store import load_json, save_json

QUEUE_FILE = "ai_task_queue.json"
BATCH = 10
KINDS = {"answer_draft": "Draft answers", "translate_german": "German translations", "translate": "Language-pair translations"}

_LOCK = threading.RLock()
_WORKER: threading.Thread | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _folder(data_dir=None) -> Path:
    return Path(data_dir) if data_dir else database_path().parent


def _load(data_dir=None) -> dict:
    queue = load_json(QUEUE_FILE, {}, _folder(data_dir)) or {}
    items = queue.get("items") if isinstance(queue.get("items"), list) else []
    return {"items": [item for item in items if isinstance(item, dict) and item.get("entry_id") and item.get("kind") in KINDS]}


def _save(queue: dict, data_dir=None) -> None:
    save_json(QUEUE_FILE, queue, _folder(data_dir))


def enqueue(kind: str, entry_ids: list[str], *, job_id: int = 0, provider: str = "default", data_dir=None) -> int:
    """Add questions to the queue. Questions already waiting or running are not added twice. Returns how many were added."""
    if kind not in KINDS:
        raise ValueError(f"Unknown AI task: {kind}")
    with _LOCK:
        queue = _load(data_dir)
        waiting = {(item["kind"], item["entry_id"]) for item in queue["items"] if item.get("status") in {"pending", "running"}}
        added = 0
        for entry_id in entry_ids:
            if (kind, str(entry_id)) in waiting:
                continue
            queue["items"].append({"kind": kind, "entry_id": str(entry_id), "job_id": int(job_id or 0), "provider": provider,
                                   "status": "pending", "added_at": _now(), "error": ""})
            waiting.add((kind, str(entry_id)))
            added += 1
        _save(queue, data_dir)
    return added


def status(data_dir=None) -> dict:
    """{kind: {"pending": n, "running": n, "done": n, "failed": n, "errors": [...]}} plus "busy"."""
    queue = _load(data_dir)
    summary: dict = {kind: {"pending": 0, "running": 0, "done": 0, "failed": 0, "errors": []} for kind in KINDS}
    for item in queue["items"]:
        bucket = summary[item["kind"]]
        bucket[item.get("status", "pending")] = bucket.get(item.get("status", "pending"), 0) + 1
        if item.get("status") == "failed" and item.get("error") and item["error"] not in bucket["errors"]:
            bucket["errors"].append(item["error"])
    summary["busy"] = bool(_WORKER and _WORKER.is_alive())
    return summary


def queued_ids(kind: str, data_dir=None) -> set[str]:
    return {item["entry_id"] for item in _load(data_dir)["items"] if item["kind"] == kind and item.get("status") in {"pending", "running"}}


def clear(kind: str, *, finished_only: bool = True, data_dir=None) -> None:
    """Forget finished items (or, with finished_only=False, also the waiting ones) of one kind."""
    with _LOCK:
        queue = _load(data_dir)
        keep = {"running"} if not finished_only else {"pending", "running"}
        queue["items"] = [item for item in queue["items"] if item["kind"] != kind or item.get("status") in keep]
        _save(queue, data_dir)


def ensure_worker(project_root: str | Path, data_dir=None) -> bool:
    """Start the background worker when questions are waiting. Returns True while it runs."""
    global _WORKER
    with _LOCK:
        if _WORKER and _WORKER.is_alive():
            return True
        queue = _load(data_dir)
        for item in queue["items"]:  # the dashboard stopped in the middle of a batch: send those again
            if item.get("status") == "running":
                item["status"] = "pending"
        _save(queue, data_dir)
        if not any(item.get("status") == "pending" for item in queue["items"]):
            return False
        _WORKER = threading.Thread(target=_run, args=(Path(project_root), data_dir), name="hirondesk-ai-queue", daemon=True)
        _WORKER.start()
        return True


def _next_batch(data_dir=None) -> list[dict]:
    with _LOCK:
        queue = _load(data_dir)
        first = next((item for item in queue["items"] if item.get("status") == "pending"), None)
        if first is None:
            return []
        batch = [item for item in queue["items"] if item.get("status") == "pending" and item["kind"] == first["kind"]
                 and item.get("job_id", 0) == first.get("job_id", 0) and item.get("provider") == first.get("provider")][:BATCH]
        for item in batch:
            item["status"] = "running"
        _save(queue, data_dir)
        return [dict(item) for item in batch]


def _finish(batch: list[dict], results: dict[str, str], data_dir=None) -> None:
    """results: {entry_id: ""} for success, {entry_id: "error text"} for failure."""
    with _LOCK:
        queue = _load(data_dir)
        for item in queue["items"]:
            if item.get("status") == "running" and item["entry_id"] in results and any(
                    item["kind"] == done["kind"] and item["entry_id"] == done["entry_id"] for done in batch):
                error = results[item["entry_id"]]
                item["status"] = "failed" if error else "done"
                item["error"] = error
                item["finished_at"] = _now()
        _save(queue, data_dir)


def _run(project_root: Path, data_dir=None) -> None:
    while True:
        batch = _next_batch(data_dir)
        if not batch:
            return
        ids = [item["entry_id"] for item in batch]
        try:
            if batch[0]["kind"] == "answer_draft":
                _draft(batch, project_root, data_dir)
            else:
                _translate(batch, data_dir)
            results = {entry_id: "" for entry_id in ids}
        except Exception as exc:  # one failed batch must not stop the queue
            results = {entry_id: str(exc)[:300] or exc.__class__.__name__ for entry_id in ids}
        _finish(batch, results, data_dir)


def _catalog(data_dir=None) -> dict:
    from application_autopilot.application_answers import load_answer_catalog

    return load_answer_catalog(_folder(data_dir))


def _draft(batch: list[dict], project_root: Path, data_dir=None) -> None:
    from types import SimpleNamespace

    from application_autopilot import web_pages
    from application_autopilot.answer_drafting import candidate_facts, draft_answers_batch, polish_answers
    from application_autopilot.application_answers import save_answer_drafts
    from application_autopilot.application_review import load_settings

    wanted = {item["entry_id"] for item in batch}
    chosen = [entry for entry in _catalog(data_dir)["answers"] if str(entry.get("id")) in wanted and not entry.get("approved_for_reuse")]
    if not chosen:
        return
    job = None
    if batch[0].get("job_id"):
        connection = connect(_folder(data_dir))
        try:
            row, _ = get_job(connection, int(batch[0]["job_id"]))
            job = dict(row) if row is not None else None
        finally:
            connection.close()
    inputs = web_pages._brief_inputs(SimpleNamespace(project_root=project_root))
    facts = candidate_facts(inputs["evidence"], inputs["master"])
    drafts = draft_answers_batch(chosen, facts, job)
    drafts = polish_answers(drafts, {item["id"]: item.get("language", "") for item in chosen},
                            auto_humanize=load_settings(_folder(data_dir))["humanize"])
    save_answer_drafts({key: {k: v for k, v in value.items() if k != "writing"} for key, value in drafts.items()}, data_dir=_folder(data_dir))


def _source_for(entry: dict, entries: list[dict]) -> tuple[str, list[str], str, bool]:
    """(source question, its phrasings, source answer, whether the question itself needs translating) for a paired row."""
    source_entry = next((item for item in entries if item.get("pair_key") and item.get("pair_key") == entry.get("pair_key")
                         and item.get("id") != entry.get("id")), {})
    question = str(entry.get("translation_source_question") or source_entry.get("question") or "")
    aliases = list(entry.get("translation_source_aliases") or [])
    translate_question = bool(entry.get("translation_source_question"))
    if translate_question and not aliases:
        aliases = list(source_entry.get("aliases") or [])
    answer = str(entry.get("translation_source_answer") or source_entry.get("answer") or "")
    return question, aliases, answer, translate_question


def _translate(batch: list[dict], data_dir=None) -> None:
    """Translate paired rows into their own language (German or English) and save them as unapproved drafts."""
    from application_autopilot.application_answers import save_translation_draft, save_translation_drafts
    from application_autopilot.translation import translate_application_answer, translate_application_answers_batch

    entries = _catalog(data_dir)["answers"]
    by_id = {str(entry.get("id")): entry for entry in entries}
    provider = batch[0].get("provider") or "default"
    grouped: dict[str, list[dict]] = {}
    for item in batch:
        target = by_id.get(item["entry_id"])
        if not target:
            continue
        question, aliases, answer, translate_question = _source_for(target, entries)
        language = "English" if str(target.get("language") or "").casefold().startswith(("en", "english")) else "German"
        if answer and question:
            # rows with a source answer go together in one request per language
            grouped.setdefault(language, []).append({"id": target["id"], "question": question, "aliases": aliases, "answer": answer})
            continue
        translated = translate_application_answer(question=question or str(target.get("question") or ""), aliases=aliases, answer=answer,
                                                  translate_question=translate_question or not answer, target_language=language,
                                                  provider_key=provider)
        save_translation_draft(target["id"], translated, data_dir=_folder(data_dir))
    for language, groups in grouped.items():
        translations = translate_application_answers_batch(groups, target_language=language, provider_key=provider)
        save_translation_drafts(translations, data_dir=_folder(data_dir))
