# Network and data-flow behavior

ApplyPath has no analytics or telemetry service. Streamlit usage statistics are disabled in the project configuration and both launch scripts. Job records, candidate profiles, answers, and documents are stored locally by default. Opening the dashboard does not run scheduled tracker sync in a new installation.

Some features inherently contact another service. The app must keep these actions user-initiated and explain what data is sent:

| Action | Data that leaves the computer | Control |
|---|---|---|
| Search a public job source | Search terms, selected location/scope, request metadata | User presses Search; source provider receives the request. |
| Open an employer page or submit a form | Browser request data; an approved submission sends the user's form answers and documents to that employer | User opens the page and approves each submission. |
| Use Claude Code for a structured AI task | The prompt and included selected text, which may contain job-posting text, candidate facts, answers, or documents | User invokes the task. **Claude Code sends prompts to an AI service for processing.** Review the included text first. |
| Use a remote OpenAI-compatible AI endpoint | The selected prompt and text included in it; the API key is sent to the configured endpoint for authentication | ApplyPath sends a request only after the user starts an AI task. The endpoint provider's retention, privacy, and billing terms apply. |
| Use an OpenAI-compatible endpoint on localhost | The selected prompt and text included in it, sent to the local service at the configured loopback address | ApplyPath allows plain HTTP only for localhost/loopback endpoints and does not send an API key unless the user enters one. Verify that the local service/model does not forward data elsewhere. |
| Use an AI brief manually | The downloaded brief and any candidate files the user chooses to upload; may include candidate facts, job details, and approved answers | Upload happens outside ApplyPath, at the user's direction. Choose a provider or truly local tool whose privacy terms you accept. |
| Sync with an external tracker | The selected job/status and the documents the user explicitly attaches; API credentials are used to authenticate | Integration is optional; sync or background scheduling must be explicitly enabled. |
| Check for a new ApplyPath version | A request to GitHub's public API for the project's latest releases. It contains nothing about the user or their job search; GitHub sees the IP address, as with any website | Only in an installed release (a copy on a release tag); development copies never check. Off until the user answers the one-time question on the dashboard; then at most once a day, cached in the private data folder. Turn it off or press **Check now** in Sources & settings. |
| Install an update | The new release is downloaded from GitHub: with Git for a cloned copy, or as the release ZIPs of the installed and the new version for a copy installed from a ZIP. If the dependencies changed, the installer downloads packages and the Playwright browser as in a first install | Only when the user presses **Update** in an installed release. Nothing about the user or their data is sent. |
| Share a community question | Only the text, language and category of the questions the user picks. Never answers, aliases, employer names, dates, links, notes or profile data | User presses **Share** in the Answer library after confirming the questions contain no personal details. Sent to the ApplyPath community database (a Supabase project run by the maintainers). New questions stay hidden until a maintainer approves them. |
| Get community questions | A read request to the community database; nothing about the user is sent (the server sees the IP address) | User presses **Get community questions** (approved questions are added to the local library without answers), or, at most once a week when the Answer library opens, a read-only check counts how many approved questions are not in the library yet. Only when the community server is configured. |

## Accounts and services

No account is required for local job tracking, candidate profile editing, search configuration, the private answer library, or manual document preparation. AI starts off unless Claude Code is already installed on the computer. There is no ApplyPath account or hosted profile service.

- **Reactive Resume:** the built-in full-CV importer accepts a Reactive Resume JSON export, so a user may need an account to create that file. The built-in Apply now/tracker workflow requires a Reactive Resume account, a read-only API key, and a Full access tracking key. The Full access key can delete data in Reactive Resume, even though ApplyPath does not use it to delete. Local job management, private answers, and document preparation work without these keys; the built-in Apply now runner does not.
- **AI:** optional. Claude Code needs a Claude sign-in if selected. A remote OpenAI-compatible endpoint needs whatever account/key its provider requires. A genuinely local Ollama/LM Studio-compatible endpoint can work without a provider account. AI can be turned off.
- **Community questions:** no account. Sharing sends question wording only, to a database run by the ApplyPath maintainers. If that free server is paused, the app says so and keeps working.
- **GitHub:** needed only if the user chooses to submit a community issue or pull request. The app does not push to GitHub.
- **LinkedIn:** ApplyPath never signs in or fetches profile data. A LinkedIn account is only needed if the user chooses to download an archive directly from LinkedIn for their own local review.
- **Employer websites:** the user may need an account to apply on a particular employer's site; that sign-in occurs in the visible browser flow.

For a strict offline workflow, import job postings and CV files from local files, choose a local-only AI service or keep AI off, disable external integrations, and do not open employer sites. Public-source searches and job applications cannot work without network requests. A localhost AI URL alone cannot guarantee that the model service will not relay requests elsewhere; check how that service is configured. ApplyPath does not claim that public searches or employer actions are offline.

The local dashboard binds to 127.0.0.1. No ApplyPath-operated server receives user data, except the question wording a user chooses to share with the community. Background tracker polling is off by default in ApplyPath. Do not enable a schedule unless you understand that it contacts the configured tracker.

## Review checklist for contributors

- No analytics SDK, crash reporter, or automatic upload is permitted.
- Do not add a network call to page load, app startup, or a background worker without a visible setting and clear data-flow explanation.
- Tests should mock or use local fixture servers for external requests.
- Never send profile answers, CVs, or documents to job sources.
- Do not add automatic GitHub publishing from the app; community questions are sent only when the user presses Share, and reach the repository only through a maintainer-reviewed pull request.
