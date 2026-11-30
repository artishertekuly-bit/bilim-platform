-- D101: translations of bank questions, 1-to-1 with the Kazakh row (Phase 2.5, RU first).
--   * The Kazakh text stays on examiner.questions; a translation is one row per (question_id, lang). There is no
--     second question: exposure, leases, fact_key diversity, grades and mastery stay on the one question_id.
--   * question_content has the parent's shape ({stem, options[{id, text}]}) with the same option ids, so the
--     answer key (ecd_evidence.code_check_target) and the per-item option shuffle serve both languages.
--   * No embedding: retrieval keeps the parent's content_embedding and also matches the translated metadata.
--   * Filled by `python -m app.examiner.bank.import_translations` (ON CONFLICT DO UPDATE, idempotent).

create table examiner.question_translations (
  question_id      uuid not null references examiner.questions (question_id) on delete cascade,
  lang             text not null check (lang ~ '^[a-z]{2}$' and lang <> 'kk'),
  question_content jsonb not null check (jsonb_typeof(question_content -> 'options') = 'array'
                                         and length(btrim(question_content ->> 'stem')) > 0),
  era              text,
  subtopic         text,
  period_label     text,
  explanation      text,
  verified_source  text,
  updated_at       timestamptz not null default now(),
  primary key (question_id, lang)
);

comment on table examiner.question_translations is
  'D101: a translation of an examiner.questions row (Kazakh is the parent). Same question_id, same option ids.';

grant select, insert, update on examiner.question_translations to examiner_svc;
