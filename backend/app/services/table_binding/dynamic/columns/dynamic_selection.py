"""질문의 단위와 분류 범위를 개별 항목 선택으로 변환한다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.retrieval import search
from app.services.statistics import indicators
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.columns import (
    dynamic_count_axes,
    dynamic_labels,
    dynamic_places,
    dynamic_sexes,
)


@dataclass
class Ask:
    dim_no: int
    dim_name: str
    options: list[tuple[str, str]]
    forced: dict[int, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.dim_name}에서 칸을 고르지 못함 (후보 {len(self.options)}개)"


MAX_ASK_OPTIONS = 8


SUM_WORDS = re.compile(r"합|합계|합친|더한|더하면|모두|전부|또는|이거나|(?<=[가-힣])(이)?나\s")


ADD_WORDS = re.compile(r"합|합계|합친|더한|더하면|모두|전부")


OR_TOKEN = re.compile(r"(?:이거나|거나|이나|나)$")


COMPARE_WORDS = re.compile(
    r"비교|차이|몇\s*배|보다|대비|vs|더\s*(많|적|높|낮)|어느\s*(게|쪽|것)|뭐가\s*더|뭘\s*더", re.I
)


RANK_PARTS = re.compile(
    r"top\s*\d|상위\s*\d|순위|(가장|제일)\s*(많|적|높|낮)|1위|몇\s*위"
    # '많은 순으로' · '많은 국적 순서로' (무엇의 순서인지 사이에 말할 수 있다)
    r"|(많|높|적|낮)은\s*(?:[가-힣]{1,8}\s*)?(?:순서(?:로|대로|가|는)?|순(?:으로|대로)?)(?![가-힣])",
    re.I,
)


REGION_RANK = re.compile(r"시도|시군구|지역|곳|어디|구별|도시|광역시")


TOTAL_TAIL = re.compile(r"(?:[\s\-·_:]+계|(?<=[주인타])계|[\s\-·_:]*(?:합계|소계|총계))$")


GRAND_TOTAL = re.compile(r"(?:총계|합계)$")


TERM_TOTAL = re.compile(r"[_\-:]\s*(?:계|합계|소계)(?=\s|$)")


def _table_target(title: str) -> str:
    title = re.sub(r"\([^()]*\)", "", title)
    title = re.sub(r"(?:\s*[-–—_／/]\s*(?:시군구|시도|읍면동|전국)(?:별)?)+\s*$", "", title)
    return title.rsplit("별", 1)[-1].strip()


def counts_households(target: str, plan: dynamic_schema.Plan, item: dynamic_schema.Dim) -> bool:
    if not dynamic_schema.HOUSEHOLD_CELL.search(target):
        return False
    codes = plan.multi[1] if plan.multi and plan.multi[0] == item.no else [plan.pick[item.no]]
    return all(
        dynamic_schema.HOUSEHOLD_CELL.search(
            _label_name(dynamic_schema.PERSON_UNIT_TAIL.sub("", item.codes[c].strip()))
        )
        for c in codes
    )


def is_subtotal(label: str) -> bool:
    return bool(TOTAL_TAIL.search(label.strip()))


def _label_name(label: str) -> str:
    name = TOTAL_TAIL.sub("", label.strip()) or label
    return " ".join(name.replace("_", " ").split()) or label


def _term_name(term: str) -> str:
    name = TERM_TOTAL.sub("", indicators.without_national(term))
    return " ".join(name.replace("_", " ").split()) or term


# 비교 말 뒤에 꾸밈을 받는 말이 오면('나이 더 많은 경우') 견주라는 말이 아니라 대상의 조건이다.
# '더 많은 쪽 · 것 · 곳 · 지역'은 견주는 말이다
COMPARE_MODIFIES = re.compile(r"은\s*(?!쪽|것|곳|편|지역|나라|시도|시군구)[가-힣]")


# '더 많은 경우'는 비율 말이 없어도 그 경우(대상)를 센다 (두 표 비율의 분자 질문에는 '비율'이 없다)
COMPARE_CASE = re.compile(r"은\s*경우")


def _compare_is_condition(question: str) -> bool:
    """비교 말이 모두 대상을 꾸미는 말인가 ('초혼 부부 중 아내가 나이 더 많은 경우 비율'): 그러면 두
    칸을 견주지 않고 그 대상의 값 · 비율을 낸다. 비율을 묻거나 꾸밈을 받는 말이 '경우'일 때만"""
    hits = list(COMPARE_WORDS.finditer(question))
    if not hits or not all(h[0].startswith("더") for h in hits):
        return False
    if dynamic_schema.PCT_ASK.search(question):
        return all(COMPARE_MODIFIES.match(question, h.end()) for h in hits)
    return all(COMPARE_CASE.match(question, h.end()) for h in hits)


def _multi_op(question: str) -> str | None:
    if COMPARE_WORDS.search(question) and not _compare_is_condition(question):
        return "compare"
    if SUM_WORDS.search(question):
        return "sum"
    return None


def _asks_one_count(question: str, parsed: dict) -> bool:
    """건수 하나를 물었는가. 칸끼리 견주거나 비율 · 구성을 물으면 걸린 칸을 더하지 않는다"""
    return (
        _multi_op(question) != "compare"
        and not dynamic_schema.PCT_ASK.search(question)
        and parsed.get("type") in (None, "value", "other", "trend")
    )


def _leaf_codes(d: dynamic_schema.Dim) -> list[str]:
    return [c for c, n in d.codes.items() if c != d.total() and not is_subtotal(n)]


RANK_AXIS_WORDS = {"국적": re.compile(r"어느\s*(?:나라|국가)|무슨\s*나라|나라\s*별|국가\s*별")}


# 순위 축으로 말한 일상어 → 표 분류 이름의 어간 (적재된 표의 분류 이름에서 고름).
# 글자가 겹치는 말(국적 · 직업 · 산업 · 종교 · 전입지 · 사유 …)은 포함 매칭으로 맞으니 적지 않는다.
# 여기 없는 말이 들어오면 _rank_dim 이 "축에 맞는 분류 없음"을 남기고 지역 순위로 떨어지지 않는다
AXIS_SYNONYMS = {
    "연령대": "연령",
    "나이대": "연령",
    "나이": "연령",
    "주택종류": "거처의종류",
    "주택유형": "거처의종류",
    "집유형": "거처의종류",
    "주거형태": "거처의종류",
    "나라": "국적",
    "국가": "국적",
    "어느나라": "국적",
    "이동사유": "전입사유",
    "이사이유": "전입사유",
    "이사한이유": "전입사유",
    "이혼이유": "이혼사유",
    "학력": "교육정도",
    "학벌": "교육정도",
    "교육수준": "교육정도",
    "직종": "직업",
    "일자리종류": "직업",
    "업종": "산업",
    "식구수": "가구원수",
    "가족수": "가구원수",
    "집종류": "거처의종류",
    "사는집형태": "거처의종류",
    "집형태": "거처의종류",
    "비자": "체류자격",
    "체류자격": "체류자격",
    "결혼상태": "혼인상태",
    "혼인여부": "혼인상태",
    "몇째": "출산순위",
    "출산순서": "출산순위",
    "자녀수": "출생자녀수",
    "아이수": "출생자녀수",
    "집소유": "점유형태",
    "자가전세": "점유형태",
}


AXIS_UNMATCHED = "축 '{axis}'에 맞는 분류가 표에 없음"


def _axis_words(axis: str) -> set[str]:
    """축 말 자체와 동의어 표의 어간 (띄어쓰기 · '별' 제거)"""
    a = dynamic_schema._norm(re.sub(r"(별|구분)$", "", axis))
    return {a, dynamic_schema._norm(AXIS_SYNONYMS.get(a, a))}


def _stem_aliases(d: dynamic_schema.Dim) -> set[str]:
    """분류 이름의 어간과 같은 축을 부르는 말들. 동의어 표를 양쪽으로 읽는다: 표가 '국가별'이고
    질문이 '국적'이어도 ('국가' → 국적 ← '나라') 같은 축이다"""
    stem = dynamic_schema._norm(re.sub(r"(별|구분)$", "", re.sub(r"\(.*?\)", "", d.name)))
    if not stem:
        return set()
    key = AXIS_SYNONYMS.get(stem, stem)
    return {stem, key} | {w for w, k in AXIS_SYNONYMS.items() if k == key}


def _rank_dim(
    question: str,
    dims: list[dynamic_schema.Dim],
    region_dim: int | None,
    tbl_nm: str,
    axis: str | None = None,
) -> dynamic_schema.Dim | None:
    """분류 안의 순위를 묻는가: 그 분류. 지역 순위("가장 많은 시도")는 아니다.
    axis: 질문 이해(rank_axis) · 재계획(combine.axis)이 정한 분류 이름. 있으면 그 이름과 동의어로
    고른다 ("어느 나라 사람이 제일 많아" → '나라' → 국적(지역)별). 못 찾으면 None 을 돌려주고,
    choose 가 지역 순위로 떨어지는 대신 AXIS_UNMATCHED 로 계산을 멈춘다"""
    if axis:
        words = _axis_words(axis)
        for d in dims:
            stems = _stem_aliases(d)
            if d.no not in (0, region_dim) and any(w in s or s in w for w in words for s in stems):
                return d
        return None
    if not RANK_PARTS.search(question) or REGION_RANK.search(question):
        return None
    q = dynamic_schema._norm(question)
    for d in dims:
        if d.no not in (0, region_dim) and any(len(s) >= 2 and s in q for s in _stem_aliases(d)):
            return d
    for axis, pattern in RANK_AXIS_WORDS.items():
        if pattern.search(question):
            hit = [
                d
                for d in dims
                if d.no not in (0, region_dim) and axis in dynamic_schema._norm(d.name)
            ]
            if len(hit) == 1:
                return hit[0]
    names = [dynamic_schema._norm(d.name) for d in dims]
    words = re.findall(r"([가-힣]+\s[가-힣]+)별", tbl_nm) + re.findall(r"([가-힣]{2,})별", tbl_nm)
    for word in words:
        w = dynamic_schema._norm(word)
        if w in q and not any(w in n for n in names):
            item = next((d for d in dims if d.no == 0), None)
            return dynamic_schema.Dim(item.no, w, item.codes) if item else None
    return None


COUNT_CELL = re.compile(r"^(인원|인구|명|건수|가구|.+수)$")


SHARE_CELL = re.compile(r"^(구성비|비율|비중)")


def _count_or_share(d: dynamic_schema.Dim, question: str) -> str | None:
    if len(d.codes) != 2:
        return None
    count = [c for c, n in d.codes.items() if COUNT_CELL.match(dynamic_schema._norm(n))]
    share = [c for c, n in d.codes.items() if SHARE_CELL.match(dynamic_schema._norm(n))]
    if len(count) != 1 or len(share) != 1:
        return None
    return share[0] if dynamic_schema.PCT_ASK.search(question) else count[0]


def choose(
    question: str,
    parsed: dict,
    dims: list[dynamic_schema.Dim],
    region_dim: int | None,
    forced: dict[int, str] | None = None,
    tbl_nm: str = "",
    couple: bool = False,
    multi: tuple[int, list[str], str] | None = None,
    quiet: dict[int, str] | None = None,
    bands: dict[int, tuple[list[str], str]] | None = None,
    chosen: bool = False,
):
    """chosen: 사용자가 되묻기에서 골랐거나 대상을 그대로 말한 표다.
    질문의 말이 칸 이름에 없어도 표의 합계로 답한다"""
    forced = forced or {}
    plan = dynamic_schema.Plan()
    sex = parsed.get("sex") or "계"
    # 숫자 구간 축의 구간 합(band.find): 그 축은 질문 조건을 이미 이은 것으로 본다
    for no, (codes, label) in (bands or {}).items():
        d = next((x for x in dims if x.no == no), None)
        if d is not None and codes and all(c in d.codes for c in codes):
            plan.bands[no] = (list(codes), label)
            plan.pick[no] = plan.matched[no] = codes[0]
    for d in dims:
        if d.no in plan.bands:
            continue
        if d.no != region_dim and d.sex_codes():
            plan.sex_dim = d
        elif d.no not in (0, region_dim) and d.is_age() and d.total():
            plan.age_dim = d
    if (
        plan.sex_dim is None
        and sex == "여"
        and search.FEMALE_ONLY_TABLE.search(dynamic_schema._norm(tbl_nm))
    ):
        # (12/01) 표 전체가 여성을 센 표(기혼여성 · 가임여성 …): 성별 칸이 없어도 '여' 조건은
        # 이미 채워졌다 (잇기 binding.bind 는 이렇게 본다. 규칙 칸 고르기만 표를 떨어뜨렸다)
        sex = "계"
    if plan.sex_dim is None and sex in ("남", "여"):
        return None, "표에 성별 구분이 없음"
    if plan.age_dim is None and parsed.get("ages"):
        return None, "표에 연령 구분이 없음"
    skip = {region_dim} | ({plan.age_dim.no} if plan.age_dim else set()) | set(plan.bands)
    hits = dynamic_places._drop_region_words(
        question, dynamic_labels._text_hits(question, dims, skip, tbl_nm), dims, region_dim, tbl_nm
    )
    household_table = dynamic_schema.HOUSEHOLD_CELL.search(_table_target(tbl_nm))
    pending: str | None = None  # 칸을 정하지 못한 분류의 이유 (맞는 칸 검사 뒤에 돌려준다)
    axis = parsed.get("rank_axis")
    ranked = _rank_dim(question, dims, region_dim, tbl_nm, axis)
    if axis and ranked is None:
        # 지역이 아닌 분류의 순위를 물었는데 이 표에 그 분류가 없다: 지역 순위로 조용히 떨어지지
        # 않고 멈춘다 (다음 출처 표 · 재계획 · 표 안내로)
        return None, AXIS_UNMATCHED.format(axis=axis)
    if ranked is not None and len(leaves := _leaf_codes(ranked)) >= 2:
        plan.multi, plan.multi_dim = (ranked.no, leaves, "rank"), ranked
        plan.pick[ranked.no] = plan.matched[ranked.no] = leaves[0]
    if multi is not None and multi[1] and (md := next((d for d in dims if d.no == multi[0]), None)):
        plan.multi, plan.multi_dim = (md.no, list(multi[1]), multi[2]), md
        plan.pick[md.no] = plan.matched[md.no] = multi[1][0]
    for d in dims:
        if d.no in skip or (plan.multi and d.no == plan.multi[0]):
            continue
        if (
            d.no in forced
            and forced[d.no] in d.codes
            and not dynamic_places._place_cell_unasked(question, d, forced[d.no], region_dim)
        ):
            plan.pick[d.no] = forced[d.no]
            how = (quiet or {}).get(d.no)
            if how is None:
                plan.matched[d.no] = forced[d.no]
            elif how == "couple":
                plan.defaults.append(
                    f"{d.name}: {d.codes[forced[d.no]]} "
                    f"{dynamic_count_axes.couple_note(region_dim)}"
                )
                plan.couple = True
            continue
        codes = hits.get(d.no, [])
        if d is plan.sex_dim:
            sex_set = set(d.sex_codes().values())
            others = [c for c in codes if c not in sex_set]
            # 남녀를 견주는 질문: 칸 이름을 그대로 말하지 않아도('남자와 여자' ↔ '남편' · '아내',
            # '남녀 차이') 성별 칸 둘을 견준다. 부부 단위 건수 표는 남편 · 아내 칸이 같은 혼인을
            # 한 번씩 센 것이라 견줄 값이 아니다
            asked_both = (sex_set <= set(codes) and _multi_op(question) == "compare") or (
                not couple and dynamic_sexes._both_sexes_compared(question, parsed)
            )
            if not plan.multi and not others and asked_both:
                both = [d.sex_codes()["남"], d.sex_codes()["여"]]
                plan.multi, plan.multi_dim = (d.no, both, "compare"), d
                plan.pick[d.no] = plan.matched[d.no] = both[0]
                continue
            if not plan.multi and others and d.total() and _multi_op(question) == "sum":
                # 성별 분류에 성별이 아닌 칸이 있다 ('이주자에 그 자녀까지 다 합치면' → 계 · 남자 ·
                # 여자 · 자녀의 '자녀'): 계에 그 칸이 들었는지는 build 가 자료로 가린다
                # (Plan.with_total)
                plan.multi, plan.multi_dim = (d.no, [d.total(), *others], "sum"), d
                plan.pick[d.no] = plan.matched[d.no] = d.total()
                plan.with_total = True
                continue
            base = (others[:1] or [d.total()] or [None])[0]
            if base is None:
                # (12/01) 성별 칸이 '○○_남자' · '○○_여자' 꼴이고 같은 묶음의 '○○_계'가 있으면
                # 그 계가 성별을 말하지 않은 질문의 칸이다. 없다고 보면 남 · 여를 따로 더한 부분
                # 합이 되고, 부분 합은 연령 조건을 싣지 못한다 (연령 · 성별 장애인 인구 표)
                base = dynamic_schema._sex_group_total(d)
                if base is not None and any(
                    len(w) >= 2 and dynamic_schema._norm(w) in dynamic_schema._norm(question)
                    for w in _label_name(d.codes[base]).split()
                ):
                    plan.matched[d.no] = (
                        base  # 질문이 그 묶음을 말했다 ('장애인' ↔ '장애인 인구_계')
                    )
            if base is None:
                rest = [c for c in d.codes if c not in sex_set]
                base = rest[0] if len(rest) == 1 else None
            if base is None and sex in ("남", "여"):
                plan.pick[d.no] = plan.matched[d.no] = d.sex_codes()[sex]
                plan.couple = couple or dynamic_count_axes._couple_code(d) is not None
                continue
            if (
                base is None
                and sex not in ("남", "여")
                and (
                    husband := dynamic_count_axes._couple_code(d)
                    or (d.sex_codes()["남"] if couple else None)
                )
            ):
                if parsed.get("ages"):
                    plan.pick[d.no] = husband
                    plan.split_sex = {"남": "남편", "여": "아내"}
                    plan.defaults.append(
                        f"{d.name}: 남편 · 아내 따로"
                        " (부부 단위 건수라 연령은 남편 · 아내 나이가 다름)"
                    )
                    plan.couple = True
                    continue
                plan.pick[d.no] = husband
                plan.defaults.append(
                    f"{d.name}: {d.codes[husband]} {dynamic_count_axes.couple_note(region_dim)}"
                )
                plan.couple = True
                continue
            if len(others) > 1:
                if (
                    why := dynamic_labels._settle(plan, d, others, tbl_nm, household_table)
                ) is not None:
                    return None, why
            elif base is None:
                male, female = d.sex_codes()["남"], d.sex_codes()["여"]
                plan.pick[d.no] = male
                plan.split_sex = {"남": d.codes[male], "여": d.codes[female]}
                plan.defaults.append(f"{d.name}: {d.codes[male]} · {d.codes[female]} 따로")
            else:
                plan.pick[d.no] = base
                if others or sex_set <= set(codes):
                    plan.matched[d.no] = base
            continue
        if len(codes) > 1 and d.total() and set(codes) == set(_leaf_codes(d)):
            plan.pick[d.no] = plan.matched[d.no] = d.total()
            continue
        if len(codes) > 1 and (whole := dynamic_schema._group_total(d, codes)):
            plan.pick[d.no] = plan.matched[d.no] = whole  # 묶음의 칸 전부 = 묶음의 계
            continue
        if (
            not codes
            and d.total() is None
            and (whole := dynamic_schema._named_subtotal(d, question))
        ):
            plan.pick[d.no] = plan.matched[d.no] = whole  # 질문이 말한 묶음의 계 ('○○_계')
            continue
        op = _multi_op(question) if len(codes) > 1 and not plan.multi else None
        if (
            op == "sum"
            and not ADD_WORDS.search(question)
            and not dynamic_labels._or_links(question, d, codes)
        ):
            op = None  # '농사짓거나 어업 하는 남자'의 '-거나'는 고른 칸들을 잇지 않는다
        if op:
            plan.multi = (d.no, codes, op)
            plan.pick[d.no] = plan.matched[d.no] = codes[0]
        elif (part := dynamic_labels._subject_part(d, codes, tbl_nm)) is not None:
            plan.pick[d.no] = plan.matched[d.no] = part
            plan.part_of = (d.no, part, next(c for c in codes if c != part))
        elif len(codes) > 1:
            if (why := dynamic_labels._settle(plan, d, codes, tbl_nm, household_table)) is not None:
                return None, why
        elif codes:
            plan.pick[d.no] = plan.matched[d.no] = codes[0]
        elif total := d.total() or (
            dynamic_ratio_values._item_whole(d, tbl_nm) if household_table else None
        ):
            plan.pick[d.no] = total
            if not dynamic_schema.SAFE_TOTAL.search(dynamic_schema._norm(d.name)):
                plan.defaults.append(f"{d.name}: {d.codes[total]}")
        elif len(d.codes) == 1:
            plan.pick[d.no] = next(iter(d.codes))
        elif (whole := dynamic_count_axes._count_axis_total(d, tbl_nm)) is not None:
            plan.pick[d.no] = whole
            plan.defaults.append(f"{d.name}: {d.codes[whole]}")
        elif (default := d.default()) is not None:
            plan.pick[d.no] = default
            plan.defaults.append(f"{d.name}: {d.codes[default]}")
        elif (count := _count_or_share(d, question)) is not None:
            plan.pick[d.no] = count
            plan.defaults.append(f"{d.name}: {d.codes[count]}")
        elif (husband := dynamic_count_axes._couple_code(d)) and not parsed.get("ages"):
            plan.pick[d.no] = husband
            plan.defaults.append(
                f"{d.name}: {d.codes[husband]} {dynamic_count_axes.couple_note(region_dim)}"
            )
            plan.couple = True
        else:
            pending = pending or dynamic_labels._unsettled(d, list(d.codes))
    if (
        not plan.matched
        and not (plan.sex_dim and sex in ("남", "여"))
        and quiet is None
        and not dynamic_labels.term_in_axis(str(parsed.get("term") or ""), dims)
        and not (chosen and _whole_table(plan, dims, region_dim))
    ):
        return None, "질문의 말과 맞는 칸이 없음"
    if pending:
        return None, pending
    return plan, None


def _whole_table(
    plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> bool:
    """고른 칸이 모두 합계이거나 하나뿐인 칸인가: 표 전체의 값"""
    return all(
        d.no == region_dim or len(d.codes) == 1 or (d.total() and plan.pick.get(d.no) == d.total())
        for d in dims
    )
