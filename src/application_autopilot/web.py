from __future__ import annotations

import base64
import html as html_lib
import os
import shutil
import signal
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import streamlit as st

from application_autopilot import saved_for_later
from application_autopilot.application_insights import (
    get_rxresume_application_snapshot,
)
from application_autopilot.application_answers import (
    normalize_question,
    save_translation_drafts,
)
from application_autopilot.config import load_local_environment
from application_autopilot.db import (
    STATUSES,
    database_path,
)
from application_autopilot.matching import load_candidate_evidence
from application_autopilot.translation import translate_application_answers_batch
from application_autopilot.sources import (
    HIRINGCAFE_SEARCH_SCOPES,
    lever_jobs,
)
from application_autopilot import ui_theme as ui
from application_autopilot import launcher
from application_autopilot import self_update
from application_autopilot import update as app_update
from application_autopilot import web_pages
from application_autopilot.web_common import (
    NAV_SECTIONS,
    PAGE_ALIASES,
    PAGE_NAMES,
    PROJECT_ROOT,
    STATUS_LABELS,
    _load_local_settings,
    _navigate,
    _page_hero,
    _page_slug,
    _save_local_settings,
    _stable_widget_key,
)
from application_autopilot.views.guide import _workflow_guide_tab
from application_autopilot.views.connections import _connections_tab
from application_autopilot.views.insights import _application_insights_tab
from application_autopilot.web_search import (
    _search_keywords,
)
from application_autopilot.views.answers import _answer_library_tab
from application_autopilot.views.candidate import _candidate_tab
from application_autopilot.views.sources import _sources_settings_tab
from application_autopilot.views.skills import _skill_intelligence_tab
from application_autopilot.web_jobs import (
    _load_jobs,
)
from application_autopilot.views.application_desk import _application_desk_tab
from application_autopilot.views.job_overview import _job_overview_tab
from application_autopilot.web_job_cards import (
    _load_activity,
    _move_jobs_to,
    _render_hidden_duplicate_list,
    _render_integration_actions,
    _render_job_card,
    _render_match_details,
    _selected_jobs,
    _selection_key,
)
from application_autopilot.views.discover import _discovery_workspace_tab
from application_autopilot.views.pipeline import _pipeline_board_tab
from application_autopilot.views.infrastructure import _infrastructure_tab


def _apply_theme() -> None:
    ui.apply_theme()


