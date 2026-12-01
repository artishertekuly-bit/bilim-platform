-- Security audit H6 (2026-12-01): answer keys must not reach students through the REST API.
--
-- `test_questions` rows (with `correct_answer` and `explanation`) were readable by every signed-in user for
-- any published test, and `ai_exams.questions` (with `correctAnswer`) for any published AI exam. The backend
-- strips keys from what it returns, but PostgREST let a student read the table directly before submitting.
--
-- After this migration:
--   * test_questions: creators and admins keep "Creators manage questions"; teachers read their courses'
--     tests; students read nothing directly. Grading stays in `submit_test_attempt` (server-side).
--   * the test catalogue gets its question counts from `test_question_counts()` (no keys);
--   * ai_exams: only the owner and admins read rows; students get exams from the backend, without keys.

drop policy if exists "Questions readable with test" on public.test_questions;

drop policy if exists "Course teachers read questions" on public.test_questions;
create policy "Course teachers read questions" on public.test_questions
  for select to authenticated
  using (exists (
    select 1
    from public.tests t
    join public.courses c on c.id = t.course_id
    where t.id = test_questions.test_id and c.teacher_id = (select auth.uid())
  ));

create or replace function public.test_question_counts(p_test_ids uuid[] default null)
returns table (test_id uuid, question_count integer)
language sql
stable
security definer
set search_path = public
as $$
  select q.test_id, count(*)::int
  from public.test_questions q
  join public.tests t on t.id = q.test_id
  where auth.uid() is not null
    and (p_test_ids is null or q.test_id = any (p_test_ids))
    and (
      t.status = 'published'
      or t.created_by = auth.uid()
      or public.has_role(auth.uid(), 'admin'::public.app_role)
      or exists (select 1 from public.courses c where c.id = t.course_id and c.teacher_id = auth.uid())
    )
  group by q.test_id
$$;

revoke all on function public.test_question_counts(uuid[]) from public, anon;
grant execute on function public.test_question_counts(uuid[]) to authenticated;

drop policy if exists ai_exams_select_own_or_published on public.ai_exams;
drop policy if exists ai_exams_select_own_or_admin on public.ai_exams;
create policy ai_exams_select_own_or_admin on public.ai_exams
  for select to authenticated
  using (owner_id = (select auth.uid()) or public.has_role((select auth.uid()), 'admin'::public.app_role));
