import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.core.stats_db import StatsNotLoadedError, StatsTableMissing
from app.services.language import agegroup
from app.services.retrieval import search
from app.services.statistics import lookup
from app.services.table_binding import band
from app.services.table_binding import dynamic_indicator as di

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
            "bound": [_compact(asdict(b)) for b in self.bound],
            "unbound": [_compact(asdict(u)) for u in self.unbound],
            **({"skipped": self.skipped} if self.skipped else {}),
        }


def _compact(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [])}


def _age_text(text: str) -> str:
    return agegroup.native_to_digits(re.sub(r"(\d+)\s*살", r"\1세", text or ""))


def _age_span(text: str) -> tuple[int, int | None] | None:
    t = _age_text(text)
    if a := agegroup.span(t):
        return a.lo, a.hi
    if one := agegroup.single_age(t):
        n = int(one.removesuffix("세"))
        return n, n
    return None


def _count_ask(text: str) -> tuple[int, str] | None:
    m = COUNT_ASK.search(text or "")
    if not m:
        return None
    raw = m["n"]
    n = int(raw) if raw.isdigit() else NATIVE_COUNT.get(raw) or SHORT_COUNT[raw]
    op = {"이상": ">=", "넘": ">", "초과": ">", "이하": "<=", "미만": "<"}.get(m["op"] or "", "==")
    return n, op


def _count_cells(ask: tuple[int, str], d: di.Dim) -> list[str]:
    nums = {}
    for code, name in d.codes.items():
        if AGE_CELL.search(name) or search.norm(name).endswith("계"):
            continue
        if m := COUNT_CELL.search(name):
            nums[code] = (int(m[1]), bool(m[2]))
    if len(nums) < MIN_COUNT_CELLS:
        return []
    n, op = ask
    ok = {
        ">=": lambda v, open_: v >= n,
        ">": lambda v, open_: v > n,
        "<=": lambda v, open_: v <= n and not open_,
        "<": lambda v, open_: v < n and not open_,
        "==": lambda v, open_: v == n and not open_,
    }[op]
    return [c for c, (v, open_) in nums.items() if ok(v, open_)]


MIN_OVERLAP = 0.5


def _related(word: str, name: str) -> bool:
    a, b = search.norm(word), search.norm(name)
    if len(a) < 2 or len(b) < 2 or not (a in b or b in a):
        return False
    return min(len(a), len(b)) / max(len(a), len(b)) >= MIN_OVERLAP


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
        if default is None and _is_scenario(d) and not said:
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
        label = _age_label(age)
        if age_dim is not None:
            out.bound.append(Bound("age", label, "age_range", age_dim.no, note=age_dim.name))
        elif parsed.get("age_group"):
            out.skipped.append(f"age {label} (지표 이름의 일부로 봄)")
        elif cells := _age_cells(age, dims, region_dim):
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
        elif _age_span(info.get("tbl_nm") or "") == age:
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
    if comp := _composition_cell(question, dims, skip | set(forced)):
        no, code, span = comp
        name = by_no[no].codes[code]
        out.bound.append(Bound("item", span, "value", no, [code], [name], note="세대구성"))
        used.add((no, code))
        asked_items = [i for i in asked_items if not _composition_word(i, span, name)]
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
        if b := _bind_item(item, dims, skip, hits, titles, age, age_dim, out):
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
        d = _class_dim(cls, dims, region_dim, sex_dim, age_dim)
        aged = any(x.cond == "age" or x.by == "age_range" for x in out.bound)
        if d is not None and d is age_dim and aged:
            out.bound.append(Bound("class", cls, "age_range", d.no, note="연령 조건으로"))
            continue
        if d is None and bands and _said_before_band(cls, question, bands.values()):
            d = by_no[next(no for no, u in bands.items() if _said_before_band(cls, question, [u]))]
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
            and (joint := _joint_cells(question, d))
            and _narrower(d, codes, joint[0])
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
    _bind_topic(slots, parsed, sex, sex_dim, out)
    return out


