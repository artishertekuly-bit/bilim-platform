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

## Wave 2 — Evidence-grounded LLM boundary, grade adaptation, psychometrics — done

### 2.1 Textbook-grounded tagging — `backend/app/tutor/tags.py`, `tutor/service.py`
| Change | Test |
|---|---|
| `canonical_fact(description, name, type)`: first sentences of the node description, ≤ 200 chars, no LLM, no backfill (fallback: name + type); every candidate line carries `— fact: …` | `test_wave2_grounding.CanonicalFactTests` |
| Tagger prompt (tutor.tags 2026-12-07.1): MISC only on explicit contradiction of the focal fact; FULL / ANALYZE / EVALUATE need explicit causal reasoning agreeing with the fact; vague claims cap at ECHO / REMEMBER | `test_tagger_sees_the_fact_and_the_grounding_rules` |

### 2.2 Grade adaptation
| Change | Test |
|---|---|
| There was no student grade anywhere. Migration `20261207090000_profiles_grade.sql`: `profiles.grade` (1–11, nullable) + read grants for tutor_svc / examiner_svc. **Not applied** | — |
| `backend/app/student_grade.py`: tolerant `student_grade()` (missing column / role → None), `grade_band()` | `GradeAdaptationTests.test_bands`, `test_missing_column_or_role_gives_no_grade` |
| Tutor: `<audience>` band rule (5–6 / 7–9 / 10–11, never named to the student) from the student's grade, else the focal node's textbook grade; grade cached 10 min per student (one query, not per turn) | `test_tutor_reply_gets_an_audience_note…`, `test_tutor_service` (query list) |
| Examiner: whole-subject level sessions keep textbooks ≤ the student's grade (`resolve_subject(max_grade=)`); `StartSessionRequest.all_grades` bypasses; a written topic is the learner's choice and is not filtered; old request hashes unchanged | `test_whole_subject_exam_keeps_textbooks_up_to_the_grade`, `test_examiner_translations` |
| Settings: students pick their grade (`GradeField`, `profile-api.fetchGrade/updateGrade`), read separately so login never depends on the new column | typecheck |

### 2.3 Grader and L2 rubric
| Change | Test |
|---|---|
| `_grading_messages` (rubric + second grader 2026-12-07.1): keyword stuffing caps at 1; length/filler ignored; reference is not the only valid phrasing; T9 quote check unchanged | `GraderRulesTests.test_anti_gaming_rules_in_the_grader` |
| `true_false_fix.md` 2026-12-07.2: a = 2 needs the applied rule / cause / mechanism (bagalau §2.2), a = 1 = correct fix without reason; stem asks for the reason; UI hint updated | `test_level2_true_false_top_anchor_needs_the_rule` |

### 2.4 Psychometrics
| Change | Test |
|---|---|
| `scoring.wilson_interval`, `mastery_confirmed`: «mastered» only when the 95% Wilson lower bound ≥ threshold or P ≥ threshold in a second independent session (`review.prior_mastery`); `p_low/p_high` in `SessionResult`; result page shows the interval and «confirm with one more session» | `WilsonTests`, `test_examiner_session.ScoringTests.test_p_and_mastery` |
| Т10 `examiner/bank/item_stats.py`: p and point-biserial r per item (completed + abandoned sessions, X1/X2), flags n ≥ 30 with r < 0.15, p < 0.15 or p > 0.95; dry-run default, `--write` → `examiner.item_stats`, `--review` → `question_state.status = 'review'` | `ItemStatsTests` |
| Т8 `examiner/session/regrade.py`: samples 3% of hash/vector-cached grades from the last 7 days, second grader, `examiner.regrade_log`, two drifts on a question in 30 days → its verified clusters `suspended`; grades unchanged (Т4); hard cap `T8_MAX_DAILY_REGRADES` (default 50); dry-run default, paid calls only with `--run`; not scheduled automatically | `RegradeTests` |
| Migration `20261207091000_examiner_item_stats_regrade_log.sql` (item_stats, regrade_log). **Not applied** | — |

