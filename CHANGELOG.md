# Changelog

Notable project changes are recorded here. Each version is published as a GitHub release; installed copies show these notes under "What's new".

## Unreleased

- **Added** a report for the Agentur für Arbeit in Reports & salary: overall applications first, then the summary of the period, key figures (response and interview rate, applications per week, applications without a reply for over 30 days, typical days to a reply) and charts (applications per month, where all applications stand, applications per week, applications by source, time to a reply), then the applications, rejections and interviews of the last N days, chosen months or a date range. Each application counts once, even when it was recorded twice or the role was saved twice. Language, details, sections, columns and notes can be customised, every row can be reviewed and edited, and the report downloads as PDF or Word. In the list of applications, those of the last 30 days and rejected ones each have their own shade, and those with no reply for over 30 days carry a small ghost.
- **Added** CSV export in Reports & salary: a short table of just the positions and their key facts, every saved role with all fields, and every application. The report's own table of positions can also be downloaded as CSV.
- **Added** a dated history of status changes, so reports show when a rejection or interview happened.
- **Added** the number of interviews you had, set on every role card (🎤 Interview) or typed straight into the 🎤 Interviews had column of the Job overview list. Every interview round now counts in Reports & salary and in the report, with a chart of interviews per month on the page and in the report.
- **Fixed** starting an application for a role whose CV and letter you approved straight from Discover: approving them now shortlists the role and marks it ready, instead of failing with "Move this role to Shortlist or Prepare". A role approved earlier, or set to "Saved in RxResume" by a Reactive Resume sync, is shortlisted when its application starts.
- **Fixed** sharing questions with the community stopping with "A selected question is blank or too short": blank or too-short questions are no longer offered for sharing, and any that slip into a selection are left out.

## 0.2.4 — 2026-12-09

- **Fixed** pages opening in the middle: a page you open now starts at its top.
- **Changed** updates are faster: dependencies are reinstalled only when they change, not for every new version (the first update after this one still reinstalls them once).

## 0.2.3 — 2026-12-09

- **Changed** the bottom of the sidebar: the version, Check for updates and Quit are centred.
- **Added** the swallow icon to start Hirondesk: on macOS the installer creates **Hirondesk.app**, which runs Hirondesk without a Terminal window, keeps the swallow in the Dock while it runs and stops it when you quit it from the Dock; on Windows it can add a Desktop shortcut with the icon; on Linux, an applications menu entry.

## 0.2.2 — 2026-12-07

- **Changed** the sidebar logo: larger and centred.
- **Fixed** Discover jobs crashing (duplicate key `scan_term_…`) when two chosen job families list the same title in a different case, such as "Data Scientist" and "Data scientist".
- **Changed** job families: only titles in English and the languages of the countries you are looking in are added (German for Germany and Austria, French for France…); every language when no country is chosen. Creating and deleting families moved under a "Manage job families" switch, so the list of families no longer looks like the selection.

## 0.2.1 — 2026-12-07

- **Added** the Hirondesk swallow logo: in the sidebar, as the browser tab icon and at the top of the README.
- **Smoother updates.** After you press **Update**, the page shows "Updating Hirondesk…" instead of Streamlit's "Connection error" box, then reloads by itself when the new version is ready: no second browser tab. Files of Hirondesk you changed by hand no longer stop the update: your versions are copied to `.application-autopilot/changed-by-hand/` and the new release replaces them (they are put back if the update fails). This applies to updates started from this version on.

## 0.2.0 — 2026-12-07

**ApplyPath is now Hirondesk.** Same app, same data: your settings, jobs and answers stay where they are.

- **Renamed** ApplyPath to **Hirondesk**: the app, the GitHub repository, the `hirondesk` command and the macOS launcher (`Hirondesk.command`). The `applypath` command, an existing `ApplyPath.command`, and `APPLYPATH_AI_API_KEY` / `APPLYPATH_COMMUNITY_*` in `.env` keep working. Your data folder and settings are unchanged.
- **Fixed** the Reactive Resume message that named the tracker key `ApplyPath job tracking`; the key is `Autopilot job tracking`.
- **Removed** the optional Cloudflare/Supabase cloud copy of job records, the `cloud sync` command and `doctor --retry-sync`. Reactive Resume sync no longer waits for a cloud copy. The Infrastructure page is now **System & sync**.
- **Fixed** the Answer library AI buttons: Claude Code is used automatically when installed, buttons say "AI" instead of "AI disabled", and a greyed-out button now explains how to switch AI on.
- **Added** a "free and runs on your computer" note at the top of the Command center, a short guide to switch on AI (Claude Code or a free local model) and an invitation to a free Reactive Resume account.
- **Added** a **Sync now** button in Discover jobs that brings in roles and stages changed in Reactive Resume (for example on a phone) and lists new roles and rejections.
- **Added** job families you can write yourself, remove with ✕ and restore, plus built-in families for Data Analytics, Data Engineering, AI Engineer, Data Science, Business Analyst and Business Intelligence.
- **Changed** Saved for later into a section of Discover jobs; roles saved for later leave every other list.
- **Changed** Rank & triage and Match & shortlist into one **Rank & shortlist** page with a list and a card view, and explained application angles and Positioning.
- **Changed** Pipeline and Application desk into one **Application desk** page (Board and Prepare & apply tabs). Old records without a posting link can be selected, confirmed and archived as rejected. Fixed the Claude Code batch choice, which never opened.
- **Changed** How it works into a section of the Command center.
- **Added** community question sharing: share question wording (never answers) and get approved community questions; a weekly GitHub Action adds approved questions to the next release.

## 0.1.2 — 2026-12-07

- Added import of job postings published as PDF files from a URL.
- Clarified deadline badges for jobs due today and tomorrow.
- Fixed search settings (role families, countries, places, work mode, phrases, sources) being undone by an older browser tab: settings are now saved when you change them, not whenever a tab shows different values.
- Removed the "Select all" row from the country list; pressing Enter could add every country.
- Added the version, **Check for updates** and **Quit** at the bottom of the sidebar.
- Launching ApplyPath while it already runs now reopens the page instead of starting a second copy.
- Copies installed from a release ZIP (without Git) now know their version and update with the **Update** button too: it downloads the release ZIPs from GitHub, stops if code files were changed by hand, and restores the previous version if anything fails.

## 0.1.1 — 2026-12-06

- Pasted job links stay in the import table while you edit it.
- Applications you confirmed by hand no longer appear in the uncertain queue.

## 0.1.0 — 2026-12-04

First public release.

- Added an optional daily check for new ApplyPath releases: a banner shows the new version with the notes of every release missed. Asked once, off unless accepted, and never in development copies.
- Added a one-click **Update** button: it switches the installed copy to the new release, reinstalls dependencies only when they changed, restarts ApplyPath and restores the previous version if anything fails. User data is not touched.
- Added a place picker for job searches: countries, then cities, regions or countries with translated names, a search radius per city, and a work mode (on-site, remote in my countries, remote from anywhere).
- Made ApplyPath start and pass its tests on Windows (file locks, process checks, background commands, UTF-8 console output).
- Prepared a public-facing ApplyPath project from the local job-search workspace.
- Added local Reactive Resume JSON import, reviewable candidate-profile controls, and editable job-search terms.
- Added optional, configurable Primary and Adjacent career-angle matching; it is off by default.
- Added public-data scanning, cross-platform CI, security and contribution guidance, and explicit network/AI processing disclosures.
- Documented that LinkedIn experience and skills are reviewed manually; ApplyPath does not import LinkedIn archives or access LinkedIn accounts.
