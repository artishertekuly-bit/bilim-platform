-- D103: көпірдің тілді нұсқасы. ru/en ойын бөлмесі сұрақты examiner.question_translations-тен алады (сол
-- question_id, сол нұсқа id-лері — кілт өзгермейді); аудармасы жоқ сұрақ қазақша беріледі. Бұл функция да тек оқиды,
-- security definer, тек games_svc шақырады (D68): games_svc-ке examiner кестелеріне рұқсат берілмейді.
-- kk бөлмелері бұрынғы 1-аргументті games.examiner_mcq_items(uuid[]) функциясын қолданады — өзгеріссіз.

create function games.examiner_mcq_items(p_ids uuid[], p_lang text)
returns table (question_id uuid, topic_id text, era text, subtopic text, tier text, content jsonb, correct_option_id text)
language sql
stable
security definer
set search_path = ''
as $$
  select q.question_id, q.topic_id, coalesce(t.era, q.era), coalesce(t.subtopic, q.subtopic), st.x_tier::text,
         jsonb_build_object('stem', coalesce(t.question_content, q.question_content) -> 'stem',
                            'options', coalesce(t.question_content, q.question_content) -> 'options'),
         q.ecd_evidence -> 'code_check_target' ->> 'correct_option_id'
  from examiner.questions q
  join examiner.question_state st on st.question_id = q.question_id
  left join examiner.question_translations t on t.question_id = q.question_id and t.lang = p_lang
  where q.question_id = any (p_ids) and q.format::text = 'mcq' and st.status = 'active'
$$;

revoke all on function games.examiner_mcq_items(uuid[], text) from public, anon, authenticated, service_role;
grant execute on function games.examiner_mcq_items(uuid[], text) to games_svc;

comment on function games.examiner_mcq_items(uuid[], text) is
  'D103: examiner_mcq_items with the question translation for p_lang (ru|en), Kazakh where none. Read-only bridge, games_svc only.';
