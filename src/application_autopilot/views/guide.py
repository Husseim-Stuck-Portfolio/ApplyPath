"""Command center → How it works: the step-by-step guide to the app."""

from __future__ import annotations

import html as html_lib
from types import SimpleNamespace

import streamlit as st

from application_autopilot import web_pages
from application_autopilot.web_common import PROJECT_ROOT


def _workflow_guide_tab() -> None:
    st.caption("Use this guide when you are unsure where to click, when to open Terminal, what Python does, how AI fits in, or when your documents reach Reactive Resume.")
    with st.expander("Starting the workspace: when to use Terminal", expanded=False):
        st.markdown(
            "**If the dashboard is already open, you can stay in the browser.** For normal job searching, reviewing, and moving selected jobs, use the dashboard buttons. "
            "Terminal is only needed to start the local dashboard, do the one-time browser/contact setup, optionally sign in to Claude Code, and run the exact command shown for one application."
        )
        st.markdown("**To start the dashboard on this Mac:** open Terminal and run these lines:")
        st.code(f'cd "{PROJECT_ROOT}"\n./run.sh', language="bash")
        st.caption("Leave that Terminal window open while using the dashboard. Open the local address it prints (usually http://localhost:8501). Press Control+C in that same window when you want to stop the dashboard.")
        with st.expander("Only if this computer has not been set up for the browser flow yet"):
            st.markdown("If browser-assisted applications are unavailable or the dashboard asks you to refresh browser support, rerun the installer:")
            st.code(f'cd "{PROJECT_ROOT}"\n./install.sh', language="bash")
            web_pages.command_block(SimpleNamespace(project_root=PROJECT_ROOT), "hirondesk apply profile setup", key="guide_profile_setup", interactive=True, title="Contact profile setup")
            st.caption("On macOS 13, if Playwright cannot install Chromium, Hirondesk can use Google Chrome when it is installed. Otherwise the dashboard will explain that browser-assisted applications are unavailable. The private contact setup is needed before an application and can be edited locally. Use only the exact job-specific command shown in the dashboard.")

    st.markdown("### The complete path")
    steps = [
        ("1", "Set up", "Profile, languages, search terms and connections"),
        ("2", "Discover", "Python searches selected sources when you ask"),
        ("3", "Select", "Compare, shortlist and organize roles"),
        ("4", "Prepare", "Create one private, role-specific brief"),
        ("5", "Review", "Approve answers and accurate PDFs"),
        ("6", "Apply", "Python opens one visible application"),
        ("7", "Track", "RxResume keeps documents and outcome"),
    ]
    flow_html = ['<div class="autopilot-workflow-map">']
    for index, (number, title, note) in enumerate(steps):
        flow_html.append(
            '<div class="autopilot-workflow-node">'
            f'<span class="autopilot-workflow-number">{number}</span>'
            f'<strong>{html_lib.escape(title)}</strong>'
            f'<small>{html_lib.escape(note)}</small>'
            '</div>'
        )
        if index < len(steps) - 1:
            flow_html.append('<div class="autopilot-workflow-arrow" aria-hidden="true">→</div>')
    flow_html.append('</div>')
    st.markdown("".join(flow_html), unsafe_allow_html=True)
    st.caption("You make every job choice and final submission decision. Python collects and organizes; your selected AI provider can help draft documents; Reactive Resume tracks applications and holds their attachments.")

    st.markdown("### Step-by-step")
    guide_steps = [
        (
            "01 · Open the workspace",
            "Do this once when starting the local app. If the dashboard is already open, stay in the browser; you do not need Terminal for everyday search or review.",
            "The Streamlit dashboard is the main workspace. Terminal is used for initial setup and the one-job application command, which keeps the browser session visible and reviewable.",
        ),
        (
            "02 · Confirm your profile and connections",
            "Use **Candidate profile** to choose English or German and review your experience, language levels and editable skill phrases. Use **Sources & settings** for search terms, boards and feeds. Use **Connections** and **System & sync** to check account links.",
            "Before an application, the private contact profile needs your name and email. If it is not ready, the Application desk shows the Terminal command `hirondesk apply profile setup`. Contact details are stored locally by default. When you approve an employer form or submission, the selected answers and documents are sent to that employer. Reactive Resume receives only the tracker entry and the PDFs you chose for that role, never your answer library.",
        ),
        (
            "03 · Find jobs with Python",
            "Open **Discover jobs**, choose a city, country, regional remote, or worldwide remote scope, enter a location when needed, then select your role phrases and any CV skills/software. Choose sources and press **Run Python scan**. Searches run only when you press the button.",
            "Python reads selected public APIs, company boards, feeds and EnglishJobs.de listings. For Google or another portal, open its search page, copy original employer posting URLs into the multi-link table under Discover jobs, and choose AI scrape. Python checks robots.txt and fetches permitted public pages; with your consent, the selected AI provider extracts the employer, title, location, work setup, employment type, date and description. Each click handles up to 15 links, one at a time with a short pause, and the next click continues the queue. Claude Code uses your signed-in Claude account; an OpenAI-compatible provider uses the configured endpoint and may require its own key. Results are previews until you select cards and add them to the pipeline or shortlist. Hirondesk does not scrape Google's result page.",
        ),
        (
            "04 · Review and organize roles",
            "Use **Job overview** to see all roles and their current stages. Use **Rank & shortlist** to compare job descriptions with evidence from your CV. Use the board in **Application desk** to move several selected jobs together, reject them, mark them not interested or remove local records.",
            "Yellow means possible duplicate; check the employer, title, location and posting date before keeping both. A recent application color takes priority: green for less than two months, red from two to less than six months. Blue means a role is in your pipeline but you have not applied. These colors are review cues; your explicit rejection and six-month reapply checks still control the workflow.",
        ),
        (
            "05 · Check the Answer library before tailoring",
            "Open **Answer library** and focus the table on approved answers, answers to review or questions awaiting your answer. Review language pairs and approve only answers that are accurate. Similar questions that need opposite answers belong in different rows.",
            "Only an exact approved answer in the posting's language can be reused. If an application reveals a new question, the process pauses. Add a definite answer, choose its category and language, translate/review the pair if needed, and check the final approval box before continuing.",
        ),
        (
            "06 · Create a brief and use your AI",
            "Move one role to **Shortlist** or **Prepare**, then open **Application desk** and select that one job. Choose the language and click **Create AI brief**. Choose the general option to download it for a service/model of your choice, or Claude Code for its isolated local workspace.",
            "The brief is created locally and includes the posting, selected profile facts and only approved answers in that language. Uploading it to a remote AI service shares that content with the provider. Ask your chosen AI to return a tailored CV, a motivation letter and a claims audit. Check every date, skill, metric, certification and statement against your real experience. Do not use a draft until you are satisfied it is accurate.",
        ),
        (
            "07 · Save reviewed PDFs",
            "In **Application desk**, upload the reviewed resume PDF and, if you created one, the reviewed motivation-letter PDF. Click **Save reviewed PDFs locally**. The page then shows the exact command for this job.",
            "The local copies stay private in the Hirondesk data folder. When you run the command, Hirondesk attaches those PDFs (and selected Reactive Resume document IDs when used) to that job's Saved Reactive Resume entry and reads the entry back to verify the files. It will not replace a conflicting existing attachment; it stops and asks you to review that tracker record.",
        ),
        (
            "08 · Start one application from Terminal",
            "Copy the exact command shown on **Application desk** and run it in Terminal. For local PDFs it looks like `application-autopilot apply start JOB_ID --resume-pdf \"/path/to/resume.pdf\" --letter-pdf \"/path/to/letter.pdf\"`. Type the requested `APPLY JOB_ID` only after checking the employer and role.",
            "The Python application runner checks prior applications and rejected status, creates or links the Saved RxResume entry, attaches and verifies the chosen PDFs, then opens the employer site in a visible browser. You sign in yourself, review the form, and confirm any clearly labelled Apply action. Contact fields are filled only when clearly identified; legal/consent choices and verification challenges stay with you.",
        ),
        (
            "09 · Finish and verify tracking",
            "Complete the employer form. If an unfamiliar question appears, answer it in the library and get it approved before restarting. Review the final page, role, website and files. Type `SUBMIT JOB_ID` only when you want to submit.",
            "After a clear employer confirmation, Hirondesk records the attempt locally, moves the same Reactive Resume entry from Saved to Applied, then reads it back and verifies that the resume and (if supplied) motivation letter are still attached. The final tracker record therefore contains both the outcome and the tailored application documents. If confirmation is unclear, the local record is marked uncertain and RxResume stays Saved; check the employer site or email before resolving it. The Application desk shows commands to sync a confirmed result if the tracker update needs attention.",
        ),
    ]
    for title, user_action, system_action in guide_steps:
        with st.container(border=True):
            st.markdown(f"#### {title}")
            action_col, system_col = st.columns(2)
            action_col.markdown("**What you do**")
            action_col.write(user_action)
            system_col.markdown("**What the app does**")
            system_col.write(system_action)

    st.markdown("### When to use each tool")
    tool_rows = [
        {"Tool": "Dashboard", "Use it for": "Search controls, selecting jobs, matching, pipeline stages, answer review, language/profile review, PDFs and setup health."},
        {"Tool": "Python", "Use it for": "Public source searches on demand, safe job-page reading, matching helpers and the one-job application runner. You do not need to write Python for normal use."},
        {"Tool": "Terminal", "Use it for": "Starting the dashboard, one-time browser/profile setup, signing into Claude Code, and running the exact `apply start` command displayed for a selected job."},
        {"Tool": "Your AI provider", "Use it for": "Drafting a role-specific CV and motivation letter from the prepared brief, then producing a claims audit. You review and upload the final PDFs."},
        {"Tool": "Reactive Resume", "Use it for": "Your original resume/letter library plus the application tracker. Each job's Saved entry receives the reviewed application PDFs; a verified submission moves that entry to Applied."},
    ]
    st.dataframe(tool_rows, hide_index=True, width="stretch")

    st.markdown("### Color guide")
    st.markdown(
        "⭐ **Light orange** — starred: a role you are very excited about. Always shown on top and before every other color.  "
        "🟩 **Light green** — applied within the last two calendar months.  "
        "🟥 **Light red** — applied from two up to (but not including) six months ago.  "
        "🟨 **Light yellow** — a possible duplicate needs review.  "
        "🟦 **Light blue** — already in the pipeline and not yet applied."
    )
    st.caption("When multiple cues apply, a recent application color is shown before duplicate or pipeline colors. Six months after an application, the recent-application tint ends; other duplicate and pipeline signals can then show again.")

    st.markdown("### Where to find things in this workspace")
    workspace_rows = [
        {"Section": "Home", "Tab": "Command center", "Purpose": "Today's focus: roles to triage, follow-ups, deadlines, interviews, integrity warnings, funnel and best next roles."},
        {"Section": "Home", "Tab": "Command center → How Hirondesk works", "Purpose": "A plain-language map of the full process, dashboard pages, tools and color signals."},
        {"Section": "Find", "Tab": "Discover jobs", "Purpose": "Select location, search phrases, skills, public sources and job cards."},
        {"Section": "Find", "Tab": "Discover jobs → Saved for later", "Purpose": "Postings you found but are not ready to decide on: kept out of every working list, with a reminder date and a note, until you bring them back or drop them."},
        {"Section": "Find", "Tab": "Rank & shortlist", "Purpose": "Ranked list or job cards with CV evidence; transparent review-priority score, deal-breakers, language gate, deadlines and posting integrity; batch shortlist."},
        {"Section": "Find", "Tab": "Job overview", "Purpose": "One searchable table of all roles with stage, application date, color signal and tracker state."},
        {"Section": "Apply", "Tab": "Application desk", "Purpose": "Board: every role by stage; move several together, reject or archive old records. Prepare & apply · batch mode: select several roles, Claude drafts CV + letter for each in a background queue, you review, edit and approve PDFs. Detail mode: integrity gate, brief, PDFs, ATS check and the one-job command."},
        {"Section": "Apply", "Tab": "Apply now", "Purpose": "Every role with a reviewed CV and letter, in your order. Reorder, tick the ones to send and start them one after another in Terminal with the usual APPLY/SUBMIT confirmations."},
        {"Section": "Apply", "Tab": "Answer library", "Purpose": "Keep bilingual application answers, review new questions and approve exact reuse."},
        {"Section": "Apply", "Tab": "Follow-ups", "Purpose": "Silent applications and finished interviews with editable follow-up / thank-you drafts. You send them yourself."},
        {"Section": "Apply", "Tab": "Interview prep", "Purpose": "Private STAR story bank, likely questions per posting, gaps and a prep pack for a mock interview with your AI of choice."},
        {"Section": "Grow", "Tab": "Applications & insights", "Purpose": "Review imported Reactive Resume history, stats and missing original posting links."},
        {"Section": "Grow", "Tab": "Reports & salary", "Purpose": "Offline HTML dashboard, report for the Agentur für Arbeit (PDF or Word), CSV export of every record and bring-your-own-data salary benchmarks."},
        {"Section": "Grow", "Tab": "Skill intelligence", "Purpose": "Skill demand, gap heatmap, prioritised learning plan and study log."},
        {"Section": "Setup", "Tab": "Positioning", "Purpose": "Optional primary and adjacent-career profiles, automatic job matching, per-role overrides, and per-profile base CVs."},
        {"Section": "Setup", "Tab": "Candidate profile", "Purpose": "Review English/German profile wording, languages and skills."},
        {"Section": "Setup", "Tab": "Sources & settings", "Purpose": "Add/remove search terms, save company boards and configure public feeds."},
        {"Section": "Setup", "Tab": "Connections", "Purpose": "Choose an AI provider and check optional Claude Code sign-in."},
        {"Section": "Setup", "Tab": "System & sync", "Purpose": "Check local setup health, AI status and send selected roles to Reactive Resume."},
    ]
    st.dataframe(workspace_rows, hide_index=True, width="stretch")
    st.info("The full printable/readable guide is also saved in the project as `docs/WORKSPACE_GUIDE.md`.")
