"""D104: бөлмедегі әр ойыншыға тапсырма өз тілінде.

Ойын күйі бөлменің тілінде тұрады (ашқан адамның тілі, D103): ортақ арна (проектор) соны көрсетеді. Тілі басқа
ойыншының көрінісінде `qid`-і бар әр бөліктің мәтіні сол тапсырманың аудармасымен ауысады — id-лер, ұпай, таймер,
кезек өзгермейді, сондықтан жарыс әділ. Аудармасы жоқ тапсырма бөлменің тілінде қалады.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

_UUID = re.compile(r"[0-9a-fA-F-]{36}")


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def qids(value: Any) -> set[str]:
    """Көріністегі барлық тапсырма id-лері (`qid`)."""
    found: set[str] = set()
    if isinstance(value, dict):
        qid = value.get("qid")
        if isinstance(qid, str) and _UUID.fullmatch(qid):
            found.add(qid)
        for item in value.values():
            found |= qids(item)
    elif isinstance(value, list):
        for item in value:
            found |= qids(item)
    return found


def localize(value: Any, rows: Mapping[str, Mapping[str, Any]]) -> Any:
    """Көріністің көшірмесі: `qid`-і аудармасы бар бөліктің мәтіндері (stem, нұсқалар, content, тұжырым, түзету,
    түсіндірме) сол тілде. Түпнұсқа өзгермейді."""
    if isinstance(value, list):
        return [localize(item, rows) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: localize(item, rows) for key, item in value.items()}
    row = rows.get(str(value.get("qid") or ""))
    if row is None:
        return out
    content = _json(row.get("content")) or {}
    texts = {str(o.get("id")): o.get("text") for o in content.get("options") or [] if isinstance(o, dict)}
    if "stem" in out and content.get("stem"):
        out["stem"] = content["stem"]
    if isinstance(out.get("options"), list):
        out["options"] = [o | {"text": texts.get(str(o["id"]), o.get("text"))} if isinstance(o, dict) and "id" in o
                          else o for o in out["options"]]
    if isinstance(out.get("content"), dict):
        out["content"] = content
    if out.get("claim") is not None:
        if str(out.get("claim_id")) in texts:
            out["claim"] = texts[str(out["claim_id"])]
        elif content.get("statement"):
            out["claim"] = content["statement"]
    if out.get("fix_text") is not None and str(out.get("fix")) in texts:
        out["fix_text"] = texts[str(out["fix"])]
    if "explanation" in out:
        out["explanation"] = row.get("explanation") or ""
    return out