# 세대구성 일상어 → 칸 이름 조각 ('부부와 결혼 안 한 형제자매' → '부부+미혼형제자매')
COMP_HEADS = {
    "부부": "부부",
    "가구주": "가구주",
    "아버지": "부",
    "아빠": "부",
    "어머니": "모",
    "엄마": "모",
}
COMP_TAILS = [
    (r"형제자매|형제", "미혼형제자매"),
    (r"기타\s*친인척|기타\s*친척|친인척|친척", "기타친인척"),
    (r"미혼\s*자녀|자녀|자식", "미혼자녀"),
    (r"양친|부모님|부모", "양친"),
    (r"한부모", "한부모"),
]
COMP_PAIR = re.compile(
    rf"({'|'.join(COMP_HEADS)})\s*(?:와|과|이랑|랑|하고|및)\s*"
    r"(?:결혼\s*(?:안|않)\s*한|결혼하지\s*않은|미혼인?)?\s*"
    rf"({'|'.join(t for t, _ in COMP_TAILS)})"
)
COMP_ALONE = re.compile(r"부부\s*(?:만|끼리|둘만|둘이서)")
COMP_CELL = re.compile(r"^(\d)세대가구(원?)[_\-]")
GENERATION = re.compile(r"(\d)\s*세대")
COUNT_HOUSEHOLD = re.compile(r"몇\s*가구|가구\s*수|가구가\s*몇")
COUNT_PEOPLE = re.compile(r"몇\s*명|인구|사람")


def _composition_key(question: str) -> tuple[str, str] | None:
    """질문의 세대구성 표현과 그 칸 이름 조각. 없으면 None"""
    if m := COMP_PAIR.search(question):
        head = COMP_HEADS[m.group(1)]
        tail = next(key for pat, key in COMP_TAILS if re.fullmatch(pat, m.group(2)))
        return m.group(0), f"{head}+{tail}"
    if m := COMP_ALONE.search(question):
        return m.group(0), "부부"
    return None


def _composition_cell(
    question: str, dims: list["di.Dim"], skip: set
) -> tuple[int, str, str] | None:
    """질문의 세대구성 표현과 이름이 정확히 같은 칸 하나: (분류 번호, 칸 코드, 질문의 표현).
    가구 · 가구원 칸이 함께 있으면 세는 말(몇 가구 · 몇 명)로 고르고, 'N세대'를 말했으면
    그 세대 칸만"""
    found = _composition_key(question)
    if found is None:
        return None
    span, key = found
    said_gen = GENERATION.search(question)
    hits = []
    for d in dims:
        if d.no in skip:
            continue
        for code, name in d.codes.items():
            m = COMP_CELL.match(name.strip())
            if not m or name.strip()[m.end() :].replace(" ", "") != key:
                continue
            if said_gen and said_gen.group(1) != m.group(1):
                continue
            hits.append((d.no, code, bool(m.group(2))))
    if len(hits) > 1 and len({no for no, _, _ in hits}) == 1:
        people = COUNT_PEOPLE.search(question) and not COUNT_HOUSEHOLD.search(question)
        households = COUNT_HOUSEHOLD.search(question) and not COUNT_PEOPLE.search(question)
        if people or households:
            hits = [h for h in hits if h[2] == bool(people)]
    if len(hits) != 1:
        return None
    no, code, _ = hits[0]
    return no, code, span


def _composition_word(item: str, span: str, cell: str) -> bool:
    """질문 해석의 조건이 세대구성 표현의 일부인가
    ('부부' · '기타 친척' · '1세대' · '부부만 사는 가구')"""
    n, s = search.norm(item), search.norm(span)
    if not n:
        return False
    if n in s or s in n:
        return True
    gen = GENERATION.search(item)
    if not gen:
        return False
    word = f"{gen.group(1)}세대"
    return cell.startswith(word) and n.startswith(word)


PART_SPLIT = re.compile(r"[_+\-\s·,()/]+")
GROUP_SPLIT = re.compile(r"[_\-]")


def _says(word: str, part: str) -> bool:
    """질문 낱말이 칸 이름 조각을 가리키는가: 조각에 그대로 들었거나, 첫 · 끝 글자가 같고 글자가
    차례대로 든 한 글자 줄임 ('친척' → '친인척')"""
    if word in part:
        return True
    if len(word) < 2 or len(part) != len(word) + 1 or part[0] != word[0] or part[-1] != word[-1]:
        return False
    rest = iter(part)
    return all(ch in rest for ch in word)


