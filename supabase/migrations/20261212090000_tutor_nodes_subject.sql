-- Tutor түйіндері бірнеше пәнге: Қазақстан тарихының жанына дүниежүзі тарихы (world_history) қосылады.
--
-- * tutor.tutor_nodes.subject_id — түйіннің пәні. Бұрынғы түйіндердің бәрі Қазақстан тарихынікі (slug = history),
--   олардың node_id-і өзгермейді, сондықтан оқушы ағаштары (student_knowledge_tree) сақталады.
-- * norm_key енді пән ішінде ғана бірегей: «Ресей», «Шыңғыс хан» екі пәнде де бар, бірақ сипаттамасы мен §-і басқа.
-- * corpus.textbooks (Supabase) — тек tutor_nodes.book FK үшін. Корпустың өзі RAG базасында (Contabo).
--
-- Оқу жолдарына әсері жоқ: баған қосылады, бұрынғы сұраулар өзгеріссіз жұмыс істейді.

alter table tutor.tutor_nodes add column subject_id uuid references public.subjects (id);

update tutor.tutor_nodes
set subject_id = (select s.id from public.subjects s where s.slug = 'history');

alter table tutor.tutor_nodes alter column subject_id set not null;
alter table tutor.tutor_nodes drop constraint tutor_nodes_norm_key_key;
alter table tutor.tutor_nodes add constraint tutor_nodes_subject_norm_key_key unique (subject_id, norm_key);

comment on column tutor.tutor_nodes.subject_id is 'Түйіннің пәні. norm_key пән ішінде бірегей; build_nodes бір пәнді ғана жаңартады.';

insert into corpus.textbooks (book, title, subject_id, grade)
select b.book, b.title, s.id, b.grade
from public.subjects s
cross join (values
  ('Dynia5.md',    'Дүниежүзі тарихы, 5-сынып',             5::smallint),
  ('Dynia6.md',    'Дүниежүзі тарихы, 6-сынып',             6::smallint),
  ('Dynia7.md',    'Дүниежүзі тарихы, 7-сынып',             7::smallint),
  ('Dynia8.md',    'Дүниежүзі тарихы, 8-сынып',             8::smallint),
  ('Dynia9.md',    'Дүниежүзі тарихы, 9-сынып',             9::smallint),
  ('Dynia10-1.md', 'Дүниежүзі тарихы (1-бөлім), 10-сынып', 10::smallint),
  ('Dynia10-2.md', 'Дүниежүзі тарихы (2-бөлім), 10-сынып', 10::smallint),
  ('Dynia11-1.md', 'Дүниежүзі тарихы (1-бөлім), 11-сынып', 11::smallint),
  ('Dynia11-2.md', 'Дүниежүзі тарихы (2-бөлім), 11-сынып', 11::smallint)
) as b (book, title, grade)
where s.slug = 'world_history'
on conflict (book) do nothing;

do $$
begin
  if (select count(*) from corpus.textbooks t join public.subjects s on s.id = t.subject_id
      where s.slug = 'world_history') <> 9 then
    raise exception 'corpus.textbooks: дүниежүзі тарихының 9 кітабы толмады (public.subjects-те world_history бар ма?)';
  end if;
end $$;
