"""Sources & settings: job sources, portals and search defaults."""

from __future__ import annotations

import html as html_lib
import re
from urllib.parse import urlsplit

import streamlit as st

from application_autopilot import job_portals
from application_autopilot.fit_ranking import load_ranking_preferences, save_ranking_preferences
from application_autopilot.search_preferences import default_excluded_job_types
from application_autopilot.sources import BOARD_PROVIDERS
from application_autopilot.web_common import _load_local_settings, _page_hero, _save_local_settings, _stable_widget_key
from application_autopilot.web_search import SEARCH_CONFIG, _built_in_search_keywords, _search_keywords


def _sources_settings_tab() -> None:
    _page_hero(
        "Configure your search",
        "Your sources, keywords, and feeds",
        "Tune what Python looks for, add public company boards, and keep your favorite job portals close at hand.",
    )
    settings = _load_local_settings()
    totals = st.columns(3)
    totals[0].metric("Search phrases", len(_search_keywords()))
    totals[1].metric("Saved company boards", len(settings.get("company_boards", [])))
    totals[2].metric("Public feeds", len(settings.get("feed_sources", [])))
    st.caption("Search preferences are stored in the private Hirondesk data folder on this computer.")
    with st.form("preferred_search_location_form"):
        preferred_location = st.text_input(
            "Preferred city, region, or country (optional)",
            value=str(settings.get("preferred_location") or ""),
            placeholder="e.g. Toronto, Canada",
        )
        save_location = st.form_submit_button("Save location on this computer")
    if save_location:
        settings["preferred_location"] = preferred_location.strip()[:200]
        _save_local_settings(settings)
        st.success("Saved locally. A public job search sends this location only when you start that search.")
        st.rerun()
    with st.expander("Job types to exclude", expanded=False):
        ranking_preferences = load_ranking_preferences()
        exclusion_options = list(dict.fromkeys([*default_excluded_job_types(), *ranking_preferences.get("excluded_job_types", [])]))
        with st.form("job_type_exclusion_form"):
            excluded_job_types = st.multiselect(
                "Hide these job types by title",
                options=exclusion_options,
                default=ranking_preferences.get("excluded_job_types", []),
                accept_new_options=True,
                help="These terms are checked in the job title only. Discover jobs hides matches (you can reveal them); Rank & shortlist marks them vetoed.",
            )
            save_exclusions = st.form_submit_button("Save job-type exclusions")
        if save_exclusions:
            ranking_preferences["excluded_job_types"] = [str(item).strip() for item in excluded_job_types if str(item).strip()]
            save_ranking_preferences(ranking_preferences)
            st.success("Job-type exclusions saved locally.")
            st.rerun()
    with st.container(border=True):
        st.markdown("### Add a search keyword")
        with st.form("add_custom_keyword_form", clear_on_submit=True):
            new_keyword = st.text_input("Keyword or role phrase", placeholder="e.g. Project Manager")
            add_keyword = st.form_submit_button("Add keyword")
        if add_keyword:
            phrase = new_keyword.strip()
            if not phrase:
                st.error("Enter a keyword first.")
            elif phrase.casefold() in {item.casefold() for item in _search_keywords()}:
                st.warning("That keyword is already in your search list.")
            else:
                settings["custom_keywords"].append(phrase)
                _save_local_settings(settings)
                st.success(f"Added “{phrase}” to keyword search.")
                st.rerun()

        custom_keywords = settings.get("custom_keywords", [])
        if custom_keywords:
            st.markdown("**Your custom phrases**")
            for index, phrase in enumerate(custom_keywords):
                phrase_col, remove_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if remove_col.button("Remove", key=_stable_widget_key("remove_custom_keyword", f"{index}-{phrase}")):
                    settings["custom_keywords"] = [item for item in custom_keywords if item != phrase]
                    _save_local_settings(settings)
                    st.rerun()
        st.caption(f"{len(_search_keywords())} search phrases are available on the Discover jobs page.")

    with st.expander("Manage built-in role, domain, and software phrases"):
        st.caption("Remove any built-in phrase from your searches. Removed phrases can be restored here; your edits stay on this computer.")
        disabled_terms = {item.casefold() for item in settings.get("disabled_keywords", [])}
        term_groups = [
            ("Role and domain searches", SEARCH_CONFIG.get("keywords", [])),
            ("Skills and software searches", SEARCH_CONFIG.get("skill_keywords", [])),
        ]
        for group_index, (group_label, group_terms) in enumerate(term_groups):
            st.markdown(f"**{group_label}**")
            active_terms = [str(term).strip() for term in group_terms if str(term).strip() and str(term).strip().casefold() not in disabled_terms]
            for term_index, phrase in enumerate(active_terms):
                phrase_col, remove_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if remove_col.button("Remove", key=f"remove_builtin_search_{group_index}_{term_index}_{_stable_widget_key('term', phrase)}"):
                    settings["disabled_keywords"] = list(dict.fromkeys([*settings.get("disabled_keywords", []), phrase]))
                    _save_local_settings(settings)
                    st.rerun()
        removed_builtins = [term for term in _built_in_search_keywords() if term.casefold() in disabled_terms]
        if removed_builtins:
            st.markdown("**Removed built-in phrases**")
            for term_index, phrase in enumerate(removed_builtins):
                phrase_col, restore_col = st.columns([5, 1])
                phrase_col.markdown(f'<div class="autopilot-setting-row">{html_lib.escape(phrase)}</div>', unsafe_allow_html=True)
                if restore_col.button("Restore", key=f"restore_builtin_search_{term_index}_{_stable_widget_key('term', phrase)}"):
                    settings["disabled_keywords"] = [item for item in settings.get("disabled_keywords", []) if item.casefold() != phrase.casefold()]
                    _save_local_settings(settings)
                    st.rerun()

    with st.container(border=True):
        st.markdown("### Save a company board for repeat searches")
        st.caption("Enter the short company identifier from its public careers address. These are public board names, not access keys.")
        with st.form("add_company_board_form"):
            provider = st.selectbox("Board platform", list(BOARD_PROVIDERS), key="settings_board_provider",
                                    help="TalentGlade: the company part of <company>.talentglade.com")
            board_slug = st.text_input("Board token / site slug", placeholder="e.g. acme", key="settings_board_slug")
            company_name = st.text_input("Company display name", key="settings_board_company")
            add_board = st.form_submit_button("Save company board")
        if add_board:
            slug = board_slug.strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
                st.error("Use the short board identifier with letters, numbers, hyphens, or underscores.")
            elif any(item.get("provider") == provider and item.get("slug", "").casefold() == slug.casefold() for item in settings["company_boards"]):
                st.warning("That company board is already saved.")
            else:
                settings["company_boards"].append({
                    "provider": provider,
                    "slug": slug,
                    "company": company_name.strip() or slug,
                })
                _save_local_settings(settings)
                st.success(f"Saved the {provider} board for {company_name.strip() or slug}.")
                st.rerun()

        boards = settings.get("company_boards", [])
        if boards:
            st.markdown("**Saved boards**")
            for index, item in enumerate(boards):
                board_col, remove_col = st.columns([5, 1])
                board_col.markdown(
                    f'<div class="autopilot-setting-row"><strong>{html_lib.escape(str(item.get("company") or item.get("slug") or "Company"))}</strong>'
                    f'<br><span class="autopilot-card-meta">{html_lib.escape(str(item.get("provider") or "Board"))} · {html_lib.escape(str(item.get("slug") or ""))}</span></div>',
                    unsafe_allow_html=True,
                )
                if remove_col.button("Remove", key=_stable_widget_key("remove_board", f"{index}-{item.get('provider')}-{item.get('slug')}")):
                    settings["company_boards"] = [saved for saved in boards if saved != item]
                    _save_local_settings(settings)
                    st.rerun()
        else:
            st.info("No company boards saved yet. Add one here, then search it from Discover jobs.")

    with st.container(border=True):
        st.markdown("### Connect a public RSS, Atom, or JSON job feed")
        st.caption("Add a public feed URL you are allowed to use. Python reads the feed only and keeps each employer posting link as the source; it does not crawl linked pages automatically.")
        with st.form("add_public_feed_form"):
            feed_name = st.text_input("Feed or company name", placeholder="e.g. Example jobs feed")
            feed_url = st.text_input("Public feed URL", placeholder="https://example.com/careers/feed.xml")
            add_feed = st.form_submit_button("Save public feed")
        if add_feed:
            parsed_feed = urlsplit(feed_url.strip())
            if parsed_feed.scheme not in {"https", "http"} or not parsed_feed.netloc or parsed_feed.username or parsed_feed.password:
                st.error("Enter a valid public HTTP or HTTPS feed URL without embedded credentials.")
            elif any(str(item.get("url", "")).casefold() == feed_url.strip().casefold() for item in settings["feed_sources"]):
                st.warning("That feed URL is already configured.")
            else:
                settings["feed_sources"].append({
                    "name": feed_name.strip() or parsed_feed.hostname or "Public job feed",
                    "url": feed_url.strip(),
                })
                _save_local_settings(settings)
                st.success("Saved. The feed will be checked only when you run a Python scan.")
                st.rerun()
        feeds = settings.get("feed_sources", [])
        if feeds:
            for index, feed in enumerate(feeds):
                feed_col, remove_col = st.columns([5, 1])
                feed_col.write(f"**{feed.get('name', 'Public feed')}**  \n{feed.get('url', '')}")
                if remove_col.button("Remove", key=f"remove_public_feed_{index}"):
                    settings["feed_sources"] = [item for item in feeds if item != feed]
                    _save_local_settings(settings)
                    st.rerun()
        else:
            st.info("No public job feeds configured yet.")

    st.markdown("### Job platforms")
    st.markdown('<div class="autopilot-section-note">Your portals in priority order. Discover jobs lists them the same way. Add any portal you use, '
                'give it a tier and move it up or down.</div>', unsafe_allow_html=True)
    _portal_manager()

    routing = SEARCH_CONFIG.get("routing", [])
    if routing:
        with st.expander("Which platforms fit each search"):
            for item in routing:
                st.markdown(f"**{html_lib.escape(str(item.get('category') or 'Role type'))}**  ·  {html_lib.escape(', '.join(item.get('platforms', [])))}")


