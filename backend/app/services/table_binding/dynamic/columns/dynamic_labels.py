"""표의 항목·분류 이름에 들어 있는 표현을 질문과 맞춘다."""

from __future__ import annotations

import re
from collections.abc import Collection
from difflib import SequenceMatcher

from app.services import qa
from app.services.language import agegroup
from app.services.statistics import indicators
from app.services.table_binding import cell_pick
from app.services.table_binding.dynamic import dynamic_names, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.columns import (
    dynamic_count_axes,
    dynamic_places,
    dynamic_selection,
    dynamic_sexes,
)

NOT_DOING_CELL = re.compile(r"(?:안함|못함|않(?:음|았음|은사람|는다))$")


NOT_DOING_SAID = re.compile(r"안\s*(?:하|해|한|함)|않|못|없|아닌|아니")


def _not_asked(question: str, name: str) -> bool:
    """질문은 하는 쪽을 말했는데 하지 않는 쪽의 칸인가."""
    cell = dynamic_schema.TOTAL_SUFFIX.sub("", dynamic_schema._norm(name))
    return bool(NOT_DOING_CELL.search(cell)) and not NOT_DOING_SAID.search(question)


def _text_hits(
    question: str, dims: list[dynamic_schema.Dim], skip: set[int], subject: str = ""
) -> dict[int, list[str]]:
    q = dynamic_places.table_words(question)
    spans = []
    counted = dynamic_schema._norm(dynamic_ratio_values.table_subject(subject))
    weak: set[tuple[int, str]] = set()
    for d in dims:
        if d.no in skip:
            continue
        for code, name in d.codes.items():
            n = dynamic_schema._norm(name)
            if len(n) < 2 or n in dynamic_schema.TOTAL_NAMES:
                continue
            bare = dynamic_schema.TOTAL_SUFFIX.sub("", n)
            words = {n, bare} if len(bare) >= 2 else {n}
            if len(bare) > 2 and bare.endswith("함") and not NOT_DOING_SAID.search(question):
                words.add(bare[:-1])
            for word in words:
                found = [
                    (m.start(), m.end(), d.no, code)
                    for m in re.finditer(dynamic_places._whole(word), q)
                ]
                if found and word == bare != n and bare == counted:
                    weak.add((d.no, code))
                spans += found
    kept = [
        a
        for a in spans
        if not any(b[0] <= a[0] and a[1] <= b[1] and b[1] - b[0] > a[1] - a[0] for b in spans)
    ]
    hits: dict[int, list[str]] = {}
    for *_, no, code in kept:
        hits.setdefault(no, [])
        if code not in hits[no]:
            hits[no].append(code)
    for no, codes in list(hits.items()):
        d = next(x for x in dims if x.no == no)
        if (strong := [c for c in codes if (no, c) not in weak]) and len(strong) < len(codes):
            hits[no] = strong
        elif not strong and _points_inside(question, d, set(codes), counted):
            hits.pop(no)
    named = {dynamic_schema._norm(d.codes[c]) for d in dims if d.no for c in hits.get(d.no, [])}
    for d in dims:
        if d.no in skip or d.no in hits:
            continue
        if found := _word_hits(question, d, subject, named if d.no == 0 else frozenset()):
            hits[d.no] = found
    for no, codes in dynamic_names._entry_year_cells(
        dims, subject, qa.slots.entry_cohort_years(question)
    ).items():
        if no not in skip:
            hits[no] = codes
    for no, (codes, _) in dynamic_count_axes._child_count_cells(
        question, dims, skip, subject
    ).items():
        hits.pop(no, None)
        if codes:
            hits[no] = codes
    for no, (codes, _) in dynamic_count_axes._order_cells(question, dims, skip).items():
        if codes and no not in hits:
            hits[no] = codes
    return hits


MAX_WORD_CELLS = 2


GENERIC_WORDS = {
    "인구", "이상", "이하", "미만", "전체", "합계", "소계", "기타", "가구", "건수", "사람",
}  # fmt: skip


CATEGORY_GENERIC = GENERIC_WORDS - {"기타"}


