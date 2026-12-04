from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from importlib import import_module
from typing import Any

from app.services.retrieval import search
from app.services.statistics import lookup as lookup
from app.services.table_binding import band
from app.services.table_binding import dynamic_indicator as di  # noqa: F401
from app.services.table_binding.rules import binding_items

logger = logging.getLogger(__name__)


BOUND, PARTIAL = "bound", "partial"


MISSED_AGE = "질문 이해에 없는 연령"


NATIVE_COUNT = {
    "하나": 1, "둘": 2, "셋": 3, "넷": 4, "다섯": 5,
    "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10,
}  # fmt: skip


SHORT_COUNT = {"한": 1, "두": 2, "세": 3, "네": 4}


COUNT_NOUN = r"(?:명|자녀|아이|개|가지|번|째)"


_NUMBER = (
    r"\d+(?!\d)|" + "|".join(NATIVE_COUNT)
    + r"|(?:" + "|".join(SHORT_COUNT) + r")(?=\s*" + COUNT_NOUN + r")"
)  # fmt: skip


COUNT_ASK = re.compile(
    r"(?<!\d)(?P<n>" + _NUMBER + r")\s*(?P<noun>" + COUNT_NOUN + r")?"
    r"\s*(?P<op>이상|넘|초과|이하|미만)?(?!\s*(?:살|세|대|년|월|일|%|퍼센트))"
)  # fmt: skip


COUNT_CELL = re.compile(r"(\d+)\s*(?:명|자녀|인|개|가구|회)?\s*(이상)?")


AGE_CELL = re.compile(r"\d+\s*(?:세|살|대)")


MIN_COUNT_CELLS = 3


@dataclass
class Bound:
    cond: str
    value: str
    by: str
    dim: int | None = None
    codes: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class Unbound:
    cond: str
    value: str
    why: str
    # 칸을 골라 달라고 되물을 수 있으면 그 분류와 후보 칸.
    # said = 질문이 이 분류를 가리켰는데 칸이 여럿 (바로 되묻기).
    # 아니면 질문이 말하지 않은 분류에 합계 칸이 없음 (recell이 먼저, 못 하면 되묻기)
    dim: int | None = None
    dim_name: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)
    said: bool = False


@dataclass
class Binding:
    tbl_id: str
    bound: list[Bound] = field(default_factory=list)
    unbound: list[Unbound] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return PARTIAL if self.unbound else BOUND

    def picks(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for b in self.bound:
            if b.dim is not None and b.codes:
                out.setdefault(b.dim, [])
                out[b.dim] += [c for c in b.codes if c not in out[b.dim]]
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "bound": [binding_items._compact(asdict(b)) for b in self.bound],
            "unbound": [binding_items._compact(asdict(u)) for u in self.unbound],
            **({"skipped": self.skipped} if self.skipped else {}),
        }


