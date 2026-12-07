-- D107: an abandoned level session that has at least one answer is closed with a result (unanswered items = 0),
-- written by the service into examiner.session_results. Before, only completed sessions counted, so a learner
-- could abandon a session that was going badly and restart until a good one completed: the latest completed
-- result was the profile. The view now takes the latest scored session, completed or abandoned. Sessions with
-- no answer (a failed preparation, an immediate exit) have no session_results row and stay out, as before.
-- Same columns in the same order (create or replace view rule); grants stay. Idempotent.

create or replace view examiner.subject_level_latest with (security_invoker = true) as
select distinct on (s.student_id, s.subject_id, s.book, s.level)
  s.student_id,
  s.subject_id,
  s.level,
  s.session_id,
  r.p,
  r.mastered,
  r.is_final,
  s.ended_at as taken_at,
  s.book
from examiner.sessions s
join examiner.session_results r on r.session_id = s.session_id
where s.status in ('completed', 'abandoned')
order by s.student_id, s.subject_id, s.book, s.level, s.ended_at desc;

-- D107: a session's textbook is the modal textbook of its X1/X2 items (topic_id = '<book>#§<no>'). A subject-wide
-- session used to keep the subject's first textbook (grade 5) even when its items came from grades 6–7. The service
-- sets it when the items are added; this backfills earlier sessions. Deterministic, idempotent.
with modal as (
  select distinct on (i.session_id) i.session_id, split_part(q.topic_id, '#', 1) as book
  from examiner.session_items i
  join examiner.questions q on q.question_id = i.question_id
  where i.tier <> 'X3' and position('#' in q.topic_id) > 0
  group by i.session_id, split_part(q.topic_id, '#', 1)
  order by i.session_id, count(*) desc, split_part(q.topic_id, '#', 1)
)
update examiner.sessions s
set book = modal.book
from modal
where modal.session_id = s.session_id and s.book is distinct from modal.book;