JOSA_TAIL = re.compile(
    r"(이랑|랑|하고|와|과|이나|나|으로|로|에서|에|의|은|는|이|가|을|를|도|만|중에|중|들)$"
)


NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _same_numbers(word: str, name: str) -> bool:
    """낱말의 숫자가 칸 이름에 같은 수로 있는지 본다.

    앞뒤 글자만 견주면 '2024년'의 '20'과 '4년'이 '20∼24년'에 맞아 버린다.
    """
    return set(NUMBER.findall(word)) <= set(NUMBER.findall(name))


DENIED = re.compile(r"\([^()]*(?:없음|제외)\s*\)")


def _held(label: str) -> str:
    return DENIED.sub("", label)


def _word_hits(
    question: str, d: dynamic_schema.Dim, subject: str = "", named: Collection[str] = frozenset()
) -> list[str]:
    """질문 낱말이 이름에 들어 있는 칸을 찾는다.

    표 이름에도 있는 낱말은 표의 주제일 수 있어, 여러 칸에 걸리면 이름이 똑같은 칸만 남기고 더 긴
    낱말의 일부로만 걸리면('외국인'과 '외국인근로자') 세지 않는다. 낱말 그대로 있거나 지역 칸이면
    센다. 항목은 '주제 + 단위' 이름이 흔해 하나에만 걸리면 센다.

    Args:
        question: 사용자 질문.
        d: 칸을 찾을 분류.
        subject: 표 이름.
        named: 다른 분류의 칸 이름으로 이미 쓴 낱말. 이 분류에서는 보지 않는다.

    Returns:
        칸 코드 목록.
    """
    topic = dynamic_schema._norm(subject)
    words = []
    for token in question.split():
        w = dynamic_schema._norm(JOSA_TAIL.sub("", token))
        if len(w) >= 2 and w not in GENERIC_WORDS and w not in named and not w.isdigit():
            words.append(w)
    whole = {d.total()} | {
        c
        for c, n in d.codes.items()
        if dynamic_selection.is_subtotal(n) or dynamic_schema._norm(n).endswith("전체")
    }
    cells = [
        (c, dynamic_schema._norm(_held(n)))
        for c, n in d.codes.items()
        if c not in whole and not _not_asked(question, n)
    ]
    out: list[str] = []
    for w in words:
        found = [
            c
            for c, n in cells
            if w in n or (len(w) >= 4 and w[:2] in n and w[-2:] in n and _same_numbers(w, n))
        ]
        if topic and w in topic:
            if len(found) > 1:
                found = [c for c in found if dynamic_schema._norm(d.codes[c]) == w]
            elif d.no != 0:
                found = [
                    c
                    for c in found
                    if dynamic_sexes._as_word(w, d.codes[c])
                    or dynamic_places._is_place_cell(d.codes[c])
                ]
        if len(found) <= MAX_WORD_CELLS:
            out += [c for c in found if c not in out]
    return out


CELL_TOKEN = re.compile(r"[0-9A-Za-z가-힣]+")


def _cell_words(question: str, counted: str) -> list[str]:
    """칸 이름과 견줄 질문 낱말을 고른다.

    조사를 뗀 말과 그대로의 말을 모두 쓰고 일상어는 표의 말로 바꾼다. 표가 세는 대상('가구')과 세는
    말('몇 개'의 '개')은 뺀다.
    """
    tokens = question.split()
    words = []
    for i, token in enumerate(tokens):
        before = tokens[i - 1] if i else ""
        if before == "몇" or before in agegroup.NATIVE_COUNT or before.isdigit():
            continue
        n = dynamic_schema._norm(token)
        said = [n, dynamic_schema._norm(JOSA_TAIL.sub("", token))]
        if len(n) > 1 and n.endswith(OR_TAIL):
            said.append(n[:-1])
        for w in said:
            w = dynamic_schema.SAME_WORDS.get(w, w)
            if w and w != counted and not w.isdigit():
                words.append(w)
    return list(dict.fromkeys(words))


