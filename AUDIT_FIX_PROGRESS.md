# Audit fix progress (D107)

Source: the pedagogical / psychometric audit of 2026-12-02 (overall 4/10). Waves are executed one at a time;
each ends with tests, this file and a local commit.

## Wave 1 — Pedagogical shield & anti-gaming (0 LLM cost) — done

### 1.1 Tutor state machine — `backend/app/tutor/engine.py`, `backend/app/tutor/service.py`
| Rule | Change | Test |
|---|---|---|
| UNSEEN cap | `_open_row`: initial mastery ≤ `UNSEEN_CAP = 0.60` (was 0.45 + 0.30 = 0.75 = MASTERED in one turn) | `test_tutor_engine.ExposureTests.test_deep_claim_on_new_node` |
| Spaced review gate | `update_node`: `review_count` grows only if ≥ `REVIEW_SPACING = 20h` since the node's last interaction (no separate "last successful review" column exists; last interaction is the conservative proxy, no migration) | `UpdateTests.test_review_count_grows_only_after_20_hours`, `test_full_argument_grows` |
| EXPOSED retrieval first | EXPOSED + PASSIVE_ASK/BROAD → scenario `7` (recall scaffold); conversation state keeps `recall = focal`; next turn with a stuck signal (GAP / passive ask, no own claim) → `3A` direct explanation. Exception: node touched < `RECALL_MIN_GAP = 1h` ago (just taught in this conversation) → `3A` at once | `RouteTests.test_exposed_and_developing`, `test_second_stuck_signal_after_recall_gets_direct_answer` |
| MASTERED lookup | MASTERED + FACT_LOOKUP (no own claim) → `11` instead of `8` | `RouteTests.test_mastered` |

### 1.2 Examiner — `backend/app/examiner/`
| Rule | Change | Test |
|---|---|---|
| No explanations mid-exam | `service.explanation()` → 403 `EXPLANATION_AFTER_EXAM` while a level session is active (`explanation_visible`); answers return `explanation: "none"` in level mode; explanations are still generated and now listed on the result page (`ResultItemSummary.explanation`, `ExamResultPage`). Mixed practice tests (D97) keep immediate feedback | `test_examiner_integrity.ExplanationVisibilityTests`, `test_examiner_hybrid_retrieval.ExplanationReuseTests` |
| Abandon ≠ free retry | `ExaminerService._score_abandoned` (explicit abandon + idle abandon): a level session with ≥ 1 answered X1/X2 item gets a `session_results` row, unanswered items = 0 (`scoring.abandoned_level_score`); profile queries use `SCORED_STATUSES`; `review.recompute_session_result` handles abandoned sessions | `AbandonedScoringTests` |
| Migration | `supabase/migrations/20261202200000_examiner_abandoned_results.sql`: `subject_level_latest` counts completed + abandoned results; deterministic backfill of `sessions.book` to the modal textbook. **Not applied** (Supabase write needs approval) | `test_profiles_and_view_count_abandoned_results` |
| Textbook attribution | `MODAL_BOOK` runs after the initial `_add_items`: session book = majority textbook of its X1/X2 items (`topic_id` prefix); `_last_results` no longer filters subject scope by the first textbook | `ModalTextbookTests` |
| Feynman length | `grading.feynman_too_short`: answer below `min_words` → 400 `FEYNMAN_TOO_SHORT` before moderation and grading (no tokens) | `FeynmanLengthTests` |
| L4 composition | `planner.COMPOSITION[4] = {case_study: 1, priority: 2}` (spec §2.3) | `test_examiner_session.CompositionTests` |
| P3 weights | `scoring.P3_WEIGHT_D = 0.55`, `P3_WEIGHT_A = 0.45`: one D point moves P3 by 6.875 instead of 8.75 | `ScoringTests.test_level3_weighted_formula_and_d37` |