def _match_cards_view(jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    """Rank & shortlist → Cards: each role with the terms it shares with your CV; select several and act on them."""
    evidence = load_candidate_evidence(PROJECT_ROOT)
    if evidence.get("available"):
        st.caption(f"Using local evidence from {evidence.get('document_name', 'your selected master CV')}. Your CV text stays on this computer.")
    else:
        st.warning(evidence.get("reason", "Candidate evidence is unavailable. You can still organize jobs."))
    history_without_url = sum(not str(job.get("url") or "").strip() for job in jobs)
    if history_without_url:
        st.caption(f"{history_without_url} imported historical tracker record(s) without URLs are kept on the Application desk board and left out of the cards.")
    filtered = [job for job in jobs if str(job.get("url") or "").strip()]
    if not filtered:
        st.info("No roles match these filters. Use Discover jobs to collect postings.")
        _render_hidden_duplicate_list(hidden_duplicates or [], "match")
        return
    web_pages.select_all_box([_selection_key(job) for job in filtered], "match_select_all_box", f"Select all {len(filtered)} visible job cards")
    st.caption("✓ terms are in both the posting and your CV. A phrase match is a review clue, not a fit score or eligibility decision.")
    card_columns = st.columns(2)
    for index, job in enumerate(filtered):
        with card_columns[index % 2]:
            _render_job_card(job, evidence, namespace="saved")
    selected = _selected_jobs(filtered)
    if selected:
        _render_integration_actions(selected, "match")
        with st.expander("See why the selected roles match"):
            for job in selected:
                st.markdown(f"#### {job.get('title')} — {job.get('company')}")
                _render_match_details(job, evidence)
    _render_hidden_duplicate_list(hidden_duplicates or [], "match")


def _application_desk_page(jobs: list[dict], hidden_duplicates: list[dict] | None = None) -> None:
    """Apply → Application desk: the stage board and the one-role preparation in one place."""
    _page_hero(
        "Apply · from shortlist to submitted",
        "Application desk",
        "Everything you are applying to, in one place. Prepare & apply takes one role (or a batch for Claude Code), creates its CV "
        "and letter from your own facts, and opens the employer's form for you to check and send. The Board tab gives the overview: "
        "every role by stage, and you can move several together.",
    )
    prepare_tab, board_tab = st.tabs(["📝 Prepare & apply", "🛤️ Board · overview of every role by stage"])
    with prepare_tab:
        _application_desk_tab(jobs)
    with board_tab:
        _pipeline_board_tab(jobs, hidden_duplicates)


def _source_adapter_cards() -> None:
    st.markdown("### Python collection adapters")
    adapters = [
        ("Arbeitnow", "Public job-board API", "Python searches cached public listings across your selected keywords."),
        ("Greenhouse", "Public company board API", "Uses each saved company board's public JSON endpoint."),
        ("Lever", "Public company board API", "Uses each saved company board's public JSON endpoint."),
        ("EnglishJobs.de", "Public search-page reader", "Reads listing cards for selected phrases in Germany; keeps employer click-through links for you to open."),
        ("Public feeds & URLs", "RSS / Atom / JSON / JobPosting", "Reads configured feeds or selected public posting URLs; checks robots.txt."),
        ("Google handoff", "Search link + multi-link AI extraction", "Search Google, paste several employer URLs into Discover jobs, review the extracted cards, and select what to add."),
    ]
    for start in range(0, len(adapters), 3):
        adapter_columns = st.columns(3)
        for index, (name, method, description) in enumerate(adapters[start:start + 3]):
            with adapter_columns[index]:
                with st.container(border=True):
                    st.markdown(f"**{name}**")
                    st.caption(method)
                    st.write(description)
    st.caption("HiringCafe uses its documented read-only search. Indeed and other portal links remain manual unless a compliant public feed/API is available.")


def _clear_pending_application_form_state() -> None:
    job_id = st.session_state.pop("_autopilot_reset_application_form", None)
    if job_id is None:
        return
    for suffix in ("applied_on", "application_reference", "application_note", "application_confirmed"):
        st.session_state.pop(_stable_widget_key(f"saved_{suffix}", str(job_id)), None)


def _clear_pending_duplicate_selection() -> None:
    job_id = st.session_state.pop("_autopilot_deselect_duplicate_job", None)
    if job_id is not None:
        st.session_state.pop(_selection_key({"id": int(job_id)}), None)


def _current_page() -> str:
    page = st.session_state.get("autopilot_page")
    if not page:
        slug = str(st.query_params.get("page", "") or "")
        page = next((name for name in (*PAGE_NAMES, *PAGE_ALIASES) if _page_slug(name) == slug), "Command center")
        if page == "Saved for later":
            st.session_state["open_saved_for_later"] = True
        if page == "How it works":
            st.session_state["open_how_it_works"] = True
    page = PAGE_ALIASES.get(page, page)
    if page not in PAGE_NAMES:
        page = "Command center"
    st.session_state["autopilot_page"] = page
    return page


BRAND_DIR = Path(__file__).with_name("resources") / "brand"


def _brand_image(name: str) -> str:
    """A logo file from resources/brand as a data URI, for HTML in the page."""
    return "data:image/svg+xml;base64," + base64.b64encode((BRAND_DIR / name).read_bytes()).decode("ascii")


def _sidebar(page: str, jobs: list[dict], hidden_duplicates: list[dict], counts: dict, badges: dict[str, int]) -> None:
    with st.sidebar:
        st.markdown(
            f'<div class="ap-brand"><img class="ap-brand-logo" src="{_brand_image("hirondesk-logo-on-dark.svg")}" alt="Hirondesk">'
            '<div class="ap-brand-sub">Free · runs on your computer</div></div>',
            unsafe_allow_html=True,
        )
        query = st.text_input("Quick find", placeholder="🔍  Find a role or company", key="sidebar_quick_find", label_visibility="collapsed")
        if query.strip():
            needle = query.casefold().strip()
            hits = [job for job in jobs if needle in f"{job.get('title')} {job.get('company')} {job.get('location')}".casefold()][:6]
            if not hits:
                st.caption("No saved role matches.")
            for job in hits:
                title = html_lib.escape(str(job.get("title") or "Untitled role"))
                link = str(job.get("url") or "")
                title_html = f'<a href="{html_lib.escape(link)}" target="_blank" rel="noopener noreferrer">{title}</a>' if link.startswith(("http://", "https://")) else title
                st.markdown(
                    f'<div class="ap-quick-hit">{title_html}<br><small>{html_lib.escape(str(job.get("company") or ""))} · '
                    f'{html_lib.escape(STATUS_LABELS.get(str(job.get("status") or ""), str(job.get("status") or "")))} · #{int(job["id"])}</small></div>',
                    unsafe_allow_html=True,
                )
        for section, pages in NAV_SECTIONS:
            st.markdown(f'<div class="ap-nav-section">{section}</div>', unsafe_allow_html=True)
            for name, icon in pages:
                badge = badges.get(name, 0)
                label = f"{icon}  {name}" + (f"  ·  {badge}" if badge else "")
                st.button(
                    label,
                    key=f"nav_{_page_slug(name)}",
                    type="primary" if name == page else "secondary",
                    on_click=_navigate,
                    args=(name,),
                    width="stretch",
                )
        total = len(jobs) or 1
        applied = sum(1 for job in jobs if job.get("latest_applied_on") or job.get("status") in {"submitted_verified", "submission_unknown", "screening", "interview", "offer"})
        st.markdown(
            f'<div class="ap-side-progress"><small>Search pulse</small>'
            f'<div class="ap-side-progress-bar"><span style="width:{min(100, round(100 * applied / total))}%"></span></div>'
            f'<small>{counts["discovered"] + counts["reviewing"]} to review · {counts["shortlisted"]} shortlisted · {applied} applied</small></div>',
            unsafe_allow_html=True,
        )
        if hidden_duplicates:
            st.caption(f"{len(hidden_duplicates)} duplicate(s) hidden")
        st.caption("Employer websites handle applications. Only records you select are synced.")
        _sidebar_footer()


# ------------------------------------------------------------------ updates
def _installed_release() -> str | None:
    """The release this copy runs, or None for a development copy (looked up once per session)."""
    if "installed_release" not in st.session_state:
        st.session_state["installed_release"] = app_update.installed_version(PROJECT_ROOT)
    return st.session_state["installed_release"]


def _update_button(tag: str, key: str) -> None:
    """Install `tag` in place: a terminal window opens, stops this page, updates and restarts Hirondesk."""
    allowed, reason = self_update.can_update(PROJECT_ROOT)
    if st.button(f"Update to {tag}", type="primary", key=key, disabled=not allowed, help=reason or None):
        try:
            self_update.start(PROJECT_ROOT, database_path().parent, tag, installed=_installed_release(),
                              port=int(st.get_option("server.port")))
        except self_update.UpdateError as exc:
            st.error(f"{exc} You can update by hand in a terminal, in the Hirondesk folder:")
            st.code(self_update.manual_steps(tag), language=None)
        else:
            st.session_state["update_started"] = tag
            st.rerun()


def _sidebar_footer() -> None:
    """Bottom of the sidebar: which version runs, check for a new one, and stop Hirondesk."""
    installed = _installed_release()
    st.divider()
    version = f"Hirondesk {installed}" if installed else "Hirondesk · development copy"
    st.markdown(f"<div class='ap-sidebar-meta'>{html_lib.escape(version)}</div>", unsafe_allow_html=True)
    actions = st.container(horizontal=True, horizontal_alignment="center")
    if installed and actions.button("Check for updates", key="sidebar_check_updates"):
        state = app_update.check(database_path().parent, force=True)
        missed = app_update.missed_releases(installed, state["releases"])
        st.session_state["manual_update_check"] = True
        st.session_state.pop("update_later", None)
        if state["error"]:
            st.session_state["sidebar_update_message"] = state["error"]
        elif missed:
            st.session_state["sidebar_update_message"] = f"Hirondesk {missed[0]['tag']} is out: see the banner above."
        else:
            st.session_state["sidebar_update_message"] = "You have the latest version."
        st.rerun()
    if actions.button("Quit", key="sidebar_quit"):
        st.session_state["confirm_quit"] = True
    message = st.session_state.get("sidebar_update_message")
    if message:
        st.markdown(f"<div class='ap-sidebar-meta'>{html_lib.escape(str(message))}</div>", unsafe_allow_html=True)
    if st.session_state.get("confirm_quit"):
        st.caption("Stop Hirondesk? Unsaved text in open forms is lost.")
        confirm = st.container(horizontal=True)
        if confirm.button("Stop", type="primary", key="sidebar_quit_confirm"):
            st.session_state["quitting"] = True
            st.rerun()
        if confirm.button("Cancel", key="sidebar_quit_cancel"):
            st.session_state.pop("confirm_quit", None)
            st.rerun()


def _stopped_page() -> None:
    """Shown after Stop; the dashboard process ends a moment later, so the page can still render."""
    st.markdown("## Hirondesk is stopped")
    st.write("You can close this tab. To start Hirondesk again, use Hirondesk.command (macOS), run.sh or run.ps1.")
    threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM)).start()


