# GitHub release checklist

Before publishing ApplyPath code to a public GitHub repository:

1. Review the destination, remote URL, and complete existing Git history. If the repository already exists, preserve its `.git` directory and inspect existing commit authorship before adding project files. Do not copy another repository's Git history.
2. Copy only the ApplyPath project files. Exclude virtual environments, browser downloads, private runtime data, credentials, personal files, and caches. Review the public file list and run:

   ```sh
   python tools/privacy_guard.py
   git add .
   python tools/privacy_guard.py --staged
   git status --short
   git diff --cached
   ```

   Read the staged changes yourself. Do not continue if a private record, unexpected file, or warning appears. Commit only after the review.
3. Run the tests on macOS, Windows, and Linux. Browser tests require Playwright Chromium and a machine or CI runner that permits Chromium to launch.
4. Confirm the AI-processing disclosure, MIT license, and third-party notices.
5. Push only after the staged files, repository history, and author metadata are acceptable. Do not include private handoff notes or candidate documents.
6. Enable private vulnerability reporting in the new repository.
7. Confirm the README and issue templates render correctly and CI passes before inviting contributors.

## Publishing a release

Installed copies update from releases, and a copy installed from a ZIP knows its version only from the code. For every release:

1. In a pull request, set the new version in `pyproject.toml`, `src/application_autopilot/__init__.py` and a new `## X.Y.Z — date` section of `CHANGELOG.md` (move the "Unreleased" entries there). A test fails if these three disagree.
2. Merge it, wait for CI, then publish a GitHub release with the tag `vX.Y.Z` on that merge commit. Not a draft, not a pre-release. The release text is what users see under "What's new".
3. If a release goes out on the wrong commit, delete both the release and its tag, then publish again.

Never upload local runtime data, candidate answers, résumés, browser profiles, credentials, logs, or private integration endpoints.

## Local verification record — 2026-12-02

- Terminal installation completed on macOS with Python 3.13. Python dependencies and Playwright Chromium were installed locally; the installer did not receive a CV, profile, answer library, or job records.
- The dashboard smoke check completed with zero Streamlit exceptions. The public question seed validates against its JSON schema.
- The focused non-browser suite passed: 85 tests. The full suite reported 126 passed and 26 browser-test failures. Chromium cannot start in this managed environment because macOS denies its Mach bootstrap permission; several tests also hit a Playwright synchronous-API/event-loop conflict. Re-run the browser suite on a standard desktop or CI runner.
- The public-data guard passed for 117 project paths. The local virtual environment, Playwright browser folder, and `.application-autopilot` data folder are ignored by Git.
- Windows has not been installation-tested. Linux is covered by CI configuration but was not tested in this local run.
- The existing public remote was checked before adding project files. Its current main branch contains only the starter files; review its existing commit author metadata before publishing additional commits.
- Project files are in the local working tree and have not been committed or pushed.
