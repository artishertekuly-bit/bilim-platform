"""Генерация промпттарының қоймасы (bagalau-zhuiesi.md §2.2, §3.2).

Промпттар `templates/*.md` файлдарында тұрады, әр файлдың басында `version:` бар. Пакетке
жазылатын `prompt_version` — жүйелік промпт пен формат ережесінің нұсқалары.

Хабарламалардың реті prompt caching-ке сай (ortaq §2.2): өзгермейтін жүйелік бөлік →
формат ережесі → оқулық үзіндісі → нақты тапсырма.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ...llm_gateway import Message, PromptRef, wrap_untrusted

PROMPT_DIR = Path(__file__).with_name("templates")
_FRONT_MATTER = re.compile(r"\A---\s*\nversion:\s*(?P<version>\S+)\s*\n---\s*\n", re.MULTILINE)

LEVEL_NAMES = {1: "1 · Білу", 2: "2 · Қолдану", 3: "3 · Пайымдау", 4: "4 · Қолдану + Пайымдау"}
MAX_DISTRACTOR_CONCEPTS = 30


@dataclass(frozen=True)
class PromptText:
    version: str
    body: str


@lru_cache(maxsize=None)
def load_prompt(name: str) -> PromptText:
    text = (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")
    match = _FRONT_MATTER.match(text)
    if match is None:
        raise ValueError(f"templates/{name}.md: басында 'version:' жоқ")
    return PromptText(version=match["version"], body=text[match.end():].strip())


def generation_prompt_ref(format_name: str) -> PromptRef:
    system = load_prompt("system")
    rules = load_prompt(format_name)
    return PromptRef(f"examiner.generation.{format_name}", f"{system.version}+{rules.version}")


@dataclass(frozen=True)
class GenerationTask:
    format: str
    level: int
    tier: str
    book_title: str
    paragraph_no: str
    paragraph_title: str | None
    concept: str | None = None
    topic_concepts: tuple[str, ...] = ()
    near_concepts: tuple[str, ...] = ()   # X3 тест: жақын алдағыштар көзі (D80)
    concept_type: str | None = None       # нысананың типі; жақын алдағыштар да сол типті
    lang: str = "kk"                      # D104: тапсырма құрушының тілі (оқулық қазақша қалады)
    error_step: tuple[int, int] | None = None  # D106: (қадам саны, қате қадамның реті) — бэкенд таңдайды


# D104: генерацияны бастаған адамның тілі. Оқулық қазақша: оқушыға көрінетін өрістер сол тілде жазылады, ал
# support_quote — оқулықтан өзгертпей көшірілетін дәлел — қазақша қалады (Т7 оны оқулық мәтінімен салыстырады).
LANGUAGE_RULES: dict[str, str] = {
    "ru": ("Язык задания — русский. Пиши на русском языке все поля, которые видит ученик (условие, варианты, "
           "утверждение, шаги, пары, ситуацию, исправление), а также ecd_skill и evidence; используй принятую "
           "школьную терминологию и обычное русское написание имён и названий. Учебник дан на казахском: поле "
           "support_quote скопируй из учебника дословно, на казахском, не переводи. Все остальные правила формата "
           "действуют без изменений."),
    "en": ("The task language is English. Write in English every field the student sees (stem, options, "
           "statement, steps, pairs, scenario, correction), and also ecd_skill and evidence; use standard school "
           "terminology and the usual English spelling of names and places. The textbook is in Kazakh: copy "
           "support_quote from the textbook word for word, in Kazakh, without translating it. Every other format "
           "rule still applies."),
}


def generation_messages(task: GenerationTask, reference: str) -> list[Message]:
    system = load_prompt("system").body
    rules = load_prompt(task.format).body
    title = f"§{task.paragraph_no}" + (f". {task.paragraph_title}" if task.paragraph_title else "")
    request: dict[str, object] = {
        "оқулық": task.book_title,
        "тақырып": title,
        "деңгей": LEVEL_NAMES[task.level],
        "санат": task.tier,
    }
    if task.concept:
        request["нысана"] = task.concept
    if task.error_step:
        request["қадам_саны"], request["қате_қадам"] = task.error_step
    if task.topic_concepts:
        others = [term for term in task.topic_concepts if term != task.concept][:MAX_DISTRACTOR_CONCEPTS]
        if others:
            request["§_ұғымдары"] = others
    near = [term for term in task.near_concepts if term != task.concept]
    if near:
        if task.concept_type:
            request["нысана_типі"] = task.concept_type
        request["жақын_алдағыштар"] = near
    messages = [Message("system", system), Message("system", rules)]
    if task.lang in LANGUAGE_RULES:   # kk-де хабарламалар (және prompt cache префиксі) бұрынғыдай
        messages.append(Message("system", LANGUAGE_RULES[task.lang]))
    return messages + [
        Message("user", wrap_untrusted(reference, "textbook")),
        Message("user", "Тапсырма:\n" + json.dumps(request, ensure_ascii=False, indent=1)),
    ]
