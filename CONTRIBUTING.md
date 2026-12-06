# Contributing

Thanks for helping improve ApplyPath. Start with a focused issue or pull request and explain the user problem it addresses.

## Safe contributions

Code, tests, synthetic browser fixtures, documentation, accessibility improvements, public-source adapters, and reusable question or skill entries are welcome. Use fictional names and synthetic data in tests and screenshots. Reusable question data may contain generic wording, language, category, non-personal answer choices, skill terms, and a generic source type.

## Never contribute

Do not submit candidate answers, profiles, résumés, letters, application history, employer names tied to a person's search, contact details, local paths, browser profiles, logs, credentials, or account-specific endpoints. Do not upload real employer form screenshots or copied personal application content. Do not bypass consent, site terms, CAPTCHA, identity checks, password prompts, or per-application submit approval.

Claude Code sends prompts to an AI service for processing. A remote OpenAI-compatible provider also receives the prompt and selected source text; a localhost provider only stays on-device if the local service/model does not relay data. Review the content before using AI and check the provider's privacy and retention terms.

## Suggest a reusable question

The easiest way: in the Answer library, use **Share questions with the ApplyPath community** and press **Share**. Only the question wording, language and category are sent to the community database; maintainers approve them, and a weekly GitHub Action opens a pull request adding approved questions to `data/questions/public_seed.json` (setup: `community/README.md`).

The Answer library and interview question bank can each prepare a question-only JSON download for an optional community contribution. Review every selected question and remove employer names, personal details, and wording copied from confidential material. The export contains question text, language, a shared category (unknown custom categories become `Other`), a generated ID, a generic source value, and an empty aliases list. It deliberately omits answers, aliases, employer and job identifiers, dates, links, private notes, and candidate profile data. A content scanner blocks common emails, phone numbers, profile links, and local paths, but manual review is still required.

To share one question, submit a GitHub issue using **New reusable question**. For several questions, open a pull request that adds reviewed entries to `data/questions/public_seed.json` using `data/questions/schema.json`. This is a manual action: ApplyPath does not connect to GitHub or upload/push the file. A GitHub account is required only for the submission.

## Pull request steps

1. Open an issue or describe the problem and intended behavior.
2. Make a focused change with a regression test where practical.
3. Run the tests and the public-data guard.
4. Review the diff for private information and generated files.
5. Explain platform or integration limitations.

Never include secrets or personal data in issues, pull requests, fixtures, or screenshots. See SECURITY.md for vulnerability reports.
