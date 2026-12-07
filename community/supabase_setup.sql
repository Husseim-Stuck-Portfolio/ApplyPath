-- Hirondesk community questions: run once in Supabase → SQL Editor → New query → Run.
-- Users never sign in. The app uses the project's publishable (public) key, which can
-- only ADD a question (always as "pending") and READ questions you approved.
-- It can never change, delete or read pending ones. Only you (the dashboard) can.

create table if not exists public.community_questions (
  id         bigint generated always as identity primary key,
  text       text not null check (char_length(text) between 3 and 500),
  language   text not null check (char_length(language) between 2 and 16),
  category   text not null default 'Other' check (char_length(category) between 2 and 80),
  status     text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
  created_at timestamptz not null default now()
);

-- The same question in the same language is stored once (the app treats a repeat as "already known").
create unique index if not exists community_questions_unique_text
  on public.community_questions (lower(text), language);

-- Row Level Security: without a matching rule below, nobody using the public key can do anything.
alter table public.community_questions enable row level security;

-- Start from zero rights for the public roles, then grant only what the app needs.
revoke all on public.community_questions from anon, authenticated;
grant insert (text, language, category) on public.community_questions to anon;
grant select (id, text, language, category, status) on public.community_questions to anon;

drop policy if exists "suggest a question" on public.community_questions;
create policy "suggest a question" on public.community_questions
  for insert to anon with check (status = 'pending');

drop policy if exists "read approved questions" on public.community_questions;
create policy "read approved questions" on public.community_questions
  for select to anon using (status = 'approved');

-- To approve: Table Editor → community_questions → set status to approved (or rejected).
-- Or approve everything you have read in one go:
--   update public.community_questions set status = 'approved' where status = 'pending' and id <= 123;