def _joint_cells(question: str, d: "di.Dim") -> list[str]:
    """질문 낱말 하나하나는 이 분류의 끝 칸 여럿에 걸려 칸을 정하지 못할 때 (_text_hits 는 칸이
    셋 이상 걸린 낱말을 버린다) 그 낱말들이 모두 든 칸. 그 칸 이름의 조각(묶음 이름 뒤)을 질문이
    모두 말한 칸이 하나뿐이면 그 칸, 낱말들이 든 칸이 한 묶음의 전부면 그 묶음의 계.
    아니면 [] (합계 칸으로 두는 기존 규칙). '부부와 결혼 안 한 형제자매가 함께 사는 가구' →
    부부 · 형제자매가 모두 든 칸 둘 중 이름 조각을 모두 말한 '1세대가구_부부+미혼형제자매'"""
    leaves = di._leaf_codes(d)
    tokens = [search.norm(di.JOSA_TAIL.sub("", t)) for t in question.split()]
    tokens = [t for t in tokens if len(t) >= 2 and not t.isdigit()]
    parts = {}
    for c in leaves:
        name = d.codes[c]
        head = GROUP_SPLIT.split(name.strip())[0] if GROUP_SPLIT.search(name) else ""
        body = name.strip()[len(head) :] if head else name
        parts[c] = [search.norm(p) for p in PART_SPLIT.split(body) if search.norm(p)]
    hits = {}
    for w in tokens:
        if w in di.GENERIC_WORDS:
            continue
        found = {
            c for c in leaves if any(_says(w, p) for p in [search.norm(d.codes[c]), *parts[c]])
        }
        if found:
            hits[w] = found
    if not hits or all(len(f) <= di.MAX_WORD_CELLS for f in hits.values()):
        return []  # 낱말 하나로 칸이 정해지거나 걸린 낱말이 없다: 기존 규칙이 맡는다
    common = set.intersection(*hits.values())
    if not common:
        return []
    told = [c for c in common if all(any(_says(t, p) for t in tokens) for p in parts[c])]
    if len(told) == 1:
        return told
    total = di._group_total(d, [c for c in leaves if c in common])
    return [total] if total else []


def _narrower(d: "di.Dim", codes: list[str], joint: str) -> bool:
    """낱말이 모두 든 칸(joint)을 잇는가: 글자 매칭이 이 분류에서 아무 칸도 못 잡았거나, 잡은 칸이
    그 칸이 든 묶음의 계 하나뿐일 때 ('1세대 가구' → '1세대가구_계' 인데 '부부와 기타 친척'까지
    말했으면 '1세대가구_부부+기타 친인척')"""
    if not codes:
        return True
    if len(codes) != 1 or not di.is_subtotal(d.codes[codes[0]]):
        return False
    group = search.norm(di._label_name(d.codes[codes[0]]))
    name = d.codes[joint]
    return GROUP_SPLIT.search(name) is not None and (
        search.norm(GROUP_SPLIT.split(name.strip())[0]) == group
    )


MATCHED_BY = {"value", "forced", "dim", "band"}


def _bind_topic(slots, parsed, sex, sex_dim, out: Binding) -> None:
    linked = {"item", "class"}
    if any(
        b.by in MATCHED_BY or (b.by in ("table", "age_range") and b.cond in linked)
        for b in out.bound
    ):
        return
    if sex in ("남", "여") and sex_dim is not None:
        return
    topic = (slots or {}).get("topic") or parsed.get("term") or parsed.get("indicator") or ""
    out.unbound.append(Unbound("topic", topic, "질문의 말과 맞는 칸이 없음"))


def _is_scenario(d: "di.Dim") -> bool:
    names = [search.norm(n) for n in d.codes.values()]
    return len(names) >= 2 and sum("추계" in n for n in names) * 2 > len(names)


