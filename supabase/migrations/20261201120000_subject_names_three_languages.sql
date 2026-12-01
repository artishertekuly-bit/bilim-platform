-- D103: пән атаулары үш тілде. «Тарих» — Қазақстан тарихы («Дүниежүзі тарихы»-нан бөлек), сондықтан толық
-- атауымен жазылады. name_en жаңа баған; corpus.subjects көрінісі (examiner_svc, tutor_svc, games_svc оқиды) оны да
-- береді. Backend атауды сұраныстың тілінде осы жерден алады (app/subject_names.py); RAG базасындағы пәндер
-- көшірмесіне тиісуге қажет жоқ. slug пен id өзгермейді.

alter table public.subjects add column if not exists name_en text;

update public.subjects
set name_kk = 'Қазақстан тарихы', name_ru = 'История Казахстана'
where slug = 'history';

update public.subjects as s
set name_en = v.name_en
from (values
  ('history', 'History of Kazakhstan'),
  ('world_history', 'World History'),
  ('math', 'Mathematics'),
  ('physics', 'Physics'),
  ('chemistry', 'Chemistry'),
  ('biology', 'Biology'),
  ('geography', 'Geography'),
  ('informatics', 'Computer Science'),
  ('informatika-ent', 'Computer Science (UNT)'),
  ('kazakh-language', 'Kazakh Language'),
  ('russian-language', 'Russian Language'),
  ('english', 'English'),
  ('python-qazaqsha', 'Python Programming')
) as v(slug, name_en)
where s.slug = v.slug;

-- Жаңа баған көріністің соңына қосылады (create or replace view бар бағандардың ретін өзгертпейді; құқықтар сақталады).
create or replace view corpus.subjects as
select id, name_kk, name_ru, slug, sort_order, name_en
from public.subjects;