def _points_inside(question: str, d: dynamic_schema.Dim, totals: set[str], counted: str) -> bool:
    """질문 낱말이 이 분류의 합계가 아닌 칸을 가리키는지 본다.

    칸 하나로 정하지 못해도 된다. 칸 이름의 낱말과 똑같으면 한 글자도 센다('개'와 '단일-개').
    """
    cells = [n for c, n in d.codes.items() if c not in totals and c != d.total()]
    names = [dynamic_schema._norm(n) for n in cells]
    tokens = {t for n in cells for t in CELL_TOKEN.findall(n)}
    for w in _cell_words(question, counted):
        if w in tokens or (len(w) >= 2 and any(w in n for n in names)):
            return True
    return False


OR_TAIL = "나"


OR_WORDS = {"또는", "혹은", "아니면"}


def _or_joined(question: str) -> set[str]:
    """'A나 B' · 'A 또는 B'로 뒤 말과 이어진 낱말 A (일상어는 표의 말로).

    '얼마나'처럼 조사가 아닌 '나'도 걸리지만, 쓰는 쪽(_category_words)이 칸에 걸린 낱말만 보므로
    칸이 없는 말은 상관없다.
    """
    tokens = question.split()
    out: set[str] = set()
    for i, token in enumerate(tokens[:-1]):
        n = dynamic_schema._norm(token)
        said: set[str] = set()
        if len(n) > 1 and n.endswith(OR_TAIL):
            said = {n[:-1]}
            if n.endswith("이" + OR_TAIL) and len(n) > 2:
                said.add(n[:-2])
        elif tokens[i + 1] in OR_WORDS:
            said = {n, dynamic_schema._norm(JOSA_TAIL.sub("", token))}
        out |= {dynamic_schema.SAME_WORDS.get(w, w) for w in said if w}
    return out


def _category_words(
    question: str, dims: list[dynamic_schema.Dim], skip: set[int], tbl_nm: str = ""
) -> tuple[int, list[str], list[str]] | None:
    """질문 낱말을 낱말 그대로 가진 끝 칸들을 한 분류에서 찾는다.

    낱말 하나가 칸 여럿에 걸려야 한다. 'A나 B'로 이어진 낱말이 같은 분류에 걸리면 합치고 겹치는 칸은
    한 번만 센다.

    Returns:
        (분류 번호, 칸 코드 목록, 쓴 낱말 목록). 없으면 None.
    """
    words = _cell_words(question, dynamic_schema._norm(dynamic_ratio_values.table_subject(tbl_nm)))
    either = _or_joined(question)
    for d in dims:
        if d.no in skip:
            continue
        leaves = dynamic_selection._leaf_codes(d)

        def having(w: str, leaves=leaves, d=d) -> list[str]:
            return [c for c in leaves if w in CELL_TOKEN.findall(_held(d.codes[c]))]

        for w in words:
            if w in CATEGORY_GENERIC:
                continue
            codes = having(w)
            if len(codes) < 2:
                continue
            if _points_fewer(question, w, [d.codes[c] for c in codes]):
                continue
            used = [w]
            others = [o for o in words if o != w and o not in CATEGORY_GENERIC and having(o)]
            if others and either & {w, *others}:
                used += others
                union = {c for o in used for c in having(o)}
                codes = [c for c in leaves if c in union]
            return d.no, codes, used
    return None


def _points_fewer(question: str, word: str, names: list[str]) -> bool:
    """질문 글과 더 길게 겹치는 칸이 그 낱말의 칸 중 일부뿐인지 본다.

    '외국인 아내와의 이혼'은 '외국인'이 든 두 칸 중 '외국인 아내의 이혼'만 가리키므로 더하면 안
    된다. 겹침이 낱말뿐이면 그 칸들을 모두 가리킨다.
    """
    text = dynamic_schema._norm(question)

    def overlap(name: str) -> int:
        cell = dynamic_schema._norm(name)
        return (
            SequenceMatcher(None, text, cell, autojunk=False)
            .find_longest_match(0, len(text), 0, len(cell))
            .size
        )

    sizes = [overlap(n) for n in names]
    best = max(sizes)
    return best > len(dynamic_schema._norm(word)) and sizes.count(best) < len(sizes)


