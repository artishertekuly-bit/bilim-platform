-- D104: ойында берілген банк тапсырмасының жауабы емтихан жағына да жазылады.
--   * examiner.practice_answers — тапсырманың статистикасы (қаншасы дұрыс, қандай нұсқа таңдалды) мен тарихы үшін.
--     Емтихан бағасына, «меңгерілді» деңгейіне кірмейді: answer_log сессияға байланған, ал ойын жауабы уақыт
--     қысымымен, ставкамен не кездейсоқ басумен берілуі мүмкін.
--   * Сол тапсырма оқушыға көрсетілді деп examiner.student_item_exposure жаңартылады: емтихан оны жақын арада
--     қайта бермейді (Е2, ai_examiner §5.5).
-- Жазуды емтихан сервисі (examiner_svc) жасайды; games_svc-ке examiner кестелеріне рұқсат берілмейді (D68 өзгермейді:
-- ойын емтихан кестесіне өзі жазбайды, сол процестегі емтихан сервисі арқылы жазады).

create table examiner.practice_answers (
  answer_id    uuid primary key default gen_random_uuid(),
  question_id  uuid not null references examiner.questions (question_id) on delete cascade,
  student_id   uuid not null references auth.users (id) on delete cascade,
  source       text not null default 'game' check (source in ('game')),
  context_id   uuid,                                   -- ойын бөлмесі (games.rooms.room_id)
  context_kind text check (context_kind is null or length(context_kind) <= 40),   -- ойын түрі
  lang         text not null default 'kk' check (lang in ('kk', 'ru', 'en')),     -- оқушы көрген тіл
  answer       jsonb check (answer is null or jsonb_typeof(answer) = 'object'),   -- код тексеретін жауап пішіні
  c            smallint check (c is null or c in (0, 1)),                         -- null — жауап жоқ (уақыт бітті)
  created_at   timestamptz not null default now()
);

create index practice_answers_question on examiner.practice_answers (question_id);
create index practice_answers_student on examiner.practice_answers (student_id, created_at desc);

-- Басқа examiner кестелері сияқты: RLS жоқ, қол жеткізу тек grant арқылы (examiner_svc).
revoke all on examiner.practice_answers from public, anon, authenticated;
grant select, insert on examiner.practice_answers to examiner_svc;

comment on table examiner.practice_answers is
  'D104: answers to exam-bank tasks given in games (practice). Item statistics only; never part of exam grades.';
