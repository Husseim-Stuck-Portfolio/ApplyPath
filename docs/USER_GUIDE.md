# ApplyPath user guide

## Accounts and AI options

The local job tracker, search settings, private answer library, and manual document preparation do not require accounts. AI starts disabled. Cloudflare and Supabase are **not required**; they are used only for optional cloud copies of selected job records. The built-in full-CV importer accepts a Reactive Resume JSON export only, so you may need an account to create that file. The built-in **Apply now** and tracker workflow requires a Reactive Resume account plus a read-only API key and a Full access tracking key. That Full access key can delete data in Reactive Resume, even though ApplyPath does not use it to delete. Without those keys, local search, private answers, and document preparation still work; the built-in Apply now runner does not. For AI, choose Claude Code, a remote OpenAI-compatible provider, a compatible local model service, or AI off. A remote API may require its own provider account and key. GitHub is only needed if you manually submit a community question contribution. ApplyPath does not sign in to LinkedIn; you may download your own LinkedIn data for local review. Employer websites may require their own sign-in.

Claude Code sends prompts to an AI service for processing. For other remote providers, ApplyPath sends selected prompt content to the configured endpoint. A local endpoint is only private to this computer if the model service does not relay requests elsewhere. Review the content and provider terms before using AI.

## 1. Prepare a truthful profile

Start in Candidate profile. Upload your complete Reactive Resume JSON export, then review every role, date, skill, language, and achievement. This is the only CV file import format currently supported. ApplyPath does not fetch or import LinkedIn profiles or archives. You can download your own LinkedIn Experience and Skills data, review it locally, add accurate roles to your CV, and update skill phrases in ApplyPath; the optional LinkedIn URL is only a local reference. Confirm each skill and remove anything stale or inaccurate. Never enter a LinkedIn password or session cookie into ApplyPath.

The profile setup guide is in PROFILE_SETUP.md. Keep the original CV and any LinkedIn export in a private local folder. ApplyPath stores its imported CV in its local data folder; do not put original documents, exports, or personal answers in the project folder or public Git repository.

## 2. Configure the search

In Sources & settings, add the job titles, skill names, tools, and phrases that describe the roles you want. Remove terms that do not fit. In Candidate profile, add or remove confirmed skill phrases. Choose a location scope and permitted public sources. These settings are local. When you press a source-search button, that source receives the selected search terms and location as part of the request.

Review matches against the employer's original posting. Ranking is a review aid, not a hiring prediction. Check language, location, eligibility, seniority, and posting status yourself.

## 3. Optional career-transition angles

Two-angle mode is off by default. Turn it on in Setup → Positioning if you are applying to both your closest-fit roles and adjacent roles that use transferable experience.

For each profile, set its name, role titles, signal terms, headline, lead skills, CV ordering, and letter guidance. Python compares each posting with those terms and suggests a profile. Review the signal and change the angle for that role when needed. If you do not need two profiles, leave the feature off; every application then uses the primary profile.

An angle changes framing and order only. It cannot add experience, qualifications, skills, metrics, or dates absent from your verified CV/profile.

## 4. Review questions and prepare materials

The Answer library is private to your local ApplyPath data. Add a question, write your own answer, and approve it only after checking it. Unknown questions are saved for your review. ApplyPath may reuse only an exact approved answer; it does not invent an answer for a new question.

Select one job, check the posting, and prepare the CV and letter. Review all claims and documents before saving them. Structured AI actions use the provider selected in Setup → Connections. The AI brief is created locally; downloading it does not send it anywhere. Uploading the brief and candidate files to an AI site is a separate action that can share candidate facts, the job posting, and approved answers with that service. Review the files and provider terms first.

## 5. Apply with explicit review

Use the visible browser helper to fill empty, clearly labelled fields from your approved profile and answers. It does not enter passwords or one-time codes, solve CAPTCHAs, choose legal/consent answers, or submit automatically.

Before each submission, review the employer, role, website, files, and answers. Approve only that specific application. If the result is unclear, record it as unknown, check the employer site or email, and do not blindly resubmit.

## 6. Understand network use

ApplyPath has no analytics or telemetry and does not send local data to an ApplyPath server. Public job searches, employer pages, submissions, AI requests, and optional tracker/cloud integrations use the network when you invoke them. See NETWORK_BEHAVIOR.md for exactly what each action sends and for offline limits.

In the Answer library or interview question bank, **Share generic question wording** creates a question-only JSON download from questions you select and review. Unknown custom category labels become `Other`; the preview shows the exact exported content. For one question, use GitHub's **New reusable question** issue form. For a group, open a pull request adding reviewed entries to `data/questions/public_seed.json` using `data/questions/schema.json`. ApplyPath does not upload it. The export excludes answers and private metadata; review the wording carefully before submitting it. A GitHub account is needed only for this optional step.

New installations do not start background tracker polling. A tracker schedule must be enabled explicitly. Keep cloud sync off unless you configure a destination and want to send selected job records.
