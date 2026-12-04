"""선택된 분류, 지역과 모집단을 결과 이름으로 표기한다."""

from __future__ import annotations

import re

from app.services import qa
from app.services.statistics import indicators
from app.services.table_binding import band, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.columns import dynamic_labels, dynamic_selection

COHORT_AXIS = re.compile(r"(입국|귀화|출생|혼인|전입|전출)(?:기준)?(?:연도|년도|시기)")


COHORT_YEAR = re.compile(r"^(?:19|20)\d{2}(?:\D|$)")


def _cohort_axis(d: dynamic_schema.Dim, tbl_nm: str) -> str | None:
    axis = COHORT_AXIS.search(dynamic_schema._norm(d.name))
    if not axis and d.no == 0 and _is_cohort_dim(d):
        axis = COHORT_AXIS.search(dynamic_schema._norm(tbl_nm))
    return axis[1] if axis else None


def _entry_year_cells(
    dims: list[dynamic_schema.Dim], tbl_nm: str, years: set[int]
) -> dict[int, list[str]]:
    if not years:
        return {}
    labels = {label for y in years for label in (str(y), f"{y}년")}
    return {
        d.no: codes
        for d in dims
        if _cohort_axis(d, tbl_nm) == "입국"
        if (
            codes := [
                code for code, label in d.codes.items() if dynamic_schema._norm(label) in labels
            ]
        )
    }


def _cohort_dimensions(
    question: str, tbl_nm: str, dims: list[dynamic_schema.Dim]
) -> list[dynamic_schema.Dim]:
    """코호트를 말하지 않으면 수록 연도가 코호트의 연도 칸을 고르지 못하게 한다."""
    out = []
    asked = dynamic_schema._norm(question)
    for d in dims:
        axis = _cohort_axis(d, tbl_nm)
        if not axis or axis in asked or (axis == "출생" and qa.slots.birth_years(question)):
            out.append(d)
        else:
            codes = {
                c: n
                for c, n in d.codes.items()
                if dynamic_schema._norm(n) in dynamic_schema.TOTAL_NAMES
                or dynamic_selection.is_subtotal(n)
            }
            out.append(dynamic_schema.Dim(d.no, d.name, codes))
    return out


def _without_age_words(term: str) -> str:
    for start, end, _ in sorted(qa.age_spans(term), reverse=True):
        rest = re.sub(r"^\s*(사이|까지|의)", "", term[end:])
        term = term[:start] + rest
    return " ".join(term.split())


def _name(
    parsed: dict,
    dims: list[dynamic_schema.Dim],
    plan: dynamic_schema.Plan,
    counted: bool,
    strip_age: bool = False,
    unit: str = "",
    target: str = "",
    question: str = "",
    tbl_nm: str = "",
) -> str:
    return _name_joined(parsed, dims, plan, counted, strip_age, unit, target, question, tbl_nm)[0]


def _name_joined(
    parsed: dict,
    dims: list[dynamic_schema.Dim],
    plan: dynamic_schema.Plan,
    counted: bool,
    strip_age: bool = False,
    unit: str = "",
    target: str = "",
    question: str = "",
    tbl_nm: str = "",
) -> tuple[str, bool]:
    """고른 칸으로 지표 이름을 만든다.

    Returns:
        (이름, 칸 이름을 이어 붙였는지). 이어 붙인 이름은 cell_name이 다시 짓는다.
    """
    term = str(parsed.get("term") or "").strip()
    if not plan.matched and not plan.bands and term and dynamic_labels.term_in_axis(term, dims):
        event = re.sub(r"\s*건수$", "", dynamic_ratio_values.table_subject(tbl_nm))
        if unit == "건" and event and dynamic_schema._norm(event) not in dynamic_schema._norm(term):
            return f"{term} {event} 건수", False
        return (term if term.endswith("수") else f"{term} 수"), False
    named = [d for d in dims if d.no in plan.matched and d.no not in plan.bands]
    table_cohort = COHORT_AXIS.search(dynamic_schema._norm(tbl_nm))
    asked_cohort = bool(table_cohort and table_cohort[1] in dynamic_schema._norm(question))
    cohort = None
    if asked_cohort:
        named = [d for d in named if not _is_cohort_dim(d)]
        cohort = _cohort_label(dims, plan, table_cohort[1])
    name, joined = _plain_name(
        parsed, named, dims, plan, counted, strip_age, unit, target, asked_cohort, tbl_nm, question
    )
    return _with_cohort(name, cohort), joined


