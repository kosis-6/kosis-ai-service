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
    """→ (이름, 칸 이름을 이어 붙인 이름인가). 이어 붙인 이름은 cell_name 이 다시 짓는다"""
    term = str(parsed.get("term") or "").strip()
    if not plan.matched and not plan.bands and term and dynamic_labels.term_in_axis(term, dims):
        # 칸 대신 분류 이름이 물은 대상을 센 표 (choose): 물은 말로 이름 짓는다.
        # 표 칸 이름('혼인')만 쓰면 '외국인 신부' · '외국인 신랑' 두 값이 모두 '혼인 수'가 된다
        event = re.sub(r"\s*건수$", "", dynamic_ratio_values.table_subject(tbl_nm))
        if unit == "건" and event and dynamic_schema._norm(event) not in dynamic_schema._norm(term):
            return f"{term} {event} 건수", False
        return (term if term.endswith("수") else f"{term} 수"), False
    named = [d for d in dims if d.no in plan.matched and d.no not in plan.bands]
    table_cohort = COHORT_AXIS.search(dynamic_schema._norm(tbl_nm))
    asked_cohort = bool(table_cohort and table_cohort[1] in dynamic_schema._norm(question))
    cohort = None
    if asked_cohort:
        # 코호트 칸('2025')은 낱말로 두면 '2025 수'가 되고, 빼기만 하면 '2025년 서울 외국인 수'처럼
        # 전체 외국인으로 읽힌다. 칸 이름 대신 '2025년 입국'으로 이름 앞에 붙인다
        named = [d for d in named if not _is_cohort_dim(d)]
        cohort = _cohort_label(dims, plan, table_cohort[1])
    name, joined = _plain_name(
        parsed, named, dims, plan, counted, strip_age, unit, target, asked_cohort, tbl_nm, question
    )
    return _with_cohort(name, cohort), joined


def _with_bands(
    name: str, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], tbl_nm: str = ""
) -> str:
    """구간 합으로 이은 조건을 이름에 넣는다 ('출생아 수' → '출생시 체중 2.5kg 미만 출생아 수').
    정의어('저체중아(2.5kg 미만)')는 그 말로 충분해 축 이름을 붙이지 않는다"""
    for no, (_, label) in plan.bands.items():
        if dynamic_schema._norm(label) in dynamic_schema._norm(name):
            continue
        word = label.split("(")[0].strip()
        if "(" in label and word and dynamic_schema._norm(word) in dynamic_schema._norm(name):
            # 이름에 정의어가 이미 있으면 그 자리에 범위를 붙인다 ('저체중아 출생아 수' →
            # '저체중아(2.5kg 미만) 출생아 수', 앞에 한 번 더 붙이지 않는다)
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
    """분류 축의 이름 ('동거기간별' → '동거기간'). 항목(0번) 축은 이름이 '항목'뿐이라 표 이름의
    'OO별' 가운데 다른 분류 축이 아닌 것이 그 축이다 ('시도/임신기간별 출생': 시도는 지역 축 →
    '임신기간'). 하나로 정해지지 않으면 빈 말 (이름에 '항목'을 쓰지 않는다)"""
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
    """고른 코호트 칸의 말과 축: ('2025년', '입국'). 합계 · 소계 칸이면 None"""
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
    """'외국인 수' → '2025년 입국 외국인 수' (이름에 '입국'이 있으면 연도만, 연도가 없는 칸은
    '입국연도 미상 외국인 수')"""
    if not cohort:
        return name
    label, axis = cohort
    if not re.search(r"\d", label):
        return f"{axis}연도 {label} {name}"
    return f"{label} {name}" if axis in name else f"{label} {axis} {name}"


def _axis_condition(d: dynamic_schema.Dim, code: str, question: str) -> str:
    """질문의 말을 이름에 담은 축에서 합계 칸을 골랐으면 그 축이 말하는 대상.
    '외국인 아내의 국적별' 축의 '계' → '외국인 아내'. 합계 칸 이름('계')은 버려지므로 이걸 넣지
    않으면 '외국인 아내'가 이름에서 사라져 전체 이혼 건수로 읽힌다 (11/30)"""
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
        return ""  # '아내의 연령별'의 '아내'처럼 한 낱말이면 부부 한쪽일 뿐 조건이 아니다
    return head


# 사람의 지금 국적을 나누는 분류: '국적' · '현재 국적' · '국적(지역)' · ('OO의') 국적.
# '출국국가'(가는 나라) · '출생국가'(태어난 나라) · '이전국적'은 사람의 국적이 아니다
NATION_AXIS = re.compile(r"(?:현재)?(?:국적|국가)")


# 국적 분류가 세는 사람의 지금 국적이 아닌 표:
# '이전국적별 한국국적을 취득한 자' · '한국국적을 취득한 자-혼인 귀화자'(칸은 귀화 전 국적) ·
# '부모의 국적별 외국인주민 자녀' · '국제결혼 가정 자녀'(부모의 국적)
OTHER_NATION = re.compile(r"이전\s*국적|부모\S*\s*국적|국적을\s*취득|자녀")