@st.cache_resource
def _record_dashboard(data_dir: str, pid: int) -> None:
    """Once per dashboard process: note where it runs, so a second launch reopens it instead of starting another."""
    try:
        launcher.record(Path(data_dir), pid, f"http://127.0.0.1:{st.get_option('server.port')}")
    except OSError:
        pass


def _update_started_notice() -> bool:
    tag = st.session_state.get("update_started")
    if tag:
        st.success(f"Updating to Hirondesk {tag} in the window that just opened. This page comes back by itself.")
        # Covers the page (and Streamlit's "Connection error" box) until the new version answers, then reloads.
        import streamlit.components.v1 as components

        components.html(self_update.overlay_html(tag), height=0)
    return bool(tag)


def _update_banner() -> None:
    """Top of every page: ask once whether to check for updates, then show a new release when there is one."""
    installed = _installed_release()
    if not installed:
        return  # development copy: follows main with git pull
    settings = _load_local_settings()
    choice = settings.get("update_check")
    manual = bool(st.session_state.get("manual_update_check"))  # "Check for updates" in the sidebar
    if choice not in {"on", "off"} and not manual:
        with st.container(border=True):
            st.markdown("**Get new versions of Hirondesk?**")
            st.caption(
                "Once a day Hirondesk can ask GitHub whether a newer release is out. The request contains nothing about "
                "you or your job search (GitHub sees your IP address, like any website you open). You can change this "
                "later in Sources & settings."
            )
            answer = st.container(horizontal=True)
            if answer.button("Yes, check once a day", type="primary", key="update_check_yes"):
                settings["update_check"] = "on"
                _save_local_settings(settings)
                st.rerun()
            if answer.button("No thanks", key="update_check_no"):
                settings["update_check"] = "off"
                _save_local_settings(settings)
                st.rerun()
        return
    if _update_started_notice() or (choice != "on" and not manual):
        return
    state = app_update.cached(database_path().parent) if manual else app_update.check(database_path().parent)
    missed = app_update.missed_releases(installed, state["releases"])
    if not missed or st.session_state.get("update_later") == missed[0]["tag"]:
        return
    with st.container(border=True):
        st.markdown(f"**Hirondesk {missed[0]['tag']} is out** (you have {installed}).")
        actions = st.container(horizontal=True)
        with actions:
            _update_button(missed[0]["tag"], "update_banner_button")
        with actions.popover("What's new"):
            st.markdown(app_update.whats_new(missed))
        if actions.button("Later", key="update_later_button"):
            st.session_state["update_later"] = missed[0]["tag"]  # hidden until the next release or app restart
            st.rerun()