def _with_bands(
    name: str, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], tbl_nm: str = ""
) -> str:
    """구간 합으로 이은 조건을 이름에 넣는다.

    '출생아 수'는 '출생시 체중 2.5kg 미만 출생아 수'가 된다. 정의어('저체중아(2.5kg 미만)')는 그
    말로 충분해 분류 이름을 붙이지 않는다.
    """
    for no, (_, label) in plan.bands.items():
        if dynamic_schema._norm(label) in dynamic_schema._norm(name):
            continue
        word = label.split("(")[0].strip()
        if "(" in label and word and dynamic_schema._norm(word) in dynamic_schema._norm(name):
            spaced = r"\s*".join(map(re.escape, word.replace(" ", "")))
            name = re.sub(spaced, label.replace("\\", "\\\\"), name, count=1)
            continue
        axis = _axis_name(next(d for d in dims if d.no == no), tbl_nm, dims)
        bare = "(" in label or not axis or dynamic_schema._norm(axis) in dynamic_schema._norm(name)
        name = f"{label} {name}" if bare else f"{axis} {label} {name}"
    return name


TITLE_AXIS = re.compile(r"([가-힣]+)별")


def _axis_name(
    d: dynamic_schema.Dim, tbl_nm: str = "", dims: list[dynamic_schema.Dim] | tuple = ()
) -> str:
    """분류의 이름을 만든다('동거기간별'은 '동거기간').

    항목 분류는 이름이 '항목'뿐이라 표 이름의 'OO별' 가운데 다른 분류가 아닌 것을 쓴다.
    '시도/임신기간별 출생'이면 '임신기간'이다.

    Returns:
        분류 이름. 하나로 정해지지 않으면 빈 문자열.
    """
    name = re.sub(r"별$", "", d.name.strip())
    if d.no != 0 or name != "항목":
        return name
    others = [dynamic_schema._norm(re.sub(r"별$", "", x.name)) for x in dims if x.no != 0]
    axes = [
        a
        for a in dict.fromkeys(TITLE_AXIS.findall(tbl_nm or ""))
        if not any(
            dynamic_schema._norm(a) in o or o in dynamic_schema._norm(a) for o in others if o
        )
    ]
    return axes[0] if len(axes) == 1 else ""


def _is_cohort_dim(d: dynamic_schema.Dim) -> bool:
    return bool(COHORT_AXIS.search(dynamic_schema._norm(d.name))) or (
        d.no == 0 and sum(bool(COHORT_YEAR.match(n)) for n in d.codes.values()) > 1
    )


def _cohort_label(
    dims: list[dynamic_schema.Dim], plan: dynamic_schema.Plan, axis: str
) -> tuple[str, str] | None:
    """고른 코호트 칸의 말과 축: ('2025년', '입국').

    합계 · 소계 칸이면 None.
    """
    for d in dims:
        if not _is_cohort_dim(d) or (code := plan.pick.get(d.no)) is None:
            continue
        label = dynamic_selection._label_name(d.codes.get(code) or "")
        if (
            not label
            or dynamic_schema._norm(label) in dynamic_schema.TOTAL_NAMES
            or dynamic_selection.is_subtotal(label)
        ):
            continue
        if re.fullmatch(r"[\d\s~]+", label):
            label = f"{label.strip()}년"
        return label, axis
    return None