SUBJECT_TAIL = re.compile(r"\s*현황$")


# 표 대상이 사람일 때만 국적의 주인으로 쓴다. '사증발급인정서 발급' · '위반자 처리' ·
# '현재 국적(중복응답)'처럼 일이나 문항이면 주인 없이 '중국 국적'만
PERSON_SUBJECT = re.compile(r"(?:외국인|자|동포|사람|인구|아동|청소년|유학생)$")


def _nation_owner(
    d: dynamic_schema.Dim, tbl_nm: str, dims: list[dynamic_schema.Dim], unit: str
) -> str | None:
    """국적 분류 칸('베트남')의 국적이 누구 것인가. 국적 분류가 아니면 None.
    '외국인 아내의 국적별' → '외국인 아내'. 'OO의'가 없으면 표가 세는 사람
    ('국적(지역)별 결혼이민자 현황' → '결혼이민자'). 건수 표('국적별 혼인')는 표 대상이 일이라
    주인 없이 '베트남 국적'만 (끝말 '혼인 건수'는 뒤에서 붙는다).
    분류 이름이 그냥 '국가'면 국적인지 가는 나라인지 모르므로 표가 외국인을 셀 때만 국적으로 본다
    ('국가별 불법체류 외국인 현황')"""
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
    """국적 분류에서 고른 칸 이름 → 그 국적의 주인 ('베트남' → '외국인 아내')"""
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
    """국적 칸 이름에 '국적'과 그 주인을 붙인다: '베트남' → '베트남 국적 외국인 아내'.
    칸 이름만 두면 '베트남 혼인 건수' · '태국 수'처럼 무엇의 국적인지 빠진다 (12/03).
    나라가 아닌 칸은 '국적'을 뒤에 붙이지 않는다: '무국적' → '무국적 등록외국인',
    '미상' → '국적 미상 등록외국인' ('무국적 국적' · '미상 국적'이 되지 않게)"""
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
    # 구간 칸('20년 이상')은 그 말만으로는 무엇의 구간인지 몰라 축 이름을 붙인다
    ranges = {
        dynamic_selection._label_name(w): " ".join(
            x for x in (_axis_name(d, tbl_nm, dims), dynamic_selection._label_name(w)) if x
        )
        for d, w in zip(named, words, strict=True)
        if band.parse_label(w) is not None
    }
    # 질문 해석의 지표 이름: 질문에 근거가 없는 이름('세 명 이상 낳은'을 '셋째 이상 출생아 수')은
    # 칸 이름 대신 쓰지 않는다
    base = str(parsed.get("indicator") or "") if parsed.get("grounded") is not False else ""
    if not words and plan.bands and base and not indicators.find_regions(base):
        # 구간 합만 이은 칸이면 이름은 지표 이름 ('이혼 건수'): 부부 단위 표 항목의 기본 칸
        # ('남편')을 이름으로 쓰면 '황혼이혼(20년 이상) 남편 수'가 된다
        return base, False
    # 항목 칸을 이름으로 (항목 축이 구간이면 고른 칸은 구간의 첫 칸일 뿐이라 쓰지 않는다)
    words = words or (
        [dims[0].codes[plan.pick[0]]] if not asked_cohort and 0 not in plan.bands else []
    )
    if unit:
        tail = re.compile(rf"\s*\(\s*{re.escape(unit)}\s*\)\s*$")
        words = [tail.sub("", w) or w for w in words]
    words = [dynamic_selection._label_name(w) for w in words]
    # '출생지 유형-계'처럼 '-계' 앞말이 분류 이름이면 그 분류의 합계다 (이름에 넣지 않는다).
    # '통학-계'(통학 전체)처럼 앞말이 분류 이름이 아니면 뜻이 있는 칸이다
    whole = {dynamic_schema._norm(re.sub(r"별$", "", d.name)) for d in named}
    # '아내의 연령-총계'처럼 총계 · 합계로 끝나는 칸은 그 분류 전체다: 앞말이 분류 이름이 아니어도
    # (항목 분류가 연령인 표) 이름에 넣지 않는다 (11/30 세진: '아내의 연령 이혼 건수')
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
    # 질문의 말이 든 축의 합계 칸('외국인 아내의 국적별'의 '계')은 그 축이 말하는 대상을 넣는다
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
            # 사전 지표와 고른 칸의 값 종류가 다르면(비율 지표인데 사람 수 칸) 사전 이름을 쓰지
            # 않는다: 다른 표에서 외국인 수를 꺼내고 '등록외국인 비율'로 답하던 것 (11/30)
            continue
        # 'named'(고른 분류 목록)를 덮어쓰지 않게 다른 이름으로: 덮어쓰면 아래 부부 표 이름 규칙이
        # 글자를 분류로 읽다 오류가 나 첫 계산이 버려졌다 (11/30)
        term_name = dynamic_selection._term_name(str(term))
        about = dynamic_schema._norm(dynamic_selection._label_name(target)) if target else ""
        needed = (
            informative
            if source == "term"
            else [w for w in words if w not in grand and w not in dynamic_schema.TOTAL_NAMES]
        )
        fits_target = bool(informative) or not about or about in dynamic_schema._norm(term_name)
        # 국적 칸은 '국적'과 주인까지 든 이름만 쓴다: 질문 해석의 '베트남 혼인 건수'를 그대로 쓰면
        # 무엇의 국적인지 빠진다 (아래 칸 이름 쪽에서 '베트남 국적 외국인 아내'로 붙인다)
        needed = [_nation_word(w, nations) for w in needed]
        if fits_target and all(
            dynamic_schema._norm(w) in dynamic_schema._norm(term_name) for w in needed
        ):
            return (_without_age_words(term_name) if strip_age else term_name), False
    if informative and base and all(w in ranges for w in informative):
        # '20년 이상 수' 대신 '동거기간 20년 이상 이혼 건수'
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
    # 끝말은 표가 세는 대상과 단위를 따른다 (칸 이름 + '수'가 다른 뜻으로 읽히지 않게, 11/30)
    subject = dynamic_ratio_values.table_subject(tbl_nm)
    event = re.sub(r"건수$", "", dynamic_schema._norm(subject))
    if unit == "건" and plan.couple and event in COUPLE_EVENTS and _couple_side(named, plan):
        # 부부 단위 표에서 한쪽 성별을 고른 건수는 그 성별의 사람 수와 같다 (한 건에 남자 한 명 ·
        # 여자 한 명): '30대 남자 혼인 건수' → '혼인한 30대 남자 수'
        return f"{event}한 {name} 수", joined
    if unit == "건" and subject and dynamic_schema._norm(subject) not in dynamic_schema._norm(name):
        if dynamic_schema._norm(name) in dynamic_schema._norm(subject):
            # 칸 이름이 이미 표 대상 안에 있다
            # ('외국인 아내' ⊂ '농림어업종사자와 외국인 아내와의 혼인')
            return f"{subject} 건수", joined
        if (last := name.split()[-1]) and dynamic_schema._norm(subject).endswith(
            dynamic_schema._norm(last)
        ):
            # 칸 이름이 이미 그 일('외국인 아내의 이혼')로 끝나면 표 대상('외국인과의 이혼')을 또
            # 붙이지 않는다 (11/30)
            return f"{name} 건수", joined
        return f"{name} {subject} 건수", joined  # '30대 남자 수 … 건' → '30대 남자 혼인 건수'
    if (
        unit in ("명", "천명")
        and subject.endswith("인구")
        and dynamic_schema._norm(subject) not in dynamic_schema._norm(name)
    ):
        return f"{name} {subject}", joined  # '내국인-이혼 수' → '내국인-이혼 인구'
    if (
        unit in ("명", "천명")
        and PERSON_SUBJECT.search(dynamic_schema._norm(subject))
        and not PERSON_SUBJECT.search(dynamic_schema._norm(name))
        and dynamic_schema._norm(name) in dynamic_schema._norm(subject)
    ):
        # 사람이 아닌 칸 이름이 표 대상 안에 있다 ('한국국적' ⊂ '한국국적을 취득한 자')
        return f"{subject} 수", joined
    if any(w.endswith("수") for w in name.split()):
        return name, joined  # 칸 이름에 이미 '수'가 있다 ('이동자수 경기도 수'가 되지 않게)
    return f"{name} 수", joined


