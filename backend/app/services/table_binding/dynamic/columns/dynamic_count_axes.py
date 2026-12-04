"""자녀 수·출산 순위와 여러 분류 칸의 합계 조건을 연결한다."""

from __future__ import annotations

import re
from functools import lru_cache

from app.services import qa
from app.services.language import agegroup
from app.services.retrieval import search_answer
from app.services.statistics import lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.columns import (
    dynamic_labels,
    dynamic_places,
    dynamic_selection,
)


def _child_count_cells(
    question: str, dims: list[dynamic_schema.Dim], skip: set, subject: str
) -> dict[int, tuple[list[str], bool]]:
    """질문의 자녀 수(하나)를 담은 칸: 자녀 수 분류마다 (칸들, 범위를 나눠 덮은 칸들인가).
    그 수와 같은 칸이 있으면 그 칸, 없으면 그 범위를 빈틈없이 나눠 덮는 칸들
    ('3명 이상' → 3명 · 4명 · 5명 이상). 자녀 수 분류가 둘 이상 맞으면(추가 계획 자녀 · 출생 자녀)
    질문이 말한 쪽만 남긴다 ('낳은' → 출생 자녀). 못 맞춘 분류는 빈 목록"""
    asked_counts = agegroup.child_counts(question)
    if len(asked_counts) != 1:
        return {}
    asked = next(iter(asked_counts))
    out: dict[int, tuple[list[str], bool]] = {}
    for d in dims:
        # 건너뛰는 분류(이미 구간으로 이은 분류)도 어느 분류를 말했는지 가릴 때는 본다
        if not _child_count_axis(d, subject):
            continue
        exact = [
            code
            for code, label in d.codes.items()
            if agegroup.child_counts(label, child_axis=True) == asked_counts
        ]
        tiles = [] if exact else _count_tiles(d, asked, _cell_child_counts)
        out[d.no] = (exact, False) if exact else (tiles, bool(tiles))
    found = [no for no, (codes, _) in out.items() if codes]
    if len(found) > 1:
        by_no = {d.no: d for d in dims}
        said = [no for no in found if _count_axis_said(question, by_no[no], out[no][0])]
        if len(said) == 1:
            out = {no: (v if no in said else ([], False)) for no, v in out.items()}
    return {no: v for no, v in out.items() if no not in skip}


def _cell_child_counts(label: str) -> set[tuple[int, int | None]]:
    return agegroup.child_counts(label, child_axis=True)


def _cell_orders(label: str) -> set[tuple[int, int | None]]:
    return agegroup.birth_orders(label, cell=True)


def _count_tiles(d: dynamic_schema.Dim, asked: tuple[int, int | None], spans_of) -> list[str]:
    """수 범위(asked: 자녀 수 · 출산 순위)를 겹치지 않고 빈틈없이 나눠 덮는 끝 칸들.
    spans_of: 칸 이름 → 범위. 못 덮으면 빈 목록"""
    lo, hi = asked
    inside: list[tuple[tuple[int, int | None], str]] = []
    for code in dynamic_selection._leaf_codes(d):
        counts = spans_of(d.codes[code])
        if len(counts) != 1:
            continue
        (a, b) = next(iter(counts))
        if a >= lo and (hi is None or (b is not None and b <= hi)):
            inside.append(((a, b), code))
    spans = [span for span, _ in inside]
    if len(inside) < 2 or len(set(spans)) != len(spans):
        return []
    if not _child_count_covered(asked, set(spans)):
        return []
    return [code for _, code in sorted(inside, key=lambda x: x[0][0])]


ORDER_NAMES = {n: f"{w}째" for w, n in agegroup.ORDINAL.items()}


def _order_axis(d: dynamic_schema.Dim) -> bool:
    return sum(1 for n in d.codes.values() if _cell_orders(n)) >= 3


