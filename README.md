<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="src/application_autopilot/resources/brand/hirondesk-logo-on-dark.svg">
    <img src="src/application_autopilot/resources/brand/hirondesk-logo-on-light.svg" alt="Hirondesk" width="380">
  </picture>
</p>

# Hirondesk

*Hirondesk was called ApplyPath until version 0.2.0. Existing installations keep working and update normally; the old `applypath` command still works.*

**Free and open source. Runs on your own computer.**

Hirondesk is a free, local workspace for your job search: discover roles, keep a pipeline, prepare application materials, get help with repetitive form entry, and track follow-ups. It runs on your computer, not in the cloud: there is no Hirondesk account, no subscription and no Hirondesk server holding your data. Your jobs, CV, answers and documents are saved in a folder on your computer, and they leave it only when you start an action that needs it (a job search, an AI request, a Reactive Resume update, or sharing a question).

### Free and local: what that means exactly

- **Hirondesk itself** is free (MIT license) and runs on your computer. Your data is stored on your computer.
- **AI** runs through a program on your computer, not through an Hirondesk server or an API key you have to buy. Two choices:
  - **Claude Code** (best results): needs a paid Claude Pro or Max plan. It runs from your computer, but each AI request is processed on Anthropic's servers.
  - **A local model such as Ollama**: free, and the text never leaves your computer. Results are usually less polished.
  - Or no AI at all: everything else still works.
- **Reactive Resume** (optional): a free, open-source CV builder with an application tracker you can use on your phone. With a free account, the changes you make on your phone sync into Hirondesk.
- **Community questions** (optional): the one feature that uses a server run by the Hirondesk creators. When you press Share, only the wording of the questions you pick is sent, never your answers.

## Creators

Hirondesk is created and developed by:

