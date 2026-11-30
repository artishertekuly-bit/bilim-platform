-- D103: көптілділік. examiner.question_translations (D101) талап бойынша аударманың кэшіне айналады:
--   * (question_id, lang) — бір сұрақ бір тілге бір рет аударылады; қазақша түпнұсқа (examiner.questions) өзгермейді;
--   * тілдер: ru, en (kk — түпнұсқаның өзі);
--   * source: import — D101 файлынан ($0), llm — сессия, аралас тест не ойын бөлмесі ашылғанда жетпегені үшін
--     `translation` маршрутымен (app/translate.py); model мен prompt_version — қай аударма екенін білу үшін;
--   * MCQ-дан басқа форматтар да (matching, sequence, short_answer …): content — түпнұсқаның пішіні, тек мәтін
--     жолдары аударылған, id-лер бірдей. Сондықтан `options` массиві енді міндетті емес, тек `stem` міндетті.
-- examiner_svc-тің құқығы (select, insert, update) өзгермейді.

alter table examiner.question_translations
  drop constraint question_translations_lang_check,
  add constraint question_translations_lang_check check (lang in ('ru', 'en')),
  drop constraint question_translations_question_content_check,
  add constraint question_translations_question_content_check
    check (jsonb_typeof(question_content) = 'object' and length(btrim(question_content ->> 'stem')) > 0),
  add column source text not null default 'import' check (source in ('import', 'llm')),
  add column model text,
  add column prompt_version text,
  add column created_at timestamptz not null default now();

comment on table examiner.question_translations is
  'D101/D103: a translation of an examiner.questions row (Kazakh is the parent), cached per (question_id, lang). '
  'Same question_id, same option ids. source=import (D101 file) or llm (on demand, app/translate.py).';