def bind(
    tbl_id: str,
    question: str,
    parsed: dict,
    slots: dict | None,
    forced: dict[int, str] | None = None,
) -> Binding:
    dims, region_dim, _ = di.schema(tbl_id)
    info = lookup._table(tbl_id)
    name_n = search.norm(info.get("tbl_nm") or "")
    titles = [name_n] + [search.norm(w) for w in (slots or {}).get("table_words") or [] if w]
    cond = (slots or {}).get("conditions") or {}
    out = Binding(tbl_id)
    by_no = {d.no: d for d in dims}

    sex_dim = next((d for d in dims if d.no != region_dim and d.sex_codes()), None)
    age_dim = next(
        (d for d in dims if d.no not in (0, region_dim) and d.is_age() and d.total()), None
    )
    sex = parsed.get("sex")
    sex = sex if sex in ("남", "여") else "계"
    try:
        couple = di.couple_counted(tbl_id)
    except Exception:
        logger.exception("부부 단위 표 확인 실패: %s", tbl_id)
        couple = False
    forced = {no: code for no, code in (forced or {}).items() if no in by_no}
    for no, code in list(forced.items()):
        d = by_no[no]
        if code not in d.codes:
            continue
        default = d.default()
        said = bool(di._text_hits(question, [d], set()))
        if default is None and binding_items._is_scenario(d) and not said:
            why = "시나리오를 말하지 않았는데 기본(중위) 추계가 없는 표"
            out.unbound.append(Unbound(d.name, d.codes[code], why))
            continue
        if default is not None and code != default and not said:
            forced[no] = code = default
            name = d.codes[code]
            out.bound.append(Bound(d.name, name, "default", no, [code], [name], note="LLM 칸 대신"))
            continue
        out.bound.append(Bound("forced", d.codes[code], "forced", no, [code], [d.codes[code]]))
    ages = parsed.get("ages") or []
    age = tuple(ages[0]) if ages else None

    if sex in ("남", "여") and not (sex_dim is not None and sex_dim.no in forced):
        if sex_dim is not None:
            code = sex_dim.sex_codes()[sex]
            out.bound.append(Bound("sex", sex, "value", sex_dim.no, [code], [sex_dim.codes[code]]))
        elif sex == "여" and search.FEMALE_ONLY_TABLE.search(name_n):
            out.bound.append(Bound("sex", sex, "table", note="표 전체가 여성"))
        elif (slots or {}).get("table_sex") == sex:
            out.bound.append(Bound("sex", sex, "table", note="표 전체가 그 성별"))
        else:
            out.unbound.append(Unbound("sex", sex, "표에 성별 구분이 없음"))

    if age:
        label = binding_items._age_label(age)
        if age_dim is not None:
            out.bound.append(Bound("age", label, "age_range", age_dim.no, note=age_dim.name))
        elif parsed.get("age_group"):
            out.skipped.append(f"age {label} (지표 이름의 일부로 봄)")
        elif cells := binding_items._age_cells(age, dims, region_dim):
            no, codes = cells
            d = by_no[no]
            if forced.get(no) in codes:
                code = forced[no]
                out.bound.append(Bound("age", label, "forced", no, [code], [d.codes[code]]))
            elif len(codes) == 1:
                out.bound.append(Bound("age", label, "value", no, codes, [d.codes[codes[0]]]))
            else:
                names = ", ".join(d.codes[c] for c in codes)
                why = f"그 연령이 든 칸이 여럿 ({names})"
                out.unbound.append(_askable("age", label, why, d, codes, said=True))
        elif binding_items._age_span(info.get("tbl_nm") or "") == age:
            out.bound.append(Bound("age", label, "table", note="표 이름의 연령 범위"))
        else:
            out.unbound.append(Unbound("age", label, "표에 연령 구분이 없음"))

    skip = {region_dim} | ({age_dim.no} if age_dim else set())
    hits = di._text_hits(question, dims, skip)
    used: set[tuple[int, str]] = set()

    # 한 분류에서 낱말이 든 칸들의 합 ('개 키우는 가구' · '강아지나 고양이 키우는 집'):
    # 그 낱말인 조건들을 칸 묶음 하나에 잇는다 (조건마다 따로 이으면 같은 분류에 칸이 둘로 갈린다)
    summed = di._category_words(question, dims, skip, info.get("tbl_nm") or "")
    # 세대구성 일상어('부부와 결혼 안 한 형제자매' · '부부만')는 이름이 정확히 같은 칸 하나에 잇고,
    # 그 말을 이룬 조건은 쓴 것으로 본다: '부부'만 따로 이으면 부부가 든 칸이 모두 더해진다
    asked_items = list(cond.get("items") or [])
    if comp := binding_items._composition_cell(question, dims, skip | set(forced)):
        no, code, span = comp
        name = by_no[no].codes[code]
        out.bound.append(Bound("item", span, "value", no, [code], [name], note="세대구성"))
        used.add((no, code))
        asked_items = [i for i in asked_items if not binding_items._composition_word(i, span, name)]
    group: Bound | None = None
    items = []
    for item in asked_items:
        key = search.norm(item)
        if summed is None or di.SAME_WORDS.get(key, key) not in summed[2]:
            items.append(item)
            continue
        no, codes, words = summed
        if group is None:
            names = [by_no[no].codes[c] for c in codes]
            group = Bound("item", item, "value", no, list(codes), names, note="낱말이 든 칸 합")
            group.note += f" ({' 또는 '.join(words)})"
            out.bound.append(group)
            used |= {(no, c) for c in codes}
        else:
            group.value += f" · {item}"

    for item in items:
        if b := binding_items._bind_item(item, dims, skip, hits, titles, age, age_dim, out):
            out.bound.append(b)
            used |= {(b.dim, c) for c in b.codes if b.dim is not None}
        elif b is None:
            out.unbound.append(Unbound("item", item, "맞는 칸 없음"))

    # 질문의 단위 구간 · 정의어가 덮는 칸들 ('2.5kg 미만' → 체중별 칸 셋)
    bands = {
        u.dim_no: u
        for u in band.find(
            [question, *(cond.get("items") or [])], dims, region_dim, info.get("tbl_nm") or ""
        )
    }
    for cls in cond.get("classes") or []:
        d = binding_items._class_dim(cls, dims, region_dim, sex_dim, age_dim)
        aged = any(x.cond == "age" or x.by == "age_range" for x in out.bound)
        if d is not None and d is age_dim and aged:
            out.bound.append(Bound("class", cls, "age_range", d.no, note="연령 조건으로"))
            continue
        if d is None and bands and binding_items._said_before_band(cls, question, bands.values()):
            d = by_no[
                next(
                    no
                    for no, u in bands.items()
                    if binding_items._said_before_band(cls, question, [u])
                )
            ]
        if d is not None and (u := bands.get(d.no)):
            # 구간이 좁힌 분류는 나눠 볼 분류가 아니다: 그 구간의 칸들을 잇는다 (합)
            names = [d.codes[c] for c in u.codes]
            out.bound.append(Bound("class", cls, "band", d.no, list(u.codes), names, u.label))
            continue
        if d is None:
            out.unbound.append(Unbound("class", cls, "그 분류가 없음"))
        else:
            out.bound.append(Bound("class", cls, "dim", d.no, note=d.name))

    _bind_region(parsed, cond, region_dim, name_n, out)
    _bind_year(parsed, info, out)
    for key in ("exclude", "target", "spouse"):
        if (slots or {}).get(key):
            out.skipped.append(f"{key} {slots[key]}")

    taken = {b.dim for b in out.bound if b.dim is not None}
    multi = di._multi_op(question)
    # 낱말이 든 칸 합(_category_words: '고양이 키우는 가구')이 맡은 분류. '기타' 같은 두루 쓰는
    # 말로 걸린 묶음은 그 대상을 말한 것이 아니다
    claimed = summed[0] if summed and set(summed[2]) - di.GENERIC_WORDS else None
    for d in dims:
        if d.no in skip or d.no in taken:
            continue
        codes = [c for c in hits.get(d.no, []) if (d.no, c) not in used]
        if (
            d is not sex_dim
            and d.no != claimed
            and (joint := binding_items._joint_cells(question, d))
            and binding_items._narrower(d, codes, joint[0])
        ):
            names = [d.codes[c] for c in joint]
            out.bound.append(Bound("word", " · ".join(names), "value", d.no, joint, names,
                                   note="질문 낱말이 모두 든 칸"))  # fmt: skip
            continue
        if d is sex_dim:
            _bind_sex_default(d, codes, couple, age, out)
        elif len(codes) > 1 and d.total() and set(codes) == set(di._leaf_codes(d)):
            total = d.total()
            names = " · ".join(d.codes[c] for c in codes)
            out.bound.append(Bound("word", names, "total", d.no, [total], [d.codes[total]]))
        elif len(codes) == 1 or (codes and multi):
            names = [d.codes[c] for c in codes]
            out.bound.append(Bound("word", " · ".join(names), "value", d.no, codes, names))
        elif codes:
            names = ", ".join(d.codes[c] for c in codes)
            out.unbound.append(_askable(d.name, names, "칸이 여럿 (되묻기)", d, codes, said=True))
        else:
            _bind_default(d, couple, age, out)
    binding_items._bind_topic(slots, parsed, sex, sex_dim, out)
    return out


