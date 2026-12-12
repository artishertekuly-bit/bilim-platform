-- Импортталған сұрақты оқулық параграфына кейін байлау (app.examiner.bank.link_topics).
--
-- examiner.questions өзгермейді (Т4). Жалғыз ерекшелік: импортталған сұрақтың бос topic_id-ін бір рет толтыру —
-- оқулық сұрақтардан кейін индекстелсе, § импорт кезінде белгісіз болады. Мәтін, кілт, дәлел, вектор және бір рет
-- қойылған topic_id бұрынғыдай өзгертілмейді; генерацияланған сұраққа ерекшелік жоқ.

create or replace function examiner.forbid_question_update()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if old.origin = 'imported' and old.topic_id is null and new.topic_id is not null
     -- sarbaz — level-ден есептелетін баған: BEFORE триггерінде new.sarbaz әлі бос, ал level-дің өзі салыстырылады.
     and (to_jsonb(new) - array['topic_id', 'sarbaz']) = (to_jsonb(old) - array['topic_id', 'sarbaz']) then
    return new;
  end if;
  raise exception 'examiner.questions: пакет өзгертілмейді (Т4); түзету үшін жаңа question_id жасаңыз';
end
$$;

grant update (topic_id) on examiner.questions to examiner_svc;

comment on table examiner.questions is 'Сұрақ пакеті (bagalau §3.4). Өзгермейді (Т4): түзету керек болса, жаңа question_id жасалады. Ерекшелік: импортталған сұрақтың бос topic_id-і бір рет толтырылады.';
