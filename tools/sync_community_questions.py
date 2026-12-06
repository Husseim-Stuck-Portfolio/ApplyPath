#!/usr/bin/env python3
"""Copy approved community questions from Supabase into data/questions/public_seed.json.

Run weekly by .github/workflows/community-questions.yml, which then opens a pull request
for the maintainers to review. It reads only *approved* questions, with the same public
(publishable) key the app uses, so it needs no secret. Run it by hand with:

    python tools/sync_community_questions.py

Exit code 0 also when nothing changed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application_autopilot import community_questions as community  # noqa: E402
from application_autopilot.community_contributions import PUBLIC_CATEGORY_LABELS  # noqa: E402

SEED = ROOT / "data" / "questions" / "public_seed.json"


def merge(existing: dict, rows: list[dict]) -> tuple[dict, int]:
    questions = list(existing.get("questions", []))
    known = {(str(item.get("language", "")).casefold(), " ".join(str(item.get("text", "")).split()).casefold()) for item in questions}
    added = 0
    for row in rows:
        text = " ".join(str(row.get("text") or "").split())[:500]
        language = " ".join(str(row.get("language") or "English").split())[:16] or "English"
        key = (language.casefold(), text.casefold())
        if len(text) < 3 or len(language) < 2 or key in known:
            continue
        known.add(key)
        questions.append({
            "id": f"community-{int(row['id'])}" if str(row.get("id", "")).isdigit() else f"community-{len(questions) + 1}",
            "text": text,
            "language": language,
            "category": PUBLIC_CATEGORY_LABELS.get(str(row.get("category") or "").casefold(), "Other"),
            "source": "community",
            "aliases": [],
        })
        added += 1
    return {"schema_version": 1, "questions": questions}, added


def main() -> int:
    if not community.is_configured():
        print("data/community.json has no Supabase URL and publishable key yet; nothing to do.")
        return 0
    try:
        rows = community.fetch_questions()
    except community.CommunityError as exc:
        print(f"Could not read the community questions: {exc}")
        return 1
    existing = json.loads(SEED.read_text(encoding="utf-8"))
    merged, added = merge(existing, rows)
    if added:
        SEED.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{added} new approved question(s) added to {SEED.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