def _category_sum(
    question: str, dims: list[dynamic_schema.Dim], skip: set[int], tbl_nm: str = ""
) -> tuple | None:
    """질문 낱말이 든 끝 칸들을 더하는 조건을 만든다.

    '개 키우는 가구'는 '단일-개'와 '복합-개+고양이'처럼 나뉜 칸을 모두 더해야 전체가 된다. 칸끼리
    겹치지 않는지는 _leaves_overlap이 확인한다.

    Returns:
        ((분류 번호, 칸 코드 목록, "sum"), 쓴 낱말). 없으면 None.
    """
    if (found := _category_words(question, dims, skip, tbl_nm)) is None:
        return None
    no, codes, used = found
    d = next((x for x in dims if x.no == no), None)
    if d is not None and dynamic_schema._group_total(d, list(codes)):
        return None
    if d is not None and set(codes) == set(d.sex_codes().values()):
        return None
    if d is not None and dynamic_sexes._sex_split(d, list(codes)):
        return None
    return (no, codes, "sum"), " 또는 ".join(used)


def term_variants(term: str) -> list[str]:
    """지표 이름과 동의어로 바꾼 이름을 모은다('외국인 신부'와 '외국인 아내')."""
    from app.services.retrieval import synonyms

    out = [term]
    for phrase, to in synonyms.load().items():
        if phrase in term and to not in out:
            out.append(term.replace(phrase, to))
    return out


def _term_in(term: str, texts: list[str]) -> bool:
    texts = [dynamic_schema._norm(t) for t in texts if t]
    return any(
        len(v := dynamic_schema._norm(x)) >= 4 and any(v in t for t in texts)
        for x in term_variants(term)
        if x
    )


def term_in_title(term: str, tbl_nm: str) -> bool:
    """지표 이름이나 동의어가 표 제목에 그대로 있는지 본다."""
    return _term_in(term, [tbl_nm])


def term_in_axis(term: str, dims: list[dynamic_schema.Dim]) -> bool:
    """지표 이름이나 동의어가 분류 이름에 그대로 있는지 본다.

    있으면 그 분류의 계 칸이 그 대상 전체라, 칸 이름에 그 말이 없어도 그 표로 답한다.
    """
    return _term_in(term, [d.name for d in dims if d.no != 0])


def settled_options(plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim]) -> list[dict]:
    """합계로 둔 분류와 그 후보 칸을 모은다."""
    by_no = {d.no: d for d in dims}
    return [
        {
            "dim_no": no,
            "col": by_no[no].col,
            "dim_name": by_no[no].name,
            "chosen": plan.pick.get(no),
            "options": [[c, n] for c, n in opts],
        }
        for no, opts in plan.settled.items()
        if no in by_no
    ]


def _unsettled(d: dynamic_schema.Dim, codes: list[str]) -> str:
    """칸을 정하지 못했을 때의 이유.

    후보가 적으면 이름을 적어 답변 불가 안내에 쓴다.
    """
    if 1 < len(codes) <= dynamic_selection.MAX_ASK_OPTIONS:
        return f"{d.name}에서 칸을 고르지 못함 (후보: {', '.join(d.codes[c] for c in codes)})"
    return f"{d.name}에서 칸을 고르지 못함"


def _or_links(question: str, d: dynamic_schema.Dim, codes: list[str]) -> bool:
    """'또는', '이나', '-거나'가 고른 칸들을 잇는지 본다.

    그 말 앞의 낱말이 고른 칸 이름에 있어야 한다. '농사짓거나 어업 하는 남자'는 '외국인 아내' 칸을
    잇지 않는다.
    """
    names = [dynamic_schema._norm(d.codes[c]) for c in codes]
    tokens = question.split()
    for i, token in enumerate(tokens):
        joined = tokens[i + 1] in OR_WORDS if i + 1 < len(tokens) else False
        if not (dynamic_selection.OR_TOKEN.search(token) or joined):
            continue
        said = [dynamic_selection.OR_TOKEN.sub("", token) if not joined else token]
        if i and token.endswith("거나"):
            said.append(tokens[i - 1])
        for w in said:
            w = dynamic_schema._norm(JOSA_TAIL.sub("", w)) or dynamic_schema._norm(w)
            w = dynamic_schema.SAME_WORDS.get(w, w)
            if w and any(w in n for n in names):
                return True
    return False


