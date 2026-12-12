"""Хабарламаны пәнге бағыттау: бір диалог, бірнеше пән (Қазақстан тарихы, дүниежүзі тарихы, …).

Оқушы пән таңдамайды (D93): тьютор әр сұрақтың пәнін өзі анықтайды да, үміткерлер, чанктар, суреттер мен пән
пакеті сол пәннен алынады. LLM де, эмбеддинг те, қадамға қосылатын SQL де жоқ.

`SubjectRouter` — оқулық мәтінінің сөздігі: әр сөз (бүктелген, алғашқы `STEM_CHARS` таңбасы — қазақша жалғау
түспейді) пәннің неше чанкында кездесетіні. Хабарламаның ұпайы — сөздердің лог-ықтималдықтарының қосындысы;
бір сөз шешімді жалғыз өзі басып кетпейді (`CLIP`).

Пән тек дәлелмен ауысады, әйтпесе диалог ағымдағы пәнінде қалады: айырма `MIN_MARGIN`-нан («бұл соғыс», «оның»
сияқты сілтеме болса — `ANAPHORA_MARGIN`-нан) кем емес ЖӘНЕ хабарлама жаңа пәннің ұғымын атайды (атаулар индексі)
не сол пәнге ғана тән сөзі бар. Пәннің өз аты айтылса («дүниежүзі тарихынан сұрағым бар»), сол пән алынады.

Сөздік пәндер тізімі өзгергенде фонда жүктеледі. Ол дайын болмаса не оқуға жарайтын пән біреу болса, бағыттау
жүрмейді: тьютор бұрынғыдай диалогтың пәнінде жұмыс істейді.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .aliases import fold, tokens

logger = logging.getLogger("bilim.tutor")

STEM_CHARS = 6
MIN_WORD_CHARS = 3
MIN_CHUNKS = 2      # бір-ақ чанкта кездескен сөз (қате терілген сөз, сирек есім) шешімге қатыспайды
CLIP = 3.0
MIN_MARGIN = 1.0
ANAPHORA_MARGIN = 2.5
DISTINCTIVE = 2.2          # атауы табылмаса: сөздің айырмасы осыдан кем емес (≈ 9 есе жиі)…
DISTINCTIVE_CHUNKS = 10    # …және пәннің кемінде осынша чанкында бар («Шоқай», «Қонаев»)
RETRY_S = 60.0

_ANAPHORA_RE = re.compile(
    r"\b(?:бұл|бұның|бұны|бұдан|осы|осының|осыны|осыдан|сол|соның|соны|содан|ол|оның|оны|оған|онда|одан|олар|олардың)\b",
    re.I,
)
# Әңгіменің өз сөздері: оқулықта кездейсоқ бір пәнде көбірек тұруы тақырыпты білдірмейді.
_CHAT_WORDS = (
    "тест сұрақ сұрағын қойшы жауап тапсырма мысал тақырып тарау параграф сабақ оқулық мектеп сынып дерек деректер факт қызық тағы "
    "маған саған бізге менің сенің айтшы айтып берші беріңіз түсіндір түсінбедім түсіндім қысқаша толық толығырақ "
    "көрсет сурет карта кесте қорытынды керек болады рахмет сәлем"
)
# Пәннің өз атауы (сұрау қазақшаға аударылып келеді; орысша/ағылшынша — аударма болмай қалған жағдайға).
_SUBJECT_CUES: dict[str, re.Pattern[str]] = {
    "world_history": re.compile(r"(?:дүние\s?жүзі|әлем)\w*\s+тарих|всемирн\w+\s+истори|world\s+history", re.I),
    "history": re.compile(r"қазақстан\w*\s+тарих|истори\w+\s+казахстан|history\s+of\s+kazakhstan", re.I),
}

CHUNKS_SQL = """/* tutor:routing_chunks */
select t.content
from corpus.chunk_meta m
join corpus.textbooks b on b.book = m.book
join corpus.chunk_text t on t.chunk_id = m.chunk_id
where b.subject_id = $1::uuid and not m.is_back_matter
"""


def stems(text: str) -> set[str]:
    return {w[:STEM_CHARS] for w in (fold(t) for t in tokens(text)) if len(w) >= MIN_WORD_CHARS}


_CHAT_STEMS = frozenset(stems(_CHAT_WORDS))


def named_subject(text: str) -> str | None:
    """Хабарламада аты аталған жалғыз пәннің slug-ы («дүниежүзі тарихы»); екеуі де аталса — None."""
    found = [slug for slug, cue in _SUBJECT_CUES.items() if cue.search(text)]
    return found[0] if len(found) == 1 else None


def _body(content: str) -> str:
    """Чанктың «[Оқулық: … | Тақырып: …]» жолынсыз мәтіні: пән аты бәрінде бар, ол сөздікті бұзады."""
    return content.split("]", 1)[1] if content.startswith("[") and "]" in content else content


@dataclass(frozen=True)
class Route:
    subject_id: str | None
    margin: float = 0.0    # үздік пәннің ағымдағы пәннен (ол үздік болса — келесісінен) артықшылығы


class SubjectRouter:
    def __init__(self, chunks: Mapping[str, Iterable[str]]) -> None:
        counts: dict[str, Counter[str]] = {}
        sizes: dict[str, int] = {}
        for subject_id, contents in chunks.items():
            counter: Counter[str] = Counter()
            n = 0
            for content in contents:
                counter.update(stems(_body(content or "")))
                n += 1
            if n:
                counts[subject_id], sizes[subject_id] = counter, n
        self.subjects: tuple[str, ...] = tuple(counts)
        self._logp: dict[str, tuple[float, ...]] = {}
        for word in set().union(*counts.values()) - _CHAT_STEMS if counts else ():
            if sum(c[word] for c in counts.values()) < MIN_CHUNKS:
                continue
            values = [math.log((counts[s][word] + 0.5) / (sizes[s] + 1)) for s in self.subjects]
            best = max(values)
            self._logp[word] = tuple(max(v - best, -CLIP) for v in values)
        self._counts = counts

    def scores(self, text: str) -> dict[str, float]:
        totals = [0.0] * len(self.subjects)
        for word in stems(text):
            for i, value in enumerate(self._logp.get(word, ())):
                totals[i] += value
        return dict(zip(self.subjects, totals))

    def _distinctive(self, text: str, subject_id: str) -> bool:
        i = self.subjects.index(subject_id)
        for word in stems(text):
            values = self._logp.get(word)
            if values is None or self._counts[subject_id][word] < DISTINCTIVE_CHUNKS:
                continue
            if all(values[i] - v >= DISTINCTIVE for j, v in enumerate(values) if j != i):
                return True
        return False

    def route(self, text: str, current: str | None, names: Callable[[str], bool] = lambda _: False) -> Route:
        """Хабарламаның пәні; ауысуға дәлел жетпесе — `current`. `names(пән)` — хабарлама сол пәннің түйінін атай ма."""
        scores = self.scores(text)
        if len(scores) < 2:
            return Route(current)
        ranked = sorted(scores, key=lambda s: -scores[s])
        best = ranked[0]
        rival = current if current in scores and current != best else ranked[1]
        margin = round(scores[best] - scores[rival], 2)
        if current not in scores or best == current:
            return Route(best, margin)
        needed = ANAPHORA_MARGIN if _ANAPHORA_RE.search(text) else MIN_MARGIN
        if margin < needed or not (names(best) or self._distinctive(text, best)):
            return Route(current, margin)
        return Route(best, margin)


class RouterCache:
    """Процеске бір сөздік. `get(subjects)` ешқашан күтпейді: сөздік жоқ не пәндер өзгерсе, фонда жүктейді де,
    дайын болғанша None қайтарады (диалог ағымдағы пәнінде қалады). Жүктеу сәтсіз болса, `RETRY_S`-тан кейін."""

    def __init__(self, rag: Any, *, clock: Any = time.monotonic) -> None:
        self._rag = rag
        self._clock = clock
        self._router: SubjectRouter | None = None
        self._wanted: tuple[str, ...] = ()
        self._task: asyncio.Task[None] | None = None
        self._retry_at = -math.inf

    async def _load(self, subjects: tuple[str, ...]) -> None:
        try:
            chunks: dict[str, Sequence[str]] = {}
            for subject_id in subjects:
                chunks[subject_id] = [r["content"] for r in await self._rag.fetch(CHUNKS_SQL, subject_id)]
            # Мыңдаған чанктың токендері — бірнеше секунд CPU: оқиғалар циклын бөгемеу үшін бөлек ағында.
            self._router = await asyncio.to_thread(SubjectRouter, chunks)
            self._wanted = subjects
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — бағыттау міндетті емес: диалогтың пәні қолданылады
            logger.warning("tutor subject router was not loaded: %s", type(exc).__name__)
            self._retry_at = self._clock() + RETRY_S

    def _refresh(self, subjects: tuple[str, ...]) -> None:
        if self._wanted == subjects or self._clock() < self._retry_at:
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._load(subjects))

    def get(self, subjects: Iterable[str]) -> SubjectRouter | None:
        wanted = tuple(sorted(subjects))
        if len(wanted) < 2:
            return None
        self._refresh(wanted)
        return self._router if self._wanted == wanted else None

    async def warm(self, subjects: Iterable[str]) -> None:
        self.get(subjects)
        if self._task is not None:
            await asyncio.shield(self._task)

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