def _bind_region(parsed, cond, region_dim, name_n, out) -> None:
    regions = parsed.get("regions") or ([cond["region"]] if cond.get("region") else [])
    for r in regions:
        if region_dim is not None:
            out.bound.append(Bound("region", r, "region", region_dim))
        elif r == "전국":
            out.bound.append(Bound("region", r, "table", note="전국 표"))
        elif search.norm(search.REGION_SHORT.get(r, r)) in name_n:
            out.bound.append(Bound("region", r, "table", note="그 지역만 다루는 표"))
        else:
            out.unbound.append(Unbound("region", r, "표에 지역 구분이 없음"))


def _bind_year(parsed, info, out) -> None:
    y0 = parsed.get("start_year") or parsed.get("year")
    y1 = parsed.get("end_year") or parsed.get("year")
    lo, hi = info.get("start_year"), info.get("end_year")
    if not y0:
        return
    label = f"{y0}" if y0 == y1 else f"{y0}~{y1}"
    if lo is None or hi is None:
        out.skipped.append(f"year {label} (표의 수록 기간 모름)")
    elif lo <= y0 and (y1 or y0) <= hi:
        out.bound.append(Bound("year", label, "period", note=f"{lo}~{hi}"))
    else:
        out.unbound.append(Unbound("year", label, f"수록 기간 밖 ({lo}~{hi})"))


