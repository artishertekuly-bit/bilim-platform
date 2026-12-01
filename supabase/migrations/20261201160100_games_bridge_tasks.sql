-- D104: көпір енді тесттен басқа код форматтарын да береді (аралас деңгейлі ойын). Бұрынғы examiner_mcq_* функциялары
-- өзгермейді (ескі бөлмелер). Бұл да тек оқиды, security definer, тек games_svc шақырады: games_svc-ке examiner
-- кестелеріне рұқсат берілмейді.
--   * content — клиентке баратын бөлік (Package.content): аудармасы болса — сол тілде (id-лер бірдей);
--   * key — код тексеретін кілт (ecd_evidence.code_check_target): тек сервер күйінде тұрады, клиентке бармайды;
--   * тек ойынға келетін, код тексеретін форматтар (3-деңгей мен ашық жауаптар жоқ).

create function games.examiner_task_items(p_ids uuid[], p_lang text)
returns table (question_id uuid, topic_id text, era text, subtopic text, level integer, format text, tier text,
               content jsonb, key jsonb, explanation text)
language sql
stable
security definer
set search_path = ''
as $$
  select q.question_id, q.topic_id, coalesce(t.era, q.era), coalesce(t.subtopic, q.subtopic), q.level::int,
         q.format::text, st.x_tier::text,
         case when q.format::text = 'mcq'
              then jsonb_build_object('stem', coalesce(t.question_content, q.question_content) -> 'stem',
                                      'options', coalesce(t.question_content, q.question_content) -> 'options')
              else coalesce(t.question_content, q.question_content) end,
         q.ecd_evidence -> 'code_check_target',
         coalesce(t.explanation, q.explanation)
  from examiner.questions q
  join examiner.question_state st on st.question_id = q.question_id
  left join examiner.question_translations t on t.question_id = q.question_id and t.lang = p_lang
  where q.question_id = any (p_ids) and st.status = 'active'
    and q.format::text in ('mcq', 'matching', 'sequence', 'error_step', 'true_false_fix', 'formula_builder', 'slider',
                           'priority')
$$;

revoke all on function games.examiner_task_items(uuid[], text) from public, anon, authenticated, service_role;
grant execute on function games.examiner_task_items(uuid[], text) to games_svc;

comment on function games.examiner_task_items(uuid[], text) is
  'D104: exam-bank tasks of code-graded formats for games (content in p_lang where translated, key server-side). '
  'Read-only bridge, games_svc only.';