def _age_cells(age: tuple, dims: list, region_dim: int | None) -> tuple[int, list[str]] | None:
    for d in dims:
        if d.no == region_dim:
            continue
        codes = [c for c, n in d.codes.items() if _age_span(n) == age]
        if codes:
            return d.no, codes
    return None


def _within(span: tuple, age: tuple) -> bool:
    lo, hi = age
    s_lo, s_hi = span
    return lo <= s_lo and (hi is None or (s_hi is not None and s_hi <= hi))


def _age_label(age: tuple) -> str:
    lo, hi = age
    return f"{lo}세 이상" if hi is None else f"{lo}~{hi}세"


def _bind_item(item, dims, skip, hits, titles, age, age_dim, out) -> "Bound | None | bool":
    key = search.norm(item)
    words = _words(item) or ([key] if len(key) >= 2 else [])
    for b in out.bound:
        if b.by == "forced" and words and all(w in search.norm(b.names[0]) for w in words):
            return Bound("item", item, "forced", b.dim, list(b.codes), list(b.names))
    for no, codes in hits.items():
        d = next(x for x in dims if x.no == no)
        near = [c for c in codes if _related(item, d.codes[c])]
        if near:
            return Bound("item", item, "value", no, near, [d.codes[c] for c in near])
    if ask := _count_ask(item):
        for d in dims:
            if d.no in skip:
                continue
            if found := _count_cells(ask, d):
                names = [d.codes[c] for c in found]
                return Bound("item", item, "value", d.no, found, names, note="수 범위")
    words = _words(item)
    if len(words) >= 2:
        cover = [
            (d.no, c)
            for d in dims
            if d.no not in skip
            for c, n in d.codes.items()
            if all(w in search.norm(n) for w in words)
        ]
        if len(cover) == 1:
            no, code = cover[0]
            name = next(x for x in dims if x.no == no).codes[code]
            return Bound("item", item, "value", no, [code], [name], note="낱말 모두 포함")
    for d in dims:
        if d.no in skip:
            continue
        same = [c for c, n in d.codes.items() if search.stem(n) == search.stem(key)]
        if len(same) == 1:
            return Bound("item", item, "value", d.no, same, [d.codes[same[0]]], note="낱말 줄기")
    if (span := _age_span(item)) is not None:
        if age is not None and _within(span, age):
            return False
        if age is None and age_dim is not None:
            return Bound("item", item, "age_range", age_dim.no, note=MISSED_AGE)
        if span == _age_span(titles[0]):
            return Bound("item", item, "table", note="표 이름의 연령 범위")
    if len(key) >= 2 and any(key in t for t in titles):
        return Bound("item", item, "table", note="표 이름")
    return None


JOINERS = {"및", "와", "과", "랑", "이랑", "하고", "또는", "그리고", "중", "의"}


def _words(text: str) -> list[str]:
    parts = re.split(r"[^0-9A-Za-z가-힣]+", text or "")
    return [search.norm(p) for p in parts if len(search.norm(p)) >= 2 and p not in JOINERS]


def _said_before_band(cls: str, question: str, unions) -> bool:
    """'혼인 지속기간 5년 미만': 분류 이름 바로 뒤에 구간을 말했다 (표가 그 축을 다른 이름으로
    불러도 그 구간의 축이다)"""
    text = di._norm(question)
    word = di._norm(cls)
    return any(word + di._norm(u.label) in text for u in unions if not u.defined)


def _class_dim(cls, dims, region_dim, sex_dim, age_dim) -> "di.Dim | None":
    raw = search.norm(cls)
    if raw in ("성별", "성", "남녀", "남녀별"):
        return sex_dim
    key = raw.removesuffix("별")
    key = search.CLASS_ALIAS.get(key, key)
    if key == "연령":
        return age_dim
    return next(
        (d for d in dims if d.no != region_dim and key and key in search.norm(d.name)), None
    )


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


def _bind_default(d: "di.Dim", couple: bool, age, out: Binding) -> None:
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
    cond: str, value: str, why: str, d: "di.Dim", codes: list[str], said: bool = False
) -> Unbound:
    if not 1 < len(codes) <= di.MAX_ASK_OPTIONS:
        return Unbound(cond, value, why.replace("(되묻기)", "(칸이 많아 되묻지 않음)"))
    options = [(c, d.codes[c]) for c in codes]
    return Unbound(cond, value, why, d.no, d.name, options, said)