- **Florent Guillaume Chevallier**, co-creator and developer. Geomatician and GIS developer based in Munich, with more than five years of processing, analysing and automating geodata, including pipelines that integrate and update map data from over 40 countries for Apple Maps. Works with Python, QGIS, PostGIS, GDAL and web mapping. [Portfolio](https://florentchevallier.github.io/portfolio/)
- **Husseim Stuck**, co-creator and developer. Data engineer and GIS engineer based in Berlin, specialised in geospatial data, data quality and large-scale analytics infrastructure; Geospatial Data Engineer at Apple (via Akkodis) from 2023 to 2026. Works with Python, SQL, Snowflake, Streamlit and Tableau. [Portfolio](https://husseim-stuck-portfolio.github.io)

## AI processing disclosure

Hirondesk uses Claude Code automatically if it is installed on your computer; otherwise AI starts off, and you can use the local features without configuring an AI account. Hirondesk never asks for an AI API key unless you choose a remote API yourself. When you choose Claude Code for extraction, translation, drafting, review, or form assistance, **Claude Code sends prompts to an AI service for processing**. You can instead choose any OpenAI-compatible remote API or a compatible local model service such as Ollama or LM Studio. One-shot AI actions use the provider you select. The interactive job workspace and background multi-role draft generation queue currently require Claude Code. A remote provider receives the selected prompt and text included with it; a local endpoint keeps the request on this computer only if its model service is configured to stay local. Review the content and provider terms before each task. You can also download a job brief and upload it yourself to any AI service; that brief can contain candidate facts, job details, and approved answers. Hirondesk does not publish your answers to the community; community contributions are a separate, opt-in action.

## What it does

- Search supported public job sources and import employer posting links you choose.
- Search several cities, regions, or countries together using an offline multilingual place index, with optional city radii.
- Add editable, multilingual role-title families and hide unwanted job types by their title.
- Keep a local job inventory with ranking, shortlist, pipeline, and follow-up views.
- Prepare and review application drafts using facts you supplied.
- Assist with form filling in a visible browser session.
- Learn from questions and answers locally, and share question wording (never answers) with the community.
- Track interviews and outcomes through optional integrations.

Hirondesk does not invent candidate facts, solve CAPTCHAs, enter passwords or one-time codes, or submit an employer application without your explicit approval for that application. An unclear submission is recorded as unknown and must be resolved before retrying.

## Install

Python 3.11 or newer is required.

**Simplest:** open the [latest release](https://github.com/Husseim-Stuck-Portfolio/Hirondesk/releases/latest), download **Source code (zip)**, unzip it where you want Hirondesk to live, then run the installer from that folder: `./install.sh` in the macOS or Linux Terminal, or `.\install.ps1` in Windows PowerShell. The **Update** button installs later versions in the same folder.

**With Git** (for contributors, or if you prefer Git): clone the repository and move to the newest release. macOS or Linux Terminal:

    git clone https://github.com/Husseim-Stuck-Portfolio/Hirondesk.git
    cd Hirondesk
    git -c advice.detachedHead=false checkout "$(git tag --list 'v*' --sort=-v:refname | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1)"
    ./install.sh

Windows PowerShell:

    git clone https://github.com/Husseim-Stuck-Portfolio/Hirondesk.git
    cd Hirondesk
    git -c advice.detachedHead=false checkout (git tag --list 'v*' --sort=-v:refname | Where-Object { $_ -match '^v\d+\.\d+\.\d+$' } | Select-Object -First 1)
    .\install.ps1

The `checkout` line moves the folder to the newest release. Without it you get the `main` branch, which is the development version: it works, but it never offers updates (update it with `git pull`). Use **Source code (zip)** from a release page, not the green **Code → Download ZIP** button, which gives the development version.

Install Hirondesk where you want to keep it: the installer records the folder's location, so after moving or renaming the folder, run the installer again.

Both installers have a check-only mode: `./install.sh --check` or `.\install.ps1 -Check`. Setup creates a project-local virtual environment and `.playwright-browsers` folder, downloads the package dependencies and Playwright Chromium, and does not configure external accounts or request credentials. On macOS 13, Playwright may not provide a compatible Chromium build; Hirondesk can use Google Chrome if it is installed, and the dashboard reports when browser-assisted applications are unavailable. These downloads use ordinary package and browser-distribution requests; they do not include your CV or job-search profile. The environment and browser files are ignored by Git. After setup, Hirondesk has no analytics or telemetry and does not automatically upload profile data. Searches, AI requests, employer pages/submissions, and configured integrations send the information needed for those actions when you invoke them. See NETWORK_BEHAVIOR.md. Use a project-managed Python environment or an OS-managed package installer. If Python is missing, install it from python.org or your OS package manager and rerun setup.

The bundled place index is `data/places.json`. It is derived from GeoNames under CC BY 4.0; see THIRD_PARTY_NOTICES.md. To refresh it, run `python tools/build_gazetteer.py`. The builder downloads the GeoNames city, region, country, and alternate-name files; the app uses the generated index locally and does not call GeoNames during searches.

## Run

macOS: double-click **Hirondesk** (the swallow app) in this folder. The installer creates it and can also add a Desktop shortcut. It runs Hirondesk without a Terminal window: the swallow stays in the Dock while Hirondesk runs, and quitting it from the Dock stops Hirondesk. Its messages go to `.application-autopilot/hirondesk.log`. If the Hirondesk folder is in Documents or on the Desktop, macOS asks once whether Hirondesk may access that folder: answer OK. `Hirondesk.command` does the same in a Terminal window, or run:

    ./run.sh

Windows (the installer can add a Desktop shortcut with the swallow icon):

    .\run.ps1

Linux: `./run.sh`; the installer can add Hirondesk to your applications menu.

The dashboard opens locally. Launching it again while it runs reopens the same page instead of starting a second copy. To stop it, use **Quit** at the bottom of the sidebar (or press Control+C in its terminal window); closing the browser tab alone leaves it running. For command-line help, activate the environment and run hirondesk --help. The original application-autopilot command remains as a compatibility alias.

### New versions

A copy installed from a release (its folder is on a release tag such as `v0.2.0`) can check GitHub once a day for a newer release. The dashboard asks once before turning this on; the request contains nothing about you. When a new version is out, a banner shows it with the notes of every release you missed. **Update** opens a terminal window that stops the dashboard, switches the folder to the new release, reinstalls dependencies only if they changed, and starts Hirondesk again in that window; keep it open while you use Hirondesk. Meanwhile the page shows "Updating Hirondesk…" and reloads by itself when the new version is ready. Your data in `.application-autopilot` is not touched. Hirondesk files you changed by hand are copied to `.application-autopilot/changed-by-hand/` before the new release replaces them. If a step fails, the previous version (with your changes) is restored and the window shows why. Change the setting in **Sources & settings → Updates**, or press **Check for updates** at the bottom of the sidebar at any time. Development copies (on `main` or a branch) never check; update them with `git pull`.

## Accounts and what is optional

Hirondesk is free. You can run local job tracking, edit your profile and search terms, keep a private answer library, and prepare documents without creating any external account. Hirondesk has no app account or hosted profile service.

- **Reactive Resume:** the built-in full-CV importer accepts a Reactive Resume JSON export, so you may need an account to create that file. The built-in **Apply now** and tracker workflow requires a Reactive Resume account plus a read-only API key and a Full access tracking key. That Full access key can delete data in Reactive Resume, even though Hirondesk does not use it to delete. Without those keys, local search, private answers, and document preparation still work; the built-in Apply now runner does not. Other CV file formats are not yet supported by the importer.
- **AI provider:** optional. Claude Code needs its own sign-in and a paid Claude plan; a remote OpenAI-compatible service needs the account/key required by its provider; a compatible local model can work without a provider account. You can turn AI off.
- **Community questions:** no account needed. Pressing **Share** in the Answer library sends only the wording, language and category of the questions you pick to the Hirondesk community database (run by the creators). Your answers never leave your computer.
- **LinkedIn:** only needed if you choose to download your Experience and Skills archive yourself. Hirondesk never signs in or fetches your profile.
- **Employer site:** a particular job site may require its own account to apply. Hirondesk uses the site's visible browser page.

See NETWORK_BEHAVIOR.md for the specific information each action sends.

## Data and privacy

- By default, Hirondesk stores its database, profile, answer library, documents, and browser profile in a local .application-autopilot folder. Keep it private and backed up.
- Local file permissions restrict access where the operating system supports them; Hirondesk does not encrypt these files. Optional Reactive Resume keys in `.env` are plain text, so keep that file private, never commit it, and protect the device with your operating system's disk encryption. For an AI API key, prefer the OS credential vault over the unencrypted local-file option.
- The public repository should contain application code, synthetic test fixtures, reusable question/skill seed data, and documentation only.
- Local answers and profile data are not included in community contributions. Sharing is opt-in; review every proposed contribution before exporting or submitting it.
- AI processing is separate from community sharing. Claude Code sends prompts to an AI service for processing when you invoke an AI feature. Remote compatible providers also receive selected prompts; a local provider is only local if its service does not relay them. See the disclosure above.
- Optional services such as Reactive Resume receive data only when you configure and invoke the relevant integration.
- Hirondesk has no analytics or telemetry. Public job searches, employer pages/submissions, AI requests, and configured tracker syncs use the network when you explicitly invoke those features. See NETWORK_BEHAVIOR.md for the data sent by each action.
- Do not put credentials, private application records, real résumés, browser profiles, or logs in issues or pull requests. Report security issues privately using SECURITY.md.

## Set up your profile

New users should upload a complete Reactive Resume JSON export and review their CV. The current importer accepts this JSON format only; a Reactive Resume account may be needed to create the export. Compare it with any LinkedIn Experience and Skills data you choose to download yourself. Hirondesk does not import LinkedIn archives, sign in to LinkedIn, or fetch profile pages. Users can add or remove skill phrases and edit job-search terms. See PROFILE_SETUP.md. LinkedIn passwords and session cookies are never requested.

## Development

    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install -e '.[browser]'
    python -m pip install pytest
    playwright install chromium
    python -m pytest -q tests

On Windows PowerShell, activate with .venv\Scripts\Activate.ps1. Browser tests use included synthetic local pages; they do not submit applications to employers.

To see the update banner from a development copy, start the dashboard with `HIRONDESK_FAKE_VERSION=v0.0.1` set; the setting and **Check now** then work as in an installed release, while **Update** stays disabled so your working copy is never switched to a release.

Run the public-data guard before opening a pull request:

    python tools/privacy_guard.py
    python tools/privacy_guard.py --staged

## Contributing

Read CONTRIBUTING.md and CODE_OF_CONDUCT.md before opening an issue or pull request. Good first contributions include documentation, synthetic form fixtures, accessibility fixes, new question/skill seed entries, and isolated public-source adapters.

To share generic questions from the Answer library, use **Share questions with the Hirondesk community**: pick the questions, confirm they contain no personal or company details, and press **Share**. Only the wording, language and category are sent; the maintainers approve them, and a weekly GitHub Action opens a pull request that adds approved questions to `data/questions/public_seed.json`, so every new release ships them (maintainer setup: `community/README.md`). The interview question bank and copies without community sharing set up prepare a question-only JSON download instead: for one question, submit the wording through the **New reusable question** issue form. For a group, open a pull request that adds reviewed entries to `data/questions/public_seed.json` using `data/questions/schema.json`. Shared questions and the file omit answers, aliases, employer/job identifiers, dates, links, private notes, and candidate profile data; unknown custom category labels become `Other`. Hirondesk never pushes to GitHub for you. See CONTRIBUTING.md.

## Current release limits

Hirondesk is based on a personal project and is being prepared for community use. A terminal install and local dashboard smoke check have been verified on macOS with Python 3.13. Windows has not been verified. The full browser automation suite could not be completed in the current managed environment because it blocks Chromium's macOS process startup; verify browser tests on a standard desktop or CI runner before describing browser automation as fully tested. Some source integrations require an account or a user-owned service. Check release notes for verified platform and integration status; do not assume a feature is live-verified from its presence in the interface.

## License

Hirondesk is distributed under the MIT License. Vendored resources retain their own license notices; see THIRD_PARTY_NOTICES.md.
