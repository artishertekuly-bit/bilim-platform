"""Мұғалімнің сынып аналитикасы мен рейтингі (api §3.9; bagalau §4.3; D23, D35, D37, D38, D83).

- Тек сынып мұғаліміне: бөтен немесе жоқ сынып `404` (api §2.1).
- Тек сыныптың пәні бойынша (D38) және тек «Пән» масштабындағы емтиханнан (D35).
- Профиль оқулық бойынша құрылады (D63): бір пәннің бірнеше сыныпқа арналған оқулығы болуы мүмкін.
- Рейтинг бір оқулық ішінде `F` бойынша, тек төрт деңгейі түгел барлар арасында; `F` тең болса,
  `X.3`-тен өткен деңгей саны шешеді, мұғалім 3-тен төмен түзеткен `X.3` есептелмейді (D37).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from ...evidence import LEDGER_ERRORS
from .dto import (
    ClassBook,
    ClassProfilesResponse,
    ClassRatingResponse,
    ClassStudentProfiles,
    DistractorResponse,
    DistractorRow,
    LevelResult,
    MisconceptionCluster,
    MisconceptionResponse,
    RatingEntry,
    SubjectInfo,
    SubjectProfile,
    TopicHeatmapResponse,
    TopicHeatRow,
)
from .errors import not_found
from .review import _classes_ready

# D107 (аудит 3.4): мұғалім тек P1–P4 мен F-ті көретін. Енді дәлелдер журналынан (public.student_evidence_events) және
# емтихан жауаптарынан — қай тақырып әлсіз, қандай қате түсінік, қай қате нұсқа жиі таңдалады. Тек SQL, LLM жоқ.
ANALYTICS_DAYS = 60
ANALYTICS_LIMIT = 30

HEATMAP_SQL = f"""
select node_id, textbook_id, count(distinct student_id)::int as students, count(*)::int as events,
       (count(*) filter (where not is_correct))::int as failures,
       (sum(case when is_correct then weight else 0 end) / nullif(sum(weight), 0))::float8 as correct_rate
from public.student_evidence_events
where student_id = any($1::uuid[]) and created_at > now() - interval '{ANALYTICS_DAYS} days'
group by node_id, textbook_id
order by correct_rate asc nulls last, failures desc
limit $2
"""

MISCONCEPTIONS_SQL = f"""
with wrong as (
  select * from public.student_evidence_events
  where student_id = any($1::uuid[]) and not is_correct and created_at > now() - interval '{ANALYTICS_DAYS} days'
)
select w.node_id, w.error_type, count(distinct w.student_id)::int as students, count(*)::int as events,
       max(w.created_at) as last_at,
       (array_agg(distinct q.question_content ->> 'stem') filter (where q.question_id is not null))[1:3] as examples
from wrong w
left join examiner.session_items i on w.source = 'exam' and i.item_id::text = w.item_id
left join examiner.questions q on q.question_id = i.question_id
group by w.node_id, w.error_type
order by students desc, events desc
limit $2
"""

DISTRACTORS_SQL = """
select al.question_id::text as question_id, q.topic_id, q.question_content, al.answer ->> 'option_id' as option_id,
       count(*)::int as picks, count(distinct al.student_id)::int as students