### 1.3 Games — `backend/app/games/engines/`
| Rule | Change | Test |
|---|---|---|
| Fact check | `truth_plan` = independent Bernoulli(0.5); `MAX_STREAK` and plan balancing (`follow_plan`) removed; wrong verdict = `−WRONG_PENALTY (100)` → random EV ≈ −9, always-believe EV = 0. UI shows negative points and the penalty rule | `test_games_phase2.FactCheckTests.test_truth_plan_is_independent_bernoulli`, `test_random_verdicts_do_not_pay` |
| Tower defense | wrong answer −`COIN_WRONG (20)` coins (floor 0): guess EV = −2.5 | `test_games_phase3…test_random_guessing_has_no_positive_expected_value` |
| Escape room | consecutive errors 10 → 20 → 40 s (`PENALTY_STEPS`), reset after a correct answer | `test_consecutive_errors_escalate_and_a_correct_answer_resets` |
| X3 15% | already implemented in `examiner/session/tasks.py` (`DEFAULT_TIER_WEIGHTS`, used by every question game via `assemble_tasks`); `games.examiner_mcq_pool` (X1/X2) only feeds Spyfall/Bunker term cards. No code change | `test_examiner_integrity.GameX3QuotaTests`, `test_examiner_game_tasks` |

### 1.4 Tone policy — done (decision 2026-12-07: «сен» for the whole student interface)
| Area | Change | Test |
|---|---|---|
| Shared policy | `backend/app/tone.py`: `TONE_POLICY`, `STUDENT_ADDRESS_KK` («сен»), `TEACHER_ADDRESS_KK` («сіз») | `test_tone_policy.TonePolicyTests` |
| LLM prompts | tutor `_RULES` (prompt 2026-12-07.1), examiner dialog (socratic, teach_ai; 2026-12-07.1), wrong-answer explanation (2026-12-07.1), learning-analysis shared rules (student modes «сен», teacher modes «сіз») use the constants | `test_llm_prompts_share_the_student_rule` |
| Generation templates | `system.md` and all 12 format templates: «сіз» rule and example stems → «сен»; versions 2026-12-07.1 | `test_generation_templates_address_the_student_with_sen`, `test_examiner_bank…sen_tone` |
| Backend student messages | examiner (`service.py`, `messages.py`, `input_filter.py`), games (`messages.py`, `service.py`, `errors.py`, `queries.py`, `provider.py`, engines), tutor `errors.py`, `i18n_messages.py` keys, student fallbacks in `learning_analysis_service.py` — phrase-level, registry keys kept equal to raise sites | `test_student_facing_backend_messages_use_sen`, `test_games_multilingual` |
| Frontend kk copy | `exam.ts` (30), `games.ts` (88), `tutor.ts` (6), `lab.ts` (5), `social.ts` (student chat footer, lessons), `common.ts` (join class) | vitest (see verification) |
| Kept «сіз» | teacher/admin/parent screens, the teacher host mode of games (`games.host.*`), shared auth/account/error screens (also used by teachers), teacher fallbacks in learning analysis | — |
| Known gap | existing bank questions keep their «сіз» stems (packages are immutable, Т4); new questions are «сен». ru/en copy unchanged (policy is Kazakh) | — |

Also fixed: `exam.abandonText` (kk/ru/en) said an abandoned session gives no points — false since 1.2; fact check and tower defense rule notes now mention the penalties.

### Verification
- Backend: `cd backend; python -m unittest discover -s tests` → 752 tests OK (1.1–1.3), 756 OK after 1.4.
- Frontend: `npm run typecheck` OK; eslint on touched files OK; `npx vitest run src/components/games/Phase2Views.test.tsx src/pages/exam` → 17 tests OK.

## Wave 2 — Evidence-grounded LLM boundary, grade adaptation, psychometrics — pending
## Wave 3 — Evidence ledger & closed loop — pending
## Wave 4 — Spec sync & final verification — pending