def _bind_sex_default(d, codes, couple, age, out) -> None:
    sex_set = set(d.sex_codes().values())
    others = [c for c in codes if c not in sex_set]
    if any(b.cond == "sex" for b in out.bound):
        return
    if others:
        out.bound.append(Bound("word", d.codes[others[0]], "value", d.no, others[:1]))
        return
    if len(named := [c for c in codes if c in sex_set]) == 1:
        # 질문 낱말이 성별 칸 하나를 이름으로 말했다 ('미혼모 몇 명'): 남녀로 나누지 않는다
        name = d.codes[named[0]]
        out.bound.append(Bound("word", name, "value", d.no, named, [name]))
        return
    if (total := d.total()) is not None:
        out.bound.append(Bound(d.name, d.codes[total], "total", d.no, [total], [d.codes[total]]))
        return
    rest = [c for c in d.codes if c not in sex_set]
    if len(rest) == 1:
        out.bound.append(Bound(d.name, d.codes[rest[0]], "total", d.no, rest, [d.codes[rest[0]]]))
        return
    husband = (di._couple_code(d) or d.sex_codes()["남"]) if couple else None
    if husband and not age:
        name = d.codes[husband]
        out.bound.append(Bound(d.name, name, "couple", d.no, [husband], [name]))
        return
    both = [d.sex_codes()["남"], d.sex_codes()["여"]]
    out.bound.append(Bound(d.name, "남 · 여", "split", d.no, both, [d.codes[c] for c in both]))


def _bind_default(d: di.Dim, couple: bool, age, out: Binding) -> None:
    if (code := d.total()) is not None:
        by = "total"
    elif (code := d.default()) is not None:
        by = "default"
    elif len(d.codes) == 1:
        code, by = next(iter(d.codes)), "total"
    elif couple and (code := di._couple_code(d)) and not age:
        by = "couple"
    else:
        out.unbound.append(_askable(d.name, "", "합계 칸이 없음 (되묻기)", d, list(d.codes)))
        return
    out.bound.append(Bound(d.name, d.codes[code], by, d.no, [code], [d.codes[code]]))


def _askable(
    cond: str, value: str, why: str, d: di.Dim, codes: list[str], said: bool = False
) -> Unbound:
    if not 1 < len(codes) <= di.MAX_ASK_OPTIONS:
        return Unbound(cond, value, why.replace("(되묻기)", "(칸이 많아 되묻지 않음)"))
    options = [(c, d.codes[c]) for c in codes]
    return Unbound(cond, value, why, d.no, d.name, options, said)


_MOVED = {
    "BOTH_FAIL": "app.services.table_binding.rules.binding_review",
    "CHECK_BLOCKED": "app.services.table_binding.rules.binding_review",
    "DIFFER": "app.services.table_binding.rules.binding_review",
    "NOT_COMPARED": "app.services.table_binding.rules.binding_review",
    "ONLY_BINDING": "app.services.table_binding.rules.binding_review",
    "ONLY_CURRENT": "app.services.table_binding.rules.binding_review",
    "QUIET": "app.services.table_binding.rules.binding_review",
    "SAME": "app.services.table_binding.rules.binding_review",
    "_composition_cell": "app.services.table_binding.rules.binding_items",
    "_composition_key": "app.services.table_binding.rules.binding_items",
    "_composition_word": "app.services.table_binding.rules.binding_items",
    "_count_ask": "app.services.table_binding.rules.binding_items",
    "_joint_cells": "app.services.table_binding.rules.binding_items",
    "_related": "app.services.table_binding.rules.binding_items",
    "_says": "app.services.table_binding.rules.binding_items",
    "ask_of": "app.services.table_binding.rules.binding_review",
    "compare": "app.services.table_binding.rules.binding_review",
    "retry_plan": "app.services.table_binding.rules.binding_review",
    "shadow": "app.services.table_binding.rules.binding_review",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