def ask_of(b: Binding, unsaid: bool = False) -> "di.Ask | None":
    """못 이은 조건이 모두 '칸 고르기'면 첫 분류를 되묻는다.

    이은 칸은 고정해 두고, 답을 받은 뒤 다시 계산한다.

    맞는 칸이 없는 조건이 하나라도 있으면 되묻지 않는다 (골라도 답이 안 나오므로 답변 불가 쪽).
    unsaid=False면 질문이 가리킨 분류만 되묻는다. 합계 칸이 없는 분류는 recell이 먼저 본다.
    """
    if not b.unbound or any(not u.options or not (u.said or unsaid) for u in b.unbound):
        return None
    u = b.unbound[0]
    forced = {
        x.dim: x.codes[0]
        for x in b.bound
        if x.dim is not None and x.dim != u.dim and len(x.codes) == 1
    }
    return di.Ask(u.dim, u.dim_name, list(u.options), forced)


SAME, DIFFER = "같음", "다름"
NOT_COMPARED = "견주지 않음 (비율 · 구성비)"
CHECK_BLOCKED = "칸 같음 · 계산 검사에서 막힘"
ONLY_BINDING, ONLY_CURRENT, BOTH_FAIL = "잇기만 성공", "지금 계산만 성공", "둘 다 실패"


def current_picks(plan: "di.Plan | None") -> dict[int, list[str]]:
    if plan is None:
        return {}
    out = {no: [code] for no, code in plan.pick.items()}
    if plan.multi:
        no, codes, _ = plan.multi
        out[no] = list(codes)
    if plan.split_sex and plan.sex_dim is not None:
        out[plan.sex_dim.no] = [plan.sex_dim.sex_codes()[s] for s in ("남", "여")]
    return out


def compare(b: Binding, plan: "di.Plan | None", ok: bool) -> dict[str, Any]:
    bound = b.status == BOUND
    if not ok and (plan is None or not bound):
        return {"vs_current": ONLY_BINDING if bound else BOTH_FAIL}
    if not bound:
        return {"vs_current": ONLY_CURRENT}
    cur, mine = current_picks(plan), b.picks()
    dims = {d.no: d for d in di.schema(b.tbl_id)[0]}
    diff = [
        {"dim": dims[x.dim].name, "current": ["연령 조건 없음"], "binding": [x.value]}
        for x in b.bound
        if x.note == MISSED_AGE and x.dim in dims
    ]
    for no in sorted(set(cur) | set(mine)):
        if no not in cur or no not in mine or set(cur[no]) == set(mine[no]):
            continue
        d = dims.get(no)
        names = d.codes if d else {}
        diff.append(
            {
                "dim": d.name if d else no,
                "current": [names.get(c, c) for c in cur[no]],
                "binding": [names.get(c, c) for c in mine[no]],
            }
        )
    if diff:
        return {"vs_current": DIFFER, "diff": diff}
    return {"vs_current": SAME if ok else CHECK_BLOCKED}


def shadow(
    tbl_id: str,
    question: str,
    parsed: dict,
    slots: dict | None,
    plan,
    ok: bool,
    forced: dict[int, str] | None = None,
) -> dict[str, Any] | None:
    try:
        b = bind(tbl_id, question, parsed, slots, forced)
        if parsed.get("type") == "composition" or di.PCT_ASK.search(question):
            return {**b.to_dict(), "vs_current": NOT_COMPARED}
        return {**b.to_dict(), **compare(b, plan, ok)}
    except di.StatsTableMissing:
        return None
    except Exception:
        logger.exception("잇기 기록 실패: %s", tbl_id)
        return {"error": "잇기 실패"}


RANK_SKIP = re.compile(r"기타|미상")


QUIET = ("total", "default", "couple")
RANK_ASK = re.compile(r"\d+\s*위|순위|제일|가장")


