-- D100: Ойындар 3-кезең — «Тауер дефенс», «Шпион», «Бункер».
--
-- Жаңа кесте де, жаңа баған да жоқ: ойын күйі match_state.state-те (jsonb), term_card пен role_card кэші
-- games.generated_questions-та (format бағанының check-і оларды бұрыннан рұқсат етеді). Тек бөлменің ойын түрлерінің
-- тізімі кеңейеді.

alter table games.rooms drop constraint rooms_game_type_check;
alter table games.rooms add constraint rooms_game_type_check
  check (game_type in ('conquest', 'checkers', 'battleship', 'debate', 'baige', 'auction', 'fact_check', 'escape_room',
                       'tower_defense', 'spyfall', 'bunker'));
