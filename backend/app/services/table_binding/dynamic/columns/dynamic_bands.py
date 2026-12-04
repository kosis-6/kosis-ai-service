"""연령 및 숫자 구간 분류의 충족 여부와 대안 범위를 확인한다."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.services.language import agegroup
from app.services.qa import measures as qa_measures
from app.services.qa.patterns import CHANGE_ASK
from app.services.review import substitute
from app.services.statistics import indicators, lookup
from app.services.table_binding import band, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.candidates import dynamic_handoff
from app.services.table_binding.dynamic.columns import (
    dynamic_count_axes,
    dynamic_labels,
    dynamic_places,
)


@dataclass
class BandMiss:
    item: str
    dim_name: str
    labels: list[str]
    dim_no: int = -1
    # 가장 가까운 칸 묶음 {"codes", "label", "asked"} (대안 답변이 이 칸으로 다시 계산한다)
    cover: dict | None = None
    # 연령 구간 축의 칸 구간들 (substitute.band_swap 이 가장 가까운 연령 구간을 고른다)
    ranges: list[list[int | None]] | None = None

    def __str__(self) -> str:
        return f"'{self.item}'에 맞는 {self.dim_name} 구간 없음"


MEASURE_UNIT = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d+)?\s*(kg|cm|개월|년(?:\s*반)?|g)(?!도)", re.I)


# 때를 말하는 말 뒤의 '년' · '개월' 조건은 기간이다 ('최근 3년 이내')
PERIOD_BEFORE = re.compile(r"(?:최근|최신|지난|요즘|요새|앞으로|향후|과거)\s*$")


def _unit_norm(text: str) -> str:
    return unicodedata.normalize("NFKC", re.sub(r"\s+", "", str(text))).lower()


def _band_unions(plan: dynamic_schema.Plan) -> list[band.Union]:
    return [band.Union(no, tuple(codes), label) for no, (codes, label) in plan.bands.items()]


def condition_asks(text: str) -> list[tuple[band.Band, str]]:
    """글의 단위 있는 조건 (체중 · 임신 주수 · 혼인 · 동거 기간). 연도 범위와 때를 말하는 '년'
    구간('최근 3년 이내' · '23~24년')은 기간이라 뺀다"""
    out = []
    for b, shown in band.measure_asks(text):
        if b.unit in ("년", "개월"):
            if b.unit == "년" and any(v is not None and v >= 1900 for v in (b.lo, b.hi)):
                continue
            point = b.lo is not None and b.lo == b.hi  # 한 점은 '두 해 사이' 기간이 아니다
            if not point and shown in text and qa_measures._period_band(text, b, shown):
                continue
            head = shown.split()[0]
            if (at := text.find(head)) > 0 and PERIOD_BEFORE.search(text[:at]):
                continue
            # 바로 뒤가 변화를 말하면 기간이다 ('3년 이상 연속 감소' · '5년 넘게 줄어든')
            rest = text[text.find(shown) + len(shown) :].split() if shown in text else []
            if rest and (rest[0].startswith("연속") or CHANGE_ASK.search(rest[0])):
                continue
        out.append((b, shown))
    return out


def _cover(text: str, d: dynamic_schema.Dim) -> dict | None:
    """글의 조건 중 이 분류의 구간 축에 해당하는 것의 가장 가까운 칸 묶음"""
    for ask, shown in condition_asks(text):
        if band.axis_ask(d, ask) is not None and (got := band.nearest_cover(d, ask)):
            return {"codes": got[0], "label": got[1], "asked": shown}
    return None


def _band_miss(
    texts: list[str], dims: list[dynamic_schema.Dim], region_dim: int | None
) -> BandMiss | None:
    for text in texts:
        for m in MEASURE_UNIT.finditer(_unit_norm(text)):
            unit = re.sub(r"\s*반$", "", m[1].lower())
            for d in dims:
                if d.no == region_dim or d.is_age():
                    continue
                # 숫자와 단위로 된 구간 칸만 ('1년미만' · '3.0 - 3.4㎏'). 낱말 속 글자('유소년')는
                # 아니다
                named = [
                    n
                    for c, n in d.codes.items()
                    if c != d.total() and re.search(rf"\d\s*{unit}", _unit_norm(n))
                ]
                if len(named) >= 2:
                    return BandMiss(m[0], d.name, named, d.no, cover=_cover(text, d))
    return None


def band_fit(question: str, tbl_id: str, spec: dict) -> str | BandMiss | substitute.Swap | None:
    """계산할 칸이 질문의 단위 있는 조건('3.2kg 이상' · '7년 6개월 만에')과 맞는가.
    - 표에 그 단위의 분류가 아예 없으면 이유 (조건을 버린 전체 값을 내지 않게)
    - 그 분류에서 칸을 고르지 않았거나(합계) 고른 칸이 조건과 겹치지 않으면 BandMiss (가장 가까운
      칸 묶음을 담아 대안 답변으로)
    - 고른 칸이 조건과 겹치지만 같지 않으면 바꾼 조건 (첫 문장에 밝힌다)"""
    asks = condition_asks(question)
    if not asks:
        return None
    dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    try:
        title = lookup._table(tbl_id)["tbl_nm"]
    except Exception:
        title = ""
    src = (spec.get("sources") or [{}])[0]
    parts = spec.get("parts_op") or {}
    axes = [
        next((x for x in dims if x.no != region_dim and band.axis_ask(x, ask) is not None), None)
        for ask, _ in asks
    ]
    for (ask, shown), d in zip(asks, axes, strict=True):
        if d is not None and sum(x is d for x in axes) > 1:
            continue  # 한 분류의 구간 여럿 ('2.5kg 미만과 4kg 이상'): 견주기 · 나열은 보지 않는다
        if d is None:
            said = [title, *(n for x in dims if x.no != region_dim for n in x.codes.values())]
            unit = re.escape(ask.unit)
            if not any(re.search(rf"\d\s*{unit}|\(\s*{unit}\s*\)", _unit_norm(t)) for t in said):
                return f"질문의 '{shown}' 조건으로 나눈 분류가 이 표에 없음"
            continue
        if parts.get("col") == d.col:
            if parts.get("op") != "sum":
                continue  # 칸마다 이름을 단 답 (비교 · 나열): 칸 이름이 조건을 밝힌다
            codes = list(parts.get("codes") or [])
        else:
            got = src.get("item_id") if d.no == 0 else (src.get("filters") or {}).get(d.col)
            codes = [got] if isinstance(got, str) else list(got or [])
        fit = band.cover_fit(d, ask, codes) if codes and codes != [d.total()] else None
        if fit is not None and fit.exact:
            continue
        cover = _cover(question, d)
        # 경계 차이가 같으면 칸 묶음 고르기 규칙(band.nearest_cover)을 따른다: 양 끝을 말한
        # 구간('30~35주')은 바깥 칸(28~29주)을 더하지 않은 안쪽 묶음
        nearer = bool(
            fit
            and cover
            and set(cover["codes"]) != set(codes)
            and band.cover_gap(d, ask, cover["codes"]) <= fit.gap
        )
        if fit is None or not fit.overlaps or nearer:
            # 고른 칸이 없거나 겹치지 않거나, 더 가까운 칸 묶음이 있다 ('1년 6개월 안에'의 '1년'
            # 글자로 '1년' 칸만 고름 → '2년 미만'): 가장 가까운 칸 묶음으로 대안 답변
            labels = [n for c, n in d.codes.items() if c != d.total()]
            return BandMiss(shown, d.name, labels, d.no, cover=cover)
        return _band_swap(shown, band.cover_label(d, codes, band.axis_ask(d, ask).unit))
    return None


def _item_age_band(
    parsed: dict, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> tuple[list[str], str] | BandMiss | None:
    """연령 구간이 분류가 아니라 항목 칸인 표('모의 연령별 출생아수(명):15-19세' · '20-24세(명)'):
    물은 연령 구간을 그 항목 칸들의 합으로 잇는다 → (칸 코드, 이름). 정확히 덮지 못하면 표의
    연령 구간들을 담은 BandMiss (가장 가까운 구간으로 대안 답변)"""
    ages = parsed.get("ages") or []
    if len(ages) != 1 or region_dim == 0 or dynamic_count_axes._has_age_dim(dims, region_dim):
        return None
    item = dims[0]
    ranges = sorted(
        {b for n in item.codes.values() if (b := lookup.parse_age(n))}, key=lambda b: b[0]
    )
    if len(ranges) < 2:
        return None
    lo, hi = ages[0]
    asked = indicators.age_label((lo, hi))
    ask = band.Band(float(lo), None if hi is None else float(hi), "세")
    if codes := band.union_codes(item, ask, age=True):
        return list(codes), asked
    labels = [n for n in item.codes.values() if lookup.parse_age(n)]
    return BandMiss(asked, "연령", labels, 0, ranges=[list(b) for b in ranges])


def _band_swap(asked: str, label: str) -> substitute.Swap:
    lead = f"표에 {asked} 구간이 없어 가장 가까운 {label} 값으로 답합니다."
    return substitute.Swap("구간", asked, label, {}, lead, because="band_mismatch")


def uncovered(
    slots: dict | None,
    plan: dynamic_schema.Plan,
    dims: list[dynamic_schema.Dim],
    parsed: dict,
    region_dim: int | None = None,
    question: str = "",
    tbl_nm: str = "",
) -> str | BandMiss | None:
    cond = (slots or {}).get("conditions") or {}
    items = cond.get("items") or []
    asked_counts = agegroup.child_counts(question) or {
        count for item in items for count in agegroup.child_counts(item)
    }
    if len(asked_counts) == 1:
        asked = next(iter(asked_counts))
        if not dynamic_count_axes._child_count_covered(
            asked, dynamic_count_axes._picked_child_counts(plan, dims, region_dim, tbl_nm)
        ):
            return "질문의 자녀 수 조건을 선택한 칸에 반영할 수 없음"
    if not slots:
        return None
    labels = [d.codes[c] for d in dims for no, c in plan.pick.items() if no == d.no]
    if plan.multi:
        md = plan.multi_dim or next(d for d in dims if d.no == plan.multi[0])
        labels += [md.codes[c] for c in plan.multi[1]]
    names = [dynamic_schema._norm(label) for label in labels]
    read = [
        dynamic_schema._norm(a)
        for a, _ in slots.get("read_as") or []
        if len(dynamic_schema._norm(a)) >= 2
    ]
    titles = [dynamic_schema._norm(w) for w in slots.get("table_words") or [] if w]
    by_cells = slots.get("cells_by_llm") or slots.get("cells_by_binding")
    from app.services.table_binding import binding

    comp = binding._composition_key(question)
    for item in [] if by_cells else items:
        if len(word := dynamic_schema._norm(item)) >= 2 and any(word in t for t in titles):
            continue
        if region_dim is not None and dynamic_places._lives_in_asked_region(item, parsed):
            continue
        if not dynamic_count_axes._item_left(item, names, read, plan, parsed, question):
            continue
        if dynamic_count_axes._words_in_cells(item, labels):
            continue
        if comp and any(binding._composition_word(item, comp[0], label) for label in labels):
            continue  # 세대구성 표현의 일부 ('부부만 사는 가구' → '1세대가구_부부' 칸)
        settled = [dynamic_schema._norm(n) for ns in plan.settled.values() for _, n in ns]
        if any(
            dynamic_schema._norm(item) in n or n in dynamic_schema._norm(item)
            for n in settled
            if len(n) >= 2
        ):
            continue  # 합계로 둔 분류의 칸 이름 (정하지 못했다고 이미 안내)
        if any(
            u.label and dynamic_schema._norm(item) in dynamic_schema._norm(u.label)
            for u in _band_unions(plan)
        ):
            continue  # 구간 합으로 이미 이었다 ("저체중아" → 2.5kg 미만 칸들)
        if dynamic_count_axes._order_covered(item, plan, dims):
            continue  # 출산 순위 ('둘째 이상' → 2아 + 3아 + …)
        if miss := _band_miss([item], dims, region_dim):
            return miss
        return f"질문의 조건 '{item}'을 표의 칸에 반영할 수 없음"
    if slots.get("exclude"):
        return f"빼 달라는 대상({', '.join(slots['exclude'])})이 합계 칸에 들어 있음"
    if slots.get("check_target") and (target := dynamic_schema._norm(slots.get("target") or "")):
        words = [
            *names,
            *(dynamic_schema._norm(w) for w in slots.get("table_words") or [] if w),
            *read,
        ]
        if not any(target in w or (len(w) >= 2 and w in target) for w in words):
            return f"질문의 대상 '{slots['target']}'이 표나 고른 칸에 없음"
    skip = {"성별"} | ({"연령", "나이"} if parsed.get("ages") else set())
    said = dynamic_labels._text_hits(question, dims, {region_dim}, tbl_nm) if question else {}
    classes = [
        c
        for c in cond.get("classes") or []
        if dynamic_schema._norm(c) not in skip
        and not _class_narrowed(c, plan, dims, said, question)
        and not (dynamic_schema._norm(c) == "미성년자녀유무" and asked_counts == {(0, 0)})
        and dynamic_schema._norm(c)
        != dynamic_schema._norm(
            dynamic_ratio_values.table_subject(tbl_nm)
        )  # 표가 세는 대상('가구')은 나눌 분류가 아니다
    ]
    split = bool(
        slots.get("cells_by_binding") and plan.multi and plan.multi[2] in dynamic_handoff.SPLIT_OPS
    )
    if classes and not split and parsed.get("type") not in ("composition", "rank", "trend"):
        return f"나눠 보기({', '.join(classes)}별)는 값 하나로 답할 수 없음"
    return None


def _class_narrowed(
    cls: str,
    plan: dynamic_schema.Plan,
    dims: list[dynamic_schema.Dim],
    said: dict[int, list[str]],
    question: str = "",
) -> bool:
    """질문이 그 분류를 이미 좁혔나: 칸 하나를 말했거나('남자') 구간으로 칸들을 묶었다('2.5kg
    미만' → 체중별 칸 셋). 질문 이해가 그 분류를 '나눠 볼 분류'로 읽어도 나눠 보기가 아니다"""
    word = dynamic_schema._norm(cls)
    if len(word) < 2:
        return False
    in_item = not any(word in dynamic_schema._norm(d.name) for d in dims)
    bands = {u.dim_no: u for u in _band_unions(plan)}
    for d in dims:
        if d.no in bands:
            cell = ""
        elif (
            d.no in plan.matched
            and plan.matched[d.no] != d.total()
            and plan.matched[d.no] in (said.get(d.no) or [])
        ):
            cell = d.codes[plan.matched[d.no]]
        else:
            continue
        if (
            word in dynamic_schema._norm(d.name)
            or (cell and word in dynamic_schema._norm(cell))
            or (in_item and d.no == 0)
        ):
            return True
    # '혼인 지속기간 5년 미만': 분류 이름 바로 뒤에 구간을 말했으면 그 구간이 좁힌 분류다
    # (표는 그 축을 다른 이름으로 부른다: '동거기간별')
    said_text = dynamic_schema._norm(question)
    return any(
        word + dynamic_schema._norm(u.label) in said_text for u in bands.values() if not u.defined
    )
