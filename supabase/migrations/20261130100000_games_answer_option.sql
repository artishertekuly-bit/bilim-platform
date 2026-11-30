-- D102: «Пәндер» — ойын мен емтиханның біріңғай сұрақ көзі (architect/v2/pander-beti.md).
-- Ойын журналы оқушы таңдаған нұсқаны да сақтайды: типтік қателер (қай алдағыш жиі таңдалады) және эталон
-- бағалау (ai_examiner.md, Harvester) емтихан жауаптарымен бір question_id бойынша біріктіріледі.
-- Бұрын тек correct (true/false) жазылатын: қате нұсқаның өзі жоғалатын.
-- games_svc-тің кестеге құқығы кесте деңгейінде (20261125090000_games_step8.sql), жаңа баған соған кіреді.

alter table games.game_answer_log
  add column option_id text check (option_id is null or length(option_id) between 1 and 8);

comment on column games.game_answer_log.option_id is
  'D102: оқушы дұрыс деп таңдаған нұсқаның id-і (тест — жауап нұсқасы; «Сенемін — Сенбеймін» — сенген тұжырымның не '
  'таңдаған түзетудің нұсқасы). Сұрақ тек көрсетілсе не жауап берілмесе — null.';
