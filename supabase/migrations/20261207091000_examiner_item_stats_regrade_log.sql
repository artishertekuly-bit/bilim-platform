-- D107 (audit 2.4): Т10 item statistics and Т8 background cache re-grading. Both were marked done in the spec but
-- had no code. Idempotent. Written only by examiner_svc (scripts / jobs), read by the teacher review tooling.

create table if not exists examiner.item_stats (
  question_id  uuid primary key references examiner.questions (question_id) on delete cascade,
  n            integer not null check (n >= 0),
  p            numeric(5, 4) not null check (p between 0 and 1),          -- difficulty: mean s / 4
  r            numeric(5, 4) check (r between -1 and 1),                   -- point-biserial vs the rest of the session
  flagged      boolean not null default false,
  reason       text,
  computed_at  timestamptz not null default now()
);
create index if not exists item_stats_flagged_idx on examiner.item_stats (flagged) where flagged;

create table if not exists examiner.regrade_log (
  regrade_id    uuid primary key default gen_random_uuid(),
  answer_id     uuid not null references examiner.answer_log (answer_id) on delete cascade,
  question_id   uuid not null references examiner.questions (question_id) on delete cascade,
  cached_score  smallint not null,
  second_score  smallint not null,
  drift         smallint not null,
  grade_source  text not null,
  model         text,
  created_at    timestamptz not null default now()
);
create unique index if not exists regrade_log_answer_idx on examiner.regrade_log (answer_id);
create index if not exists regrade_log_question_idx on examiner.regrade_log (question_id, created_at desc);
create index if not exists regrade_log_day_idx on examiner.regrade_log (created_at);

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'examiner_svc') then
    grant select, insert, update, delete on examiner.item_stats to examiner_svc;
    grant select, insert on examiner.regrade_log to examiner_svc;
  end if;
end $$;
