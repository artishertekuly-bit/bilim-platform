-- D107 (audit 2.2): the student's grade. It was stored nowhere, so the tutor answered a grade-5 and a grade-11
-- student in the same register and the whole-subject exam gave grade-9 topics to a grade-5 student. The student
-- sets it in Settings (own row, the existing profiles update policy). Nullable: no grade = behaviour as before.
-- Idempotent.

alter table public.profiles add column if not exists grade smallint;

do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'profiles_grade_range') then
    alter table public.profiles add constraint profiles_grade_range check (grade between 1 and 11);
  end if;
end $$;

-- The tutor and the examiner read only the grade (and the key), never other profile fields.
do $$
declare
  role_name text;
begin
  foreach role_name in array array['tutor_svc', 'examiner_svc'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('grant select (user_id, grade) on public.profiles to %I', role_name);
      if not exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'profiles'
                     and policyname = 'profiles_grade_read_' || role_name) then
        execute format('create policy %I on public.profiles for select to %I using (true)',
                       'profiles_grade_read_' || role_name, role_name);
      end if;
    end if;
  end loop;
end $$;
