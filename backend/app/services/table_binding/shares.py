"""표의 한 분류 전체를 나눈 구성비 ('가구원수별 가구 비율' · '세대구성별 구성').

질문이 말한 분류를 표에서 찾고, 합계와 그 합계를 빠짐없이 나눈 칸들을 값으로 가려 고른다.
칸 이름만으로는 묶음('1세대 가구' ⊃ '부부')과 합계를 가릴 수 없어, 전국 마지막 해의 값이
맞아떨어지는지 본다
"""

import logging
import re
from collections import Counter

from app.services.statistics import lookup
from app.services.table_binding import dynamic_indicator as di

logger = logging.getLogger(__name__)

MAX_LEAVES = 12
MAX_BANDS = 25
TITLE_AXIS = (r"([가-힣]+\s[가-힣]+)별", r"([가-힣]{2,})별")
MIN_GROUP = 3


def axis(question: str, dims: list[di.Dim], region_dim: int | None, tbl_nm: str) -> di.Dim | None:
    """질문이 나눠 보자고 한 분류.

    표 제목에는 있는데 분류에 없으면 항목이 그 분류다 ('세대구성 및 가구원수별 가구'의 항목 1인 ·
    2인 …).
    """
    q = di._norm(question)
    for d in dims:
        stems = di._stem_aliases(d)
        if d.no not in (0, region_dim) and any(len(s) >= 2 and f"{s}별" in q for s in stems):
            return d
    item = next((d for d in dims if d.no == 0), None)
    names = [di._norm(d.name) for d in dims]
    for pattern in TITLE_AXIS:
        for word in re.findall(pattern, tbl_nm):
            w = di._norm(word)
            if item and f"{w}별" in q and not any(w in n for n in names):
                return di.Dim(0, w, item.codes)
    return None


def _groups(d: di.Dim, question: str) -> list[dict[str, str]]:
    """한 분류에 여러 측정이 섞인 항목('총가구_가구' · '총가구_가구원_계')을 측정끼리 묶는다.

    질문이 말한 측정('가구')을 먼저 본다.
    """
    tails = Counter(n.rsplit("_", 1)[-1] for n in d.codes.values() if "_" in n)
    q = di._norm(question)
    kept = [t for t, n in tails.items() if n >= MIN_GROUP]
    kept.sort(key=lambda t: di._norm(t) not in q)
    out = [{c: n for c, n in d.codes.items() if n.endswith(f"_{t}")} for t in kept]
    return [*out, dict(d.codes)]


def _values(tbl_id: str, d: di.Dim, codes: dict, dims: list[di.Dim], region_dim: int | None):
    """전국 마지막 해의 칸마다 값.

    다른 분류는 합계로 둔다. 합계가 없는 분류가 있으면 None.
    """
    fixed, item = {}, None
    for x in dims:
        if x.no in (d.no, region_dim):
            continue
        code = x.total() or x.default() or (next(iter(x.codes)) if len(x.codes) == 1 else None)
        if x.no == 0:
            code = code or next(iter(x.codes))
        if code is None:
            return None
        if x.no == 0:
            item = code
        else:
            fixed[x.col] = code
    rows = []
    for code, name in codes.items():
        src = {"table": tbl_id, "level": "전국", "item_id": item or code}
        src["filters"] = fixed if d.no == 0 else {**fixed, d.col: code}
        spec = {"name": name, "unit": "", "kind": "count", "method": "lookup", "sources": [src]}
        r = lookup.value(spec, "전국", lookup._years(src)[1], "계")
        rows.append({"code": code, "label": name, "value": r.get("value")})
    return rows


def partition(rows: list[dict]) -> tuple[str, list[str]] | None:
    """합계 칸과 그 합계를 빠짐없이 나눈 칸들을 값으로 찾는다.

    값이 맞아떨어지는 묶음 가운데 가장 큰 것을 고른다.
    """
    nested = dict(di._nested_totals(rows))
    if not nested:
        return None
    whole = max(nested, key=lambda i: rows[i]["value"])

    def leaves(i: int) -> list[int]:
        return [x for m in nested[i] for x in (leaves(m) if m in nested else [m])]

    members = leaves(whole)
    if len(members) > MAX_LEAVES and any(m in nested for m in nested[whole]):
        members = nested[whole]
    members = [i for i in members if rows[i]["value"]]
    ordered = all(re.match(r"\s*\d", rows[i]["label"]) for i in members)
    if not 2 <= len(members) <= (MAX_BANDS if ordered else MAX_LEAVES):
        return None
    return rows[whole]["code"], [rows[i]["code"] for i in members]


def find(
    question: str, tbl_id: str, dims: list[di.Dim], region_dim: int | None, tbl_nm: str
) -> tuple[di.Dim, str, list[str]] | None:
    """구성비를 낼 분류, 합계 칸, 나눈 칸들을 찾는다.

    Returns:
        (분류, 합계 칸, 나눈 칸들). 분류를 찾지 못하거나 값이 맞아떨어지지 않으면 None.
    """
    d = axis(question, dims, region_dim, tbl_nm)
    if d is None:
        return None
    for codes in _groups(d, question):
        if len(codes) < MIN_GROUP:
            continue
        try:
            rows = _values(tbl_id, d, codes, dims, region_dim)
        except Exception:
            logger.exception("구성 칸의 값 읽기 실패: %s", tbl_id)
            return None
        if rows and (got := partition(rows)):
            return d, *got
    return None
