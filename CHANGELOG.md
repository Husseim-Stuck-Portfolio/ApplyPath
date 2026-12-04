# Changelog

Notable project changes are recorded here. ApplyPath has not yet been published as a public release.

## Unreleased

- Added an optional daily check for new ApplyPath releases: a banner shows the new version with the notes of every release missed. Asked once, off unless accepted, and never in development copies.
- Added a one-click **Update** button: it switches the installed copy to the new release, reinstalls dependencies only when they changed, restarts ApplyPath and restores the previous version if anything fails. User data is not touched.
- Made ApplyPath start and pass its tests on Windows (file locks, process checks, background commands, UTF-8 console output).

- Prepared a public-facing ApplyPath project from the local job-search workspace.
- Added local Reactive Resume JSON import, reviewable candidate-profile controls, and editable job-search terms.
- Added optional, configurable Primary and Adjacent career-angle matching; it is off by default.
- Added public-data scanning, cross-platform CI, security and contribution guidance, and explicit network/AI processing disclosures.
- Documented that LinkedIn experience and skills are reviewed manually; ApplyPath does not import LinkedIn archives or access LinkedIn accounts.
