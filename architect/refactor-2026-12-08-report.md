# Refactor report — 2026-12-08 (gateway, subject-neutral judge, English prompts, T10/T8, teacher analytics)

Nothing is committed. No live paid OpenAI call was made: all LLM paths in tests use fake providers. The live database was
only **read** (Supabase project `xhkrvkwyvwvncywglrnv`); no migration was created or applied.

## Files by task

**Task 1: `learning_analysis` through `llm_gateway`**
- `backend/app/llm_gateway/contracts.py`: `Task.LEARNING_ANALYSIS`, priority `INTERACTIVE`.
- `backend/config/llm_gateway.json`: route `learning_analysis` (small, sync, `max_output_tokens` 1500, `timeout_s` 30,
  `prompt_cache` true, `reasoning_effort` none). The dead variants `game_mcq`, `game_topic_mcq` and `game_debate` are
  removed: before removal, grep found references only in docs.
- `backend/app/services/learning_analysis_llm.py`: rewritten on `get_gateway().complete(...)`. There is no raw OpenAI
  client any more; budget, retries and metrics come from the gateway. The public API is unchanged.
- `backend/app/ai_engine.py` and `backend/app/main.py`: DEPRECATED notice on the legacy `/api/ai/*`. It still works.
  A test confirms that no v2 module imports `ai_engine`.
- `backend/app/llm_gateway/budget.py`: comment only.
- Tests: `tests/test_learning_analysis_gateway.py` (new) and `tests/test_security_hardening.py` (`LegacyEngineIsolationTests`).

**Task 2: subject-neutral judge, unified grader language rules**
- `backend/app/games/judge.py`: «тарих пәні» is gone. The subject is now whatever the statement and the `<textbook>`
  excerpt are about.
- `backend/app/examiner/session/ai_grader.py`: one English rubric. `reason` is always in Kazakh and
  `evidence_quotes` are copied VERBATIM from the answer. The explanation system prompt is now one static text, and the
  language goes in a `<reply_language>` note in the user message.

**Task 3: static prompts in English (version `2026-12-08.1`)**
- `backend/app/tone.py`: `STUDENT_ADDRESS`, `TEACHER_ADDRESS` and `TONE_POLICY_EN`. These are English rules with
  «сен»/«сіз» quoted. The Kazakh constants are kept for the generation templates.
- Rewritten prompts:
  - `tutor/prompts.py` and `tutor/service.py` (`REMEDIATION_NOTE`)
  - `examiner/session/ai_grader.py`, `dialog.py` and `input_filter.py`
  - `examiner/bank/concepts.py` and `checks.py` (solver)
  - `games/judge.py`
  - `services/learning_analysis_prompt.py`
- The generation `templates/*.md` stay in Kazakh, as you chose.
- Invariants are pinned by `tests/test_prompt_invariants.py` (new):
  - Kazakh stays the default reply language, and `<reply_language>` / `LANGUAGE_RULES` override it.
  - The static system prompt is byte-identical across languages.
  - These strings are preserved verbatim: `NOT_IN_DATABASE`, `[DIALOG_END]`, `[[VISUAL:<id>]]`, the `wrap_untrusted`
    tags and the JSON keys.
  - The concept types keep their Kazakh values.
- `concepts.py` has a new `CONCEPT_CACHE_EPOCH` (pinned to the old version). Without it, the version bump would
  invalidate the concept cache and trigger a paid re-extraction.

**Task 4: T10 weekly, T8 off by default**
- `backend/app/examiner/bank/item_stats.py`: new `scheduler_loop` and `run_scheduled`.
  - Schedule: Sunday 02:00–06:00 UTC+5, `--write --review`.
  - Idempotent: inside one transaction it takes `pg_try_advisory_xact_lock`, then checks `max(item_stats.computed_at)`
    and skips if the last run is under 6 days old.
  - Catch-up: if the last run is 8 days old or more, it runs at any hour.
  - Off switch: `T10_SCHEDULER=0`. LLM cost is $0.
- `backend/app/main.py`: the lifespan starts the loop when `EXAMINER_DATABASE_URL` is set.
- `backend/app/examiner/session/api.py`: `get_pool()`.
- `backend/app/examiner/session/regrade.py`:
  - `T8_REGRADE_ENABLED` defaults to 0. While it is 0, even `--run` stays a dry-run at $0.
  - `T8_MAX_WEEKLY_REGRADES` defaults to 15.
  - The effective cap is `min(daily 50, weekly 15)`.
- Docs:
  - `architect/v2/bagalau-zhuiesi.md`: the T10 decision table is reconciled with the code, and the env vars and cron
    command are documented.
  - `architect/v2/README.md` (D107).
  - `architect/v2/geimifikatsiya.md`: the removed variants.
  - `architect/zhuie-auditi.md`: migrations and grants, and findings #4, #6, #7 and #8.

**Task 5: Teacher Analytics UI**
- `src/components/teacher/ClassInsights.tsx` (new): three sub-views — Topics heatmap, Misconceptions and Wrong options.
  - Each view has loading, error-with-retry and empty states. The empty state reads «Деректер әлі жеткіліксіз».
  - `kazakh6.md#§10` is shown as «§10 · <textbook title>».
- `src/components/teacher/ClassAnalytics.tsx`: a third tab «Аналитика», shown only to `role === 'teacher'`.
  - The route is already `TEACHER_ROLES` and the backend answers 403 to anyone else.
  - The component checks the role again itself.