def _with_cohort(name: str, cohort: tuple[str, str] | None) -> str:
    """이름에 입국 연도를 넣는다('2025년 입국 외국인 수').

    이름에 '입국'이 있으면 연도만 넣고, 연도가 없는 칸은 '입국연도 미상'으로 적는다.
    """
    if not cohort:
        return name
    label, axis = cohort
    if not re.search(r"\d", label):
        return f"{axis}연도 {label} {name}"
    return f"{label} {name}" if axis in name else f"{label} {axis} {name}"


def _axis_condition(d: dynamic_schema.Dim, code: str, question: str) -> str:
    """합계 칸을 고른 분류가 말하는 대상을 이름에 쓸 말로 만든다.

    '외국인 아내의 국적별' 분류의 '계'는 '외국인 아내'다. 합계 칸 이름은 버려지므로 넣지 않으면 전체
    이혼 건수로 읽힌다.
    """
    label = d.codes.get(code, "")
    if not (
        code == d.total()
        or (
            dynamic_schema._norm(dynamic_selection._label_name(label)) in dynamic_schema.TOTAL_NAMES
        )
    ):
        return ""
    axis = re.sub(r"별$", "", d.name.strip())
    if "의 " not in axis:
        return ""
    head = axis.rsplit("의 ", 1)[0].strip()
    if len(head.split()) < 2 or dynamic_schema._norm(head) not in dynamic_schema._norm(question):
        return ""
    return head


NATION_AXIS = re.compile(r"(?:현재)?(?:국적|국가)")


OTHER_NATION = re.compile(r"이전\s*국적|부모\S*\s*국적|국적을\s*취득|자녀")


SUBJECT_TAIL = re.compile(r"\s*현황$")


PERSON_SUBJECT = re.compile(r"(?:외국인|자|동포|사람|인구|아동|청소년|유학생)$")


def _nation_owner(
    d: dynamic_schema.Dim, tbl_nm: str, dims: list[dynamic_schema.Dim], unit: str
) -> str | None:
    """국적 분류 칸('베트남')의 국적이 누구의 것인지 찾는다.

    '외국인 아내의 국적별'이면 '외국인 아내'다. 'OO의'가 없으면 표가 세는 사람이고, 건수 표('국적별
    혼인')는 주인을 붙이지 않는다. 분류 이름이 '국가'뿐이면 국적인지 가는 나라인지 모르므로 표가
    외국인을 셀 때만 국적으로 본다.

    Returns:
        국적의 주인. 국적 분류가 아니면 None.
    """
    axis = re.sub(r"\([^)]*\)", "", _axis_name(d, tbl_nm, dims)).strip()
    owner = axis.rsplit("의 ", 1)[0].strip() if "의 " in axis else ""
    core = dynamic_schema._norm(axis.rsplit("의 ", 1)[-1])
    if not NATION_AXIS.fullmatch(core) or OTHER_NATION.search(tbl_nm or ""):
        return None
    if not owner and unit != "건":
        owner = SUBJECT_TAIL.sub("", dynamic_ratio_values.table_subject(tbl_nm)).strip()
        owner = owner if PERSON_SUBJECT.search(dynamic_schema._norm(owner)) else ""
    if core.endswith("국가") and "외국인" not in dynamic_schema._norm(owner):
        return None
    return owner


def _nation_owners(
    plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], tbl_nm: str, unit: str
) -> dict[str, str]:
    """국적 분류에서 고른 칸마다 그 국적의 주인을 찾는다.

    Returns:
        칸 이름을 키로, 주인을 값으로 갖는 dict('베트남'이면 '외국인 아내').
    """
    owners: dict[str, str] = {}
    for d in dims:
        code = plan.matched.get(d.no) or (plan.pick.get(0) if d.no == 0 else None)
        label = dynamic_selection._label_name(d.codes.get(code or "", ""))
        if (
            not label
            or dynamic_schema._norm(label) in dynamic_schema.TOTAL_NAMES
            or dynamic_selection.is_subtotal(label)
        ):
            continue
        if (owner := _nation_owner(d, tbl_nm, dims, unit)) is not None:
            owners[label] = owner
    return owners


