-- Production: move the app's tables out of `public` into their own schema, `cse642`.
-- Why: on Supabase, tables in `public` are reachable through the Data API with the project's public
-- (anon) key. Our backend talks to Postgres directly, so nothing needs that API. A schema of our own
-- keeps the tables private and leaves room for another app in the same free project.
create schema if not exists cse642;

alter table if exists public.messages set schema cse642;
alter table if exists public.job_postings set schema cse642;

-- LangGraph creates its checkpoint and Store tables without naming a schema, so they land in the
-- first schema on the search_path. Put cse642 first for the role the backend connects as.
-- `extensions` is where Supabase installs pgvector; locally the extension lives in `public`.
alter role postgres set search_path = cse642, extensions, public;