def _order_cells(
    question: str, dims: list[dynamic_schema.Dim], skip: set
) -> dict[int, tuple[list[str], bool]]:
    """질문의 출산 순위(하나)를 담은 칸: 출산 순위 분류마다 (칸들, 범위를 나눠 덮은 칸들인가).
    '둘째' → '2아' · '둘째아', '둘째 이상' → 2아 + 3아 + … + 8아이상
    (칸 이름은 '1아' · '첫째아' 꼴)"""
    asked_set = agegroup.birth_orders(question)
    if len(asked_set) != 1:
        return {}
    asked = next(iter(asked_set))
    out: dict[int, tuple[list[str], bool]] = {}
    for d in dims:
        if d.no in skip or not _order_axis(d):
            continue
        exact = [c for c, n in d.codes.items() if _cell_orders(n) == asked_set]
        tiles = [] if exact else _count_tiles(d, asked, _cell_orders)
        out[d.no] = (exact, False) if exact else (tiles, bool(tiles))
    return out


def _order_label(asked: tuple[int, int | None]) -> str:
    lo, hi = asked
    name = ORDER_NAMES.get(lo, f"{lo}째")
    if hi is None:
        return f"{name} 이상"
    return name if hi == lo else f"{name}~{ORDER_NAMES.get(hi, f'{hi}째')}"


def _order_covered(item: str, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim]) -> bool:
    """조건 말('둘째 이상')의 출산 순위를 고른 칸(구간 합 포함)이 정확히 덮나"""
    asked = agegroup.birth_orders(item)
    if len(asked) != 1:
        return False
    picked: set[tuple[int, int | None]] = set()
    for d in dims:
        if d.no in plan.bands:
            codes = plan.bands[d.no][0]
        elif d.no in plan.pick:
            codes = [plan.pick[d.no]]
        else:
            continue
        for code in codes:
            picked |= _cell_orders(d.codes[code])
    return _child_count_covered(next(iter(asked)), picked)


def _count_axis_said(question: str, d: dynamic_schema.Dim, codes: list[str]) -> bool:
    """자녀 수 분류(이름 · 고른 칸)의 말을 질문이 했나. 자녀 · 수 말은 빼고 본다
    ('추가 계획 자녀 3명이상'의 '추가' · '계획', '출생자녀 수별'의 '출생' ↔ '낳은')"""
    text = " ".join([d.name, *(d.codes[c] for c in codes)])
    if agegroup.BIRTH.search(question) and agegroup.BIRTH.search(text):
        return True
    q = dynamic_schema._norm(question)
    for token in dynamic_labels.CELL_TOKEN.findall(text):
        word = agegroup.CHILD_COUNT_AXES.sub("", token)
        if (
            len(word) >= 2
            and word not in dynamic_labels.GENERIC_WORDS
            and not re.search(r"\d|수별$", word)
            and word in q
        ):
            return True
    return False


def _count_axis_total(d: dynamic_schema.Dim, tbl_nm: str) -> str | None:
    """질문이 고르지 않은 자녀 수 분류의 합계: 칸이 '…-계' 하나와 자녀 수 칸들뿐이면 그 '…-계'"""
    if not _child_count_axis(d, tbl_nm):
        return None
    totals = [c for c, n in d.codes.items() if dynamic_selection.is_subtotal(n)]
    if len(totals) != 1:
        return None
    rest = [n for c, n in d.codes.items() if c != totals[0]]
    if rest and all(agegroup.child_counts(n, child_axis=True) for n in rest):
        return totals[0]
    return None


def _couple_code(d: dynamic_schema.Dim) -> str | None:
    names = {dynamic_schema._norm(n): c for c, n in d.codes.items()}
    if set(names) == {"남편", "아내"}:
        return names["남편"]
    return None


COUPLE_NOTE = "기준 (부부 단위 건수. 지역별 값은 남편 주소지 기준으로, 공표된 시도별 건수와 같음)"


COUPLE_NOTE_NATIONAL = "기준 (부부 단위 건수)"


