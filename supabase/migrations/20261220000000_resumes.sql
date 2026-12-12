-- Same SQL as backend/app/career/resumes.sql (the backend also creates this table on first use).
-- Your resumes: several versions (for example one per kind of role), each matched against your saved jobs.
-- One row per owner and resume. resume_id is a hash of the text, so uploading the same resume again updates it.
-- The backend runs this on first use (safe to run again), so an existing database gets the table without a reset.
create schema if not exists cse642;

create table if not exists cse642.resumes (
  id bigint generated always as identity primary key,
  owner text not null,
  resume_id text not null,
  name text not null,
  filename text not null default '',
  skills text[] not null default '{}',
  content text not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (owner, resume_id)
);
