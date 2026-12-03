"""Your job portals: the built-in list plus portals you add, in the priority order you choose.

* Built-in portals come from ``job_search_config.json``; your own live in ``job_portals.json``
  (private data folder).
* Every portal has a priority tier (Top, Regular, Occasional, Hidden) and a position inside
  its tier. Discover jobs lists portals in that order.
* A portal you add can carry a search-URL template with ``{keyword}``, ``{keyword_slug}``
  and ``{location}``, and an optional job-link pattern for "Import from a results page".
"""

from __future__ import annotations

import re
import uuid
from urllib.parse import quote, quote_plus, urlsplit

from application_autopilot.private_store import load_json, save_json

PORTALS_FILE = "job_portals.json"
TIERS = {"top": "⭐ Top", "regular": "Regular", "occasional": "Occasional", "hidden": "Hidden"}
LOCATIONS = {"local": "", "country": "", "region_remote": "Remote", "worldwide_remote": "Remote"}


def _load(directory=None) -> dict:
    value = load_json(PORTALS_FILE, {}, directory)
    return {
        "custom": [item for item in value.get("custom", []) if isinstance(item, dict) and item.get("id") and item.get("name")],
        "tiers": {str(key): str(tier) for key, tier in (value.get("tiers") or {}).items() if tier in TIERS},
        "order": [str(item) for item in value.get("order", [])],
        "overrides": {str(key): item for key, item in (value.get("overrides") or {}).items() if isinstance(item, dict)},
    }


def _save(state: dict, directory=None) -> None:
    save_json(PORTALS_FILE, state, directory)


def all_portals(builtin: list[dict], directory=None, *, include_hidden: bool = True) -> list[dict]:
    """Built-in + your portals with ``tier``, ``custom`` and ``search_template``, sorted by tier then your order."""
    state = _load(directory)
    portals = []
    for item in builtin:
        portals.append({**item, **state["overrides"].get(str(item["id"]), {}), "custom": False})
    portals += [{**item, "custom": True} for item in state["custom"]]
    order = {portal_id: index for index, portal_id in enumerate(state["order"])}
    tier_rank = {tier: index for index, tier in enumerate(TIERS)}
    for index, portal in enumerate(portals):
        portal["tier"] = state["tiers"].get(str(portal["id"]), portal.get("default_tier", "regular"))
        portal["_position"] = order.get(str(portal["id"]), 10_000 + index)
    portals.sort(key=lambda portal: (tier_rank.get(portal["tier"], 1), portal["_position"]))
    return [portal for portal in portals if include_hidden or portal["tier"] != "hidden"]


def _check_url(url: str) -> str:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Enter the portal's full web address, starting with https://")
    return url


def add_portal(name: str, url: str, *, search_template: str = "", notes: str = "", tier: str = "regular", link_pattern: str = "", directory=None) -> dict:
    name = " ".join(str(name or "").split())[:80]
    if not name:
        raise ValueError("Give the portal a name.")
    url = _check_url(url)
    if search_template.strip():
        _check_url(search_template.replace("{keyword}", "x").replace("{keyword_slug}", "x").replace("{location}", "x"))
    if link_pattern.strip():
        try:
            re.compile(link_pattern)
        except re.error as exc:
            raise ValueError(f"The job-link pattern is not a valid regular expression: {exc}") from None
    state = _load(directory)
    if any(item["name"].casefold() == name.casefold() for item in state["custom"]):
        raise ValueError("You already added a portal with that name.")
    portal = {"id": "custom_" + uuid.uuid4().hex[:8], "name": name, "url": url, "search_template": search_template.strip(),
              "notes": str(notes or "").strip()[:400], "link_pattern": link_pattern.strip()[:200], "mode": "custom_portal"}
    state["custom"].append(portal)
    state["tiers"][portal["id"]] = tier if tier in TIERS else "regular"
    _save(state, directory)
    return portal


def update_portal(portal_id: str, directory=None, **changes) -> None:
    """Tier for any portal; name/url/template/notes/pattern for yours (for built-ins: notes, template and pattern)."""
    state = _load(directory)
    if "tier" in changes and changes["tier"] in TIERS:
        state["tiers"][portal_id] = changes["tier"]
    editable = {key: str(value).strip() for key, value in changes.items() if key in {"name", "url", "search_template", "notes", "link_pattern"} and value is not None}
    if "url" in editable:
        editable["url"] = _check_url(editable["url"])
    custom = next((item for item in state["custom"] if item["id"] == portal_id), None)
    if custom is not None:
        custom.update({key: value for key, value in editable.items() if key != "name" or value})
    elif editable:
        state["overrides"][portal_id] = {**state["overrides"].get(portal_id, {}),
                                         **{key: value for key, value in editable.items() if key in {"notes", "search_template", "link_pattern"}}}
    _save(state, directory)


def remove_portal(portal_id: str, directory=None) -> None:
    """Your portals are deleted; built-in ones are hidden (you can bring them back)."""
    state = _load(directory)
    if any(item["id"] == portal_id for item in state["custom"]):
        state["custom"] = [item for item in state["custom"] if item["id"] != portal_id]
        state["tiers"].pop(portal_id, None)
        state["order"] = [item for item in state["order"] if item != portal_id]
    else:
        state["tiers"][portal_id] = "hidden"
    _save(state, directory)


def move(portal_id: str, direction: int, builtin: list[dict], directory=None) -> None:
    """Move a portal one place up (-1) or down (+1) inside its tier."""
    portals = all_portals(builtin, directory)
    target = next((portal for portal in portals if portal["id"] == portal_id), None)
    if target is None:
        return
    same_tier = [portal["id"] for portal in portals if portal["tier"] == target["tier"]]
    index = same_tier.index(portal_id)
    swap = index + direction
    if 0 <= swap < len(same_tier):
        same_tier[index], same_tier[swap] = same_tier[swap], same_tier[index]
    ordered = []
    for tier in TIERS:
        ordered += same_tier if tier == target["tier"] else [portal["id"] for portal in portals if portal["tier"] == tier]
    state = _load(directory)
    state["order"] = ordered
    _save(state, directory)


def search_url(portal: dict, keyword: str, region: str, fallback=None, *, location: str = "") -> str:
    """The portal's search URL for one keyword and location scope."""
    template = str(portal.get("search_template") or "")
    if template:
        slug = re.sub(r"[^a-z0-9äöüß]+", "-", keyword.casefold()).strip("-")
        return (template.replace("{keyword_slug}", quote(slug, safe="-")).replace("{keyword}", quote_plus(keyword.strip()))
                .replace("{location}", quote_plus(str(location or LOCATIONS.get(region, "")))))
    if fallback is not None:
        try:
            return fallback(portal, keyword, region, location)
        except Exception:  # noqa: BLE001 - a portal without a known search URL opens its home page
            pass
    return str(portal.get("url") or "")