def couple_note(region_dim: int | None) -> str:
    return COUPLE_NOTE if region_dim is not None else COUPLE_NOTE_NATIONAL


def table_notice(notice: str | None, couple: bool) -> str | None:
    if not notice or not couple:
        return notice
    left = notice.replace(search_answer.NO_TOTAL_NOTE.rstrip("."), "")
    return re.sub(r"(?:\.\s*){2,}", ". ", left).strip(" .") or None


@lru_cache(maxsize=512)
def couple_counted(tbl_id: str) -> bool:
    dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    d = next((x for x in dims if x.no != region_dim and x.sex_codes()), None)
    if d is None or d.total() is not None or set(d.codes) != set(d.sex_codes().values()):
        return False
    conds, params = [], []
    if region_dim is not None:
        region = next((x for x in dims if x.no == region_dim), None)
        top = region.total() if region else None
        if top is None:
            return False
        cond, keys = lookup._in(f"v.c{region_dim}", tbl_id, region_dim, [top])
        conds.append(cond)
        params += keys
    known = lookup._codes(tbl_id, d.no)
    male, female = (known[d.sex_codes()[s]][0] for s in ("남", "여"))
    column = "v.item_key" if d.no == 0 else f"v.c{d.no}"
    row = dynamic_indicator._rows(
        f"select sum(v.value) filter (where {column} = ?)::float8 as m,"
        f" sum(v.value) filter (where {column} = ?)::float8 as f"
        f" from stat_value v where v.tbl_key = ? and v.{lookup.YEARLY}"
        + "".join(f" and {c}" for c in conds),
        [male, female, lookup._tbl_key(tbl_id), *params],
    )[0]
    return bool(row["m"]) and row["m"] == row["f"]


def _child_count_axis(d: dynamic_schema.Dim, tbl_nm: str) -> bool:
    return bool(
        agegroup.CHILD_COUNT_AXES.search(d.name)
        or (d.no == 0 and "자녀수" in dynamic_schema._norm(tbl_nm))
    )


def _picked_child_counts(plan, dims, region_dim, tbl_nm) -> set[tuple[int, int | None]]:
    out = set()
    for d in dims:
        if d.no == region_dim or d.no not in plan.pick:
            continue
        if plan.multi and plan.multi[0] == d.no:
            codes = plan.multi[1]
        elif d.no in plan.bands:
            codes = plan.bands[d.no][0]  # 자녀 수 범위를 나눠 덮은 칸들 ('3명 이상')
        else:
            codes = [plan.pick[d.no]]
        child_axis = _child_count_axis(d, tbl_nm)
        for code in codes:
            out.update(agegroup.child_counts(d.codes[code], child_axis=child_axis))
    return out


def _child_count_covered(
    asked: tuple[int, int | None], picked: set[tuple[int, int | None]]
) -> bool:
    """고른 칸을 순서대로 더한 범위가 질문과 정확히 같은가."""
    if not picked:
        return False
    start, expected_end = asked
    for lo, hi in sorted(picked, key=lambda count: count[0]):
        if lo != start or (hi is not None and hi < lo):
            return False
        start = hi + 1 if hi is not None else None
    return start == (expected_end + 1 if expected_end is not None else None)


def _words_in_cells(item: str, names: list[str]) -> bool:
    """'미성년 자녀가 없는'처럼 조사와 어미만 다른 낱말을 한 칸 안에서 잇는다."""
    if asked := agegroup.child_counts(item):
        if len(asked) != 1:
            return False
        count = next(iter(asked))
        names = [name for name in names if _child_count_covered(count, agegroup.child_counts(name))]
        item = agegroup.COUNT_BEFORE_UNIT.sub(lambda m: str(agegroup.NATIVE_COUNT[m[1]]), item)
    words = [
        dynamic_schema._norm(dynamic_labels.JOSA_TAIL.sub("", token)) for token in item.split()
    ]
    words = [w for w in words if w and w not in dynamic_labels.GENERIC_WORDS]
    if len(words) < 2:
        return False
    # 활용형은 이어도 숫자를 줄이거나 단위를 떼면 다른 분류를 뜻한다.
    parts = [
        f"(?:{re.escape(w)}|{re.escape(w[:-1])})"
        if len(w) >= 2 and not any(c.isdigit() for c in w)
        else re.escape(w)
        for w in words
    ]
    pattern = re.compile(".{0,2}".join(parts))
    return any(pattern.search(dynamic_schema._norm(name)) for name in names)


