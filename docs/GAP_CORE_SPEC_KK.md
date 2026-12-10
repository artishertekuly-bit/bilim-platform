# GAP-Core + Domain Packs: тьютор архитектурасының спецификациясы

Мәртебесі: бекітілді (2026-12-10). Іске асыру: Phase A → B → C, әрқайсысы бір жергілікті коммит.

## 0. Шектеулер (өзгермейді)

- Бір қадамда ≤ 2 генерация шақыруы: 1 тег/диагностика (кіші модель) + Python контроллері + 1 жауап (stream).
  Эмбеддинг (1 шақыру) генерация емес. Ескерту: ru/en-да сұрау аудармасы (`translate.py`) — бүгінгі 3-шақыру;
  бұл спецификация оны өзгертпейді, бөлек шешіледі.
- SSE ағыны, $5/тәулік пилот бюджеті, FastAPI + Supabase + Contabo RAG сақталады.
- Әр қадамға қосымша LLM-судья/критик жоқ; пилот дерегі жиналғанша калибрленбеген `U(a)` салмақтары жоқ.
- Strangler: жаңа модульдер `backend/app/tutor/` ішінде; `engine.py`, `Tags`, `TurnPlan` өзгермейді, орап алынады.
- Әр жаңа мінез-құлық `TUTOR_GAP_<FEATURE>=off|shadow|on` жалауымен; әдепкі `shadow` (есептеледі, `meta`-ға
  жазылады, қолданылмайды). Бар тесттер бұрынғы мінез-құлықты тексереді, жаңа тесттер `on` қосады.

## 1. Алты кезең және қазіргі код

| Кезең | Қазіргі код | Олқылық |
|---|---|---|
| 1. Context Engine | `service._turn` басы (күй, тарих, аударма, атаулар, векторлар, `R.candidates`, граф) | Пән әдепкіде тарих (`rag_db.DEFAULT_SUBJECT_SLUG`) |
| 2. Diagnostics | тег (LLM) + `apply_help_guard`, `clear_false_alert`, `engine.node_status`, `is_minimal_reply`, `is_test_item` | Cognitive / Communication / System бөлінбеген; System класы мүлде жоқ |
| 3. Adaptive Decision | `engine.gate`, `service._plan`, `engine.choose_scenario`, override-тар, notes | Сұрақ саясаты 4 жерде қайталанады |
| 4. Knowledge Orchestrator | `context_scope`, `node_chunks`, `compose_chunk_rows`, `excerpt`, `VisualFinder` | Бір ғана мақсат (focal); сурет промптқа кірмеген чанктан да келеді |
| 5. Response Generation | `prompts.build_reply_messages`, `SYSTEM`, `SCENARIO_GUIDE`, `ROLE_LABELS` | Пәнге тән мәтін тұрақты SYSTEM ішінде |
| 6. Validation | `ReplyFilter`, `VisualTagFilter`, `coverage`, `answer_leak_suspect`, `question_marks` | Тек метрика; құрылымды жауап жоспары жоқ |

Ядродағы тарихқа тән болжамдар (Phase A–C бойы пакетке көшеді): `PREREQ_EXCLUDED_TYPES` (location/organization),
`time_anchor` / `ANACHRONISM_YEARS` / `TIMELINE_TYPES`, жалғыз `focal_node`, `HISTORICAL_CONTEXT` және тарих
мысалдары тег промптында, жылға негізделген тест нұсқалары, `GENERIC_WORDS`/`TITLE_WORDS` (хан, сұлтан…),
`_expand_term` жыл аралығы, `coverage` бірліктері (≥ 2 цифр), 9/10 сценарийдің «дилемма/сахна» мәнері,
`HOLD_NOTE`/`TEST_ITEM_NOTE` («дата, жыл»), Markdown тыйымы (код блогы), `reply_filter` `style=` фрагментін
өшіруі (HTML/CSS бұзылады), сурет пәндері тек `kz_history`/`world_history`, `CANDIDATES`/`ALIAS_PAGE` пән
бойынша сүзілмейді, `build_nodes` тек әдепкі пәнге.