def _updates_settings_section() -> None:
    st.markdown("### Updates")
    installed = _installed_release()
    if not installed:
        st.caption(
            "This is a development copy (its Git folder is not on a release tag), so it never checks for updates: "
            "get the latest code with `git pull`. Installed releases can check GitHub once a day for a newer version."
        )
        return
    settings = _load_local_settings()
    enabled = st.toggle("Check GitHub for a new version once a day", value=settings.get("update_check") == "on",
                        help="Asks GitHub's public API for the latest Hirondesk releases. Nothing about you is sent.")
    if enabled != (settings.get("update_check") == "on"):
        settings["update_check"] = "on" if enabled else "off"
        _save_local_settings(settings)
        st.rerun()
    data_dir = database_path().parent
    state = app_update.check(data_dir, force=True) if st.button("Check now") else app_update.cached(data_dir)
    missed = app_update.missed_releases(installed, state["releases"])
    if _update_started_notice():
        return
    if missed:
        st.info(f"Hirondesk {missed[0]['tag']} is out (you have {installed}).")
        _update_button(missed[0]["tag"], "update_settings_button")
    elif state["checked_at"]:
        st.caption(f"You have Hirondesk {installed}, the latest release.")
    else:
        st.caption(f"You have Hirondesk {installed}. Not checked yet.")
    if state["checked_at"]:
        st.caption("Last checked " + datetime.fromtimestamp(state["checked_at"]).strftime("%d.%m.%Y %H:%M") + ".")
    if state["error"]:
        st.caption(state["error"] + " The last known answer is kept.")
    if state["releases"]:
        latest = state["releases"][0]
        with st.expander(f"What's new in Hirondesk {latest['tag']}"):
            st.markdown(app_update.whats_new([latest]))


