# Set up your local job-search profile

ApplyPath is designed to work with your own complete career history. Use material that belongs to you and review every imported fact before it is used.

## First-run checklist

1. **Provide your full CV.** In Candidate profile, upload a complete Reactive Resume JSON export with your roles, dates, education, projects, languages, and skills. This is the only CV import format currently supported. The file is validated and saved in ApplyPath's private local data folder; the import itself does not call an AI service or upload the file. Keep your original CV as your source of truth. Do not put it in a public issue or pull request.
2. **Review LinkedIn yourself.** If useful, download your own LinkedIn data archive from your account settings and review its Experience and Skills files on your computer. ApplyPath does not import LinkedIn archives, sign in to LinkedIn, or fetch profile pages. Add accurate roles to your CV, export an updated Reactive Resume JSON file, and replace the CV in ApplyPath. Add or remove confirmed skill phrases in Candidate profile. You may save your profile URL as a local reference. Never give ApplyPath your LinkedIn password, session cookie, or one-time code.
3. **Review and edit skills.** CV skill phrases are source evidence, not proof of proficiency. Keep only terms you can support with real experience; remove stale, irrelevant, or inaccurate phrases. A skill you add manually requires your confirmation before it is used for matching.
4. **Choose job-search terms.** In Sources & settings, add target titles, role families, tools, and skill terms. Remove terms that do not fit your search. These terms stay local until you explicitly run a public job search, which sends the selected query and location to the chosen job source.
5. **Choose a location and work arrangement.** Add only the regions and remote-work scopes you want. Review country and work-authorisation requirements on each employer posting.
6. **Optionally configure two application angles.** Career changers can define a primary profile and an adjacent-career profile, each with target titles and signal terms. When enabled, Python compares the posting with those user-configured terms and suggests an angle. Review or change the suggestion for each role. The feature is off by default and can be turned off in Setup → Positioning.
7. **Review private answers.** Add reusable form answers yourself. Keep each answer unapproved until you have checked it. Personal, legal, salary, eligibility, and consent answers require your review.

## Local-first handling

Imported files and profile data belong in the local ApplyPath data folder, which is ignored by Git. Do not add real CVs, LinkedIn exports, answers, or local paths to the public repository. The README and NETWORK_BEHAVIOR.md explain the separate cases where a user action sends data to a job source, an employer, an external tracker, or an AI provider.

Claude Code sends prompts to an AI service for processing. If you choose a remote OpenAI-compatible provider, ApplyPath sends selected prompt content to that endpoint. A local-compatible endpoint is only private to this computer if its model service does not relay data. Prompts can include job text, candidate facts, answers, or draft documents; review the scope before using AI. Manual profile entry and local job imports work with AI turned off.