## 2. Контрактілер (`tutor/contracts.py`)

`GapClass` (COGNITIVE | COMMUNICATION | SYSTEM), `Target` (node_id, role: primary | pair | context, source),
`Gap` (cls, subtype, evidence), `TurnDiagnostics` (tags, gaps, targets, relation_query; `focal`/`pair`),
`QuestionPolicy`, `DecisionPlan`, `KnowledgeBundle`, `ValidationResult`, `GapTraceEvent`, `DomainPack` (Protocol).

`DomainPack` пәнге тән шешімдердің бәрін ұстайды; ядро оны тек `domain.registry.for_subject(slug)` арқылы алады.
Phase A мүшелері: `key`, `subject_slugs`, `visual_key`, `clarifying_visual_types`, `allow_code_blocks`,
`target_rank`, `is_relation_query`, `prereq_eligible`, `time_anchor`, `expand_term`, `visual_conflict`.
Phase B/C қосады: `tagger_examples`, `reply_domain_rules`, `preserve_spans`, `option_values`,
`generic_words`/`title_words`.

Пакеттер:
- `HistoryDomainPack` (`history`, `world_history`): person/event/period > concept/term > artifact >
  organization/location; хронология мен анахронизм сүзгісі; «сыртқы ↔ ішкі» сурет қайшылығы.
- `GeographyDomainPack` (Phase C): location/region primary; жер алғышарттан алынбайды; хронология жоқ;
  «100–200 м» бөлінбейді.
- `InformaticsDomainPack` (Phase C): concept/term/function primary; `=СУММ(A1:A5)`, `<div style="…">`, `&&`
  өзгеріссіз; код блогына рұқсат.
- `GenericDomainPack`: пәні белгілі, бірақ пакеті жоқ пән — типтер тең, хронология жоқ.

## 3. Нақты сәтсіздіктердің шешімі

1. «Абылай ханның Рсеймен байланысы» (2026-12-09, meta: scenario 3A, focal 53 Ресей, bridge null, scope narrow).
   `targets.resolve_targets`: байланыс/салыстыру сұрағында тегердің focal/bridge-і, атау бойынша табылғандар және
   үміткер атауларына 1 әріптік fuzzy сәйкестік (сөз ≥ 5 әріп) біріктіріліп, `pack.target_rank` бойынша
   реттеледі → [primary Абылай хан, pair Ресей], `Gap(SYSTEM, FOCUS_INVERSION)`, `Gap(SYSTEM, LEXICAL_MISS)`.
   Multi-target retrieval: екі мақсаттың entity-лері 0-деңгейде, екеуін бірге атайтын чанкқа бонус, әр мақсатқа
   ≥ 1 чанк. Жауап промптында `pair` рөлі: «Осы жауапта байланыстырылатын тақырып».
   «келесі тақырыпта» фразасы bridge рөлінен емес (bridge жоқ еді) — модель 3A-да өзі кейінге қалдырды:
   Phase B-де `DEFERRAL_PHRASE` тексерісі.
2. «түсінбедім / нақты факт бер» кезіндегі артық сұрақ пен қайталау (Phase B): `REPEAT_REQUEST`, `FACT_DEMAND`,
   `OVER_QUESTIONED`, `REPETITION_RISK` → `REPAIR_SIMPLIFY` / `DIRECT_FACTS`, бір `QuestionPolicy`;
   `max_questions=0` болса, соңғы «?» сөйлемі ағында ұсталып, тасталады (`QUESTION_TRIMMED`).
3. Қайшы сурет (Phase B): тек промпт чанкына байланған не мақсат атауы бар сурет; § тақырыбы сәйкестігі;
   `pack.visual_conflict`; тасталғандары `dropped_visuals`-та себебімен.
