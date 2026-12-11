# Hirondesk user guide

## Accounts and AI options

Hirondesk is free and runs on your computer. The local job tracker, search settings, private answer library, and manual document preparation do not require accounts. If Claude Code is installed, Hirondesk uses it; otherwise AI starts off. The built-in full-CV importer accepts a Reactive Resume JSON export only, so you may need an account to create that file. The built-in **Apply now** and tracker workflow requires a Reactive Resume account plus a read-only API key and a Full access tracking key. That Full access key can delete data in Reactive Resume, even though Hirondesk does not use it to delete. Without those keys, local search, private answers, and document preparation still work; the built-in Apply now runner does not. For AI, choose Claude Code, a remote OpenAI-compatible provider, a compatible local model service, or AI off. A remote API may require its own provider account and key. GitHub is only needed if you manually submit a community question contribution. Hirondesk does not sign in to LinkedIn; you may download your own LinkedIn data for local review. Employer websites may require their own sign-in.

Claude Code sends prompts to an AI service for processing. For other remote providers, Hirondesk sends selected prompt content to the configured endpoint. A local endpoint is only private to this computer if the model service does not relay requests elsewhere. Review the content and provider terms before using AI.

## 1. Prepare a truthful profile

Start in Candidate profile. Upload your complete Reactive Resume JSON export, then review every role, date, skill, language, and achievement. This is the only CV file import format currently supported. Hirondesk does not fetch or import LinkedIn profiles or archives. You can download your own LinkedIn Experience and Skills data, review it locally, add accurate roles to your CV, and update skill phrases in Hirondesk; the optional LinkedIn URL is only a local reference. Confirm each skill and remove anything stale or inaccurate. Never enter a LinkedIn password or session cookie into Hirondesk.

The profile setup guide is in PROFILE_SETUP.md. Keep the original CV and any LinkedIn export in a private local folder. Hirondesk stores its imported CV in its local data folder; do not put original documents, exports, or personal answers in the project folder or public Git repository.

## 2. Configure the search

In Sources & settings, add the job titles, skill names, tools, and phrases that describe the roles you want. Remove terms that do not fit. In Candidate profile, add or remove confirmed skill phrases. Choose a location scope and permitted public sources. These settings are local. When you press a source-search button, that source receives the selected search terms and location as part of the request.

Review matches against the employer's original posting. Ranking is a review aid, not a hiring prediction. Check language, location, eligibility, seniority, and posting status yourself.

## 3. Optional career-transition angles

Two-angle mode is off by default. Turn it on in Setup → Positioning if you are applying to both your closest-fit roles and adjacent roles that use transferable experience.

For each profile, set its name, role titles, signal terms, headline, lead skills, CV ordering, and letter guidance. Python compares each posting with those terms and suggests a profile. Review the signal and change the angle for that role when needed. If you do not need two profiles, leave the feature off; every application then uses the primary profile.

An angle changes framing and order only. It cannot add experience, qualifications, skills, metrics, or dates absent from your verified CV/profile.

## 4. Review questions and prepare materials

The Answer library is private to your local Hirondesk data. Add a question, write your own answer, and approve it only after checking it. Unknown questions are saved for your review. Hirondesk may reuse only an exact approved answer; it does not invent an answer for a new question.

Select one job, check the posting, and prepare the CV and letter. Review all claims and documents before saving them. Structured AI actions use the provider selected in Setup → Connections. The AI brief is created locally; downloading it does not send it anywhere. Uploading the brief and candidate files to an AI site is a separate action that can share candidate facts, the job posting, and approved answers with that service. Review the files and provider terms first.

## 5. Apply with explicit review

Use the visible browser helper to fill empty, clearly labelled fields from your approved profile and answers. It does not enter passwords or one-time codes, solve CAPTCHAs, choose legal/consent answers, or submit automatically.

Before each submission, review the employer, role, website, files, and answers. Approve only that specific application. If the result is unclear, record it as unknown, check the employer site or email, and do not blindly resubmit.

## 6. Report your search and export your records

Open **Grow → Reports & salary**.

- **Report for the Agentur für Arbeit** builds a proof of your own job search efforts (Nachweis der Eigenbemühungen). It starts with the overall picture of all your applications since the search began, the summary of the period, key figures (response rate, interview rate, applications per week, applications without a reply for over 30 days, typical days to a reply) and charts (applications per month, where all your applications stand, applications per week in the period, applications by source, time to a reply), then lists the applications, rejections and interviews of the period you choose. An application counts once, even when it was imported and also marked as applied by hand, or when the same role was saved twice.
  - **Period:** the last N days (30 by default), one or more whole months, or a from/to date range.
  - **Customise:** report language (German or English), your name, customer number (Kundennummer / BG-Nummer) and recipient, the title, which sections appear (overall picture, key figures, charts, summary, applications, rejections, interviews) and in which order, which table columns appear (date, employer, position, location, application type, status, link), notes at the end, and a line for place, date and signature. These choices are remembered for the next report.
  - **Interviews:** set how many interviews you had on any role card (🎤 Interview → Interviews you had) or in the 🎤 Interviews had column of **Job overview** (type the number in the row), with a date if you want them per month. Every round counts: in the key figures, in the interviews-per-month chart, and as its own row in the interviews table. Reports & salary also shows interviews per month above the offline HTML report.
  - **Marks:** in the list of applications, those sent in the last 30 days are shaded blue, rejected ones red, and those with no reply for over 30 days carry a small ghost. A legend above the table explains them, and the review table shows the same marks.
  - **Review:** each table can be edited before export. Untick a row to leave it out, correct any text, or add a row, for example an application sent by post.
  - **Download** the report as PDF or as a Word (.docx) file that you can edit further, or the table of positions in the period as CSV. Nothing is sent: you hand in or upload the file yourself.
  - Rejections and interviews are dated from the day the status was set in Hirondesk. Status changes are recorded with their date from this version on; older records use the date of their last status change. Correct a date in the review table if the real date differs.
- **CSV export** downloads a short table of just the positions and their key facts (title, employer, location, workplace and employment type, status, last application date, link; only the positions you applied to, or all), every saved role with all its fields (one row per role), and every application (one row per application). Choose a semicolon for Excel in German or a comma for international spreadsheets. The files use UTF-8, so umlauts open correctly.

## 7. Understand network use

Hirondesk has no analytics or telemetry and does not send local data to an Hirondesk server. Public job searches, employer pages, submissions, AI requests, and the optional Reactive Resume tracker use the network when you invoke them. See NETWORK_BEHAVIOR.md for exactly what each action sends and for offline limits.

In the Answer library or interview question bank, **Share generic question wording** creates a question-only JSON download from questions you select and review. Unknown custom category labels become `Other`; the preview shows the exact exported content. For one question, use GitHub's **New reusable question** issue form. For a group, open a pull request adding reviewed entries to `data/questions/public_seed.json` using `data/questions/schema.json`. Hirondesk does not upload it. The export excludes answers and private metadata; review the wording carefully before submitting it. A GitHub account is needed only for this optional step.

New installations do not start background tracker polling. A tracker schedule must be enabled explicitly.
