-- D104: тапсырма оны құрған адамның тілінде генерацияланады (ойын бөлмесін ашқан не емтихан тапсырушы). Оқулық
-- қазақша, сондықтан support_quote (дәлел) қазақша қалады; оқушыға көрінетін мәтін — examiner.questions.lang тілінде.
-- Басқа тілдер — сол тапсырманың аудармасы (examiner.question_translations, id-лер мен кілт бірдей): енді kk та
-- аударма бола алады (ru/en-де құрылған тапсырманың қазақшасы). Бұрынғы тапсырмалардың бәрі — kk.

alter table examiner.questions
  add column lang text not null default 'kk' check (lang in ('kk', 'ru', 'en'));

alter table examiner.question_translations
  drop constraint question_translations_lang_check,
  add constraint question_translations_lang_check check (lang in ('kk', 'ru', 'en'));

comment on column examiner.questions.lang is
  'D104: the language the task was generated in (the requester''s); translations hold the other languages.';