from examiner.answer_log al
join examiner.questions q on q.question_id = al.question_id
where al.student_id = any($1::uuid[]) and q.format = 'mcq' and al.c = 0 and al.answer ? 'option_id'
group by al.question_id, q.topic_id, q.question_content, al.answer ->> 'option_id'
order by picks desc, students desc
limit $2
"""


@dataclass(frozen=True)
class ClassScope:
    class_id: str
    subject_id: str
    subject_title: str
    students: list[str]
    books: list[ClassBook]


async def load_class(conn: Any, teacher_id: str, class_id: str, rag: Any = None) -> ClassScope:
    """Сынып пен оқушылары Supabase-тен (`conn`), пәннің оқулықтары RAG базасынан (`rag`; берілмесе — `conn`)."""
    if not await _classes_ready(conn):
        raise not_found("Сынып табылмады.")
    row = await conn.fetchrow(
        """
        select c.subject_id::text as subject_id, coalesce(s.name_kk, '') as subject_title
        from public.classes c
        left join corpus.subjects s on s.id = c.subject_id
        where c.class_id = $1::uuid and c.teacher_id = $2::uuid
        """,
        class_id,
        teacher_id,
    )
    if row is None:
        raise not_found("Сынып табылмады.")
    members = await conn.fetch(
        "select student_id::text as student_id from public.class_members where class_id = $1::uuid order by joined_at",
        class_id,
    )
    books = await (rag or conn).fetch(
        "select book, title, grade from corpus.textbooks where subject_id = $1::uuid order by grade, book",
        row["subject_id"],
    ) if row["subject_id"] else []
    return ClassScope(
        class_id=class_id,
        subject_id=row["subject_id"],
        subject_title=row["subject_title"],
        students=[m["student_id"] for m in members],
        books=[ClassBook(book=b["book"], title=b["title"], grade=b["grade"]) for b in books],
    )


async def _latest_levels(conn: Any, scope: ClassScope) -> list[dict[str, Any]]:
    """Соңғы деңгейлер Supabase-тен; оқулық атауы мен сыныбы `scope.books`-тан (RAG базасы, load_class).
    Екі база JOIN-делмейді: сыныптың пәніне жатпайтын оқулықтың жолы бұрынғы JOIN-дегідей түспейді."""
    if not scope.students:
        return []
    rows = await conn.fetch(
        """
        select l.student_id::text as student_id, l.book, l.level::int as level, l.p::float8 as p, l.mastered,
               l.is_final, l.taken_at, r.x3_status, r.x3_rating_valid
        from examiner.subject_level_latest l
        join examiner.session_results r on r.session_id = l.session_id
        where l.student_id = any($1::uuid[]) and l.subject_id = $2::uuid
        """,
        scope.students,
        scope.subject_id,
    )
    books = {b.book: b for b in scope.books}
    out = [{**dict(row), "book_title": books[row["book"]].title, "grade": books[row["book"]].grade}
           for row in rows if row["book"] in books]
    out.sort(key=lambda r: (r["grade"], r["book"], r["level"]))
    return out


def group_profiles(scope: ClassScope, rows: list[Any]) -> dict[tuple[str, str], SubjectProfile]:
    """(student_id, book) → SubjectProfile; F тек төрт деңгей түгел болғанда (bagalau §4.3)."""
    grouped: dict[tuple[str, str], SubjectProfile] = {}
    for row in rows:
        key = (row["student_id"], row["book"])
        profile = grouped.get(key)
        if profile is None:
            profile = grouped[key] = SubjectProfile(
                subject=SubjectInfo(id=scope.subject_id, title=scope.subject_title, grade=row["grade"],
                                    book=row["book"], book_title=row["book_title"]),
                levels=[LevelResult(level=level, p=None, mastered=False, is_final=False, taken_at=None)
                        for level in (1, 2, 3, 4)],
                f=None,
                f_is_final=False,
            )
        profile.levels[row["level"] - 1] = LevelResult(
            level=row["level"], p=row["p"], mastered=row["mastered"], is_final=row["is_final"],
            taken_at=row["taken_at"])
    for profile in grouped.values():
        if all(level.p is not None for level in profile.levels):
            profile.f = round(sum(level.p or 0 for level in profile.levels) / 4, 2)
            profile.f_is_final = all(level.is_final for level in profile.levels)
    return grouped


async def class_profiles(conn: Any, teacher_id: str, class_id: str, rag: Any = None) -> ClassProfilesResponse:
    scope = await load_class(conn, teacher_id, class_id, rag)
    grouped = group_profiles(scope, await _latest_levels(conn, scope))
    students = [
        ClassStudentProfiles(
            student_id=student,
            profiles=[profile for (sid, _), profile in grouped.items() if sid == student],
        )
        for student in scope.students
    ]
    return ClassProfilesResponse(
        class_id=class_id,
        subject_id=scope.subject_id,
        subject_title=scope.subject_title,
        books=scope.books,
        students=students,
    )


def rank_entries(candidates: list[tuple[str, float, bool, int]]) -> list[RatingEntry]:
    """(student_id, F, f_is_final, x3_passed) → орын: F кемуі, тең болса X.3; толық тең болса бір орын."""
    ordered = sorted(candidates, key=lambda c: (-c[1], -c[3], c[0]))
    entries: list[RatingEntry] = []
    for index, (student, f, is_final, x3) in enumerate(ordered):
        if index and (f, x3) == (ordered[index - 1][1], ordered[index - 1][3]):
            rank = entries[-1].rank
        else:
            rank = index + 1
        entries.append(RatingEntry(rank=rank, student_id=student, f=f, f_is_final=is_final, x3_passed=x3))
    return entries


async def class_rating(conn: Any, teacher_id: str, class_id: str, book: str | None = None,
                       rag: Any = None) -> ClassRatingResponse:
    scope = await load_class(conn, teacher_id, class_id, rag)
    if book is not None and book not in {b.book for b in scope.books}:
        raise not_found("Оқулық бұл сыныптың пәніне жатпайды.")
    rows = await _latest_levels(conn, scope)
    grouped = group_profiles(scope, rows)
    x3_passed: dict[tuple[str, str], int] = {}
    for row in rows:
        if row["x3_status"] == "passed" and row["x3_rating_valid"] is not False:
            key = (row["student_id"], row["book"])
            x3_passed[key] = x3_passed.get(key, 0) + 1

    full = {key: profile for key, profile in grouped.items() if profile.f is not None}
    if book is None:
        # Оқулық берілмесе — толық профилі ең көп оқулық (тең болса, кіші сынып).
        counts = {b.book: sum(1 for (_, bk) in full if bk == b.book) for b in scope.books}
        book = max(scope.books, key=lambda b: (counts[b.book], -b.grade)).book if scope.books else None
    candidates = [
        (student, profile.f, profile.f_is_final, x3_passed.get((student, bk), 0))
        for (student, bk), profile in full.items()
        if bk == book and profile.f is not None
    ]
    return ClassRatingResponse(
        class_id=class_id,
        book=book,
        total=len(scope.students),
        full_count=len(candidates),
        entries=rank_entries(candidates),
    )


async def _ledger_rows(conn: Any, sql: str, students: list[str], limit: int) -> list[Any]:
    """Журнал әлі көшірілмесе не рұқсат жоқ болса — бос тізім (бет құламайды)."""
    if not students:
        return []
    try:
        return list(await conn.fetch(sql, students, limit))
    except LEDGER_ERRORS:
        return []


async def class_topic_heatmap(conn: Any, teacher_id: str, class_id: str, rag: Any = None,
                              limit: int = ANALYTICS_LIMIT) -> TopicHeatmapResponse:
    """Тақырыптардың жылу картасы: әр § бойынша оқушы саны, оқиға, қате және салмақты дұрыс үлесі (әлсізі жоғарыда)."""
    scope = await load_class(conn, teacher_id, class_id, rag)
    rows = await _ledger_rows(conn, HEATMAP_SQL, scope.students, limit)
    return TopicHeatmapResponse(class_id=class_id, days=ANALYTICS_DAYS, topics=[
        TopicHeatRow(node_id=r["node_id"], textbook_id=r["textbook_id"], students=r["students"], events=r["events"],
                     failures=r["failures"],
                     correct_rate=None if r["correct_rate"] is None else round(float(r["correct_rate"]), 4))
        for r in rows
    ])


async def class_misconceptions(conn: Any, teacher_id: str, class_id: str, rag: Any = None,
                               limit: int = ANALYTICS_LIMIT) -> MisconceptionResponse:
    """Қате түсінік кластерлері: § × қате түрі, оқушы саны, соңғы мысалдар (емтихан сұрақтарының мәтіні)."""
    scope = await load_class(conn, teacher_id, class_id, rag)
    rows = await _ledger_rows(conn, MISCONCEPTIONS_SQL, scope.students, limit)
    return MisconceptionResponse(class_id=class_id, days=ANALYTICS_DAYS, clusters=[
        MisconceptionCluster(node_id=r["node_id"], error_type=r["error_type"], students=r["students"],
                             events=r["events"], last_at=r["last_at"],
                             examples=[e for e in (r["examples"] or []) if e])
        for r in rows
    ])


def _option_text(content: Any, option_id: str | None) -> str:
    data = json.loads(content) if isinstance(content, str) else (content or {})
    return next((str(o.get("text") or "") for o in data.get("options") or [] if o.get("id") == option_id), "")


async def class_top_distractors(conn: Any, teacher_id: str, class_id: str, rag: Any = None,
                                limit: int = ANALYTICS_LIMIT) -> DistractorResponse:
    """Сыныптың емтихан тесттерінде ең жиі таңдалған қате нұсқалар — оқушы неге қателесетінін көрсетеді."""
    scope = await load_class(conn, teacher_id, class_id, rag)
    rows = list(await conn.fetch(DISTRACTORS_SQL, scope.students, limit)) if scope.students else []
    out = []
    for r in rows:
        content = json.loads(r["question_content"]) if isinstance(r["question_content"], str) else r["question_content"]
        out.append(DistractorRow(
            question_id=r["question_id"], node_id=r["topic_id"], stem=str((content or {}).get("stem") or ""),
            option_id=r["option_id"], option_text=_option_text(content, r["option_id"]), picks=r["picks"],
            students=r["students"],
        ))
    return DistractorResponse(class_id=class_id, distractors=out)
