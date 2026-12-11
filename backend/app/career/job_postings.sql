-- Session 10: the job descriptions each student pastes in /coach, embedded for the pgvector retriever.
-- One row per owner and JD. job_id is a hash of the text, so pasting the same JD again updates it.
-- The vector size must match the pinned embedding model (openai/text-embedding-3-small, 1536). The
-- embedding is empty when the JD was saved without a key; word match still finds it.
create extension if not exists vector;
create schema if not exists cse642;

create table if not exists cse642.job_postings (
  id bigint generated always as identity primary key,
  owner text not null,
  job_id text not null,
  title text not null,
  company text not null default '',
  skills text[] not null default '{}',
  interests text[] not null default '{}',
  content text not null,
  embedding vector(1536),
  created_at timestamptz not null default now(),
  unique (owner, job_id)
);
