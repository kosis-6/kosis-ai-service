"""조회에 필요한 분류 선택지를 질문에 맞게 표시한다."""

from __future__ import annotations

import re

from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.columns import dynamic_selection


def ask_answer(question, parsed, tbl_id, tbl_nm, ask: dynamic_selection.Ask, forced=None) -> dict:
    names = [name for _, name in ask.options]
    forced = forced or ask.forced
    prompt = f"'{tbl_nm}' 표에서 {ask.dim_name} 중 어느 것을 볼까요?"
    return {
        "status": "clarify_question",
        "answer": prompt,
        "parsed": parsed,
        "result": {"status": "clarify_question"},
        "sources": [],
        "chart": None,
        "trace": {},
        "question": question,
        "clarification": {
            "kind": "table_cell",
            "prompt": prompt,
            "options": names,
            "context": {
                "tbl_id": tbl_id,
                "tbl_nm": tbl_nm,
                "dim_no": ask.dim_no,
                "codes": {name: code for code, name in ask.options},
                "forced": {str(k): v for k, v in (forced or {}).items()},
                "parsed": parsed,
            },
        },
    }


ORDINAL = re.compile(r"^\s*(\d+)\s*번?\s*$")


def pick_option(reply: str, clarification: dict) -> str | None:
    codes = (clarification.get("context") or {}).get("codes") or {}
    names = clarification.get("options") or []
    if m := ORDINAL.match(reply):
        i = int(m[1]) - 1
        return codes.get(names[i]) if 0 <= i < len(names) else None
    key = dynamic_schema._norm(reply)
    exact = [n for n in names if dynamic_schema._norm(n) == key]
    if exact:
        return codes.get(exact[0])
    inside = [n for n in names if dynamic_schema._norm(n) and dynamic_schema._norm(n) in key]
    return codes.get(inside[0]) if len(inside) == 1 else None