def _portal_manager() -> None:
    """Settings → Job platforms: priority tiers, order, your own portals."""
    portals = job_portals.all_portals(SEARCH_CONFIG.get("platforms", []))
    for tier, tier_label in job_portals.TIERS.items():
        group = [portal for portal in portals if portal["tier"] == tier]
        if not group:
            continue
        with st.expander(f"{tier_label} · {len(group)}", expanded=tier == "top"):
            for index, portal in enumerate(group):
                pid = str(portal["id"])
                name_col, tier_col, up_col, down_col, more_col = st.columns([3.2, 1.4, 0.45, 0.45, 0.9], vertical_alignment="center")
                name_col.markdown(f"**{html_lib.escape(portal['name'])}**" + (" <span class='autopilot-chip'>yours</span>" if portal.get("custom") else "")
                                  + f"<br><span class='autopilot-card-meta'>{html_lib.escape(str(portal.get('notes') or portal.get('url') or ''))[:160]}</span>",
                                  unsafe_allow_html=True)
                new_tier = tier_col.selectbox("Tier", list(job_portals.TIERS), index=list(job_portals.TIERS).index(tier), format_func=job_portals.TIERS.get,
                                              key=f"portal_tier_{pid}", label_visibility="collapsed")
                if new_tier != tier:
                    job_portals.update_portal(pid, tier=new_tier)
                    st.rerun()
                if up_col.button("↑", key=f"portal_up_{pid}", disabled=index == 0, help="Move up"):
                    job_portals.move(pid, -1, SEARCH_CONFIG.get("platforms", []))
                    st.rerun()
                if down_col.button("↓", key=f"portal_down_{pid}", disabled=index == len(group) - 1, help="Move down"):
                    job_portals.move(pid, 1, SEARCH_CONFIG.get("platforms", []))
                    st.rerun()
                with more_col.popover("⋯", width="stretch"):
                    if portal.get("url"):
                        st.link_button("Open ↗", str(portal["url"]), width="stretch")
                    template = st.text_input("Search URL ({keyword}, {keyword_slug}, {location})", value=str(portal.get("search_template") or ""), key=f"portal_tpl_{pid}")
                    pattern = st.text_input("Job-link pattern (optional regex)", value=str(portal.get("link_pattern") or ""), key=f"portal_pat_{pid}")
                    notes = st.text_area("Notes", value=str(portal.get("notes") or ""), key=f"portal_notes_{pid}", height=70)
                    if st.button("Save", key=f"portal_save_{pid}"):
                        try:
                            job_portals.update_portal(pid, search_template=template, link_pattern=pattern, notes=notes)
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
                    if st.button("Delete portal" if portal.get("custom") else "Hide portal", key=f"portal_remove_{pid}"):
                        job_portals.remove_portal(pid)
                        st.rerun()
    with st.form("add_job_portal", clear_on_submit=True):
        st.markdown("**Add a job portal**")
        cols = st.columns([1.2, 1.8, 1])
        name = cols[0].text_input("Name", placeholder="e.g. Example Job Board")
        url = cols[1].text_input("Web address", placeholder="https://…")
        tier = cols[2].selectbox("Priority", [tier for tier in job_portals.TIERS if tier != "hidden"], format_func=job_portals.TIERS.get, index=1)
        template = st.text_input("Search URL template (optional)", placeholder="https://example.com/jobs?q={keyword}&where={location}",
                                 help="Run one search on the portal, copy the address and replace your search word with {keyword} (or {keyword_slug} for words-with-dashes) and the city with {location}.")
        pattern = st.text_input("Job-link pattern (optional)", placeholder=r"/job/\d+",
                                help="Only needed if “Import from a results page” does not find the postings automatically: a regular expression that matches links to single postings.")
        notes = st.text_input("Notes (optional)")
        if st.form_submit_button("Add portal", type="primary"):
            try:
                job_portals.add_portal(name, url, search_template=template, notes=notes, tier=tier, link_pattern=pattern)
                st.success(f"Added {name}.")
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
