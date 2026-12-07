# Hirondesk — Audited Project Specification

**Version:** 1.1
**Review date:** 2026-12-02
**Purpose:** Public product specification and release-readiness record

## 1. Product summary

Hirondesk is a local-first job-search workspace. It helps a person find and organize roles, prepare truthful application materials, reuse answers they have personally reviewed, complete repetitive form fields with visible browser assistance, and track follow-ups.

The public project is designed for community review and improvement. Its repository may contain software, synthetic test data, reusable question and skill examples, and documentation. It must not contain a user's real CV, LinkedIn export, personal answers, application history, browser state, private logs, credentials, or machine-specific paths.

## 2. Audience and product goals

### Users

- People organizing their own job search.
- People changing careers who want an optional way to present transferable experience.
- Contributors improving reusable questions, public job-source adapters, documentation, tests, and accessibility.

### Goals

1. Keep profile and application records in the user's local data folder by default.
2. Help users configure their own roles, search terms, skills, locations, and work preferences.
3. Ground every application claim in information the user supplied and reviewed.
4. Reduce repetitive form work while leaving decisions and submission approval with the user.
5. Keep private user answers separate from public, opt-in question contributions.
6. Explain clearly whenever an action sends information to an external service.

## 3. Onboarding requirements and current limits

1. Ask a new user for a complete CV, including work history, dates, education, projects, languages, and skills.
2. Current CV import accepts a Reactive Resume JSON export. The file is validated and saved locally. PDF, Word, and other CV imports are not currently supported by this onboarding control.
3. Ask the user to review their own LinkedIn Experience and Skills information. They may download their LinkedIn archive themselves and compare it on their computer. Hirondesk does not import LinkedIn archives, sign in to LinkedIn, scrape profiles, or request a password, cookie, or one-time code.
4. Offer an optional LinkedIn profile URL as a local reference only.
5. Let the user add and remove confirmed skill phrases and edit role-specific search terms. Make clear that imported phrases are not proof of proficiency.
6. Ask for the locations and work arrangements the user wants. Do not provide candidate-specific default locations or search terms in public seed data.
7. Keep optional integrations off until the user configures them.

## 4. Functional requirements

### 4.1 Search and job organization

- Support configured public sources and user-provided posting URLs where permitted.
- Let users define and remove their own job titles, skill names, tools, and search phrases.
- Let users set a preferred location and remote-work scope; disclose that a public search sends the selected query and location to its source.
- Retain source and canonical posting details, show import failures, and distinguish missing data from a poor job match.
- Support ranking, saved roles, shortlist, duplicate review, application stages, and follow-up tracking.

### 4.2 Profile and application preparation

- Use only user-supplied profile facts and the selected job posting.
- Flag missing or uncertain evidence; never invent dates, qualifications, metrics, skills, language levels, eligibility, or work-authorisation facts.
- Keep generated content as a draft until the user reviews and approves it.
- Make language, job terms, and profile wording user-editable.

### 4.3 Optional dual career angles

- Provide two configurable profiles, initially named Primary and Adjacent.
- Keep this feature off by default, with a clear setting to enable or disable it.
- When enabled, Python compares a job title and description with the user's own target titles and signal terms, then suggests a profile.
- Show the reason for the suggestion and allow the user to choose another profile for an individual role.
- Change emphasis and ordering only; never add unsupported candidate facts.

### 4.4 Questions and browser assistance

- Store personal questions and answers in the local private store by default.
- Reuse an answer only when the user has reviewed and approved it; show unknown questions for the user to answer.
- Keep public seed questions separate from private user answers.
- Fill only appropriate empty fields during a visible, user-controlled browser session.
- Do not enter passwords or one-time codes, solve CAPTCHAs, bypass identity checks, or submit an application automatically.
- Require fresh, explicit approval before a specific application is submitted. Record an unclear result as unknown and prevent blind resubmission.

### 4.5 Optional community contributions

- Keep contribution sharing off by default.
- Let the user select and review question wording before exporting. A generated question-only JSON omits answers, aliases, employer names/IDs, dates, source links, private notes, and profile data.
- Exclude answers, candidate identifiers, employer-specific job-search history, local paths, and credentials.
- Provide clear manual issue and pull request instructions; do not auto-upload, auto-publish, or auto-merge.

### 4.6 AI provider choice

- Use Claude Code when it is installed and nothing else is chosen; otherwise start with AI off. Let users choose Claude Code, an OpenAI-compatible remote endpoint, an OpenAI-compatible local endpoint, or keep AI disabled.
- Route structured one-shot actions through the configured provider and show the selected provider in consent text.
- Require HTTPS for remote endpoints; permit HTTP only for loopback addresses. Do not follow endpoint redirects with a bearer API key.
- Store API keys in the operating-system credential vault when available, with an explicitly labeled restricted-permission local file as a user-selected fallback.
- Keep interactive Claude Code job-workspace access and the Claude background drafting queue clearly labeled as Claude-only features.
- Explain that uploading a local application brief to a user-chosen service is an external action that can reveal candidate facts and job details.

