"""API қате хабарламаларының аудармасы (D103).

Қатенің `code`-ы өзгермейді. Сервистер хабарламаны бұрынғыдай қазақша жазады; exception handler оны сұраныстың тілімен
(`X-Lang`) осы каталогтан аударады. Каталогта жоқ хабарлама қазақша қалады — kk ағыны мүлде өзгермейді.

Жазба екі түрлі:
* дәл мәтін: `"Табылмады."`;
* үлгі: `"… {found} / {needed} …"` — қазақша хабарламаға сай келсе, орындар аудармаға қойылады. Орындағы мән
  `WORDS` сөздігінде болса (мысалы, «сұрақ»), ол да аударылады.
Әр модуль өз хабарламаларын `register(...)` арқылы қосады (D103 фазалары).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from .lang import Lang, normalize_lang

_EXACT: dict[str, dict[str, str]] = {}
_TEMPLATES: list[tuple[re.Pattern[str], dict[str, str]]] = []
WORDS: dict[str, dict[str, str]] = {}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _pattern(template: str) -> re.Pattern[str]:
    parts = _PLACEHOLDER.split(template)
    regex = "".join(re.escape(part) if i % 2 == 0 else f"(?P<{part}>.+?)" for i, part in enumerate(parts))
    return re.compile(f"^{regex}$", re.DOTALL)


def register(entries: Mapping[str, Mapping[str, str]], words: Mapping[str, Mapping[str, str]] | None = None) -> None:
    """Қазақша хабарлама (не үлгі) → {ru, en}. Қайта тіркеу алдыңғысын ауыстырады."""
    for kk, translations in entries.items():
        if _PLACEHOLDER.search(kk):
            _TEMPLATES.append((_pattern(kk), dict(translations)))
        else:
            _EXACT[kk] = dict(translations)
    for word, translations in (words or {}).items():
        WORDS[word] = dict(translations)


def localize(message: str, lang: str | Lang) -> str:
    """Хабарламаның `lang` тіліндегі нұсқасы. kk не каталогта жоқ болса — өзгеріссіз."""
    target = normalize_lang(lang)
    if target == "kk" or not message:
        return message
    exact = _EXACT.get(message)
    if exact is not None:
        return exact.get(target, message)
    for pattern, translations in _TEMPLATES:
        match = pattern.match(message)
        if match and target in translations:
            values = {k: WORDS.get(v, {}).get(target, v) for k, v in match.groupdict().items()}
            return translations[target].format(**values)
    return message


def localize_body(body: dict, lang: str | Lang) -> dict:
    """`{"error": {code, message, details}}` — тек `message` аударылады (code мен details өзгермейді)."""
    error = body.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return {**body, "error": {**error, "message": localize(error["message"], lang)}}
    return body


# ------------------------------------------------------------------ ортақ хабарламалар (барлық сервис)

register({
    "Табылмады.": {"ru": "Не найдено.", "en": "Not found."},
    "Сұраныстың өрістері қате.": {"ru": "Неверные поля запроса.", "en": "Some request fields are invalid."},
    "Бұл әрекетке рұқсат жоқ.": {"ru": "Нет доступа к этому действию.", "en": "You are not allowed to do this."},
    "Ойындар уақытша қолжетімсіз. Сәлден кейін қайталап көріңіз.": {
        "ru": "Игры временно недоступны. Попробуйте чуть позже.",
        "en": "Games are temporarily unavailable. Please try again shortly.",
    },
    "Емтихан сервисі уақытша қолжетімсіз.": {
        "ru": "Сервис экзаменов временно недоступен.",
        "en": "The exam service is temporarily unavailable.",
    },
    "Тьютор уақытша қолжетімсіз. Сәлден кейін қайталап көріңіз.": {
        "ru": "Тьютор временно недоступен. Попробуйте чуть позже.",
        "en": "The tutor is temporarily unavailable. Please try again shortly.",
    },
})