def _subject_part(d: dynamic_schema.Dim, codes: list[str], tbl_nm: str) -> str | None:
    """표가 세는 대상 칸과 다른 칸이 함께 걸렸으면 다른 칸을 고른다.

    대상 칸은 표 주제를 말했을 뿐이고 질문은 다른 칸으로 좁혔다. 그 칸이 대상 안의 값인지는 build가
    자료로 확인한다.

    Returns:
        다른 칸의 코드. 그런 짝이 아니면 None.
    """
    if d.no != 0 or len(codes) != 2:
        return None
    whole = dynamic_ratio_values._item_whole(d, tbl_nm)
    return next((c for c in codes if c != whole), None) if whole in codes else None


def _settle(
    plan: dynamic_schema.Plan, d: dynamic_schema.Dim, codes: list[str], tbl_nm: str, household_table
) -> str | None:
    """질문 말에 칸 여럿이 걸렸는데 더하기 · 비교 뜻이 없을 때.

    사용자에게 묻지 않는다: 합계 칸이 있으면 합계로 답하고 그렇게 했다고 안내, 없으면 고르지 못한
    이유(답변 불가).
    """
    total = d.total() or (dynamic_ratio_values._item_whole(d, tbl_nm) if household_table else None)
    names = " · ".join(d.codes[c] for c in codes[: dynamic_selection.MAX_ASK_OPTIONS])
    plan.settled[d.no] = [(c, d.codes[c]) for c in codes]
    if total is None:
        plan.pick[d.no] = codes[0]
        plan.defaults.append(
            f"{d.name}: {d.codes[codes[0]]} (질문의 '{names}' 중 하나를 정하지 못해 첫 후보)"
        )
        return None
    plan.pick[d.no] = total
    plan.defaults.append(
        f"{d.name}: {d.codes[total]} (질문의 '{names}' 중 하나를 정하지 못해 합계)"
    )
    return None


def llm_groups(
    question: str, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> list[cell_pick.Group]:
    out = []
    for d in dims:
        if d.no == region_dim:
            continue
        if d.no != 0 and d.is_age() and d.total():
            continue
        sex = set(d.sex_codes().values())
        if sex and not [c for c in d.codes if c not in sex and c != d.total()]:
            continue
        cells = list(d.codes.items())
        out.append(cell_pick.Group(d.no, d.name, cell_pick.narrow(question, cells), len(cells)))
    return out


def drop_unasked_picks(
    question: str, picked: cell_pick.Picked, groups: list[cell_pick.Group], tbl_nm: str
) -> list[str]:
    """질문이 말하지 않은 분류를 LLM이 좁혔으면 합계 칸으로 되돌린다.

    질문의 낱말을 표 이름과 다른 칸이 이미 다 담은 경우다.

    Returns:
        되돌린 칸 이름 목록.
    """
    words = [dynamic_schema._norm(JOSA_TAIL.sub("", w)) for w in re.findall(r"[가-힣]+", question)]
    words = [w for w in words if len(w) >= 2 and w not in GENERIC_WORDS]
    words = [w for w in words if not indicators.find_regions(w)]
    names = {
        g.no: dynamic_schema._norm(dict(g.cells).get(picked.forced.get(g.no), "")) for g in groups
    }
    read = {dynamic_schema._norm(b) for _, b in picked.read_as}
    dropped = []
    for g in groups:
        name = names[g.no]
        total = next(
            (c for c, n in g.cells if dynamic_schema._norm(n).endswith(("계", "전체"))), None
        )
        if not name or total in (None, picked.forced[g.no]) or any(r in name for r in read):
            continue
        rest = [dynamic_schema._norm(tbl_nm), *(n for no, n in names.items() if no != g.no)]
        if words and all(any(w in n for n in rest) for w in words):
            if not any(w in name for w in words):
                picked.forced[g.no] = total
                dropped.append(name)
    return dropped