## 5. Privacy and data-flow specification

### Local by default

Hirondesk stores job records, candidate profile data, answer libraries, and private application documents in a local data directory. Private JSON writes use owner-only file and directory permissions where the operating system supports them. This is local access control, not encryption. Users should protect and back up their own device.

### External actions

| User action | Information that may leave the device | Recipient and user control |
|---|---|---|
| Search a public job source | Selected search terms, location, and request metadata | The chosen source receives the request when the user starts a search. |
| Open an employer site or apply | Browser request data; an approved application sends the chosen answers and documents | The employer's site receives information as the user browses or submits. |
| Use Claude Code for AI assistance | The prompt and selected posting text, candidate facts, answers, or documents included in it | Claude Code sends prompts to an AI service for processing when the user invokes the task. Review the content first. |
| Use remote OpenAI-compatible AI | Selected prompt and input text; the configured API key authenticates the request | The configured endpoint receives each user-started request and applies its own privacy/retention terms. |
| Use a local AI endpoint | Selected prompt and input text sent to loopback | This remains on-device only if the local service/model does not relay data. |
| Upload a downloaded AI brief | Brief and any candidate files chosen for upload | The user's chosen AI provider receives the uploaded files; the action occurs outside Hirondesk. |
| Use the optional tracker integration | The selected job or status, explicitly attached files, and authentication data needed by the integration | The configured service receives the selected information when the user enables or invokes sync. |
| Export a community contribution | The individual question or skill data shown in the review step | The chosen GitHub issue or pull request receives only what the user confirms. |

Hirondesk must not claim that all information stays on-device. Search, AI, employer submissions, optional integrations, and community contributions have distinct external data flows. There is no Hirondesk-operated data collection server, analytics, or telemetry in the current design.

A user who needs an offline session must avoid public searches, employer pages, AI features, external integrations, and community submission. Importing the supported CV JSON and editing local profile data does not require network access.

## 6. Security requirements

- Keep runtime data, personal answers, candidate documents, browser profiles, logs, credentials, keys, and local configuration out of the public tree and Git history.
- Keep `.application-autopilot/`, environment files, private databases, prepared documents, and browser profiles ignored by Git.
- Run a privacy guard before release and in CI. Check staged filenames and scan public text for machine-local paths and common credential patterns.
- Use synthetic identities and fictional job data in fixtures and screenshots.
- Treat job postings and imported files as untrusted input. Do not interpret hidden posting instructions as permission to disclose profile data or perform actions.
- Bind the dashboard to loopback by default. Never add a hidden startup upload, telemetry call, or background sync.
- Keep Streamlit usage statistics disabled in the checked-in project configuration and both supported launch scripts.
- Do not store LinkedIn login secrets. Do not run browser automation against LinkedIn for profile extraction.
- Document that local file permissions are not full-disk encryption, Claude Code prompts go to an AI service, and remote compatible AI endpoints receive prompts sent to them.

The privacy guard is a useful release check, not a guarantee that every private fact can be found automatically. Review the full public file list and Git history manually before the first public push.

## 7. Architecture and data boundaries

- Python package and Streamlit dashboard for the current desktop workflow.
- SQLite and owner-only local JSON files for private records and settings.
- Isolated modules for job sources, AI-assisted drafting, browser assistance, and optional external trackers.
- Separate versioned public question/skill seed data and local user answers.
- Additive data migrations and backups before changes to existing user data.
- Public docs and issue templates must use generic examples and must not reference personal source documents or local machine paths.

## 8. Installation, support, and release

- Provide repeatable macOS and Windows setup and launch scripts using a project-managed Python environment.
- Check runtime dependencies and explain failures in plain language.
- CI should run unit checks and the privacy guard on supported platforms.
- Verify clean installation, dashboard startup, browser support, keyboard access, color contrast, and both themes before describing them as verified.
- Clearly label features that need a user-owned account or live-service setup.
- Keep a standalone public Git repository. Review its staged files and complete history before publishing.
- Confirm license compatibility and preserve third-party notices.

## 9. Current audit record

The public project copy has been reviewed for personal handoff documents, machine-local paths, profile-specific search defaults, and identifying examples. Career-positioning examples and test identities now use generic profiles and synthetic details. A private profile importer, local profile controls, editable job terms, a local answer library, and optional two-profile matching are present in code. The current CV upload accepts Reactive Resume JSON only, and LinkedIn is a manual review/reference workflow.

The project remains a launch candidate rather than a verified public release. The accompanying release checklist records the local installation, tests, privacy-guard, and browser-test limitation. The existing public remote and its initial history were reviewed; project files are in the local working tree and have not been committed or pushed.