# Streamlit keeps the scroll position when the page changes, so a new page would open in the middle.
_SCROLL_TO_TOP_HTML = """<script>
(function () {
  var doc = window.parent.document;
  function top() {
    var main = doc.querySelector('[data-testid="stMain"]');
    if (main) { main.scrollTo(0, 0); }
  }
  // again while the new page is drawn, as it can grow after the first call
  [0, 60, 250, 600].forEach(function (delay) { setTimeout(top, delay); });
})();
</script>"""


def _scroll_to_top(page: str) -> None:
    """Open a page at its top (called once per page change)."""
    import streamlit.components.v1 as components

    count = int(st.session_state.get("scroll_to_top_count", 0)) + 1
    st.session_state["scroll_to_top_count"] = count
    # A zero-height frame. Its text must differ each time: Streamlit keeps a frame whose content did not change,
    # and the script would not run again.
    with st.sidebar:
        components.html(f"<!-- {html_lib.escape(page)} #{count} -->" + _SCROLL_TO_TOP_HTML, height=0)


def main() -> None:
    _clear_pending_application_form_state()
    _clear_pending_duplicate_selection()
    load_local_environment(PROJECT_ROOT / ".env")
    configured_data = Path(os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR", "").strip() or ".application-autopilot").expanduser()
    if not configured_data.is_absolute():
        configured_data = PROJECT_ROOT / configured_data
    os.environ["APPLICATION_AUTOPILOT_DATA_DIR"] = str(configured_data.resolve())
    try:  # Claude Code sessions opened in this folder get /humanizer and application-writing without any setup
        from application_autopilot.project_skills import install as _install_project_skills

        _install_project_skills(PROJECT_ROOT)
    except Exception:
        pass
    st.set_page_config(page_title="Hirondesk", page_icon=str(BRAND_DIR / "hirondesk-icon-128.png"), layout="wide", initial_sidebar_state="expanded")
    _apply_theme()
    if st.session_state.get("quitting"):
        _stopped_page()
        st.stop()
    _record_dashboard(os.environ["APPLICATION_AUTOPILOT_DATA_DIR"], os.getpid())
    all_jobs = web_pages.sort_by_score(SimpleNamespace(project_root=PROJECT_ROOT, search_keywords=_search_keywords), _load_jobs())
    hidden_duplicates = [job for job in all_jobs if job.get("duplicate_of_job_id")]
    later_entries = saved_for_later.load()
    parked = saved_for_later.parked_ids(entries=later_entries)
    # postings saved for later stay in the database but out of every working list
    jobs = [job for job in all_jobs if not job.get("duplicate_of_job_id") and int(job.get("id") or 0) not in parked]
    counts = {status: sum(job.get("status") == status for job in jobs) for status in STATUSES}
    try:
        followups_due = sum(1 for row in web_pages.followup_rows(jobs) if row["action"])
    except Exception:  # a damaged private file must not break navigation
        followups_due = 0
    badges = {
        "Rank & shortlist": counts["discovered"] + counts["reviewing"],
        "Application desk": counts["shortlisted"] + counts["preparing"] + counts["ready_for_review"],
        "Follow-ups": followups_due,
        "Interview prep": counts["interview"],
        "Discover jobs": len(saved_for_later.due(later_entries)),
    }
    try:
        badges["Apply now"] = len(web_pages._apply_queue.ready_jobs(
            [job for job in jobs if job.get("status") in web_pages.READINESS_STATUSES],
            web_pages.doc_states([job for job in jobs if job.get("status") in web_pages.READINESS_STATUSES]),
        ))
    except Exception:
        pass
    page = _current_page()
    _sidebar(page, jobs, hidden_duplicates, counts, badges)
    if st.session_state.get("last_page_shown") != page:
        st.session_state["last_page_shown"] = page
        _scroll_to_top(page)
    ctx = SimpleNamespace(
        status_labels=STATUS_LABELS,
        project_root=PROJECT_ROOT,
        navigate=_navigate,
        move_jobs_to=_move_jobs_to,
        load_activity=lambda limit=6: _load_activity(limit=limit),
        search_keywords=_search_keywords,
        render_cards=_match_cards_view,
        render_guide=_workflow_guide_tab,
        nav_sections=NAV_SECTIONS,
    )

    web_pages.usage_header(ctx)
    _update_banner()

    notice = st.session_state.pop("stage_move_notice", "")
    if notice:
        st.warning(notice)

    rx_snapshot = {}
    if page in {"Command center", "Applications & insights", "Discover jobs"}:
        rx_snapshot = get_rxresume_application_snapshot()

    if page == "Command center":
        web_pages.command_center(ctx, jobs, len(hidden_duplicates), rx_snapshot)
    elif page == "Job overview":
        _job_overview_tab(all_jobs)
    elif page == "Applications & insights":
        _application_insights_tab(rx_snapshot)
    elif page == "Discover jobs":
        _discovery_workspace_tab(rx_snapshot, all_jobs, later_entries)
    elif page == "Rank & shortlist":
        web_pages.rank_and_triage(ctx, jobs, hidden_duplicates)
    elif page == "Application desk":
        _application_desk_page(jobs, hidden_duplicates)
    elif page == "Apply now":
        web_pages.apply_now_page(ctx, jobs)
    elif page == "Answer library":
        _answer_library_tab(jobs)
    elif page == "Follow-ups":
        web_pages.followups_page(ctx, jobs)
    elif page == "Interview prep":
        web_pages.interview_prep_page(ctx, jobs)
    elif page == "Reports & salary":
        web_pages.reports_and_salary(ctx, jobs)
    elif page == "Skill intelligence":
        _skill_intelligence_tab(jobs)
    elif page == "Positioning":
        web_pages.positioning_page(ctx, jobs)
    elif page == "Candidate profile":
        _candidate_tab(jobs)
    elif page == "Connections":
        _connections_tab()
        web_pages.setup_check_panel(ctx)
        web_pages.claude_usage_panel(ctx)
    elif page == "Sources & settings":
        _sources_settings_tab()
        _source_adapter_cards()
        _updates_settings_section()
    elif page == "System & sync":
        _infrastructure_tab(all_jobs)


if __name__ == "__main__":
    main()