Notes: a 10-item session can no longer give «mastered» on its own (100% → lower bound 72%); mixed practice tests are not grade-filtered yet (their MCQs sample the whole subject bank).

### Verification (Wave 2)
- Backend: `cd backend; python -m unittest discover -s tests` → 771 tests OK.
- Frontend: `npm run typecheck` OK; eslint on touched files OK; `npx vitest run src/pages/exam src/pages/account` → 7 OK (no account page tests exist).

## Wave 3 — Evidence ledger & closed loop — done

### 3.1 One mastery scale — `backend/app/mastery_scale.py` (new)
| Change | Test |
|---|---|
| Level thresholds (80/85/75/75), score bands (<50 / <65 / <80 / stable), pass 70%, tutor M cutoffs (0.30 / 0.75) and evidence weights now live in one module; `composition.THRESHOLDS`, `learning_analysis_context._score_band/_is_passed_attempt`, `tutor.engine.EXPOSED_MAX/MASTERED_MIN` read it. Values unchanged | `test_wave3_ledger.MasteryScaleTests` |

### 3.2 Evidence ledger — `backend/app/evidence.py` (new)
| Change | Test |
|---|---|
| Migration `20261207100000_student_evidence_events.sql`: `public.student_evidence_events` (student_id, node_id = textbook § `topic_id`, textbook_id, source tutor/exam/game, is_correct, weight, error_type, item_id, session_id), 3 indexes + unique (source, session_id, item_id), RLS, revoke from anon/authenticated, select/insert for tutor_svc / examiner_svc. Core Supabase DB. **Not applied** | `MigrationTests` |
| Weights: exam 1.00, tutor 0.70, game 0.25. Every write runs in a savepoint and is skipped silently while the table / grant is missing — grading and tutor turns never fail on it | `EvidenceWriterTests` |
| Exam: `_complete` and `_score_abandoned` call `record_exam_session` — one event per graded X1/X2 item (effective grade, s ≥ 3 = correct, `EXAM_WRONG`), X3 excluded, idempotent | `test_exam_session_sql`, `test_examiner_mixed` |
| Games: `practice.record_practice` writes answered bank items (`GAME_WRONG`) to the ledger only — never `answer_log` / `session_results` (D3) | `GamePracticeTests`, `test_examiner_practice` |
| Tutor: a turn is evidence only when it tags GAP/MISC (incorrect) or an ACTIVE_CLAIM with ECHO/FULL depth (correct); passive questions and paste-suspect turns write nothing | `tutor_evidence` rules, `test_student_error_is_written_to_the_ledger`, `test_passive_question_is_not_evidence` |