4. Пәндердің масштабталуы (Phase C): registry, `GenericDomainPack`, `CANDIDATES`/`ALIAS_PAGE`-ке
   `n.book = any($books)` сүзгісі (миграциясыз), сурет slug-тары. Деректің өзі (`build_nodes`, индекстеу) — бөлек.

## 4. Бақылау: `meta["gap"]` (миграциясыз)

```json
"gap": {"v": 1, "subject": "history", "pack": "history@1",
  "modes": {"targets": "on", "diagnostics": "shadow", "validation": "shadow"},
  "events": [{"stage": "diagnostics", "gap_class": "SYSTEM", "gap_subtype": "FOCUS_INVERSION",
              "evidence": "tagger:location->rank:person", "action": "SWAP_TARGETS"}],
  "decision": {"strategy": "DIRECT", "scenario": "3A", "max_questions": 1, "hold": false, "targets": [4369, 53]},
  "knowledge": {"chunks": 2, "per_target": {"4369": 2, "53": 1}, "visual_dropped": {}},
  "validation_flags": [], "shadow": {"targets": [53]}, "prev": {"REPEAT_REQUEST": "RESOLVED"}}
```

- Оқушы мәтіні trace-ке кірмейді, тек детерминистік кодтар (evidence-тегі ASCII емес таңбалар `*`-ге ауысады);
  көлемі ≤ 1 KB. `modes` — әр жалаудың режимі: RSR-да «әрекет жасалған» GAP = режимі `on`; `shadow` — есептелген,
  бірақ қолданылмаған шешімдер.
- `resolved_next_turn`: қосымша UPDATE жоқ. Алдыңғы қадамның GAP-тары `conversation.state.pending_gaps`-те
  (FINALIZE-тың өз statement-і), келесі қадам оларды бағалап, өз `meta.gap.prev`-іне жазады:
  Communication — сол subtype қайталанбаса, хабарлама бос болмаса, шаршау белгісі болмаса;
  Cognitive — сол мақсатта `error_type` NONE не ACTIVE_CLAIM; System — оқушы сол мақсатты қайта сұрамаса.

Метрикалар (бекітілген анықтамалар):
- **RSR (Repair Success Rate)** = шешілген GAP саны / әрекет жасалған GAP саны, `gap_subtype × strategy` бойынша.
- **RR (Recurrence Rate)** = сол `gap_subtype` келесі 2 қадам ішінде қайталанған GAP-тардың үлесі.

Екеуі де `tutor.messages.meta` бойынша read-only SQL-мен есептеледі. 100–200 пилот диалогынан кейін қолмен
қойылған шектер (`NO_PROGRESS_CAP`, `WITHHOLD_CAP`, `TEST_HOLD_TURNS`, `COVERAGE_MIN`) RSR/RR бойынша тексеріледі;
BKT параметрлері кейін дәлелдер журналынан; `U(a)` дерек жиналғанша жоқ.

## 5. Фазалар

| Фаза | Файлдар | Тәуекел | API |
|---|---|---|---|
| A. DomainPack + History + multi-target | `contracts.py`, `domain/{__init__,generic,history}.py`, `targets.py`, `service.py`, `retrieval.py`, `prompts.py`, `tests/test_gap_targets.py` | төмен (re-export, `shadow`) | $0 |
| B. 3-класты диагностика + Communication repair + сурет/шығыс тексерісі | `diagnostics.py`, `validation.py`, `service.py`, `prompts.py`, тесттер | орташа (notes тесттері) | $0 |
| C. Shadow trace + Geography/Informatics + пәндер регрессиясы | `trace.py`, `domain/{geography,informatics}.py`, `queries.py`, `reply_filter.py`, `visual_assets.py`, тесттер | төмен-орташа | $0 |

Әр фазадан кейін толық suite; `shadow` → `on` ауыстыру алдында бөлек рұқсатпен тірі тексеріс.
