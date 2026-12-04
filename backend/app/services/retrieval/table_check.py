"""질문 조건을 통계표의 실제 칸에 연결해 지원 여부를 확인한다.

검사 결과의 항목은 다음과 같다.

- cells_ok: 질문 조건이 모두 칸으로 이어졌다.
- differs: 모두 이었고 그 칸이 앞 답이 쓴 칸과 다르다.
- cells_exist: 잇지 못한 조건이 있지만 고를 칸이 있어 recell이 뜻으로 이을 수 있다.
- kind_ok: 묻는 값의 종류(수, 비율)와 고른 칸의 단위가 맞는다. 단위를 모르면 참이다.
- topic_ok: 질문의 말이 그 표의 어느 칸과는 닿는다.
"""

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.services.table_binding import binding
from app.services.table_binding import dynamic_indicator as di

NO_AXIS = ("구분이 없음", "시나리오를 말하지 않았는데")
RATIO_ASK = re.compile(
    r"비율|비중|%|퍼센트|몇\s*명\s*꼴|\d*\s*(?:명|인|가구)\s*당|[률율](?:은|는|이|가|을|를|$|\s)"
)
COUNT_ASK = re.compile(
    r"몇\s*(?:명|건|가구|쌍|개|곳)|(?:수|인구|건수)\s*(?:는|가|를|은)?\s*(?:몇|얼마)"
)
COUNT_UNITS = {"명", "건", "가구", "쌍", "개", "호", "천명", "만명"}


@dataclass
class Check:
    tbl_id: str
    cells_ok: bool = False
    differs: bool = False
    cells_exist: bool = False
    kind_ok: bool = True
    topic_ok: bool = True
    reasons: list[str] = field(default_factory=list)

    @property
    def cells(self) -> bool:
        """칸을 다시 고르면 고칠 수 있는지 본다."""
        return self.differs or self.cells_exist

    @property
    def fits(self) -> bool:
        return self.kind_ok and self.topic_ok

    def as_trace(self) -> dict[str, Any]:
        return {**asdict(self), "cells": self.cells, "fits": self.fits}


def _unit_kind(unit: str | None) -> str | None:
    u = re.sub(r"[\s()]", "", unit or "")
    if not u:
        return None
    if "%" in u or "당" in u or "‰" in u:
        return "ratio"
    if u in COUNT_UNITS:
        return "count"
    return None


def kind_ok(question: str, unit: str | None) -> bool:
    """비율을 물었는데 건수 단위로, 수를 물었는데 비율 단위로 답했으면 False."""
    kind = _unit_kind(unit)
    if kind is None:
        return True
    ratio = bool(RATIO_ASK.search(question or ""))
    if ratio and kind == "count":
        return False
    return not (not ratio and kind == "ratio" and COUNT_ASK.search(question or ""))


def _differs(b: binding.Binding, used: dict[int, set[str]]) -> bool:
    """칸 잇기가 고른 칸이 앞 답이 쓴 칸과 다른지 본다.

    사전 답처럼 앞 답의 칸을 모르면, 값으로 고른 칸이 있을 때 다르다고 본다.
    """
    for x in b.bound:
        if x.dim is None or not x.codes:
            continue
        have = used.get(x.dim, set())
        if x.by in binding.QUIET:
            if have and have != set(x.codes):
                return True
        elif set(x.codes) != have:
            return True
    return False


def check(
    tbl_id: str,
    question: str,
    parsed: dict,
    slots: dict | None = None,
    used: set[tuple[int, str]] | None = None,
    hinted_cells: list[str] | None = None,
) -> Check:
    """표 하나가 질문 조건을 지원하는지 검사한다.

    Args:
        tbl_id: 검사할 통계표 ID.
        question: 사용자 질문.
        parsed: 질문에서 읽은 조건.
        slots: 검색 조건.
        used: 앞 답이 쓴 칸.
        hinted_cells: 먼저 볼 칸 이름.

    Returns:
        검사 결과. 표 구조가 없으면 schema가 예외를 낸다.
    """
    dims, region_dim, _ = di.schema(tbl_id)
    b = binding.bind(tbl_id, question, parsed, slots, {})
    out = Check(tbl_id, cells_ok=b.status == binding.BOUND)
    by_dim: dict[int, set[str]] = {}
    for no, code in used or set():
        by_dim.setdefault(no, set()).add(code)
    if out.cells_ok:
        out.differs = _differs(b, by_dim)
        out.reasons.append(
            "조건이 모두 칸으로 이어짐" + (" · 앞 답과 다른 칸" if out.differs else "")
        )
    else:
        hard = [u for u in b.unbound if any(w in u.why for w in NO_AXIS)]
        open_dims = [d for d in dims if d.no != region_dim and len(d.codes) > 1]
        out.cells_exist = not hard and bool(open_dims)
        left = ", ".join(f"{u.cond}={u.value or '-'}({u.why})" for u in b.unbound)
        out.reasons.append(f"못 이은 조건: {left}")
        if hard:
            out.reasons.append("표에 그 구분이 없음 → 칸으로 못 고침")
    out.topic_ok = not any(u.cond == "topic" for u in b.unbound)
    if not out.topic_ok:
        out.reasons.append("질문의 말이 표의 어느 칸과도 닿지 않음")
    if RATIO_ASK.search(question) or COUNT_ASK.search(question):
        picks = b.picks()
        items = picks.pop(0, [])
        picks.pop(region_dim, None)
        hinted_items = [
            code
            for d in dims
            if d.no == 0
            for code, name in d.codes.items()
            if name in (hinted_cells or [])
        ]
        units = [di._unit(tbl_id, item, picks)[0] for item in hinted_items or items]
        out.kind_ok = all(kind_ok(question, unit) for unit in units)
        if not out.kind_ok:
            shown = ", ".join(dict.fromkeys(unit for unit in units if unit))
            out.reasons.append(f"묻는 값의 종류와 다시 고른 칸의 단위({shown})가 다름")
    return out