### 3.3 Closed loop in the tutor — `backend/app/tutor/service.py`, `TutorPage.tsx`
| Change | Test |
|---|---|
| `remediation_topics`: § where exam + game failures outweigh successes in the last 14 days (tutor's own evidence is not read back); cached 10 min per student with the grade (one query on the first turn) | `ClosedLoopTests`, `TURN_QUERIES` |
| Focal node in that list → route gets one extra fail-streak step (tree untouched) and the reply prompt gets `REMEDIATION_NOTE` (check understanding with one question, do not mention the exam/game) | `test_recent_exam_failure_adds_remediation_note`, `test_no_remediation_note_without_ledger_failures` |
| `GET /tutor/conversations/current` returns `review_topics` (§ titles from `corpus.paragraphs` on the RAG DB; unknown titles hidden). The tutor page shows them as chips above the input until the student sends a message; a click asks to review that § (`tutor.reviewTitle`, `tutor.reviewAsk`, kk/ru/en) | `test_conversation_offers_review_topics`, typecheck |

### 3.4 Teacher analytics — `backend/app/examiner/session/analytics.py`, `api.py`
| Change | Test |
|---|---|
| `GET /teacher/classes/{id}/heatmap`: per § students, events, failures, weighted correct rate, weakest first (ledger, 60 days) | `TeacherAnalyticsTests.test_heatmap_weakest_first` |
| `GET …/misconceptions`: § × error type clusters with student counts and up to 3 exam question stems | `test_misconceptions_and_distractors` |
| `GET …/distractors`: most picked wrong MCQ options from the exam `answer_log` | same |
| SQL only, no LLM; teacher-owned class check (404 otherwise); empty lists while the ledger is missing | `test_heatmap_without_ledger_is_empty`, `test_analytics_sql_is_bounded` |

Open items:
- Teacher analytics have endpoints only — no frontend UI yet.
- Game events have no item_id, so a replayed room can add duplicate game events (weight 0.25, ledger only).
- Students who already have exam history get no ledger events until their next exam (no backfill, by protocol).

### Verification (Wave 3)
- Backend: `cd backend; python -m unittest discover -s tests` → 794 tests OK (new `test_wave3_ledger.py`: 18).
- Frontend: `tsc -p tsconfig.app.json --noEmit` OK; eslint on TutorPage / tutor-api / tutor.ts OK; `npx vitest run src/pages` → 12 OK.

## Wave 4 — Spec sync & final verification — done

### 4.1 Specs synced with code (`architect/v2/`)
| Document | Updated |
|---|---|
| `bagalau-zhuiesi.md` | §2.2 L2 anchor (`a = 2` needs rule / cause / mechanism); §2.3 session sizes L1 15 / L2 10 / L3 A×8 (30 s) + D×2 / L4 3, minutes 15 / 15 / 16 / 25; §4.2 `P3 = 0.55·D + 0.45·A` and why; §4.3 abandoned sessions scored (unanswered = 0), modal textbook, Wilson 95% lower bound or second session, shared `mastery_scale`; Т8 and Т10 implementation status (dry-run default, caps, not scheduled) |
| `lightrag_personarag.md` | §3.2 UNSEEN cap 0.60; §3.4 20 h `review_count` gate; §5.1 EXPOSED retrieval first, MASTERED fact lookup → 11, ledger fail-streak; new §7.4 `canonical_fact` tagging, grade `<audience>`, tone; new §8 evidence ledger, tutor remediation, teacher analytics (open risks → §9) |
| `geimifikatsiya.md` | §1 games read from the exam bank, D3 isolation, ledger only; §3 current rule (50/35/15 levels, 40/45/15 tiers, `student_item_exposure`, `practice_answers`), D45 kept as history; §6 analytics wording; §10.5 anti-guessing (Bernoulli + −100, −20 coins, 10 → 20 → 40 s) and «сен» |
| `README.md` | Boundary exception (ledger); games bullet; D36, D45, D62 marked superseded with current values; new D107 row (all four waves, migrations, doc pointers) |
| `ai_examiner.md`, `api-kelisimderi.md` | Abandoned-session rule (D36 → D107); explanation 403 `EXPLANATION_AFTER_EXAM`; `review_topics`; `/heatmap`, `/misconceptions`, `/distractors` |
| `backend/app/examiner/bank/templates/system.md` | Already «сен» since Wave 1.4 — no change |

`backend/tests/test_spec_sync.py` (12 tests) reads the code constants (composition, minutes, P3 weights, thresholds, Wilson z, T8 cap/rate/window, T10 n/r/p, UNSEEN cap, review spacing, tutor cutoffs, evidence weights, remediation days, game tier/level weights, game penalties) and fails when a spec no longer states the same value.

### 4.2 Final verification — the 15 audit findings (audit §6)
| # | Finding | File(s) changed | Test(s) | Status |
|---|---|---|---|---|
| 1 | One answer makes a new node MASTERED | `tutor/engine.py` (`UNSEEN_CAP`) | `test_tutor_engine…test_deep_claim_on_new_node` | ✅ |
| 2 | `review_count` grows without spacing | `tutor/engine.py` (`REVIEW_SPACING`) | `test_review_count_grows_only_after_20_hours` | ✅ |
| 3 | MASTERED fact lookup refused (scenario 8); EXPOSED answered without recall | `tutor/engine.py`, `tutor/service.py` | `RouteTests.test_mastered`, `test_second_stuck_signal_after_recall_gets_direct_answer` | ✅ |
| 4 | Tagger decides MISC / Bloom without the textbook | `tutor/tags.py`, `tutor/service.py` | `CanonicalFactTests`, `test_tagger_sees_the_fact_and_the_grounding_rules` | ✅ |
| 5 | Grader rewards keyword lists / length; `min_words` unchecked | `examiner/session/ai_grader.py`, `grading.py`, `service.py` | `GraderRulesTests`, `FeynmanLengthTests` | ✅ |
| 6 | Explanations open mid-exam | `examiner/session/service.py`, `ExamResultPage` | `ExplanationVisibilityTests` | ✅ |
| 7 | Random answers pay off in games | `games/engines/fact_check.py`, `tower_defense.py`, `escape_room.py` | `test_truth_plan_is_independent_bernoulli`, `test_random_verdicts_do_not_pay`, `test_random_guessing_has_no_positive_expected_value`, `test_consecutive_errors_escalate_and_a_correct_answer_resets` | ✅ (Bunker / Spy verbal scoring not in scope) |
| 8 | «сен» / «сіз» conflict; stale specs (sizes, D62, games) | `app/tone.py`, prompts, templates, kk copy; `architect/v2/*` | `TonePolicyTests`, `test_spec_sync` | ✅ |
| 9 | Abandon-and-retry inflates P; session booked to the first textbook | `examiner/session/service.py`, `scoring.py`, `review.py`; migration `20261202200000` | `AbandonedScoringTests`, `ModalTextbookTests` | ✅ (migration not applied) |
| 10 | No item statistics (Т10) | `examiner/bank/item_stats.py`; migration `20261207091000` | `ItemStatsTests` | ✅ (manual run, not scheduled; migration not applied) |
| 11 | No grade adaptation (tutor, exam pool) | `student_grade.py`, `tutor/prompts.py`, `examiner/session/service.py`, settings `GradeField`; migration `20261207090000` | `GradeAdaptationTests`, `test_whole_subject_exam_keeps_textbooks_up_to_the_grade` | ✅ (migration not applied; students must set a grade) |
| 12 | «Mastered» from one short session | `examiner/session/scoring.py`, `review.py`, result page | `WilsonTests`, `ScoringTests.test_p_and_mastery` | ✅ |
| 13 | Four mastery scales, open learning loop | `mastery_scale.py`, `evidence.py`, examiner/tutor/practice writers; migration `20261207100000` | `ClosedLoopTests`, `test_recent_exam_failure_adds_remediation_note`, `test_conversation_offers_review_topics` | ⚠️ Partial: weighted ledger + remediation, no per-node BKT/Elo model |
| 14 | Teacher sees only P1–P4 / F | `examiner/session/analytics.py`, `api.py`, `dto.py` | `TeacherAnalyticsTests` | ⚠️ Partial: endpoints only, no teacher UI |
| 15 | Level 2 «Қолдану» tests recall, not transfer | `templates/true_false_fix.md` (2026-12-07.2), bagalau §2.2 | `test_level2_true_false_top_anchor_needs_the_rule` | ⚠️ Partial: top anchor requires the rule; the other L2 formats (sequence, error step) are not redesigned |

Also closed during the waves: L4 = 3 tasks (`CompositionTests`), P3 0.55 / 0.45 (`test_level3_weighted_formula_and_d37`), X3 15% in games (`GameX3QuotaTests`), Т8 cache regrade with a hard cap (`RegradeTests`).

### Not done / needs approval
- Four migrations are files only: `20261202200000`, `20261207090000`, `20261207091000`, `20261207100000` — applying them to Supabase needs explicit approval. Until then the new paths stay silent (guarded).
- Т8 / Т10 jobs are not scheduled; Т8 paid runs need `--run` and approval.
- Partial items 13–15 above.

### Verification (Wave 4)
- Backend: `cd backend; python -m unittest discover -s tests` → 806 tests OK (new `test_spec_sync.py`: 12). No LLM calls, $0.
- Frontend: not touched in Wave 4.