@dataclass
class Retry:
    forced: dict[int, str]
    multi: tuple[int, list[str], str] | None
    parsed: dict
    quiet: dict[int, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "forced": self.forced,
            "multi": list(self.multi) if self.multi else None,
            "quiet": self.quiet,
        }


def _subject_part(tbl_id: str, d: "di.Dim", codes: list[str], question: str) -> str | None:
    """항목에서 표가 세는 대상 칸과 다른 칸 둘이 걸렸고 질문이 두 칸을 더하라고 하지 않았으면
    다른 칸 ('농사짓거나 어업 하는 남자가 외국 여자랑' → '외국인 아내'). 규칙 칸 고르기
    (dynamic_indicator.build)와 같은 판단이다: '-거나'가 두 칸을 잇지 않으면 합이 아니다"""
    if d.no != 0 or len(codes) != 2:
        return None
    if di.ADD_WORDS.search(question) or di._or_links(question, d, codes):
        return None
    try:
        part = di._subject_part(d, codes, lookup._table(tbl_id).get("tbl_nm") or "")
        if part is None:
            return None
        # 다른 칸이 대상 칸 안의 값인지 자료로 확인한다 (다른 분류는 모두 계 칸으로)
        dims, region_dim, _ = di.schema(tbl_id)
        fixed = {}
        for o in dims:
            if o.no in (d.no, region_dim):
                continue
            if (total := o.total()) is None:
                return None
            fixed[o.col] = total
        whole = next(c for c in codes if c != part)
        src = {"table": tbl_id, "item_id": whole, "filters": fixed}
        return part if di.part_within_whole(src, "item_id", [part], whole) is None else None
    except (StatsTableMissing, StatsNotLoadedError):
        return None  # 표 정보 · 자료를 읽지 못하면 좁히지 않는다 (지금처럼 합 · 비교)


def retry_plan(b: Binding, question: str, parsed: dict, ratio_ok: bool = False) -> Retry | None:
    if b.status != BOUND:
        return None
    ratio = parsed.get("type") == "composition" or bool(di.PCT_ASK.search(question))
    if ratio and not ratio_ok:
        return None
    dims = {d.no: d for d in di.schema(b.tbl_id)[0]}
    forced: dict[int, str] = {}
    quiet: dict[int, str] = {}
    multi = None
    q = dict(parsed)
    for x in b.bound:
        if x.by == "table" and x.cond == "sex":
            q["sex"] = None
        if x.by in ("table", "value", "forced") and x.cond == "age":
            q["ages"] = None
        if x.note == MISSED_AGE and (span := _age_span(x.value)):
            q["ages"] = [list(span)]
        if x.dim is None or x.by in ("age_range", "region", "split"):
            continue
        if x.by == "dim":
            d = dims[x.dim]
            rank = (
                parsed.get("type") == "rank"
                or bool(di.TOP_N.search(question))
                or bool(RANK_ASK.search(question))
            )
            codes = [c for c in di._leaf_codes(d) if not (rank and RANK_SKIP.search(d.codes[c]))]
            # '국적별 이혼 통계'처럼 분류를 통째로 물은 말은 비교가 아니라 목록이다. 비교 말이
            # 없는데 compare 로 두면 가장 큰 칸과 가장 작은 칸을 견준 답이 나갔다 (11/30 S-40)
            compare = di._multi_op(question) == "compare"
            group = (x.dim, codes, "rank" if rank else "compare" if compare else "list")
        elif len(x.codes) > 1:
            if (part := _subject_part(b.tbl_id, dims[x.dim], x.codes, question)) is not None:
                if forced.get(x.dim, part) != part:
                    return None
                forced[x.dim] = part
                continue
            group = (x.dim, list(x.codes), di._multi_op(question) or "sum")
        else:
            if forced.get(x.dim, x.codes[0]) != x.codes[0]:
                return None
            forced[x.dim] = x.codes[0]
            if x.by in QUIET:
                quiet[x.dim] = x.by
            continue
        if multi is not None and multi[0] != group[0]:
            return None
        multi = group
    if multi is not None:
        if ratio:
            return None
        forced.pop(multi[0], None)
        quiet.pop(multi[0], None)
    return Retry(forced, multi, q, quiet)