- `src/lib/examiner-api.ts`: DTO types that mirror `dto.py`, plus three client methods.
- `src/i18n/messages/teacher.ts`: 24 keys in kk, ru and en. Kazakh is the default and teachers are addressed with «сіз».

## Token savings (static system text, before → after)

Estimates: 2.5 chars/token for Cyrillic, 4 chars/token for Latin (the gateway's own estimate). No tokenizer was
downloaded.

| Prompt | Before | After | Change |
|---|---:|---:|---:|
| learning_analysis · creator | 2453 | 1254 | −49% |
| learning_analysis · course_advisor | 2418 | 1195 | −51% |
| learning_analysis · teacher_student | 2300 | 1158 | −50% |
| learning_analysis · teacher_course | 2271 | 1168 | −49% |
| learning_analysis · student_tracker | 2245 | 1128 | −50% |
| tutor SYSTEM | 2152 | 1688 | −22% (kept ≥ 1024 so the prefix cache still applies) |
| concepts | 473 | 352 | −26% |
| grading rubric | 360 | 293 | −19% |
| dialog · socratic | 350 | 279 | −20% |
| judge | 336 | 313 | −7% |
| dialog · teach_ai | 294 | 246 | −16% |
| moderation | 186 | 162 | −13% |
| tutor notes | 161 | 132 | −18% |
| explanation | 154 | 155 | ±0 (now one text for all languages: better cache reuse) |
| HYBRID_NOTES | 133 | 109 | −18% |
| solver | 111 | 85 | −23% |

The 30–50% target is met only for learning analysis, which is the largest prompt family. Most of the small prompts
gain 10–25%, because they carry quoted Kazakh terms, JSON keys and verbatim markers that must stay. The tutor
prompt was deliberately kept above 1024 tokens for OpenAI prefix caching, as you chose.

## Live schema check (read-only)

- The 4 migrations are present: `item_stats`, `regrade_log`, `student_evidence_events`, `profiles.grade` and its
  check, the `question_state` check that allows `review`, and the policies.
- Grants match the guarded queries:
  - `examiner_svc`: CRUD on `item_stats`; select/insert on `regrade_log`; select/insert/update on `question_state`;
    select/insert/update on `answer_vectors`; select/insert on the ledger.
  - `tutor_svc`: select/insert on the ledger.
  - `games_svc`: no ledger grant, by design. Games write evidence through examiner practice.
  - `authenticated` cannot read the ledger.
- **Gap:** `examiner.subject_level_latest` on the live database still has `where s.status = 'completed'`. The view part
  of `20261202200000` is not applied, so abandoned-session results do not count toward a level. Right now the live
  data has 0 abandoned sessions with results.
  - None of the 4 versions is recorded in `supabase_migrations.schema_migrations`.
  - No new migration is needed: re-applying the view statement of the existing idempotent migration fixes it.
  - Not done; this waits for your approval.

## Tests and build

- Backend: `python -m unittest discover -s tests -t .` → **828 tests OK** (806 before the new tests).
- Frontend:
  - `npx tsc --noEmit -p tsconfig.app.json` → exit 0.
  - `npm run build` → built OK. It shows the existing >500 kB chunk warning for `NomadScene3D`.
  - `npx vitest run` → 90/90 OK.
  - `eslint` on the changed files → clean.
- The UI was not checked in a browser: it needs a signed-in teacher account on the live backend.

### Assertions changed, and why

Most changed assertions checked the old **Kazakh wording** of a static prompt. They now check the same rule in its
English wording; the rule itself is unchanged:
- `test_examiner_ai_grading`: final-turn note.
- `test_examiner_cues`: hybrid notes and checkpoint.
- `test_examiner_bank`: solver and address rule.
- `test_examiner_multilingual`: the explanation is now one static text plus a language note.
- `test_tutor_context`, `test_tutor_reply_format`, `test_tutor_service` and `test_tutor_visuals`: tutor phrases. The
  length threshold went from 4000 to 5000 characters, and the prompt is 6,550 characters.
- `test_tone_policy`: the English tone constants, and it now also covers the judge.

Two assertions were not about wording:
- `test_wave2_grounding.ItemStatsTests`: the working copy already had an uncommitted `R_MIN_REST = 4` in
  `item_stats.py`, so `r` is computed only from sessions with at least 4 other items. The test's 3-item sessions
  therefore gave `r = None`. The test now passes `min_rest=2` and also asserts the default behaviour.
- `test_wave3_ledger.test_remediation_sql_window_and_sources`: the working copy already had an uncommitted change in
  `evidence.py` that caps a game's clearing weight at 0.75 (`GAME_CLEAR_CAP`). The test now asserts that SQL.

### Not part of this refactor

These files already have uncommitted changes in the working copy; I did not touch them:
- `backend/app/evidence.py`, `examiner/session/review.py`, `examiner/session/scoring.py`
- `architect/v2/lightrag_personarag.md`
- `src/i18n/messages/exam.ts`, `src/pages/exam/ExamResultPage.tsx`
- `backend/tests/test_audit_math_fixes.py`

Also left untouched, as required: on-demand generation (`generation_fast` / `preparing`), import scripts and
`gold_sample` grading. Changing the grading prompt version means gold-sample agreement should be tracked per
`prompt_version` from now on.