def _nation_word(word: str, owners: dict[str, str]) -> str:
    """국적 칸 이름에 '국적'과 그 주인을 붙인다.

    칸 이름만 두면 '베트남 혼인 건수'처럼 무엇의 국적인지 빠진다. 나라가 아닌 칸은 '국적'을 뒤에
    붙이지 않는다.

    - '베트남' → '베트남 국적 외국인 아내'
    - '무국적' → '무국적 등록외국인'
    - '미상' → '국적 미상 등록외국인'
    """
    if word not in owners:
        return word
    owner = owners[word]
    core = dynamic_schema._norm(word)
    if core == "무국적":
        head = (word,)
    elif core in ("미상", "국적미상"):
        head = ("국적 미상",)
    else:
        head = (word, "국적")
    return " ".join(x for x in (*head, owner) if x)


def _plain_name(
    parsed: dict,
    named: list[dynamic_schema.Dim],
    dims: list[dynamic_schema.Dim],
    plan: dynamic_schema.Plan,
    counted: bool,
    strip_age: bool,
    unit: str,
    target: str,
    asked_cohort: bool,
    tbl_nm: str = "",
    question: str = "",
) -> tuple[str, bool]:
    named = [d for d in named if len(d.codes) > 1] or named
    conditions = [c for d in named if (c := _axis_condition(d, plan.matched[d.no], question))]
    words = [d.codes[plan.matched[d.no]] for d in named]
    ranges = {
        dynamic_selection._label_name(w): " ".join(
            x for x in (_axis_name(d, tbl_nm, dims), dynamic_selection._label_name(w)) if x
        )
        for d, w in zip(named, words, strict=True)
        if band.parse_label(w) is not None
    }
    base = str(parsed.get("indicator") or "") if parsed.get("grounded") is not False else ""
    if not words and plan.bands and base and not indicators.find_regions(base):
        return base, False
    words = words or (
        [dims[0].codes[plan.pick[0]]] if not asked_cohort and 0 not in plan.bands else []
    )
    if unit:
        tail = re.compile(rf"\s*\(\s*{re.escape(unit)}\s*\)\s*$")
        words = [tail.sub("", w) or w for w in words]
    words = [dynamic_selection._label_name(w) for w in words]
    whole = {dynamic_schema._norm(re.sub(r"별$", "", d.name)) for d in named}
    grand = {
        dynamic_selection._label_name(d.codes[plan.matched[d.no]])
        for d in named
        if dynamic_selection.GRAND_TOTAL.search(d.codes[plan.matched[d.no]].strip())
    }
    informative = [
        w
        for w in words
        if w not in dynamic_schema.TOTAL_NAMES
        and dynamic_schema._norm(w) not in whole
        and w not in grand
    ]
    informative = [
        c
        for c in conditions
        if not any(dynamic_schema._norm(c) in dynamic_schema._norm(w) for w in informative)
    ] + informative
    words = informative or [w for w in words if w not in grand] or words
    nations = _nation_owners(plan, dims, tbl_nm, unit)
    for source in ("term", "indicator"):
        term = parsed.get(source)
        if not term or re.search(r"\d{4}", str(term)):
            continue
        if indicators.find_regions(str(term)):
            continue
        if (sp := indicators.spec(str(term))) and (sp.get("unit") == "%") != (unit == "%"):
            continue
        term_name = dynamic_selection._term_name(str(term))
        about = dynamic_schema._norm(dynamic_selection._label_name(target)) if target else ""
        needed = (
            informative
            if source == "term"
            else [w for w in words if w not in grand and w not in dynamic_schema.TOTAL_NAMES]
        )
        fits_target = bool(informative) or not about or about in dynamic_schema._norm(term_name)
        needed = [_nation_word(w, nations) for w in needed]
        if fits_target and all(
            dynamic_schema._norm(w) in dynamic_schema._norm(term_name) for w in needed
        ):
            return (_without_age_words(term_name) if strip_age else term_name), False
    if informative and base and all(w in ranges for w in informative):
        return f"{' '.join(ranges[w] for w in informative)} {base}", False
    if not informative and target:
        words = [dynamic_selection._label_name(target)]
    words = [_nation_word(w, nations) for w in words]
    name = " ".join(words)
    head = (dynamic_selection._label_name(target).split() or [""])[-1] if target else ""
    if (
        head in dynamic_indicator.COUNTED_UNITS
        and dynamic_indicator.COUNT_CLASS.match(name)
        and head not in name
    ):
        name = f"{name} {head}"
    joined = len(informative) >= 2 or "-" in name
    if not counted:
        return name, joined
    subject = dynamic_ratio_values.table_subject(tbl_nm)
    event = re.sub(r"건수$", "", dynamic_schema._norm(subject))
    if unit == "건" and plan.couple and event in COUPLE_EVENTS and _couple_side(named, plan):
        return f"{event}한 {name} 수", joined
    if unit == "건" and subject and dynamic_schema._norm(subject) not in dynamic_schema._norm(name):
        if dynamic_schema._norm(name) in dynamic_schema._norm(subject):
            return f"{subject} 건수", joined
        if (last := name.split()[-1]) and dynamic_schema._norm(subject).endswith(
            dynamic_schema._norm(last)
        ):
            return f"{name} 건수", joined
        return f"{name} {subject} 건수", joined
    if (
        unit in ("명", "천명")
        and subject.endswith("인구")
        and dynamic_schema._norm(subject) not in dynamic_schema._norm(name)
    ):
        return f"{name} {subject}", joined
    if (
        unit in ("명", "천명")
        and PERSON_SUBJECT.search(dynamic_schema._norm(subject))
        and not PERSON_SUBJECT.search(dynamic_schema._norm(name))
        and dynamic_schema._norm(name) in dynamic_schema._norm(subject)
    ):
        return f"{subject} 수", joined
    if any(w.endswith("수") for w in name.split()):
        return name, joined
    return f"{name} 수", joined