COUPLE_EVENTS = {"혼인", "이혼"}


COUPLE_SIDES = {"남자", "여자", "남", "여", "남편", "아내"}


def _couple_side(named: list[dynamic_schema.Dim], plan: dynamic_schema.Plan) -> bool:
    """부부 단위 표에서 질문이 한쪽 성별 칸을 골랐나 (기본으로 붙인 남편 칸은 matched 에 없다)"""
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
            # 구간 합은 더한 칸을 모두 적는다: 첫 칸만 적으면 '1.5㎏미만'으로 답한 것으로 읽힌다
            codes, label = plan.bands[d.no]
            out.append(f"{d.name} {' + '.join(d.codes[c] for c in codes)} ({label})")
        else:
            out.append(f"{d.name} {d.codes[plan.pick[d.no]]}")
    return ", ".join(out)


def _share_label(label: str, labels: list[str]) -> str:
    """모든 칸에 똑같이 붙은 꼬리('총가구_가구' · '일반가구_가구'의 '_가구')를 뗀 이름"""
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
        return dynamic_selection._label_name(
            rest
        )  # '주택_단독주택' → '단독주택': 묶음 이름이 칸 이름에 이미 있다
    return dynamic_selection._label_name(label)


def _counts_indicator(name: str | None, spec: dict) -> bool:
    """이 표가 사전 지표를 세는 표인가"""
    known = indicators.spec(name or "") or {}
    return spec["sources"][0]["table"] in {s.get("table") for s in known.get("sources") or []}
