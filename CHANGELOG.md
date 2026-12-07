# Changelog

Notable project changes are recorded here. Each version is published as a GitHub release; installed copies show these notes under "What's new".

## Unreleased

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
