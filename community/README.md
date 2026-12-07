# Community questions: setup for maintainers

Users share the **wording** of application and interview questions (never their answers).
The questions go to a Supabase project run by the Hirondesk maintainers; users need no account.
Once a week a GitHub Action copies the questions you approved into
`data/questions/public_seed.json` and opens a pull request, so every new release ships them.

## 1. Create the database table (once)

1. Sign in at supabase.com and open your project (or create one; the free plan is enough).
2. Open **SQL Editor → New query**, paste everything from `community/supabase_setup.sql`, press **Run**.

## 2. Connect the app (once)

1. In Supabase open **Project Settings → API Keys** (and **Data API** for the URL).
2. Copy the **Project URL** (looks like `https://abcd1234.supabase.co`) and the **publishable key**
   (starts with `sb_publishable_`; older projects call it the `anon` key).
3. Paste them into `data/community.json` as `supabase_url` and `publishable_key`, commit, and open a pull request.

Both values are meant to be public: the SQL above only lets them add pending questions and read approved ones.
**Never** put the *secret* key (`sb_secret_…` or `service_role`) in the repository or the app.

## 3. Approve questions

Supabase → **Table Editor → community_questions**. New rows arrive with `status = pending`.
Read them; set good ones to `approved` and anything with personal or company details to `rejected`.
Only approved questions are visible to the app and to the weekly job.

## 4. Weekly GitHub job

`.github/workflows/community-questions.yml` runs every Monday (or press **Run workflow** under the
repository's **Actions** tab). It needs no secrets. Allow it to open pull requests once:
**Settings → Actions → General → Workflow permissions → tick "Allow GitHub Actions to create and approve pull requests" → Save.**
Then review and merge the pull request it opens.

## If the server is paused

A free Supabase project pauses after about a week without activity. The app then shows a friendly
"server is taking a break" message and keeps working. Resume the project in the Supabase dashboard
(**Restore project**). Regular sharing or the weekly job usually keeps it awake.
