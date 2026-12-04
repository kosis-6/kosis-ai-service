"""지표·연령·분류 항목을 표의 조회 칸과 연결한다."""

from __future__ import annotations

import re

from app.services.language import agegroup
from app.services.retrieval import search
from app.services.table_binding import binding
from app.services.table_binding import dynamic_indicator as di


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
    m = binding.COUNT_ASK.search(text or "")
    if not m:
        return None
    raw = m["n"]
    n = int(raw) if raw.isdigit() else binding.NATIVE_COUNT.get(raw) or binding.SHORT_COUNT[raw]
    op = {"이상": ">=", "넘": ">", "초과": ">", "이하": "<=", "미만": "<"}.get(m["op"] or "", "==")
    return n, op


def _count_cells(ask: tuple[int, str], d: di.Dim) -> list[str]:
    nums = {}
    for code, name in d.codes.items():
        if binding.AGE_CELL.search(name) or search.norm(name).endswith("계"):
            continue
        if m := binding.COUNT_CELL.search(name):
            nums[code] = (int(m[1]), bool(m[2]))
    if len(nums) < binding.MIN_COUNT_CELLS:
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


def _composition_cell(question: str, dims: list[di.Dim], skip: set) -> tuple[int, str, str] | None:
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


def _joint_cells(question: str, d: di.Dim) -> list[str]:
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


def _narrower(d: di.Dim, codes: list[str], joint: str) -> bool:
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


def _bind_topic(slots, parsed, sex, sex_dim, out: binding.Binding) -> None:
    linked = {"item", "class"}
    if any(
        b.by in MATCHED_BY or (b.by in ("table", "age_range") and b.cond in linked)
        for b in out.bound
    ):
        return
    if sex in ("남", "여") and sex_dim is not None:
        return
    topic = (slots or {}).get("topic") or parsed.get("term") or parsed.get("indicator") or ""
    out.unbound.append(binding.Unbound("topic", topic, "질문의 말과 맞는 칸이 없음"))


def _is_scenario(d: di.Dim) -> bool:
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


def _bind_item(item, dims, skip, hits, titles, age, age_dim, out) -> binding.Bound | None | bool:
    key = search.norm(item)
    words = _words(item) or ([key] if len(key) >= 2 else [])
    for b in out.bound:
        if b.by == "forced" and words and all(w in search.norm(b.names[0]) for w in words):
            return binding.Bound("item", item, "forced", b.dim, list(b.codes), list(b.names))
    for no, codes in hits.items():
        d = next(x for x in dims if x.no == no)
        near = [c for c in codes if _related(item, d.codes[c])]
        if near:
            return binding.Bound("item", item, "value", no, near, [d.codes[c] for c in near])
    if ask := _count_ask(item):
        for d in dims:
            if d.no in skip:
                continue
            if found := _count_cells(ask, d):
                names = [d.codes[c] for c in found]
                return binding.Bound("item", item, "value", d.no, found, names, note="수 범위")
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
            return binding.Bound("item", item, "value", no, [code], [name], note="낱말 모두 포함")
    for d in dims:
        if d.no in skip:
            continue
        same = [c for c, n in d.codes.items() if search.stem(n) == search.stem(key)]
        if len(same) == 1:
            return binding.Bound(
                "item", item, "value", d.no, same, [d.codes[same[0]]], note="낱말 줄기"
            )
    if (span := _age_span(item)) is not None:
        if age is not None and _within(span, age):
            return False
        if age is None and age_dim is not None:
            return binding.Bound("item", item, "age_range", age_dim.no, note=binding.MISSED_AGE)
        if span == _age_span(titles[0]):
            return binding.Bound("item", item, "table", note="표 이름의 연령 범위")
    if len(key) >= 2 and any(key in t for t in titles):
        return binding.Bound("item", item, "table", note="표 이름")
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


def _class_dim(cls, dims, region_dim, sex_dim, age_dim) -> di.Dim | None:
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