COUPLE_EVENTS = {"혼인", "이혼"}


COUPLE_SIDES = {"남자", "여자", "남", "여", "남편", "아내"}


def _couple_side(named: list[dynamic_schema.Dim], plan: dynamic_schema.Plan) -> bool:
    """부부 단위 표에서 질문이 한쪽 성별 칸을 골랐나 (기본으로 붙인 남편 칸은 matched 에 없다)."""
    return any(
        dynamic_schema._norm(dynamic_selection._label_name(d.codes.get(plan.matched[d.no], "")))
        in COUPLE_SIDES
        for d in named
        if d.no in plan.matched
    )


def _cells(plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim]) -> str:
    out = []
    for d in dims:
        if d.no not in plan.pick or len(d.codes) <= 1:
            continue
        if d.no in plan.bands:
            codes, label = plan.bands[d.no]
            out.append(f"{d.name} {' + '.join(d.codes[c] for c in codes)} ({label})")
        else:
            out.append(f"{d.name} {d.codes[plan.pick[d.no]]}")
    return ", ".join(out)


def _share_label(label: str, labels: list[str]) -> str:
    """모든 칸에 똑같이 붙은 꼬리('총가구_가구' · '일반가구_가구'의 '_가구')를 뗀 이름."""
    tails = {x.rsplit("_", 1)[-1] for x in labels if "_" in x}
    if len(tails) == 1 and all("_" in x for x in labels):
        label = label.rsplit("_", 1)[0]
    head, _, rest = label.partition("_")
    alone = sum(x.endswith(f"_{rest}") or x == rest for x in labels) == 1
    if (
        rest
        and alone
        and not dynamic_selection.is_subtotal(label)
        and dynamic_schema._norm(head) in dynamic_schema._norm(rest)
    ):
        return dynamic_selection._label_name(rest)
    return dynamic_selection._label_name(label)


def _counts_indicator(name: str | None, spec: dict) -> bool:
    """이 표가 사전 지표를 세는 표인가."""
    known = indicators.spec(name or "") or {}
    return spec["sources"][0]["table"] in {s.get("table") for s in known.get("sources") or []}
