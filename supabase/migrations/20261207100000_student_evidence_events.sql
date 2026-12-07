-- D107 (audit 3.2): one evidence ledger for Tutor, Examiner and Games. Before, the tutor (M 0–1), the exam
-- (P1–P4 / F) and the games (points) kept separate notions of mastery and never saw each other: a student who
-- failed a topic in the exam got no remediation from the tutor, and the teacher saw only P per level.
--
-- node_id is the textbook § key shared by tutor nodes (tutor.tutor_nodes.topic_id) and exam questions
-- (examiner.questions.topic_id), e.g. 'kazakh6.md#§10'. textbook_id is its book part.
-- Weights (app/mastery_scale.EVIDENCE_WEIGHTS): exam 1.00, tutor 0.70, game 0.25. Game events go to this ledger
-- only: official exam P / F never read it (D3). Idempotent.

create table if not exists public.student_evidence_events (
  id           uuid primary key default gen_random_uuid(),
  student_id   uuid not null references auth.users (id) on delete cascade,
  node_id      text not null check (length(node_id) between 1 and 300),
  textbook_id  text,
  source       text not null check (source in ('tutor', 'exam', 'game')),
  is_correct   boolean not null,
  weight       numeric(3, 2) not null check (weight > 0 and weight <= 1),
  error_type   text,
  item_id      text,
  session_id   text,
  created_at   timestamptz not null default now()
);

create index if not exists student_evidence_student_node_idx
  on public.student_evidence_events (student_id, node_id, created_at desc);
create index if not exists student_evidence_node_error_idx
  on public.student_evidence_events (node_id, error_type);
create index if not exists student_evidence_textbook_idx
  on public.student_evidence_events (textbook_id, created_at desc);
-- One event per exam/game item: a re-run of the writer (recompute, retry) adds nothing.
create unique index if not exists student_evidence_item_once_idx
  on public.student_evidence_events (source, session_id, item_id)
  where item_id is not null and session_id is not null;

alter table public.student_evidence_events enable row level security;
-- Supabase grants new public tables to anon/authenticated by default: the ledger is backend-only.
revoke all on public.student_evidence_events from public, anon, authenticated;

do $$
declare
  role_name text;
begin
  foreach role_name in array array['tutor_svc', 'examiner_svc'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('grant select, insert on public.student_evidence_events to %I', role_name);
      if not exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'student_evidence_events'
                     and policyname = 'evidence_rw_' || role_name) then
        execute format('create policy %I on public.student_evidence_events for all to %I using (true) with check (true)',
                       'evidence_rw_' || role_name, role_name);
      end if;
    end if;
  end loop;
end $$;