def _item_left(
    item: str,
    names: list[str],
    read: list[str],
    plan: dynamic_schema.Plan,
    parsed: dict,
    question: str = "",
) -> bool:
    word = dynamic_schema._norm(item)
    if not word:
        return False
    # 칸 이름과는 표의 말로도 견준다 ('강아지' 조건 → '단일-개' 칸)
    said = {word, dynamic_places._table_said(word)}
    if any(w in n or n in w for w in said for n in names if len(n) >= 2):
        return False
    counts = [w for w in agegroup.count_words(item, question) if re.search(r"\d", w)]
    if counts and all(any(w in n for n in names) for w in counts):
        return False
    if any(word in r or r in word for r in read):
        return False
    is_age = lookup.parse_age(item) or qa.extract_ages(item)
    # 연령은 연령 분류나, 연령 구간이 항목 칸인 표의 항목 칸 묶음(_item_age_band)이 담았다
    item_ages = 0 in plan.bands and lookup.parse_age(plan.bands[0][1])
    if is_age and parsed.get("ages") and (plan.age_dim is not None or item_ages):
        return False
    return not (
        any(word in w for w in ("남자", "여자", "남성", "여성")) and plan.sex_dim is not None
    )


def _report_cells(
    slots: dict | None,
    plan: dynamic_schema.Plan | None,
    dims: list[dynamic_schema.Dim],
    parsed: dict,
    region_dim: int | None,
) -> None:
    report = (slots or {}).get("report")
    if report is None:
        return
    items = ((slots or {}).get("conditions") or {}).get("items") or []
    if plan is None:
        report.update(cells=[], leftover=list(items))
        return
    cells = [
        d.codes[plan.matched[d.no]] for d in dims if d.no in plan.matched and d.no != region_dim
    ]
    names = [
        dynamic_schema._norm(d.codes[c]) for d in dims for no, c in plan.pick.items() if no == d.no
    ]
    if plan.multi:
        md = plan.multi_dim or next(d for d in dims if d.no == plan.multi[0])
        names += [dynamic_schema._norm(md.codes[c]) for c in plan.multi[1]]
    read = [
        dynamic_schema._norm(a)
        for a, _ in (slots or {}).get("read_as") or []
        if len(dynamic_schema._norm(a)) >= 2
    ]
    report.update(
        cells=cells,
        leftover=[
            i
            for i in items
            if _item_left(i, names, read, plan, parsed, (slots or {}).get("question") or "")
        ],
    )


def _has_age_dim(dims: list[dynamic_schema.Dim], region_dim: int | None) -> bool:
    return any(d.no not in (0, region_dim) and d.is_age() and d.total() for d in dims)


def _filters(
    plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> dict:
    out = {
        d.col: plan.pick[d.no] for d in dims if d.no not in (0, region_dim) and d.no in plan.pick
    }
    for d in dims:
        if d.no in plan.bands and d.no not in (0, region_dim):
            out[d.col] = list(plan.bands[d.no][0])  # 칸 여러 개 → lookup 이 더한다
    return out


def _sex_override(plan: dynamic_schema.Plan, sex: str) -> dict:
    d = plan.sex_dim
    code = plan.pick[d.no] if sex == "계" else d.sex_codes()[sex]
    return {"item_id": code} if d.no == 0 else {"filters": {d.col: code}}
