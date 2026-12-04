import asyncio
import contextlib
import contextvars
import logging
import re
import time
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache

from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsTableMissing
from app.core.stats_db import rows as _rows
from app.services import qa
from app.services.calculation import plan_cache
from app.services.language import agegroup
from app.services.memory_cache import MISSING, MemoryCache
from app.services.observability import flow, progress
from app.services.qa import measures as qa_measures
from app.services.qa.patterns import CHANGE_ASK, SUPPRESSED_GUIDE, SUPPRESSED_WHY
from app.services.retrieval import search, search_answer
from app.services.review import alternative, substitute
from app.services.statistics import indicators, load_queue, lookup, partial_table, table_cache
from app.services.table_binding import band, cell_name, cell_pick

logger = logging.getLogger(__name__)
HIDDEN_TEXT = "비공개(X)"  # 값이 'X'(비밀보호)인 칸을 답에 적는 말 ('자료 없음'과 나눈다)

SAFE_TOTAL = re.compile(
    r"(?<!특)성별|연령|각세|나이|국적|교육정도|혼인상태|가구원수|세대구성|거처|점유형태|사용방수|직업|산업|"
    r"경제활동|종사상지위|체류자격|체류기간|출산순위|자녀|전입지|전출지|현거주지|통근통학지|"
    r"거주외국인|외국인(아내|남편)"
)
NOTE = "지표 사전에 없는 값을 통계표에서 바로 계산했습니다. 공식 지표 정의와 다를 수 있습니다"
OTHER_TABLE_NOTE = "지표 사전의 표에 없는 값이라 같은 통계의 다른 통계표에서 바로 꺼냈습니다"
PROJECTION_NOTE = "장래추계 표의 추계값입니다(실적 아님). 다음 추계 때 바뀔 수 있습니다"
PROJECTION_ANSWER = "장래추계에 따른 예상값으로, 실제 통계가 아닙니다."
TOTAL_NAMES = {"계", "합계", "전체", "총계", "소계", "총", "전국"}
SEX_NAMES = {"남": {"남자", "남", "남성", "남편"}, "여": {"여자", "여", "여성", "아내"}}
TOTAL_HEADS = ("총", "전체")
COUNT_UNITS = {"명", "가구", "건", "개", "세대", "호", "곳", "개소", "천명", "천가구"}
SAME_WORDS = {
    "출퇴근": "통근", "출근": "통근",
    "강아지": "개", "반려견": "개", "애완견": "개", "반려묘": "고양이", "애완묘": "고양이",
    "애완동물": "반려동물",
}  # fmt: skip
UNIT_TAIL = re.compile(r"\s*\([^()]*\)\s*$")
SCHOOL_GOING = re.compile(r"(?:^|(?<=\s))학교\s*(?:에\s*)?(?:가는|가고|간|다니는|다니고|다닌)")
MOVE_CONTEXT = re.compile(
    r"출근|출퇴근|통근|지하철|전철|버스|자가용|승용차|자전거|타고|걸어서|교통"
)
BIRTH_WORD = r"출생(?:한|해|하여)?(?![가-힣]|\s*아(?:\s|$))"
BIRTHPLACE_AFTER = re.compile(
    rf"\s*(?:출신|{BIRTH_WORD}|태생|에서\s*(?:\S+\s+)?(?:태어|{BIRTH_WORD}))"
)
BIRTHPLACE_BEFORE = re.compile(r"고향(?:은|이)?\s*$")
BIRTHPLACE_AXIS = re.compile(r"출생지|태어난\s*곳")
PLACE_AFTER = re.compile(
    r"\s*(?:에서\s*(?:\S+\s+)?(?:온|왔|오는|이사|이주|이동|전출|옮|떠난)"
    r"|(?:으로|로)\s*(?:\S+\s+)?(?:간|가는|갔|이사|이주|이동|전입|옮|통근|통학|출퇴근|출근|등교|다니)"
    r"|에\s*(?:살던|살았던|거주하던|있던))"
)
PLACE_BEFORE = re.compile(r"(?:년\s*전(?:에)?|전\s*거주지(?:가|는)?)\s*$")
NOT_PLACE_WORDS = {"전체"}
PLACE_REST = re.compile(
    r"[()\[\]\-·_,./]|직할시|특별시|광역시|특별자치시|특별자치도|시부|군부|구부|동부|읍부|면부|미상"
    r"|합계|소계|계|이외|외|지역|도|시|군|구"
)
TOTAL_SUFFIX = re.compile(r"(계|합계|소계|전체)$")
PCT_ASK = re.compile(r"%|퍼센트|비율|비중|몇\s*프로")
HOUSEHOLD_ASK = re.compile(
    r"가구\s*(?:[은는이가을를]\s*)?(?:수|몇|얼마|[?.!]|$)"
    r"|가구\s*[은는이가을를](?=\s)|몇\s*가구"
)
PERSON_ASK = re.compile(r"가구원|몇\s*명|사람|인구(?!\s*총조사)|평균|구성비|%|퍼센트|비율|비중")
HOUSEHOLD_CELL = re.compile(r"가구(?:\s*수)?$")
POPULATION_TARGET = re.compile(r"인구(?:\s*수)?$")
PERSON_UNIT_TAIL = re.compile(r"\s*\(\s*(?:천\s*)?명\s*\)$")
HOUSEHOLD_UNITS = {"명": "가구", "천명": "천가구"}
WITHIN = re.compile(r"\s+(?:중(?:에?서|에)?|가운데)\s+")
NORM = re.compile(r"[\s·,.()\[\]{}<>\"'‘’“”_/-]")


def _norm(text: str) -> str:
    return NORM.sub("", str(text))


@dataclass
class Dim:
    no: int
    name: str
    codes: dict[str, str]

    @property
    def col(self) -> str:
        return "item_id" if self.no == 0 else f"c{self.no}_id"

    def total(self) -> str | None:
        found = [
            c for c, n in self.codes.items()
            if _norm(n) in TOTAL_NAMES or _norm(UNIT_TAIL.sub("", n)) in TOTAL_NAMES
        ]  # fmt: skip
        return found[0] if len(found) == 1 else None

    def default(self) -> str | None:
        names = {c: _norm(n) for c, n in self.codes.items()}
        whole = [c for c, n in names.items() if n == "총인구"]
        if len(whole) == 1 and set(names.values()) - {"총인구"} <= {"내국인", "외국인"}:
            return whole[0]
        if any(n.startswith(("고위", "저위")) for n in names.values()):
            middle = [c for c, n in names.items() if n.startswith("중위")]
            if len(middle) == 1:
                return middle[0]
        return None

    def sex_codes(self) -> dict[str, str]:
        out = {}
        groups = {_norm(_label_name(n)) for n in self.codes.values() if is_subtotal(n)}
        normed = {c: _norm(n) for c, n in self.codes.items()}
        # 성별이 항목 이름 앞에 붙은 칸: '총인구수' 옆의 '남자인구수' · '여자인구수'
        stems = {
            n[len(head) :]
            for n in normed.values()
            for head in TOTAL_HEADS
            if n.startswith(head) and len(n) > len(head)
        }
        for sex, names in SEX_NAMES.items():
            hits = [c for c, n in self.codes.items() if _norm(n) in names]
            if not hits and groups:
                hits = [
                    c
                    for c, n in self.codes.items()
                    if len(part := re.split(r"[_\-]", n.strip())) >= 2
                    and _norm(part[-1]) in names
                    and _norm(" ".join(part[:-1])) in groups
                ]
            if not hits and stems:
                hits = [
                    c
                    for c, n in normed.items()
                    if any(n.startswith(w) and n[len(w) :] in stems for w in names)
                ]
            if len(hits) == 1:
                out[sex] = hits[0]
        return out if len(out) == 2 else self._parent_pair()

    def _parent_pair(self) -> dict[str, str]:
        """칸이 둘뿐이고 이름이 끝 글자 모(어머니) · 부(아버지)만 다르면 여 · 남 칸이다
        ('미혼모' · '미혼부'). '미혼모의 자녀'나 세대구성의 '부+미혼자녀'는 성별 칸이 아니다"""
        if len(self.codes) != 2:
            return {}
        (a, na), (b, nb) = ((c, _norm(n)) for c, n in self.codes.items())
        if len(na) != len(nb) or na[:-1] != nb[:-1]:
            return {}
        ends = {na[-1]: a, nb[-1]: b}
        return {"여": ends["모"], "남": ends["부"]} if set(ends) == {"모", "부"} else {}

    def is_age(self) -> bool:
        ages = [n for n in self.codes.values() if lookup.parse_age(n)]
        return len(ages) >= 3 and len(ages) * 2 >= len(self.codes)


def only_counted_unit(b, tbl_nm: str) -> bool:
    """잇기 결과가 '표가 세는 대상의 합계 칸'(가구 표의 '가구-계') 말고는 질문의 말을 칸에 잇지
    못했는가. 합계로 둔 분류(by=total) · 지역 · 시점은 조건을 이은 것이 아니다"""
    counted = _norm(table_subject(tbl_nm))
    words = [x for x in b.bound if x.by not in ("total", "forced", "table")]
    if not counted or not words:
        return False
    return all(
        x.cond == "word"
        and x.names
        and all(TOTAL_SUFFIX.sub("", _norm(n)).strip("-_ ") == counted for n in x.names)
        for x in words
    )


def _sex_group_total(d: "Dim") -> str | None:
    """성별 칸이 '묶음_남자' · '묶음_여자' 꼴일 때 그 묶음의 계 칸 ('묶음_계'). 없으면 None"""
    codes = d.sex_codes()
    if not codes:
        return None
    parts = re.split(r"[_\-]", d.codes[codes["남"]].strip())
    if len(parts) < 2:
        return None
    group = _norm(" ".join(parts[:-1]))
    totals = [c for c, n in d.codes.items() if is_subtotal(n) and _norm(_label_name(n)) == group]
    return totals[0] if len(totals) == 1 else None


def _named_subtotal(d: "Dim", question: str) -> str | None:
    """축 전체가 한 묶음('○○_계'와 '○○_갈래'들)이고 질문이 그 묶음 이름을 말했으면 그 계 칸.
    묶음이 여럿인 축(반려동물 종류처럼 갈래를 골라야 하는 표)은 해당 없음: 칸 고르기가 정한다"""
    totals = [c for c, n in d.codes.items() if is_subtotal(n)]
    if len(totals) != 1:
        return None
    members = [c for c in d.codes if c != totals[0]]
    if _group_total(d, members) != totals[0]:
        return None
    q = _norm(question)
    label = _label_name(d.codes[totals[0]])
    return totals[0] if any(len(w) >= 2 and _norm(w) in q for w in label.split()) else None


def _group_total(d: "Dim", codes: list[str]) -> str | None:
    """codes 가 '묶음_○○' 꼴 칸들이고 그 묶음의 나머지 없이 전부이며 '묶음_계'가 있으면 그 계 칸.
    묶음을 이루는 칸을 모두 더한 값은 공표된 계와 같다: 더하지 않고 계 칸을 읽는다 (부분 합은
    추이 · 연령 같은 다른 조건을 싣지 못한다)"""
    if len(codes) < 2:
        return None
    heads = {
        _norm(" ".join(parts[:-1]))
        for c in codes
        if len(parts := re.split(r"[_\-]", d.codes[c].strip())) >= 2
    }
    if len(heads) != 1 or len(codes) != sum(1 for c in codes if re.search(r"[_\-]", d.codes[c])):
        return None
    group = next(iter(heads))
    totals = [c for c, n in d.codes.items() if is_subtotal(n) and _norm(_label_name(n)) == group]
    members = [
        c
        for c, n in d.codes.items()
        if c not in totals
        and len(parts := re.split(r"[_\-]", n.strip())) >= 2
        and _norm(" ".join(parts[:-1])) == group
    ]
    return totals[0] if len(totals) == 1 and set(members) == set(codes) else None


@dataclass
class Plan:
    pick: dict[int, str] = field(default_factory=dict)
    matched: dict[int, str] = field(default_factory=dict)
    defaults: list[str] = field(default_factory=list)
    sex_dim: Dim | None = None
    age_dim: Dim | None = None
    multi: tuple[int, list[str], str] | None = None
    multi_dim: Dim | None = None
    couple: bool = False
    split_sex: dict[str, str] | None = None
    # 숫자 구간 축의 구간 합 (band.py): 분류 번호 → (칸 코드들, 답에 쓰는 말).
    # 건수면 합, 비율이면 합 ÷ 합계
    bands: dict[int, tuple[list[str], str]] = field(default_factory=dict)
    # multi 가 질문 낱말 하나를 가진 칸들의 합일 때 그 말 ('개' → 단일-개 + 복합-개+고양이 + …)
    multi_word: str | None = None
    # multi 가 한 값의 남 · 여 칸일 때 그 값의 이름 ('기대수명' · '기대수명 - 남' · '- 여')
    multi_name: str | None = None
    # 표가 세는 대상 칸 대신 그 안의 칸을 골랐다: (분류, 고른 칸, 대상 칸). build 가 자료로 확인
    part_of: tuple[int, str, str] | None = None
    # multi 가 합계 칸과 그 분류의 다른 칸의 합이다 (계 + 자녀). build 가 자료로 가린다
    with_total: bool = False
    # multi 가 한 분류를 빠짐없이 나눈 칸들일 때(구성비) 그 합계 칸
    share_total: str | None = None
    # 칸을 정하지 못해 합계로 둔 분류: 분류 번호 → 질문에 걸린 (코드, 이름)들 (묻지 않음)
    # 답 판정이 거절하면 후보를 하나씩 다시 계산한다 (ask_session._repick_compute)
    settled: dict[int, list[tuple[str, str]]] = field(default_factory=dict)


def schema(tbl_id: str) -> tuple[list[Dim], int | None, str]:
    if (part := partial_table.active(tbl_id)) is not None:
        dims = [
            Dim(n, name, {c: nm for c, (_, nm) in sorted(codes.items())})
            for n, (name, codes) in sorted(part.dims.items())
        ]
        return dims, part.region_dim, partial_table.level(part)
    key = lookup._tbl_key(tbl_id)
    names = {
        r["dim_no"]: r["name"]
        for r in _rows("select dim_no, name from stat_dimension where tbl_key = ?", [key])
    }
    dim_nos = [
        r["dim_no"]
        for r in _rows(
            "select distinct dim_no from stat_code where tbl_key = ? order by dim_no", [key]
        )
    ]
    dims = [
        Dim(n, names.get(n, "항목" if n == 0 else f"분류{n}"), dict(_labels(tbl_id, n)))
        for n in dim_nos
    ]
    region_dim = lookup._region_dim(tbl_id)
    level = "전국"
    if region_dim is not None:
        longest = _rows(
            "select max(length(region_code)) as n from region_code_map"
            " where tbl_id = ? and src_dim = ? and region_code <> '00'",
            [tbl_id, region_dim],
        )[0]["n"]
        if longest:
            level = "시군구" if longest >= 5 else "시도"
    return dims, region_dim, level


def is_projection(tbl_id: str) -> bool:
    if lookup._projection(tbl_id):
        return True
    r = _rows("select survey_name, table_name from table_meta where tbl_id = ?", [tbl_id])
    return bool(r and search.PROJECTION_TABLE.search(f"{r[0]['survey_name']} {r[0]['table_name']}"))


def _asks_future(q: dict, after: int) -> bool:
    years = [y for y in (q.get("year"), q.get("start_year"), q.get("end_year")) if y]
    return bool(years) and min(years) > after


def _labels(tbl_id: str, dim_no: int) -> list[tuple[str, str]]:
    return sorted((code, name) for code, (_, name) in lookup._codes(tbl_id, dim_no).items())


def _unit(
    tbl_id: str, item: str, cells: dict[int, list[str]] | None = None
) -> tuple[str | None, bool]:
    if (part := partial_table.active(tbl_id)) is not None:
        return partial_table.unit_of(part, item, cells)
    conds, params = [], []
    for n, codes in {0: [item], **(cells or {})}.items():
        cond, keys = lookup._in("v.item_key" if n == 0 else f"v.c{n}", tbl_id, n, codes)
        conds.append(cond)
        params += keys
    r = _rows(
        "select mode() within group (order by u.name) as u,"
        " bool_and(v.value = trunc(v.value)) as whole"
        " from stat_value v join stat_unit u using (unit_key)"
        f" where v.tbl_key = ? and v.{lookup.YEARLY}" + "".join(f" and {c}" for c in conds),
        [lookup._tbl_key(tbl_id), *params],
    )
    if cells and (not r or r[0]["u"] is None):
        return _unit(tbl_id, item)
    if (not r or r[0]["u"] is None) and (named := _item_unit(tbl_id, item)):
        return named
    return (r[0]["u"], bool(r[0]["whole"])) if r else (None, False)


ITEM_UNIT = re.compile(r"\(\s*([가-힣]{1,3})\s*\)")


def _item_unit(tbl_id: str, item: str) -> tuple[str, bool] | None:
    """단위가 적재되지 않은 표는 항목 이름의 단위로 ('35-39세(명)', '출생아수(명):15-19세')"""
    dims, _, _ = schema(tbl_id)
    m = ITEM_UNIT.search(dims[0].codes.get(item, "")) if dims and dims[0].no == 0 else None
    if m is None or m[1] not in COUNT_UNITS:
        return None
    cond, keys = lookup._in("v.item_key", tbl_id, 0, [item])
    r = _rows(
        "select bool_and(v.value = trunc(v.value)) as whole from stat_value v"
        f" where v.tbl_key = ? and v.{lookup.YEARLY} and {cond}",
        [lookup._tbl_key(tbl_id), *keys],
    )
    return m[1], bool(r and r[0]["whole"])


NAME_UNIT = re.compile(r"\(\s*(백만원|천만원|만원|천원|원|%|세|㎡|m²|평)\s*\)\s*$")


# KOSIS가 단위를 비워 둔 칸에서 이름만으로 단위가 정해지는 값
BLANK_UNITS = (
    (re.compile(r"기대\s*(?:수명|여명)"), "년"),
    (re.compile(r"평균.*(?:연령|나이)"), "세"),
)


def _name_unit(plan: Plan, dims: list[Dim], unit: str) -> str:
    if not unit:
        names = [d.codes.get(plan.pick.get(d.no, ""), "") for d in dims]
        if plan.multi:
            by_no = {d.no: d for d in dims}
            names += [by_no[plan.multi[0]].codes.get(c, "") for c in plan.multi[1]]
        return next((u for p, u in BLANK_UNITS if any(p.search(n) for n in names)), unit)
    if unit not in COUNT_UNITS:
        return unit
    for d in sorted(dims, key=lambda d: d.no):
        if (m := NAME_UNIT.search(d.codes.get(plan.pick.get(d.no, ""), ""))) is not None:
            return m[1]
    return unit


# 세는 말 없이 기준만 적은 비율 단위. 값을 '10만 명당 747.2명'으로 쓴다
PER_UNITS = {"천명당": "1천 명당", "십만명당": "10만 명당"}
MEMBER_UNITS = {"가구": "명", "천가구": "천명", "세대": "명"}


def _member_unit(plan: Plan, dims: list[Dim], unit: str) -> str:
    """가구 표는 단위가 표 전체에 '가구'로 붙어 가구원(사람) 칸도 '가구'로 나온다 (DT_1JD1501 의
    다문화가구_가구원_계). 가구원 · 세대원 칸은 사람 수로 본다 (가구 수로 보이면 판정이 맞는 답을
    "사람 수를 물었는데 가구 수"로 막는다)"""
    if unit not in MEMBER_UNITS:
        return unit
    name = _label_name(dims[0].codes.get(plan.pick.get(0, ""), ""))
    if MEMBER_CELL.match(name.replace(" ", "_")) and "당" not in name:
        return MEMBER_UNITS[unit]
    return unit


def _unit_cells(plan: Plan, dims: list[Dim], region_dim: int | None) -> dict[int, list[str]]:
    skip = {0, region_dim, plan.age_dim.no if plan.age_dim else None}
    cells = {d.no: [plan.pick[d.no]] for d in dims if d.no not in skip and d.no in plan.pick}
    if plan.multi and plan.multi[0] not in skip:
        cells[plan.multi[0]] = list(plan.multi[1])
    return cells


COUNT_CLASS = re.compile(r"^\d+\s*(?:자녀|명|인|세대)")
COUNTED_UNITS = ("가구", "인구", "세대")


def table_words(question: str) -> str:
    if MOVE_CONTEXT.search(question):
        question = SCHOOL_GOING.sub("통학", question)
    return _table_said(_norm(agegroup.count_digits(question)))


def _table_said(text: str) -> str:
    """일상어를 표의 말로 ('강아지' → '개' · '출퇴근' → '통근')"""
    for word, same in SAME_WORDS.items():
        text = text.replace(word, same)
    return text


def _is_place_cell(name: str) -> bool:
    n = _norm(name)
    if n == "전국":
        return True
    try:
        found = [f for f in indicators.find_regions(name) if f not in NOT_PLACE_WORDS]
    except Exception:
        logger.warning("지역 이름 확인 실패 → 지역 칸 검사 건너뜀: %s", name)
        return False
    for f in sorted(found, key=len, reverse=True):
        n = n.replace(f, "")
    return bool(found) and not PLACE_REST.sub("", n)


@dataclass(frozen=True)
class PlaceMention:
    name: str
    role: str | None
    phrase: str


def _place_mentions(question: str) -> list[PlaceMention]:
    try:
        mentions = indicators.region_mentions(question)
    except Exception:
        return []
    out = []
    for i, (start, end, name) in enumerate(mentions):
        before = question[:start]
        next_start = mentions[i + 1][0] if i + 1 < len(mentions) else len(question)
        after = BIRTHPLACE_AFTER.match(question, end, next_start)
        prefix = BIRTHPLACE_BEFORE.search(before)
        role = "birthplace" if after or prefix else None
        if role is None:
            after = PLACE_AFTER.match(question, end)
            prefix = PLACE_BEFORE.search(before)
            role = "other" if after or prefix else None
        if role:
            end = after.end() if after else end
            while end < len(question) and not question[end].isspace():
                end += 1
        out.append(PlaceMention(name, role, question[prefix.start() if prefix else start : end]))
    return out


def _other_places(question: str) -> list[str]:
    return [mention.name for mention in _place_mentions(question) if mention.role]


def _named_place(cell: str, places: list[str]) -> bool:
    if not places:
        return False
    cell_names = [_norm(f) for f in indicators.find_regions(cell) if f not in NOT_PLACE_WORDS]
    return any(c.startswith(p) or p.startswith(c) for c in cell_names for p in map(_norm, places))


def _drop_region_words(
    question: str,
    hits: dict[int, list[str]],
    dims: list[Dim],
    region_dim: int | None,
    subject: str = "",
) -> dict[int, list[str]]:
    if region_dim is None:
        return hits
    by_no = {d.no: d for d in dims}
    places = _other_places(question)

    def allowed(d: Dim | None, code: str) -> bool:
        return (
            d is None
            or d.no == region_dim
            or not _is_place_cell(d.codes[code])
            or _named_place(d.codes[code], places)
        )

    out = {}
    for no, codes in hits.items():
        d = by_no.get(no)
        kept = [c for c in codes if allowed(d, c)]
        if not kept and d is not None:
            kept = [c for c in _word_hits(question, d, subject) if allowed(d, c)]
        if kept:
            out[no] = kept
    return out


def _place_cell_unasked(question: str, d: Dim, code: str, region_dim: int | None) -> bool:
    return (
        region_dim is not None
        and d.no != region_dim
        and code != d.total()
        and _is_place_cell(d.codes[code])
        and not _named_place(d.codes[code], _other_places(question))
    )


def _whole(word: str) -> str:
    """칸 이름 찾기 패턴. 숫자로 시작하거나 끝나는 칸 이름은 더 긴 수의 일부와 맞추지 않는다
    ('3년' 칸이 '2023년'의 끝과 맞지 않게)"""
    pattern = re.escape(word)
    if word[:1].isdigit():
        pattern = rf"(?<![\d.]){pattern}"
    if word[-1:].isdigit():
        pattern = rf"{pattern}(?![\d.])"
    return pattern


# '통근·통학 안함' · '일하지 않았음' 칸은 하지 않는다고 말한 질문에만 고른다
NOT_DOING_CELL = re.compile(r"(?:안함|못함|않(?:음|았음|은사람|는다))$")
NOT_DOING_SAID = re.compile(r"안\s*(?:하|해|한|함)|않|못|없|아닌|아니")


def _not_asked(question: str, name: str) -> bool:
    """질문은 하는 쪽을 말했는데 하지 않는 쪽의 칸인가"""
    cell = TOTAL_SUFFIX.sub("", _norm(name))
    return bool(NOT_DOING_CELL.search(cell)) and not NOT_DOING_SAID.search(question)


def _text_hits(
    question: str, dims: list[Dim], skip: set[int], subject: str = ""
) -> dict[int, list[str]]:
    q = table_words(question)
    spans = []
    # 표가 세는 대상의 이름으로만 잡은 칸 ('…유형별가구' 표의 '가구-계'를 '가구 수'의 '가구'로):
    # 무엇을 세는지 말했을 뿐이라, 다른 말이 이 분류의 칸을 가리키면 버린다 (아래)
    counted = _norm(table_subject(subject))
    weak: set[tuple[int, str]] = set()
    for d in dims:
        if d.no in skip:
            continue
        for code, name in d.codes.items():
            n = _norm(name)
            if len(n) < 2 or n in TOTAL_NAMES:
                continue
            bare = TOTAL_SUFFIX.sub("", n)
            words = {n, bare} if len(bare) >= 2 else {n}
            if len(bare) > 2 and bare.endswith("함") and not NOT_DOING_SAID.search(question):
                words.add(bare[:-1])  # '통근·통학' ↔ '통근·통학함-계'
            for word in words:
                found = [(m.start(), m.end(), d.no, code) for m in re.finditer(_whole(word), q)]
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
            hits[no] = strong  # 칸 이름을 그대로 말했다 ('단일 고양이 가구 수')
        elif not strong and _points_inside(question, d, set(codes), counted):
            hits.pop(no)  # 다른 말이 칸을 가리킨다 ('고양이 키우는 가구 수')
    # 항목 이름의 일부로만 걸린 낱말이 다른 분류의 칸 이름 그대로면 그 칸을 말한 것이다
    # ('통근' ↔ 통근·통학여부의 '통근', 이용 교통수단의 '통근·통학차량'이 아님)
    named = {_norm(d.codes[c]) for d in dims if d.no for c in hits.get(d.no, [])}
    for d in dims:
        if d.no in skip or d.no in hits:
            continue
        if found := _word_hits(question, d, subject, named if d.no == 0 else frozenset()):
            hits[d.no] = found
    for no, codes in _entry_year_cells(
        dims, subject, qa.slots.entry_cohort_years(question)
    ).items():
        if no not in skip:
            hits[no] = codes
    for no, (codes, _) in _child_count_cells(question, dims, skip, subject).items():
        hits.pop(no, None)
        if codes:
            hits[no] = codes
    for no, (codes, _) in _order_cells(question, dims, skip).items():
        if codes and no not in hits:
            hits[no] = codes  # '둘째' ↔ '2아': 글자로는 맞지 않는 출산 순위 칸
    return hits


def _child_count_cells(
    question: str, dims: list[Dim], skip: set, subject: str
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


def _count_tiles(d: Dim, asked: tuple[int, int | None], spans_of) -> list[str]:
    """수 범위(asked: 자녀 수 · 출산 순위)를 겹치지 않고 빈틈없이 나눠 덮는 끝 칸들.
    spans_of: 칸 이름 → 범위. 못 덮으면 빈 목록"""
    lo, hi = asked
    inside: list[tuple[tuple[int, int | None], str]] = []
    for code in _leaf_codes(d):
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


def _order_axis(d: Dim) -> bool:
    return sum(1 for n in d.codes.values() if _cell_orders(n)) >= 3


def _order_cells(question: str, dims: list[Dim], skip: set) -> dict[int, tuple[list[str], bool]]:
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


def _order_covered(item: str, plan: "Plan", dims: list[Dim]) -> bool:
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


def _count_axis_said(question: str, d: Dim, codes: list[str]) -> bool:
    """자녀 수 분류(이름 · 고른 칸)의 말을 질문이 했나. 자녀 · 수 말은 빼고 본다
    ('추가 계획 자녀 3명이상'의 '추가' · '계획', '출생자녀 수별'의 '출생' ↔ '낳은')"""
    text = " ".join([d.name, *(d.codes[c] for c in codes)])
    if agegroup.BIRTH.search(question) and agegroup.BIRTH.search(text):
        return True
    q = _norm(question)
    for token in CELL_TOKEN.findall(text):
        word = agegroup.CHILD_COUNT_AXES.sub("", token)
        if (
            len(word) >= 2
            and word not in GENERIC_WORDS
            and not re.search(r"\d|수별$", word)
            and word in q
        ):
            return True
    return False


def _count_axis_total(d: Dim, tbl_nm: str) -> str | None:
    """질문이 고르지 않은 자녀 수 분류의 합계: 칸이 '…-계' 하나와 자녀 수 칸들뿐이면 그 '…-계'"""
    if not _child_count_axis(d, tbl_nm):
        return None
    totals = [c for c, n in d.codes.items() if is_subtotal(n)]
    if len(totals) != 1:
        return None
    rest = [n for c, n in d.codes.items() if c != totals[0]]
    if rest and all(agegroup.child_counts(n, child_axis=True) for n in rest):
        return totals[0]
    return None


MAX_WORD_CELLS = 2
GENERIC_WORDS = {
    "인구", "이상", "이하", "미만", "전체", "합계", "소계", "기타", "가구", "건수", "사람",
}  # fmt: skip
# 칸 묶음(같은 낱말을 가진 칸들의 합)을 가리키지 못하는 말: 세는 대상 · 범위 · 합계를 뜻한다.
# '기타'는 갈래 이름이라 묶음을 가리킬 수 있다 ('단일-기타' · '복합-개+기타')
CATEGORY_GENERIC = GENERIC_WORDS - {"기타"}
JOSA_TAIL = re.compile(
    r"(이랑|랑|하고|와|과|이나|나|으로|로|에서|에|의|은|는|이|가|을|를|도|만|중에|중|들)$"
)
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _same_numbers(word: str, name: str) -> bool:
    """낱말의 숫자가 칸 이름에 같은 수로 있다. 앞뒤 글자만 견주면 숫자가 쪼개져 맞는다
    ('2024년'의 '20' · '4년' → '20∼24년')"""
    return set(NUMBER.findall(word)) <= set(NUMBER.findall(name))


# 칸 이름에서 그 칸에 없는 것을 적은 괄호 ('전세(월세 없음)'은 월세가 아니다)
DENIED = re.compile(r"\([^()]*(?:없음|제외)\s*\)")


def _held(label: str) -> str:
    return DENIED.sub("", label)


def _word_hits(
    question: str, d: Dim, subject: str = "", named: Collection[str] = frozenset()
) -> list[str]:
    """질문 낱말이 칸 이름에 들어 있으면 그 칸을 말한 것으로 본다.
    표 이름(subject)에도 있는 낱말은 표의 주제다. 그런 낱말은 다음일 때 칸을 고른 말로 보지 않는다
    - 칸 여러 개에 걸림: 주제를 말한 것 ('한국' → '중국(한국계)' · '러시아(한국계)',
      '통근' → '통근·통학 인구' · '통근·통학버스'). 칸 이름과 똑같은 칸만 남긴다
    - 분류 칸에서 더 긴 낱말의 일부로만 걸림: 주제와 다른 하위 분류다
      ('외국인' → '외국인근로자', '주민' → '주민등록인구', '국적' → '무국적', '연령' → '연령미상')
    분류 칸 이름에 낱말 그대로 있거나('혼인' → '미혼→혼인 변화') 지역 칸이면('인천' → '인천광역시',
    지역 규칙이 맡음) 센다. 항목(0번)은 '주제 + 단위' 이름이 흔해 하나에만 걸리면 센다
    ('이혼' → '이혼건수', '다문화가구' → '다문화가구 현황')
    named: 다른 분류의 칸 이름으로 이미 쓴 낱말 (이 분류에서는 보지 않음)"""
    topic = _norm(subject)
    words = []
    for token in question.split():
        w = _norm(JOSA_TAIL.sub("", token))
        if len(w) >= 2 and w not in GENERIC_WORDS and w not in named and not w.isdigit():
            words.append(w)
    whole = {d.total()} | {
        c for c, n in d.codes.items() if is_subtotal(n) or _norm(n).endswith("전체")
    }
    cells = [
        (c, _norm(_held(n)))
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
                found = [c for c in found if _norm(d.codes[c]) == w]
            elif d.no != 0:
                found = [c for c in found if _as_word(w, d.codes[c]) or _is_place_cell(d.codes[c])]
        if len(found) <= MAX_WORD_CELLS:
            out += [c for c in found if c not in out]
    return out


CELL_TOKEN = re.compile(r"[0-9A-Za-z가-힣]+")


def _cell_words(question: str, counted: str) -> list[str]:
    """칸 이름과 견줄 질문 낱말: 조사를 뗀 말과 그대로의 말 ('고양이'의 '이'는 조사가 아니다),
    일상어는 표의 말로. 표가 세는 대상('가구')과 세는 말('몇 개'의 '개')은 뺀다"""
    tokens = question.split()
    words = []
    for i, token in enumerate(tokens):
        before = tokens[i - 1] if i else ""
        if before == "몇" or before in agegroup.NATIVE_COUNT or before.isdigit():
            continue
        n = _norm(token)
        said = [n, _norm(JOSA_TAIL.sub("", token))]
        if len(n) > 1 and n.endswith(OR_TAIL):
            said.append(n[:-1])  # '고양이나'는 '고양이' + '나' ('이나'를 떼면 '고양')
        for w in said:
            w = SAME_WORDS.get(w, w)
            if w and w != counted and not w.isdigit():
                words.append(w)
    return list(dict.fromkeys(words))


def _points_inside(question: str, d: Dim, totals: set[str], counted: str) -> bool:
    """질문 낱말이 이 분류의 합계(totals) 아닌 칸 이름에 들어 있나 ('고양이' → '단일-고양이' ·
    '복합-개+고양이'). 칸 하나로 정하지 못해도(여럿) 합계가 아닌 칸을 가리킨 것이다.
    칸 이름의 낱말과 똑같으면 한 글자도 센다 ('개' → '단일-개')"""
    cells = [n for c, n in d.codes.items() if c not in totals and c != d.total()]
    names = [_norm(n) for n in cells]
    tokens = {t for n in cells for t in CELL_TOKEN.findall(n)}
    for w in _cell_words(question, counted):
        if w in tokens or (len(w) >= 2 and any(w in n for n in names)):
            return True
    return False


OR_TAIL = "나"  # '강아지나' · '개나' · '고양이나' (조사 '(이)나')
OR_WORDS = {"또는", "혹은", "아니면"}


def _or_joined(question: str) -> set[str]:
    """'A나 B' · 'A 또는 B'로 뒤 말과 이어진 낱말 A (일상어는 표의 말로).
    '얼마나'처럼 조사가 아닌 '나'도 걸리지만, 쓰는 쪽(_category_words)이 칸에 걸린 낱말만 보므로
    칸이 없는 말은 상관없다"""
    tokens = question.split()
    out: set[str] = set()
    for i, token in enumerate(tokens[:-1]):
        n = _norm(token)
        said: set[str] = set()
        if len(n) > 1 and n.endswith(OR_TAIL):
            said = {n[:-1]}  # '고양이나'는 '고양이' + '나', '강아지나'도 같다
            if n.endswith("이" + OR_TAIL) and len(n) > 2:
                said.add(n[:-2])  # '사람이나' 같은 '이나'
        elif tokens[i + 1] in OR_WORDS:
            said = {n, _norm(JOSA_TAIL.sub("", token))}
        out |= {SAME_WORDS.get(w, w) for w in said if w}
    return out


def _category_words(
    question: str, dims: list[Dim], skip: set[int], tbl_nm: str = ""
) -> tuple[int, list[str], list[str]] | None:
    """질문 낱말을 낱말 그대로 가진 한 분류의 끝 칸들 → (분류, 칸들, 쓴 낱말들).
    낱말 하나가 칸 여럿에 걸려야 한다 ('개' → 단일-개 · 복합-개+고양이 · …).
    'A나 B'로 이어진 다른 낱말이 같은 분류의 칸에 걸리면 그 칸도 합친다 (합집합: '강아지나 고양이
    키우는 집' → 개가 든 칸 + 고양이가 든 칸, 둘 다 든 칸은 한 번)"""
    words = _cell_words(question, _norm(table_subject(tbl_nm)))
    either = _or_joined(question)
    for d in dims:
        if d.no in skip:
            continue
        leaves = _leaf_codes(d)

        def having(w: str, leaves=leaves, d=d) -> list[str]:
            return [c for c in leaves if w in CELL_TOKEN.findall(_held(d.codes[c]))]

        for w in words:
            if w in CATEGORY_GENERIC:
                continue  # '낮 인구가 밤 인구의 몇 배'의 '인구'는 칸을 고른 말이 아니다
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
    """질문 글이 낱말보다 길게 겹치는 칸이 그 낱말의 칸 중 일부뿐인가.
    '외국인 아내와의 이혼'의 '외국인'은 '외국인 아내의 이혼' · '외국인 남편의 이혼' 두 칸에 있지만
    질문은 '외국인 아내'(5자)까지 겹치는 앞 칸만 가리킨다: 두 칸을 더하면 안 된다 (11/30 세진).
    '강아지나 고양이'의 '고양이'처럼 겹침이 낱말뿐이면 그 칸들을 모두 가리킨다"""
    text = _norm(question)

    def overlap(name: str) -> int:
        cell = _norm(name)
        return (
            SequenceMatcher(None, text, cell, autojunk=False)
            .find_longest_match(0, len(text), 0, len(cell))
            .size
        )

    sizes = [overlap(n) for n in names]
    best = max(sizes)
    return best > len(_norm(word)) and sizes.count(best) < len(sizes)


def _category_sum(question: str, dims: list[Dim], skip: set[int], tbl_nm: str = "") -> tuple | None:
    """질문 낱말이 한 분류의 끝 칸 여럿에 낱말 그대로 들어 있으면 그 칸들의 합
    → ((분류, 칸들, "sum"), 그 낱말).
    '개 키우는 가구'의 개 → 단일-개 + 복합-개+고양이 + 복합-개+기타 + 복합-개+고양이+기타:
    여러 마리를 함께 키우는 가구를 따로 나눈 표라, 그 말을 가진 칸을 모두 더해야 그 대상 전체다.
    'A나 B'면 두 말의 칸을 합친다 (_category_words). 끝 칸(합계 · 소계가 아닌 칸)끼리 겹치지
    않는지는 _leaves_overlap 이 자료로 확인한다"""
    if (found := _category_words(question, dims, skip, tbl_nm)) is None:
        return None
    no, codes, used = found
    d = next((x for x in dims if x.no == no), None)
    if d is not None and _group_total(d, list(codes)):
        # (12/01) 그 말을 가진 칸이 한 묶음의 전부이고 묶음의 계 칸이 있다: 더하지 않는다
        return None
    if d is not None and set(codes) == set(d.sex_codes().values()):
        # (12/01) 그 말을 가진 칸이 남 · 여 둘뿐이다: 여러 갈래를 더할 대상이 아니라 성별로
        # 나뉜 한 대상이다. 합으로 만들지 않고 성별 처리(계 칸 또는 남 · 여)에 맡긴다. 부분 합은
        # 연령 조건을 싣지 못해 '65세 이상'을 물어도 전체 값이 나갔다
        return None
    if d is not None and _sex_split(d, list(codes)):
        # 한 값과 그 남 · 여 칸 ('기대수명' · '기대수명 - 남'): _sex_split_cells 가 고른다
        return None
    return (no, codes, "sum"), " 또는 ".join(used)


SEX_TAIL = re.compile(r"^(?P<head>.+?)\s*[_\-]\s*(?P<sex>[^_\-]+)$")


def _sex_split(d: Dim, codes: list[str]) -> tuple[str, dict[str, str]] | None:
    """칸들이 한 값의 칸('기대수명')과 그 남 · 여 칸('기대수명 - 남' · '기대수명 - 여')뿐인가
    → (그 값의 칸, {'남': 칸, '여': 칸}). 성별로 나눈 한 값이라 더할 갈래가 아니다
    (셋을 더하면 같은 값을 두 번 센다)"""
    if len(codes) != 3:
        return None
    plain, sexes, heads = [], {}, set()
    for c in codes:
        head, sex = _sex_tail(d.codes[c])
        if sex is None:
            plain.append(c)
        else:
            sexes[sex] = c
            heads.add(head)
    if len(plain) != 1 or len(sexes) != 2 or heads != {_norm(d.codes[plain[0]])}:
        return None
    return plain[0], sexes


def _sex_tail(label: str) -> tuple[str, str | None]:
    """'기대수명 - 남' → ('기대수명', '남'). 끝이 성별이 아니면 (이름, None)"""
    m = SEX_TAIL.match(label.strip())
    sex = next((s for s, names in SEX_NAMES.items() if m and _norm(m["sex"]) in names), None)
    return (_norm(m["head"]), sex) if m and sex else (_norm(label), None)


def _both_sexes_compared(question: str, parsed: dict) -> bool:
    """남녀를 견주는 질문인가 ('여자가 남자보다 몇 년 길어' · '남녀 차이').
    지역 둘을 견주는 질문의 '남녀'는 견줄 대상이 아니다"""
    return (
        _multi_op(question) == "compare"
        and bool(qa.SEX_SPLIT.search(question))
        and len(parsed.get("regions") or []) <= 1
    )


def _sex_split_cells(
    question: str, dims: list[Dim], skip: set[int], tbl_nm: str
) -> tuple[int, str, dict[str, str]] | None:
    """질문 낱말이 가리킨 칸들이 한 값과 그 남 · 여 칸이면 (분류, 그 값의 칸, 남 · 여 칸)"""
    if (found := _category_words(question, dims, skip, tbl_nm)) is None:
        return None
    no, codes, _ = found
    d = next(x for x in dims if x.no == no)
    split = _sex_split(d, list(codes))
    return (no, *split) if split else None


def _as_word(word: str, name: str) -> bool:
    """칸 이름에 word가 낱말 그대로 있는지
    ('미혼→혼인 변화'의 '혼인'은 예, '외국인근로자'의 '외국인'은 아니오)"""
    return word in {_norm(part) for part in re.split(r"[^0-9A-Za-z가-힣]+", name) if part}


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


def counts_households(target: str, plan: "Plan", item: "Dim") -> bool:
    if not HOUSEHOLD_CELL.search(target):
        return False
    codes = plan.multi[1] if plan.multi and plan.multi[0] == item.no else [plan.pick[item.no]]
    return all(
        HOUSEHOLD_CELL.search(_label_name(PERSON_UNIT_TAIL.sub("", item.codes[c].strip())))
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
    if PCT_ASK.search(question):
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
        and not PCT_ASK.search(question)
        and parsed.get("type") in (None, "value", "other", "trend")
    )


def _leaf_codes(d: Dim) -> list[str]:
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
    a = _norm(re.sub(r"(별|구분)$", "", axis))
    return {a, _norm(AXIS_SYNONYMS.get(a, a))}


def _stem_aliases(d: Dim) -> set[str]:
    """분류 이름의 어간과 같은 축을 부르는 말들. 동의어 표를 양쪽으로 읽는다: 표가 '국가별'이고
    질문이 '국적'이어도 ('국가' → 국적 ← '나라') 같은 축이다"""
    stem = _norm(re.sub(r"(별|구분)$", "", re.sub(r"\(.*?\)", "", d.name)))
    if not stem:
        return set()
    key = AXIS_SYNONYMS.get(stem, stem)
    return {stem, key} | {w for w, k in AXIS_SYNONYMS.items() if k == key}


def _rank_dim(
    question: str, dims: list[Dim], region_dim: int | None, tbl_nm: str, axis: str | None = None
) -> Dim | None:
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
    q = _norm(question)
    for d in dims:
        if d.no not in (0, region_dim) and any(len(s) >= 2 and s in q for s in _stem_aliases(d)):
            return d
    for axis, pattern in RANK_AXIS_WORDS.items():
        if pattern.search(question):
            hit = [d for d in dims if d.no not in (0, region_dim) and axis in _norm(d.name)]
            if len(hit) == 1:
                return hit[0]
    names = [_norm(d.name) for d in dims]
    words = re.findall(r"([가-힣]+\s[가-힣]+)별", tbl_nm) + re.findall(r"([가-힣]{2,})별", tbl_nm)
    for word in words:
        w = _norm(word)
        if w in q and not any(w in n for n in names):
            item = next((d for d in dims if d.no == 0), None)
            return Dim(item.no, w, item.codes) if item else None
    return None


COUNT_CELL = re.compile(r"^(인원|인구|명|건수|가구|.+수)$")
SHARE_CELL = re.compile(r"^(구성비|비율|비중)")


def _count_or_share(d: Dim, question: str) -> str | None:
    if len(d.codes) != 2:
        return None
    count = [c for c, n in d.codes.items() if COUNT_CELL.match(_norm(n))]
    share = [c for c, n in d.codes.items() if SHARE_CELL.match(_norm(n))]
    if len(count) != 1 or len(share) != 1:
        return None
    return share[0] if PCT_ASK.search(question) else count[0]


def choose(
    question: str,
    parsed: dict,
    dims: list[Dim],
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
    plan = Plan()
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
    if plan.sex_dim is None and sex == "여" and search.FEMALE_ONLY_TABLE.search(_norm(tbl_nm)):
        # (12/01) 표 전체가 여성을 센 표(기혼여성 · 가임여성 …): 성별 칸이 없어도 '여' 조건은
        # 이미 채워졌다 (잇기 binding.bind 는 이렇게 본다. 규칙 칸 고르기만 표를 떨어뜨렸다)
        sex = "계"
    if plan.sex_dim is None and sex in ("남", "여"):
        return None, "표에 성별 구분이 없음"
    if plan.age_dim is None and parsed.get("ages"):
        return None, "표에 연령 구분이 없음"
    skip = {region_dim} | ({plan.age_dim.no} if plan.age_dim else set()) | set(plan.bands)
    hits = _drop_region_words(
        question, _text_hits(question, dims, skip, tbl_nm), dims, region_dim, tbl_nm
    )
    household_table = HOUSEHOLD_CELL.search(_table_target(tbl_nm))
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
            and not _place_cell_unasked(question, d, forced[d.no], region_dim)
        ):
            plan.pick[d.no] = forced[d.no]
            how = (quiet or {}).get(d.no)
            if how is None:
                plan.matched[d.no] = forced[d.no]
            elif how == "couple":
                plan.defaults.append(f"{d.name}: {d.codes[forced[d.no]]} {couple_note(region_dim)}")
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
                not couple and _both_sexes_compared(question, parsed)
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
                base = _sex_group_total(d)
                if base is not None and any(
                    len(w) >= 2 and _norm(w) in _norm(question)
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
                plan.couple = couple or _couple_code(d) is not None
                continue
            if (
                base is None
                and sex not in ("남", "여")
                and (husband := _couple_code(d) or (d.sex_codes()["남"] if couple else None))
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
                plan.defaults.append(f"{d.name}: {d.codes[husband]} {couple_note(region_dim)}")
                plan.couple = True
                continue
            if len(others) > 1:
                if (why := _settle(plan, d, others, tbl_nm, household_table)) is not None:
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
        if len(codes) > 1 and (whole := _group_total(d, codes)):
            plan.pick[d.no] = plan.matched[d.no] = whole  # 묶음의 칸 전부 = 묶음의 계
            continue
        if not codes and d.total() is None and (whole := _named_subtotal(d, question)):
            plan.pick[d.no] = plan.matched[d.no] = whole  # 질문이 말한 묶음의 계 ('○○_계')
            continue
        op = _multi_op(question) if len(codes) > 1 and not plan.multi else None
        if op == "sum" and not ADD_WORDS.search(question) and not _or_links(question, d, codes):
            op = None  # '농사짓거나 어업 하는 남자'의 '-거나'는 고른 칸들을 잇지 않는다
        if op:
            plan.multi = (d.no, codes, op)
            plan.pick[d.no] = plan.matched[d.no] = codes[0]
        elif (part := _subject_part(d, codes, tbl_nm)) is not None:
            plan.pick[d.no] = plan.matched[d.no] = part
            plan.part_of = (d.no, part, next(c for c in codes if c != part))
        elif len(codes) > 1:
            if (why := _settle(plan, d, codes, tbl_nm, household_table)) is not None:
                return None, why
        elif codes:
            plan.pick[d.no] = plan.matched[d.no] = codes[0]
        elif total := d.total() or (_item_whole(d, tbl_nm) if household_table else None):
            plan.pick[d.no] = total
            if not SAFE_TOTAL.search(_norm(d.name)):
                plan.defaults.append(f"{d.name}: {d.codes[total]}")
        elif len(d.codes) == 1:
            plan.pick[d.no] = next(iter(d.codes))
        elif (whole := _count_axis_total(d, tbl_nm)) is not None:
            plan.pick[d.no] = whole
            plan.defaults.append(f"{d.name}: {d.codes[whole]}")
        elif (default := d.default()) is not None:
            plan.pick[d.no] = default
            plan.defaults.append(f"{d.name}: {d.codes[default]}")
        elif (count := _count_or_share(d, question)) is not None:
            plan.pick[d.no] = count
            plan.defaults.append(f"{d.name}: {d.codes[count]}")
        elif (husband := _couple_code(d)) and not parsed.get("ages"):
            plan.pick[d.no] = husband
            plan.defaults.append(f"{d.name}: {d.codes[husband]} {couple_note(region_dim)}")
            plan.couple = True
        else:
            pending = pending or _unsettled(d, list(d.codes))
    if (
        not plan.matched
        and not (plan.sex_dim and sex in ("남", "여"))
        and quiet is None
        and not term_in_axis(str(parsed.get("term") or ""), dims)
        and not (chosen and _whole_table(plan, dims, region_dim))
    ):
        return None, "질문의 말과 맞는 칸이 없음"
    if pending:
        return None, pending
    return plan, None


def _whole_table(plan: Plan, dims: list[Dim], region_dim: int | None) -> bool:
    """고른 칸이 모두 합계이거나 하나뿐인 칸인가: 표 전체의 값"""
    return all(
        d.no == region_dim or len(d.codes) == 1 or (d.total() and plan.pick.get(d.no) == d.total())
        for d in dims
    )


def term_variants(term: str) -> list[str]:
    """지표 이름과 그 동의어 바꿈 ('외국인 신부' → '외국인 아내')"""
    from app.services.retrieval import synonyms

    out = [term]
    for phrase, to in synonyms.load().items():
        if phrase in term and to not in out:
            out.append(term.replace(phrase, to))
    return out


def _term_in(term: str, texts: list[str]) -> bool:
    texts = [_norm(t) for t in texts if t]
    return any(
        len(v := _norm(x)) >= 4 and any(v in t for t in texts) for x in term_variants(term) if x
    )


def term_in_title(term: str, tbl_nm: str) -> bool:
    """지표 이름(동의어 포함)이 표 제목에 그대로 있는가
    ('외국인 신랑' → '…외국인 남편의 국적별 혼인')"""
    return _term_in(term, [tbl_nm])


def term_in_axis(term: str, dims: list[Dim]) -> bool:
    """지표 이름(동의어 포함)이 분류 이름에 그대로 있는가 ('외국인 신부' → '외국인 아내의 국적별').
    그 분류의 계 칸이 곧 그 대상 전체라, 칸 이름에 그 말이 없어도 그 표로 답한다"""
    return _term_in(term, [d.name for d in dims if d.no != 0])


def settled_options(plan: Plan, dims: list[Dim]) -> list[dict]:
    """합계로 둔 분류와 후보 칸 (결과 · 판정 · 후보 칸 다시 계산용)"""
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


def _unsettled(d: Dim, codes: list[str]) -> str:
    """칸을 정하지 못했을 때의 이유. 후보가 적으면 이름을 적어 답변 불가 안내에 쓴다"""
    if 1 < len(codes) <= MAX_ASK_OPTIONS:
        return f"{d.name}에서 칸을 고르지 못함 (후보: {', '.join(d.codes[c] for c in codes)})"
    return f"{d.name}에서 칸을 고르지 못함"


def _or_links(question: str, d: Dim, codes: list[str]) -> bool:
    """'또는 · (이)나 · -거나'가 고른 칸을 잇는가: 그 말 앞의 낱말(움직씨면 그 앞 낱말까지)이 고른
    칸 이름에 있어야 한다. '걸어서 가거나 자전거로'의 '걸어서'는 잇고, '농사짓거나 어업 하는 남자가
    외국 여자랑'의 '농사짓'은 고른 칸('농림어업종사자' · '외국인 아내')을 잇지 않는다"""
    names = [_norm(d.codes[c]) for c in codes]
    tokens = question.split()
    for i, token in enumerate(tokens):
        joined = tokens[i + 1] in OR_WORDS if i + 1 < len(tokens) else False
        if not (OR_TOKEN.search(token) or joined):
            continue
        said = [OR_TOKEN.sub("", token) if not joined else token]
        if i and token.endswith("거나"):
            said.append(tokens[i - 1])  # '걸어서 가거나'
        for w in said:
            w = _norm(JOSA_TAIL.sub("", w)) or _norm(w)
            w = SAME_WORDS.get(w, w)
            if w and any(w in n for n in names):
                return True
    return False


def _subject_part(d: Dim, codes: list[str], tbl_nm: str) -> str | None:
    """항목에서 표가 세는 대상 칸('농림어업종사자와 외국인 아내와의 혼인'의 '농림어업종사자')과
    다른 칸('외국인 아내') 둘이 걸렸으면 다른 칸: 대상 칸은 표 주제를 말했을 뿐이고 질문은 대상을
    그 칸으로 좁혔다. 그 칸이 대상 안의 값인지는 build 가 자료로 확인한다 (Plan.part_of)"""
    if d.no != 0 or len(codes) != 2:
        return None
    whole = _item_whole(d, tbl_nm)
    return next((c for c in codes if c != whole), None) if whole in codes else None


def _settle(plan: Plan, d: Dim, codes: list[str], tbl_nm: str, household_table) -> str | None:
    """질문 말에 칸 여럿이 걸렸는데 더하기 · 비교 뜻이 없을 때. 사용자에게 묻지 않는다:
    합계 칸이 있으면 합계로 답하고 그렇게 했다고 안내, 없으면 고르지 못한 이유(답변 불가)"""
    total = d.total() or (_item_whole(d, tbl_nm) if household_table else None)
    names = " · ".join(d.codes[c] for c in codes[:MAX_ASK_OPTIONS])
    plan.settled[d.no] = [(c, d.codes[c]) for c in codes]
    if total is None:
        # 합계 칸이 없어도 표를 버리지 않는다: 첫 후보로 답하고 후보를 남겨 판정이
        # 거절하면 repick 이 나머지 후보를 하나씩 계산한다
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


def _couple_code(d: Dim) -> str | None:
    names = {_norm(n): c for c, n in d.codes.items()}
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
    dims, region_dim, _ = schema(tbl_id)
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
    row = _rows(
        f"select sum(v.value) filter (where {column} = ?)::float8 as m,"
        f" sum(v.value) filter (where {column} = ?)::float8 as f"
        f" from stat_value v where v.tbl_key = ? and v.{lookup.YEARLY}"
        + "".join(f" and {c}" for c in conds),
        [male, female, lookup._tbl_key(tbl_id), *params],
    )[0]
    return bool(row["m"]) and row["m"] == row["f"]


def llm_groups(question: str, dims: list[Dim], region_dim: int | None) -> list[cell_pick.Group]:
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
    """질문의 낱말을 표 이름과 다른 칸이 이미 다 담았는데 LLM 이 한 분류를 더 좁혀 골랐으면
    그 분류의 합계 칸으로 되돌린다 ('통학 인구'에 교통수단 '복합수단'). 되돌린 칸 이름을 준다"""
    words = [_norm(JOSA_TAIL.sub("", w)) for w in re.findall(r"[가-힣]+", question)]
    words = [w for w in words if len(w) >= 2 and w not in GENERIC_WORDS]
    words = [w for w in words if not indicators.find_regions(w)]
    names = {g.no: _norm(dict(g.cells).get(picked.forced.get(g.no), "")) for g in groups}
    read = {_norm(b) for _, b in picked.read_as}
    dropped = []
    for g in groups:
        name = names[g.no]
        total = next((c for c, n in g.cells if _norm(n).endswith(("계", "전체"))), None)
        if not name or total in (None, picked.forced[g.no]) or any(r in name for r in read):
            continue
        rest = [_norm(tbl_nm), *(n for no, n in names.items() if no != g.no)]
        if words and all(any(w in n for n in rest) for w in words):
            if not any(w in name for w in words):
                picked.forced[g.no] = total
                dropped.append(name)
    return dropped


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


def _band_unions(plan: Plan) -> list[band.Union]:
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


def _cover(text: str, d: Dim) -> dict | None:
    """글의 조건 중 이 분류의 구간 축에 해당하는 것의 가장 가까운 칸 묶음"""
    for ask, shown in condition_asks(text):
        if band.axis_ask(d, ask) is not None and (got := band.nearest_cover(d, ask)):
            return {"codes": got[0], "label": got[1], "asked": shown}
    return None


def _band_miss(texts: list[str], dims: list[Dim], region_dim: int | None) -> BandMiss | None:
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


def band_fit(question: str, tbl_id: str, spec: dict) -> "str | BandMiss | substitute.Swap | None":
    """계산할 칸이 질문의 단위 있는 조건('3.2kg 이상' · '7년 6개월 만에')과 맞는가.
    - 표에 그 단위의 분류가 아예 없으면 이유 (조건을 버린 전체 값을 내지 않게)
    - 그 분류에서 칸을 고르지 않았거나(합계) 고른 칸이 조건과 겹치지 않으면 BandMiss (가장 가까운
      칸 묶음을 담아 대안 답변으로)
    - 고른 칸이 조건과 겹치지만 같지 않으면 바꾼 조건 (첫 문장에 밝힌다)"""
    asks = condition_asks(question)
    if not asks:
        return None
    dims, region_dim, _ = schema(tbl_id)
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
    parsed: dict, dims: list[Dim], region_dim: int | None
) -> "tuple[list[str], str] | BandMiss | None":
    """연령 구간이 분류가 아니라 항목 칸인 표('모의 연령별 출생아수(명):15-19세' · '20-24세(명)'):
    물은 연령 구간을 그 항목 칸들의 합으로 잇는다 → (칸 코드, 이름). 정확히 덮지 못하면 표의
    연령 구간들을 담은 BandMiss (가장 가까운 구간으로 대안 답변)"""
    ages = parsed.get("ages") or []
    if len(ages) != 1 or region_dim == 0 or _has_age_dim(dims, region_dim):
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


def _band_swap(asked: str, label: str) -> "substitute.Swap":
    lead = f"표에 {asked} 구간이 없어 가장 가까운 {label} 값으로 답합니다."
    return substitute.Swap("구간", asked, label, {}, lead, because="band_mismatch")


def uncovered(
    slots: dict | None,
    plan: Plan,
    dims: list[Dim],
    parsed: dict,
    region_dim: int | None = None,
    question: str = "",
    tbl_nm: str = "",
) -> "str | BandMiss | None":
    cond = (slots or {}).get("conditions") or {}
    items = cond.get("items") or []
    asked_counts = agegroup.child_counts(question) or {
        count for item in items for count in agegroup.child_counts(item)
    }
    if len(asked_counts) == 1:
        asked = next(iter(asked_counts))
        if not _child_count_covered(asked, _picked_child_counts(plan, dims, region_dim, tbl_nm)):
            return "질문의 자녀 수 조건을 선택한 칸에 반영할 수 없음"
    if not slots:
        return None
    labels = [d.codes[c] for d in dims for no, c in plan.pick.items() if no == d.no]
    if plan.multi:
        md = plan.multi_dim or next(d for d in dims if d.no == plan.multi[0])
        labels += [md.codes[c] for c in plan.multi[1]]
    names = [_norm(label) for label in labels]
    read = [_norm(a) for a, _ in slots.get("read_as") or [] if len(_norm(a)) >= 2]
    titles = [_norm(w) for w in slots.get("table_words") or [] if w]
    by_cells = slots.get("cells_by_llm") or slots.get("cells_by_binding")
    from app.services.table_binding import binding

    comp = binding._composition_key(question)
    for item in [] if by_cells else items:
        if len(word := _norm(item)) >= 2 and any(word in t for t in titles):
            continue
        if region_dim is not None and _lives_in_asked_region(item, parsed):
            continue
        if not _item_left(item, names, read, plan, parsed, question):
            continue
        if _words_in_cells(item, labels):
            continue
        if comp and any(binding._composition_word(item, comp[0], label) for label in labels):
            continue  # 세대구성 표현의 일부 ('부부만 사는 가구' → '1세대가구_부부' 칸)
        settled = [_norm(n) for ns in plan.settled.values() for _, n in ns]
        if any(_norm(item) in n or n in _norm(item) for n in settled if len(n) >= 2):
            continue  # 합계로 둔 분류의 칸 이름 (정하지 못했다고 이미 안내)
        if any(u.label and _norm(item) in _norm(u.label) for u in _band_unions(plan)):
            continue  # 구간 합으로 이미 이었다 ("저체중아" → 2.5kg 미만 칸들)
        if _order_covered(item, plan, dims):
            continue  # 출산 순위 ('둘째 이상' → 2아 + 3아 + …)
        if miss := _band_miss([item], dims, region_dim):
            return miss
        return f"질문의 조건 '{item}'을 표의 칸에 반영할 수 없음"
    if slots.get("exclude"):
        return f"빼 달라는 대상({', '.join(slots['exclude'])})이 합계 칸에 들어 있음"
    if slots.get("check_target") and (target := _norm(slots.get("target") or "")):
        words = [*names, *(_norm(w) for w in slots.get("table_words") or [] if w), *read]
        if not any(target in w or (len(w) >= 2 and w in target) for w in words):
            return f"질문의 대상 '{slots['target']}'이 표나 고른 칸에 없음"
    skip = {"성별"} | ({"연령", "나이"} if parsed.get("ages") else set())
    said = _text_hits(question, dims, {region_dim}, tbl_nm) if question else {}
    classes = [
        c
        for c in cond.get("classes") or []
        if _norm(c) not in skip
        and not _class_narrowed(c, plan, dims, said, question)
        and not (_norm(c) == "미성년자녀유무" and asked_counts == {(0, 0)})
        and _norm(c) != _norm(table_subject(tbl_nm))  # 표가 세는 대상('가구')은 나눌 분류가 아니다
    ]
    split = bool(slots.get("cells_by_binding") and plan.multi and plan.multi[2] in SPLIT_OPS)
    if classes and not split and parsed.get("type") not in ("composition", "rank", "trend"):
        return f"나눠 보기({', '.join(classes)}별)는 값 하나로 답할 수 없음"
    return None


def _class_narrowed(
    cls: str, plan: Plan, dims: list[Dim], said: dict[int, list[str]], question: str = ""
) -> bool:
    """질문이 그 분류를 이미 좁혔나: 칸 하나를 말했거나('남자') 구간으로 칸들을 묶었다('2.5kg
    미만' → 체중별 칸 셋). 질문 이해가 그 분류를 '나눠 볼 분류'로 읽어도 나눠 보기가 아니다"""
    word = _norm(cls)
    if len(word) < 2:
        return False
    in_item = not any(word in _norm(d.name) for d in dims)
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
        if word in _norm(d.name) or (cell and word in _norm(cell)) or (in_item and d.no == 0):
            return True
    # '혼인 지속기간 5년 미만': 분류 이름 바로 뒤에 구간을 말했으면 그 구간이 좁힌 분류다
    # (표는 그 축을 다른 이름으로 부른다: '동거기간별')
    said_text = _norm(question)
    return any(word + _norm(u.label) in said_text for u in bands.values() if not u.defined)


def _chosen_places(plan: Plan, dims: list[Dim], region_dim: int | None) -> list[tuple[Dim, str]]:
    matched = {no: [code] for no, code in plan.matched.items()}
    if plan.multi:
        no, codes, op = plan.multi
        matched[no] = codes if op != "rank" else []
    return [
        (d, d.codes[code])
        for d in dims
        if d.no != region_dim
        for code in matched.get(d.no, [])
        if code != d.total() and _is_place_cell(d.codes[code])
    ]


def _elsewhere(parsed: dict, cells: list[str], mentions: list[PlaceMention]) -> list[str]:
    residences = [m.name for m in mentions if m.role is None]
    regions = parsed.get("regions") or []
    used = [
        r
        for r in regions
        if not _named_place(r, residences) and any(_named_place(c, [r]) for c in cells)
    ]
    return used if used and len(used) < len(regions) else []


def _place_name(
    name: str,
    mentions: list[PlaceMention],
    places: list[str],
    target: str,
    counted: bool,
) -> str:
    if not places or not target or not _norm(name).startswith(_norm(_label_name(places[0]))):
        return name
    phrase = _label_name(places[0])
    for mention in mentions:
        if mention.role and _named_place(places[0], [mention.name]):
            phrase = mention.phrase
            break
    whole = f"{phrase} {_label_name(target)}"
    return f"{whole} 수" if counted and not whole.endswith("수") else whole


def _birthplace_axes(dims: list[Dim], region_dim: int | None, title: str) -> set[int]:
    axes = {d.no for d in dims if d.no != region_dim and BIRTHPLACE_AXIS.search(d.name)}
    if not axes and region_dim != 0 and BIRTHPLACE_AXIS.search(title):
        return {0}
    return axes


LIVES_IN = re.compile(r"\s*(?:에\s*)?(?:사는|살고\s*있는|거주하는|거주자|거주)\s*$")


def _lives_in_asked_region(item: str, parsed: dict) -> bool:
    place = LIVES_IN.sub("", item)
    regions = parsed.get("regions") or []
    return bool(place) and _is_place_cell(place) and _named_place(place, regions)


DIVORCE_COUNT = re.compile(r"이혼\s*(?:의\s*)?건")


def _child_count_axis(d: Dim, tbl_nm: str) -> bool:
    return bool(
        agegroup.CHILD_COUNT_AXES.search(d.name) or (d.no == 0 and "자녀수" in _norm(tbl_nm))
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
    words = [_norm(JOSA_TAIL.sub("", token)) for token in item.split()]
    words = [w for w in words if w and w not in GENERIC_WORDS]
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
    return any(pattern.search(_norm(name)) for name in names)


def _item_left(
    item: str, names: list[str], read: list[str], plan: Plan, parsed: dict, question: str = ""
) -> bool:
    word = _norm(item)
    if not word:
        return False
    # 칸 이름과는 표의 말로도 견준다 ('강아지' 조건 → '단일-개' 칸)
    said = {word, _table_said(word)}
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
    slots: dict | None, plan: Plan | None, dims: list[Dim], parsed: dict, region_dim: int | None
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
    names = [_norm(d.codes[c]) for d in dims for no, c in plan.pick.items() if no == d.no]
    if plan.multi:
        md = plan.multi_dim or next(d for d in dims if d.no == plan.multi[0])
        names += [_norm(md.codes[c]) for c in plan.multi[1]]
    read = [_norm(a) for a, _ in (slots or {}).get("read_as") or [] if len(_norm(a)) >= 2]
    report.update(
        cells=cells,
        leftover=[
            i
            for i in items
            if _item_left(i, names, read, plan, parsed, (slots or {}).get("question") or "")
        ],
    )


def _has_age_dim(dims: list[Dim], region_dim: int | None) -> bool:
    return any(d.no not in (0, region_dim) and d.is_age() and d.total() for d in dims)


def _filters(plan: Plan, dims: list[Dim], region_dim: int | None) -> dict:
    out = {
        d.col: plan.pick[d.no] for d in dims if d.no not in (0, region_dim) and d.no in plan.pick
    }
    for d in dims:
        if d.no in plan.bands and d.no not in (0, region_dim):
            out[d.col] = list(plan.bands[d.no][0])  # 칸 여러 개 → lookup 이 더한다
    return out


def _sex_override(plan: Plan, sex: str) -> dict:
    d = plan.sex_dim
    code = plan.pick[d.no] if sex == "계" else d.sex_codes()[sex]
    return {"item_id": code} if d.no == 0 else {"filters": {d.col: code}}


COHORT_AXIS = re.compile(r"(입국|귀화|출생|혼인|전입|전출)(?:기준)?(?:연도|년도|시기)")
COHORT_YEAR = re.compile(r"^(?:19|20)\d{2}(?:\D|$)")


def _cohort_axis(d: Dim, tbl_nm: str) -> str | None:
    axis = COHORT_AXIS.search(_norm(d.name))
    if not axis and d.no == 0 and _is_cohort_dim(d):
        axis = COHORT_AXIS.search(_norm(tbl_nm))
    return axis[1] if axis else None


def _entry_year_cells(dims: list[Dim], tbl_nm: str, years: set[int]) -> dict[int, list[str]]:
    if not years:
        return {}
    labels = {label for y in years for label in (str(y), f"{y}년")}
    return {
        d.no: codes
        for d in dims
        if _cohort_axis(d, tbl_nm) == "입국"
        if (codes := [code for code, label in d.codes.items() if _norm(label) in labels])
    }


def _cohort_dimensions(question: str, tbl_nm: str, dims: list[Dim]) -> list[Dim]:
    """코호트를 말하지 않으면 수록 연도가 코호트의 연도 칸을 고르지 못하게 한다."""
    out = []
    asked = _norm(question)
    for d in dims:
        axis = _cohort_axis(d, tbl_nm)
        if not axis or axis in asked or (axis == "출생" and qa.slots.birth_years(question)):
            out.append(d)
        else:
            codes = {c: n for c, n in d.codes.items() if _norm(n) in TOTAL_NAMES or is_subtotal(n)}
            out.append(Dim(d.no, d.name, codes))
    return out


def _without_age_words(term: str) -> str:
    for start, end, _ in sorted(qa.age_spans(term), reverse=True):
        rest = re.sub(r"^\s*(사이|까지|의)", "", term[end:])
        term = term[:start] + rest
    return " ".join(term.split())


def _name(
    parsed: dict,
    dims: list[Dim],
    plan: Plan,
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
    dims: list[Dim],
    plan: Plan,
    counted: bool,
    strip_age: bool = False,
    unit: str = "",
    target: str = "",
    question: str = "",
    tbl_nm: str = "",
) -> tuple[str, bool]:
    """→ (이름, 칸 이름을 이어 붙인 이름인가). 이어 붙인 이름은 cell_name 이 다시 짓는다"""
    term = str(parsed.get("term") or "").strip()
    if not plan.matched and not plan.bands and term and term_in_axis(term, dims):
        # 칸 대신 분류 이름이 물은 대상을 센 표 (choose): 물은 말로 이름 짓는다.
        # 표 칸 이름('혼인')만 쓰면 '외국인 신부' · '외국인 신랑' 두 값이 모두 '혼인 수'가 된다
        event = re.sub(r"\s*건수$", "", table_subject(tbl_nm))
        if unit == "건" and event and _norm(event) not in _norm(term):
            return f"{term} {event} 건수", False
        return (term if term.endswith("수") else f"{term} 수"), False
    named = [d for d in dims if d.no in plan.matched and d.no not in plan.bands]
    table_cohort = COHORT_AXIS.search(_norm(tbl_nm))
    asked_cohort = bool(table_cohort and table_cohort[1] in _norm(question))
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


def _with_bands(name: str, plan: Plan, dims: list[Dim], tbl_nm: str = "") -> str:
    """구간 합으로 이은 조건을 이름에 넣는다 ('출생아 수' → '출생시 체중 2.5kg 미만 출생아 수').
    정의어('저체중아(2.5kg 미만)')는 그 말로 충분해 축 이름을 붙이지 않는다"""
    for no, (_, label) in plan.bands.items():
        if _norm(label) in _norm(name):
            continue
        word = label.split("(")[0].strip()
        if "(" in label and word and _norm(word) in _norm(name):
            # 이름에 정의어가 이미 있으면 그 자리에 범위를 붙인다 ('저체중아 출생아 수' →
            # '저체중아(2.5kg 미만) 출생아 수', 앞에 한 번 더 붙이지 않는다)
            spaced = r"\s*".join(map(re.escape, word.replace(" ", "")))
            name = re.sub(spaced, label.replace("\\", "\\\\"), name, count=1)
            continue
        axis = _axis_name(next(d for d in dims if d.no == no), tbl_nm, dims)
        bare = "(" in label or not axis or _norm(axis) in _norm(name)
        name = f"{label} {name}" if bare else f"{axis} {label} {name}"
    return name


TITLE_AXIS = re.compile(r"([가-힣]+)별")


def _axis_name(d: Dim, tbl_nm: str = "", dims: list[Dim] | tuple = ()) -> str:
    """분류 축의 이름 ('동거기간별' → '동거기간'). 항목(0번) 축은 이름이 '항목'뿐이라 표 이름의
    'OO별' 가운데 다른 분류 축이 아닌 것이 그 축이다 ('시도/임신기간별 출생': 시도는 지역 축 →
    '임신기간'). 하나로 정해지지 않으면 빈 말 (이름에 '항목'을 쓰지 않는다)"""
    name = re.sub(r"별$", "", d.name.strip())
    if d.no != 0 or name != "항목":
        return name
    others = [_norm(re.sub(r"별$", "", x.name)) for x in dims if x.no != 0]
    axes = [
        a
        for a in dict.fromkeys(TITLE_AXIS.findall(tbl_nm or ""))
        if not any(_norm(a) in o or o in _norm(a) for o in others if o)
    ]
    return axes[0] if len(axes) == 1 else ""


def _is_cohort_dim(d: Dim) -> bool:
    return bool(COHORT_AXIS.search(_norm(d.name))) or (
        d.no == 0 and sum(bool(COHORT_YEAR.match(n)) for n in d.codes.values()) > 1
    )


def _cohort_label(dims: list[Dim], plan: Plan, axis: str) -> tuple[str, str] | None:
    """고른 코호트 칸의 말과 축: ('2025년', '입국'). 합계 · 소계 칸이면 None"""
    for d in dims:
        if not _is_cohort_dim(d) or (code := plan.pick.get(d.no)) is None:
            continue
        label = _label_name(d.codes.get(code) or "")
        if not label or _norm(label) in TOTAL_NAMES or is_subtotal(label):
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


def _axis_condition(d: Dim, code: str, question: str) -> str:
    """질문의 말을 이름에 담은 축에서 합계 칸을 골랐으면 그 축이 말하는 대상.
    '외국인 아내의 국적별' 축의 '계' → '외국인 아내'. 합계 칸 이름('계')은 버려지므로 이걸 넣지
    않으면 '외국인 아내'가 이름에서 사라져 전체 이혼 건수로 읽힌다 (11/30)"""
    label = d.codes.get(code, "")
    if not (code == d.total() or (_norm(_label_name(label)) in TOTAL_NAMES)):
        return ""
    axis = re.sub(r"별$", "", d.name.strip())
    if "의 " not in axis:
        return ""
    head = axis.rsplit("의 ", 1)[0].strip()
    if len(head.split()) < 2 or _norm(head) not in _norm(question):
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


def _nation_owner(d: Dim, tbl_nm: str, dims: list[Dim], unit: str) -> str | None:
    """국적 분류 칸('베트남')의 국적이 누구 것인가. 국적 분류가 아니면 None.
    '외국인 아내의 국적별' → '외국인 아내'. 'OO의'가 없으면 표가 세는 사람
    ('국적(지역)별 결혼이민자 현황' → '결혼이민자'). 건수 표('국적별 혼인')는 표 대상이 일이라
    주인 없이 '베트남 국적'만 (끝말 '혼인 건수'는 뒤에서 붙는다).
    분류 이름이 그냥 '국가'면 국적인지 가는 나라인지 모르므로 표가 외국인을 셀 때만 국적으로 본다
    ('국가별 불법체류 외국인 현황')"""
    axis = re.sub(r"\([^)]*\)", "", _axis_name(d, tbl_nm, dims)).strip()
    owner = axis.rsplit("의 ", 1)[0].strip() if "의 " in axis else ""
    core = _norm(axis.rsplit("의 ", 1)[-1])
    if not NATION_AXIS.fullmatch(core) or OTHER_NATION.search(tbl_nm or ""):
        return None
    if not owner and unit != "건":
        owner = SUBJECT_TAIL.sub("", table_subject(tbl_nm)).strip()
        owner = owner if PERSON_SUBJECT.search(_norm(owner)) else ""
    if core.endswith("국가") and "외국인" not in _norm(owner):
        return None
    return owner


def _nation_owners(plan: Plan, dims: list[Dim], tbl_nm: str, unit: str) -> dict[str, str]:
    """국적 분류에서 고른 칸 이름 → 그 국적의 주인 ('베트남' → '외국인 아내')"""
    owners: dict[str, str] = {}
    for d in dims:
        code = plan.matched.get(d.no) or (plan.pick.get(0) if d.no == 0 else None)
        label = _label_name(d.codes.get(code or "", ""))
        if not label or _norm(label) in TOTAL_NAMES or is_subtotal(label):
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
    core = _norm(word)
    if core == "무국적":
        head = (word,)
    elif core in ("미상", "국적미상"):
        head = ("국적 미상",)
    else:
        head = (word, "국적")
    return " ".join(x for x in (*head, owner) if x)


def _plain_name(
    parsed: dict,
    named: list[Dim],
    dims: list[Dim],
    plan: Plan,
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
        _label_name(w): " ".join(x for x in (_axis_name(d, tbl_nm, dims), _label_name(w)) if x)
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
    words = [_label_name(w) for w in words]
    # '출생지 유형-계'처럼 '-계' 앞말이 분류 이름이면 그 분류의 합계다 (이름에 넣지 않는다).
    # '통학-계'(통학 전체)처럼 앞말이 분류 이름이 아니면 뜻이 있는 칸이다
    whole = {_norm(re.sub(r"별$", "", d.name)) for d in named}
    # '아내의 연령-총계'처럼 총계 · 합계로 끝나는 칸은 그 분류 전체다: 앞말이 분류 이름이 아니어도
    # (항목 분류가 연령인 표) 이름에 넣지 않는다 (11/30 세진: '아내의 연령 이혼 건수')
    grand = {
        _label_name(d.codes[plan.matched[d.no]])
        for d in named
        if GRAND_TOTAL.search(d.codes[plan.matched[d.no]].strip())
    }
    informative = [
        w for w in words if w not in TOTAL_NAMES and _norm(w) not in whole and w not in grand
    ]
    # 질문의 말이 든 축의 합계 칸('외국인 아내의 국적별'의 '계')은 그 축이 말하는 대상을 넣는다
    informative = [
        c for c in conditions if not any(_norm(c) in _norm(w) for w in informative)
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
        term_name = _term_name(str(term))
        about = _norm(_label_name(target)) if target else ""
        needed = (
            informative
            if source == "term"
            else [w for w in words if w not in grand and w not in TOTAL_NAMES]
        )
        fits_target = bool(informative) or not about or about in _norm(term_name)
        # 국적 칸은 '국적'과 주인까지 든 이름만 쓴다: 질문 해석의 '베트남 혼인 건수'를 그대로 쓰면
        # 무엇의 국적인지 빠진다 (아래 칸 이름 쪽에서 '베트남 국적 외국인 아내'로 붙인다)
        needed = [_nation_word(w, nations) for w in needed]
        if fits_target and all(_norm(w) in _norm(term_name) for w in needed):
            return (_without_age_words(term_name) if strip_age else term_name), False
    if informative and base and all(w in ranges for w in informative):
        # '20년 이상 수' 대신 '동거기간 20년 이상 이혼 건수'
        return f"{' '.join(ranges[w] for w in informative)} {base}", False
    if not informative and target:
        words = [_label_name(target)]
    words = [_nation_word(w, nations) for w in words]
    name = " ".join(words)
    head = (_label_name(target).split() or [""])[-1] if target else ""
    if head in COUNTED_UNITS and COUNT_CLASS.match(name) and head not in name:
        name = f"{name} {head}"
    joined = len(informative) >= 2 or "-" in name
    if not counted:
        return name, joined
    # 끝말은 표가 세는 대상과 단위를 따른다 (칸 이름 + '수'가 다른 뜻으로 읽히지 않게, 11/30)
    subject = table_subject(tbl_nm)
    event = re.sub(r"건수$", "", _norm(subject))
    if unit == "건" and plan.couple and event in COUPLE_EVENTS and _couple_side(named, plan):
        # 부부 단위 표에서 한쪽 성별을 고른 건수는 그 성별의 사람 수와 같다 (한 건에 남자 한 명 ·
        # 여자 한 명): '30대 남자 혼인 건수' → '혼인한 30대 남자 수'
        return f"{event}한 {name} 수", joined
    if unit == "건" and subject and _norm(subject) not in _norm(name):
        if _norm(name) in _norm(subject):
            # 칸 이름이 이미 표 대상 안에 있다
            # ('외국인 아내' ⊂ '농림어업종사자와 외국인 아내와의 혼인')
            return f"{subject} 건수", joined
        if (last := name.split()[-1]) and _norm(subject).endswith(_norm(last)):
            # 칸 이름이 이미 그 일('외국인 아내의 이혼')로 끝나면 표 대상('외국인과의 이혼')을 또
            # 붙이지 않는다 (11/30)
            return f"{name} 건수", joined
        return f"{name} {subject} 건수", joined  # '30대 남자 수 … 건' → '30대 남자 혼인 건수'
    if unit in ("명", "천명") and subject.endswith("인구") and _norm(subject) not in _norm(name):
        return f"{name} {subject}", joined  # '내국인-이혼 수' → '내국인-이혼 인구'
    if (
        unit in ("명", "천명")
        and PERSON_SUBJECT.search(_norm(subject))
        and not PERSON_SUBJECT.search(_norm(name))
        and _norm(name) in _norm(subject)
    ):
        # 사람이 아닌 칸 이름이 표 대상 안에 있다 ('한국국적' ⊂ '한국국적을 취득한 자')
        return f"{subject} 수", joined
    if any(w.endswith("수") for w in name.split()):
        return name, joined  # 칸 이름에 이미 '수'가 있다 ('이동자수 경기도 수'가 되지 않게)
    return f"{name} 수", joined


COUPLE_EVENTS = {"혼인", "이혼"}
COUPLE_SIDES = {"남자", "여자", "남", "여", "남편", "아내"}


def _couple_side(named: list[Dim], plan: Plan) -> bool:
    """부부 단위 표에서 질문이 한쪽 성별 칸을 골랐나 (기본으로 붙인 남편 칸은 matched 에 없다)"""
    return any(
        _norm(_label_name(d.codes.get(plan.matched[d.no], ""))) in COUPLE_SIDES
        for d in named
        if d.no in plan.matched
    )


def _cells(plan: Plan, dims: list[Dim]) -> str:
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


def _total_plus_others(
    plan: Plan, dims: list[Dim], region_dim: int | None, tbl_id: str
) -> str | None:
    """합계 칸 + 그 분류의 다른 칸('계' + '자녀')을 더해도 되는가. 모든 지역 · 연도에서
    - 계 = 남 + 여: 다른 칸은 계 밖이다 → 계 + 다른 칸을 더한다
    - 계 = 남 + 여 + 다른 칸: 계가 이미 다 담았다 → 계 하나
    둘 다 아니면 더하지 않는다 (이유를 돌려준다)"""
    no, codes, _ = plan.multi
    d = plan.multi_dim or next(x for x in dims if x.no == no)
    total, others = codes[0], codes[1:]
    sexes = sorted(set(d.sex_codes().values()))
    item = plan.pick.get(0) if no != 0 else None
    fixed = {k: v for k, v in _filters(plan, dims, region_dim).items() if k != d.col}
    try:
        apart = _part_rows(tbl_id, d.col, sexes, total, fixed, item)
        inside = _part_rows(tbl_id, d.col, [*sexes, *others], total, fixed, item)
    except Exception:
        logger.exception("합계 칸과 다른 칸을 더해도 되는지 확인 실패: %s", tbl_id)
        return f"{d.name}의 칸을 더해도 되는지 확인하지 못함"

    def same(rows) -> bool:
        pairs = [(n, t) for n, t, *_ in rows if n is not None and t is not None]
        return bool(pairs) and all(abs(n - t) <= max(0.5, abs(t) * 1e-6) for n, t in pairs)

    if same(apart):
        return None
    if same(inside):
        # 계가 이미 다 담았다: 계를 이루는 칸들의 합으로 보인다 (남자 + 여자 + 자녀 = 계)
        male, female = d.sex_codes()["남"], d.sex_codes()["여"]
        plan.multi = (no, [male, female, *others], "sum")
        plan.with_total = False
        return None
    return f"{d.name}의 {', '.join(d.codes[c] for c in others)} 칸이 합계에 들었는지 알 수 없음"


def _filled_years(src: dict, multi: tuple | None = None) -> tuple[int, int] | None:
    """고른 칸에 값이 있는 기간이 표(항목)의 기간보다 먼저 끝나면 그 기간. 아니면 None.
    같은 항목 아래 칸마다 공표 시점이 다른 표('사망자수'는 2025년, '기대수명'은 2024년까지):
    연도를 말하지 않으면 마지막 해를 고르는데, 표의 마지막 해로 고르면 이 칸은 값이 없다.
    칸 여럿을 견주는 분류(multi)는 그 분류에 자리만 채운 칸 하나로 재지 않고 견주는 칸들로
    잰다: 그 칸이 옛 자료뿐이면 표 전체가 그해까지인 것처럼 돼 마지막 해 값을 못 냈다
    (12/03). 견주지 않는 칸은 재지 않는다: 다른 칸에만 최근 값이 있으면 기간 제한이
    풀려, 견주는 칸에 값이 없는 해를 고른다.
    순위 · 목록은 칸마다 값이 있는 만큼 보이므로 칸들 가운데 가장 늦은 해까지, 비교 · 합계는
    모든 칸에 값이 있어야 하므로 칸마다 잰 기간이 겹치는 해까지"""
    if partial_table.active(src["table"]) is not None:
        return None
    try:
        _, last = lookup._years(src)
        spans = [_filled_span(probe) for probe in _period_probes(src, multi)]
    except Exception:
        logger.exception("칸의 값이 있는 기간 확인 실패: %s", src.get("table"))
        return None
    spans = [(lo, hi) for lo, hi in spans if lo is not None and hi is not None]
    if not spans:
        return None
    lo, hi = max(lo for lo, _ in spans), min(hi for _, hi in spans)
    return (lo, hi) if lo <= hi and last and hi < last else None


def _filled_span(src: dict) -> tuple[int | None, int | None]:
    return _filled_years_db(
        src["table"],
        lookup._items(src),
        tuple(sorted((k, tuple(v) if isinstance(v, list) else v)
                     for k, v in (src.get("filters") or {}).items())),
    )  # fmt: skip


def _period_probes(src: dict, multi: tuple | None) -> list[dict]:
    """값이 있는 기간을 잴 칸들. 칸 하나 값 · 항목 축은 고른 칸 그대로. 비교 · 합계는 칸마다
    따로 (겹치는 기간을 내려고), 그 밖(순위 · 분류별 목록)은 보이는 칸 전체를 한 번에
    (가장 이른 해 ~ 가장 늦은 해): 칸마다 공표 시점이 달라도 최신 값이 있는 칸은 최신 해로 보인다"""
    if not multi or multi[0] == 0 or not src.get("filters") or not multi[1]:
        return [src]
    col = f"c{multi[0]}_id"
    if multi[2] in NEEDS_EVERY_CELL:
        return [{**src, "filters": {**src["filters"], col: code}} for code in multi[1]]
    return [{**src, "filters": {**src["filters"], col: list(multi[1])}}]


# 견주는 칸 모두에 값이 있어야 답이 되는 계산 (multi 의 세 번째 값)
NEEDS_EVERY_CELL = ("compare", "sum")


@lru_cache(maxsize=1024)
def _filled_years_db(tbl_id: str, items: tuple, filters: tuple) -> tuple[int | None, int | None]:
    src = {"table": tbl_id, "item_id": list(items)}
    # 캐시 키로 쓰려고 튜플로 바꾼 칸 목록을 목록으로 되돌린다: 튜플째로 넘기면 칸 코드 하나로
    # 읽혀 조건이 'false'가 되고 기간을 못 잰다
    cells = {k: list(v) if isinstance(v, tuple) else v for k, v in filters}
    conds, params = lookup._conds(src, "item_id", cells, None)
    row = _rows(
        "select min(v.period) as lo, max(v.period) as hi from stat_value v"
        f" where v.tbl_key = ? and v.{lookup.YEARLY} and v.value is not null"
        + "".join(f" and {c}" for c in conds),
        [lookup._tbl_key(tbl_id), *params],
    )[0]
    return row["lo"], row["hi"]


def _unasked_subset(question: str, tbl_nm: str) -> str | None:
    """표가 세는 대상(이름 끝 · 괄호)을 좁힌 말(쌍태아 · 초혼 · 재혼 · 북한이탈)을 질문이 하지
    않았으면 그 말. 그 표의 값은 질문한 대상 전체가 아니다 ('둘째 이상 출생' ≠ '출생(쌍태아 이상)').
    분류 이름의 말('초혼연령별 기혼자'의 '초혼')은 대상을 좁힌 것이 아니라 보지 않는다.
    '발생기준'은 대상이 아니라 집계 기준이라 보지 않는다"""
    name = _norm(" ".join([table_subject(tbl_nm), *re.findall(r"\(([^()]*)\)", tbl_nm or "")]))
    for word, asked in search.SUBSET_MODIFIERS.items():
        if word != "발생기준" and word in name and not asked.search(question):
            return word
    return None


def other_population(question: str, tbl_id: str) -> str | None:
    """질문의 지표가 집계 대상을 조사로 정해 두었는데 ('외국인주민 수' = 외국인주민현황) 표가 다른
    조사면 그 이유"""
    population = indicators.population_spec(question)
    survey = _norm(indicators._survey_of(tbl_id) or "") if population else ""
    if population and survey != _norm(population["population_survey"]):
        return f"'{population['name']}'의 집계 대상과 다른 조사"
    return None


JOINED_NAMES = re.compile(r"([가-힣]{2,})[·ㆍ]([가-힣]{2,})")


def one_of_joined(question: str, name: str) -> tuple[str, str] | None:
    """둘을 합친 이름('통근·통학 인구')에서 질문이 하나만 말했으면 (말한 것, 합친 이름)"""
    asked = _norm(question)
    for pair in JOINED_NAMES.findall(name):
        # '통근·통학지' · '통근·통학함'의 끝 글자는 '통학'을 말한 질문과 견줄 때 뗀다
        said = [
            x
            for w in pair
            if (x := next((v for v in (w, w[:-1]) if len(v) > 1 and v in asked), None))
        ]
        if len(said) == 1:
            return said[0], "·".join(pair)
    return None


def _joined_total(question: str, plan: Plan, dims: list[Dim], region_dim: int | None) -> str | None:
    """둘을 합친 합계 칸('통근·통학 인구-계')인데 질문은 그중 하나만('통근 인구') 말했으면 그 이유.
    다른 분류에서 그 하나의 칸을 골랐으면('통근·통학여부별 통근') 합계로 세지 않은 값이다"""
    cells = [d.codes[c] for d in dims if d.no != region_dim and (c := plan.pick.get(d.no))]
    for name in cells:
        found = one_of_joined(question, name) if _norm(name).endswith("계") else None
        if found and not any(found[0] in n for n in cells if n != name):
            return f"질문은 '{found[0]}'만 물었는데 둘을 합친 '{found[1]}' 칸"
    return None


def _one_of_joined(name: str) -> str:
    """둘을 합친 이름에서 고른 하나만 남긴다
    ('통근·통학 인구(12세 이상) 통근 수' → '통근 인구(12세 이상) 수',
    '통근함 통근·통학 인구' → '통근 인구', '통근·통학함 통근·통학 인구' → '통근·통학 인구')"""
    words = name.split()
    for i, word in enumerate(words):
        pair = JOINED_NAMES.match(word)
        for k, other in enumerate(words) if pair else []:
            one = other.removesuffix("함")
            if k != i and one in (*pair.groups(), pair[0]):
                words[i] = word.replace(pair[0], one, 1)
                return " ".join(w for n, w in enumerate(words) if n != k)
    return name


def build(
    tbl_id: str,
    question: str,
    parsed: dict,
    forced: dict[int, str] | None = None,
    slots: dict | None = None,
) -> tuple[dict | None, "str | Ask | None"]:
    if why := other_population(question, tbl_id):
        return None, why
    dims, region_dim, level = schema(tbl_id)
    if not dims or dims[0].no != 0:
        return None, "항목 정보가 없음"
    projection = {}
    if is_projection(tbl_id):
        future_after = indicators._data_years()[1]
        if not _asks_future(parsed, future_after):
            return None, "장래추계 표는 미래 연도를 물을 때만 씀"
        projection = {
            "future_after": future_after,
            "note": f"{NOTE}. {PROJECTION_NOTE}",
            "answer_note": PROJECTION_ANSWER,
        }
    ignore_ages = False
    if parsed.get("ages") and parsed.get("age_group") and not _has_age_dim(dims, region_dim):
        parsed, ignore_ages = {**parsed, "ages": None}, True
    try:
        tbl_nm = lookup._table(tbl_id)["tbl_nm"]
    except Exception:
        tbl_nm = ""
    if subset := _unasked_subset(question, tbl_nm):
        return None, f"질문에 없는 '{subset}' 대상으로 좁힌 통계표"
    group = (slots or {}).get("table_target")
    chosen = bool((slots or {}).get("table_chosen"))
    named = _says_table(question, tbl_nm)
    if _is_group(group) and _norm(group) in _norm(question):
        # 질문이 표의 대상을 그대로 말했다: 고른 표와 같고, 대상 이름의 낱말로 칸을 고르지 않는다
        # ('기타 외국인' 표의 국적 '기타')
        chosen = True
        question = re.sub(r"\s*".join(map(re.escape, _norm(group))), " ", question)
    if agegroup.child_counts(question):
        divorce_count = DIVORCE_COUNT.search(question) or parsed.get("indicator") == "이혼 건수"
        divorce_table = "이혼" in tbl_nm or any("이혼" in name for name in dims[0].codes.values())
        if divorce_count and not divorce_table:
            return None, "이혼 건수를 물었는데 이 통계표는 이혼 건수를 집계하지 않음"
        if (
            divorce_table
            and "이혼" in question
            and qa.slots.spouse_of(tbl_nm)
            and not re.search(r"외국인?|다문화", question)
        ):
            return None, "질문에 없는 외국인 배우자 조건으로 집계 대상을 좁힌 표"
    dims = _cohort_dimensions(question, tbl_nm, dims)
    if any(not d.codes for d in dims):
        return None, "코호트를 지정하지 않았는데 전체를 집계한 칸이 없음"
    entry_years = qa.slots.entry_cohort_years(question)
    entry_cells = _entry_year_cells(dims, tbl_nm, entry_years)
    entry_dim, entry_codes = next(iter(entry_cells.items()), (None, []))
    if entry_years and (len(entry_cells) != 1 or len(entry_codes) != len(entry_years)):
        return None, "질문의 입국연도 조건을 표의 칸에 반영할 수 없음"
    target = _table_target(tbl_nm)
    housing = qa.housing_population_condition(question) or parsed.get("housing_condition")
    if housing and "고령자" in target:
        ages = qa.resolved_ages(question)
        if not ages or any(lo < 60 for lo, _ in ages):
            return None, "이 통계표의 집계 대상은 고령자로 한정됨"
    household_asked = HOUSEHOLD_ASK.search(question) and not PERSON_ASK.search(question)
    if household_asked and POPULATION_TARGET.search(target):
        return None, "가구 수를 물었는데 이 통계표의 집계 대상은 사람 수"
    mentions = _place_mentions(question)
    birthplaces = [m.name for m in mentions if m.role == "birthplace"]
    birthplace_axes = _birthplace_axes(dims, region_dim, tbl_nm) if birthplaces else set()
    if birthplaces and not birthplace_axes:
        return None, "질문의 출생지 조건을 적용할 분류가 이 통계표에 없음"
    if (
        not (birthplaces or housing)
        and PER_AVERAGE.search(question)
        and (avg := _per_average(tbl_id, dims, region_dim, level))
    ):
        return {**avg, **projection}, None
    try:
        couple = partial_table.active(tbl_id) is None and couple_counted(tbl_id)
    except Exception:
        logger.exception("부부 단위 표 확인 실패: %s", tbl_id)
        couple = False
    multi = (slots or {}).get("binding_multi")
    if multi and any(d.no == multi[0] and not set(multi[1]) <= d.codes.keys() for d in dims):
        multi = None
    quiet = (slots or {}).get("binding_quiet")
    answers = None
    if (chosen or named) and multi is None:
        # 표 · 조사 이름의 말은 표를 찾은 말이라 칸을 고르지 않는다
        # ('기관 및 시설 이용 여부'의 '시설' ↔ '입소 시설', '사할린동포'실태조사 ↔ '사할린')
        found_by = _norm(f"{tbl_nm} {indicators._survey_of(tbl_id) or ''} 통계표 자료 조사")
        rest = " ".join(w for w in question.split() if _norm(w) not in found_by)
        said = {*_text_hits(rest, dims, {region_dim}, tbl_nm), *(forced or {})}
        said |= {u.dim_no for u in band.find([rest], dims, region_dim, tbl_nm)}
        if answers := _answer_cells(tbl_id, dims, region_dim, said):
            multi, question = (answers["dim"], answers["codes"], "list"), rest
    if entry_dim is not None:
        forced = {no: code for no, code in (forced or {}).items() if no != entry_dim}
        if len(entry_codes) == 1:
            forced[entry_dim] = entry_codes[0]
        if multi and multi[0] == entry_dim:
            multi = None
        if quiet is not None:
            quiet = {no: value for no, value in quiet.items() if no != entry_dim}
    # 숫자 구간 축의 구간 합: "2.5kg 미만" · "고령산모(35세 이상)"가 덮는 칸들을 그 축에 잇는다
    items = list(((slots or {}).get("conditions") or {}).get("items") or [])
    # 세대구성 일상어('부부와 결혼 안 한 형제자매' · '부부만')는 이름이 같은 칸 하나로 정한다:
    # '부부'가 든 칸을 모두 더하거나 '세대구성별 계'로 두지 않게 (칸 잇기와 같은 규칙)
    from app.services.table_binding import binding

    comp = binding._composition_cell(question, dims, {region_dim, *(forced or {})})
    if comp is not None:
        forced = {**(forced or {}), comp[0]: comp[1]}
    # 칸 이름이 글자로 있으면 그 매칭이 맡는다
    literal = _text_hits(question, dims, {region_dim}, tbl_nm)
    category = None
    settled_dims = {region_dim} | ({comp[0]} if comp else set())
    summed = _category_sum(question, dims, settled_dims | set(literal), tbl_nm)
    if summed is None and literal and _asks_one_count(question, parsed):
        # 글자로 걸린 칸이 한 낱말을 가진 칸 전부다 ('월세' → 보증금 있는 · 없는 월세): 더할 칸이다
        same = _category_sum(question, dims, settled_dims, tbl_nm)
        if same and set(literal.get(same[0][0], ())) == set(same[0][1]):
            summed = same
    if multi is None and summed:
        multi, category = summed
    elif multi and summed and summed[0][0] == multi[0] and set(summed[0][1]) == set(multi[1]):
        category = summed[1]  # 칸 잇기가 같은 칸 묶음을 이었다: 답 이름은 그 낱말로
    share_total = None
    if multi is None and parsed.get("type") == "composition":
        from app.services.table_binding import shares

        if found := shares.find(question, tbl_id, dims, region_dim, tbl_nm):
            axis_dim, share_total, members = found
            multi, category = (axis_dim.no, members, "share"), None
    choose_parsed = parsed
    split = None if multi else _sex_split_cells(question, dims, {region_dim, *literal}, tbl_nm)
    if split and split[0] not in (forced or {}):
        # 한 값을 남 · 여로 나눈 칸들 ('기대수명' · '기대수명 - 남' · '기대수명 - 여'): 남녀를
        # 견주면 남 · 여 칸, 한 성별이면 그 칸, 말하지 않았으면 그 값의 칸
        no, whole, sexes = split
        sex = parsed.get("sex") or "계"
        if _both_sexes_compared(question, parsed):
            multi = (no, [sexes["남"], sexes["여"]], "compare")
        else:
            forced = {**(forced or {}), no: sexes.get(sex, whole)}
            if sex in sexes:
                choose_parsed = {**parsed, "sex": "계"}  # 성별은 고른 칸이 담았다
    # 같은 칸을 가리키면 구간으로 둔다 ('20년 이상' → '20년이상' 칸): 칸 이름만으로는 무엇의
    # 구간인지 몰라 답 이름이 '20년이상 수'가 된다. 정의어 구간은 글자 매칭보다 먼저다: 항목 축에
    # 연령 칸이 있는 표('35-39세(명)')에서 '출생아 수'는 측정을 말한 것이고 조건은 '고령산모'다
    bands = {
        u.dim_no: (list(u.codes), u.label)
        for u in band.find([question, *items], dims, region_dim, tbl_nm)
        if u.defined
        or u.dim_no not in literal
        or set(literal[u.dim_no]) == set(u.codes)
        # 구간 말의 경계 수만 칸 이름과 맞았다 ('37주 미만'의 '37주' 칸): 구간 밖 칸이다
        or not set(literal[u.dim_no]) & set(u.codes)
    }
    for no, (codes, label) in ((slots or {}).get("band_cover") or {}).items():
        bands[int(no)] = (list(codes), label)  # 대안 답변: 가장 가까운 구간의 칸 묶음
    for no, (codes, tiled) in _child_count_cells(question, dims, {region_dim}, tbl_nm).items():
        if tiled and no not in bands:
            # 자녀 수 범위를 나눠 덮은 칸들 ('3명 이상' → 3명 + 4명 + 5명 이상): 구간 합으로 더한다
            lo, hi = next(iter(agegroup.child_counts(question)))
            label = f"{lo}명 이상" if hi is None else f"{lo}~{hi}명"
            bands[no] = (codes, label)
    for no, (codes, tiled) in _order_cells(question, dims, {region_dim}).items():
        if tiled and no not in bands:
            # 출산 순위 범위를 나눠 덮은 칸들 ('둘째 이상' → 2아 + 3아 + … + 8아이상)
            bands[no] = (codes, _order_label(next(iter(agegroup.birth_orders(question)))))
    excluded_axes = set()
    for w in band.asked_words([question, *items]):
        # 정의어('고령산모' = 모의 연령 35세 이상)는 조건이다: 그 구간을 칸으로 만들지 못하는 표는
        # 조건을 버린 값(전체 출생아 수)을 낸다
        if band.excludes_word(question, w.word):
            axes = {
                no for no, (_, label) in bands.items() if _norm(f"{w.word} 제외") in _norm(label)
            }
            if not axes:
                return None, f"질문의 '{w.word}' 제외 조건을 이 표에서 계산할 수 없음"
            excluded_axes.update(axes)
            continue
        named = any(_norm(w.word) in _norm(n) for d in dims for n in d.codes.values())
        if not named and not any(_norm(w.word) in _norm(label) for _, label in bands.values()):
            return None, f"질문의 '{w.word}'({w.range})를 이 표의 칸으로 만들 수 없음"
    # 숫자 구간('3kg 이상')도 정의어처럼 조건이다: 그 단위의 축이 없는 표는 조건을 버린 값을 낸다
    if unplaced := band.unplaced_asks(" ".join([question, *items]), dims, region_dim):
        return None, f"질문의 '{unplaced[0]}'을 이 표의 칸으로 만들 수 없음"
    item_ages = None if 0 in bands else _item_age_band(parsed, dims, region_dim)
    if isinstance(item_ages, BandMiss):
        return None, item_ages
    if item_ages:
        bands[0] = item_ages
        choose_parsed = {**choose_parsed, "ages": None}  # 연령은 항목 칸이 담았다
    plan, why = choose(
        question,
        choose_parsed,
        dims,
        region_dim,
        forced,
        tbl_nm,
        couple,
        multi,
        quiet,
        bands or None,
        chosen=chosen,
    )
    if plan and category and plan.multi and list(plan.multi[1]) == list(multi[1]):
        plan.multi_word = category
    if plan and share_total and plan.multi and plan.multi[2] == "share":
        plan.share_total, plan.multi_dim = share_total, axis_dim
    if plan and split and plan.multi and plan.multi[0] == split[0]:
        whole_dim = next(x for x in dims if x.no == split[0])
        plan.multi_name = _label_name(whole_dim.codes[split[1]])
    if plan and plan.part_of:
        no, part, whole = plan.part_of
        src0 = {"table": tbl_id, "item_id": whole, "filters": _filters(plan, dims, region_dim)}
        if part_within_whole(src0, "item_id", [part], whole) is not None:
            return None, "항목에서 칸을 고르지 못함"
    if plan and plan.with_total and (why := _total_plus_others(plan, dims, region_dim, tbl_id)):
        return None, why
    if plan and entry_dim is not None:
        picked = (
            plan.multi[1]
            if plan.multi and plan.multi[0] == entry_dim
            else [plan.pick.get(entry_dim)]
        )
        if set(picked) != set(entry_codes):
            return None, "질문의 입국연도 조건을 선택한 칸에 반영할 수 없음"
    if (seen := (slots or {}).get("seen")) is not None:
        seen["plan"] = plan
    _report_cells(slots, plan, dims, parsed, region_dim)
    if plan is None:
        items = list(((slots or {}).get("conditions") or {}).get("items") or [])
        if not isinstance(why, Ask) and (miss := _band_miss([*items, question], dims, region_dim)):
            return None, miss
        return None, why
    chosen_places = _chosen_places(plan, dims, region_dim)
    birthplace_cells = [cell for d, cell in chosen_places if d.no in birthplace_axes]
    if any(
        not any(_named_place(cell, [place]) for cell in birthplace_cells) for place in birthplaces
    ):
        return None, "질문의 출생지 조건이 선택한 칸에 반영되지 않음"
    if ignore_ages:
        expr = _norm((parsed.get("age_group") or {}).get("expr") or "")
        names = [_norm(d.codes[plan.matched[d.no]]) for d in dims if d.no in plan.matched]
        names += [_norm(tbl_nm)] + [_norm(w) for w in (slots or {}).get("table_words") or [] if w]
        if not expr or not any(expr in n for n in names):
            return None, "질문의 연령 조건을 표의 칸에 반영할 수 없음"
    if why := uncovered(slots, plan, dims, parsed, region_dim, question, tbl_nm):
        return None, why
    if why := _joined_total(question, plan, dims, region_dim):
        return None, why
    miss = _band_miss([question], dims, region_dim)
    if miss and not ({miss.dim_no} & (set(plan.matched) | set(plan.bands) | set(plan.settled))):
        return None, miss
    item: str | list[str] = plan.pick[0]
    if 0 in plan.bands and region_dim != 0:
        item = list(plan.bands[0][0])  # 항목 축의 구간 ('35-39세' · '40-44세'): lookup 이 더한다
    src = {"table": tbl_id, "level": level, "item_id": item}
    if excluded_axes:
        src["complete_dims"] = sorted(excluded_axes)
    if level == "전국":
        src["national_only"] = True
    filters = _filters(plan, dims, region_dim)
    if plan.sex_dim is not None:
        filters.pop(plan.sex_dim.col, None)
    if filters:
        src["filters"] = filters
    if plan.age_dim is not None:
        d = plan.age_dim
        bands = [lookup.parse_age(n) for n in d.codes.values()]
        src.update(
            age_dim=f"c{d.no}",
            age_total=d.total(),
            age_min=min(b[0] for b in bands if b),
        )
    if years := _filled_years(src, plan.multi):
        src["years"] = years
    unit, whole = _unit(tbl_id, plan.pick[0], _unit_cells(plan, dims, region_dim))
    unit = _member_unit(plan, dims, _name_unit(plan, dims, unit or ""))
    counted = unit in COUNT_UNITS and whole
    if item_ages and len(item_ages[0]) > 1 and not counted:
        return None, "비율 · 평균 칸은 연령 구간 여럿을 더할 수 없음"
    picked_names = [d.codes[c] for d in dims if (c := plan.pick.get(d.no)) in d.codes]
    if (
        counted
        and AVERAGE_ASK.search(question)
        and not any("평균" in n for n in [tbl_nm, *picked_names])
    ):
        # 평균(연령 · 수명 …)을 물었는데 고른 칸은 건수 · 사람 수다: 건수끼리 견주면 다른 답이다
        return None, "평균을 물었는데 이 통계표의 칸은 건수"
    display_unit = unit
    if counted and (household_unit := HOUSEHOLD_UNITS.get(unit)):
        if counts_households(target, plan, dims[0]):
            display_unit = household_unit
        elif household_asked:
            return None, "가구 수를 물었는데 고른 칸은 사람 수(단위 명)를 센 칸"
    if housing:
        if not counted or display_unit not in ("명", "천명"):
            return None, "거주 인원을 물었는데 고른 칸은 사람 수를 집계하지 않음"
        if not any(
            _norm(housing) in _norm(d.codes[plan.pick[d.no]])
            for d in dims
            if d.no != region_dim and d.no in plan.pick
        ):
            return None, f"'{housing}' 조건이 선택한 칸에 반영되지 않음"
    strip_age = bool(
        plan.age_dim
        and parsed.get("ages")
        and parsed.get("type") != "composition"
        and not PCT_ASK.search(question)
    )
    places = [cell for _, cell in chosen_places]
    base_name, joined = _name_joined(
        parsed, dims, plan, counted, strip_age, unit, target, question, tbl_nm
    )
    name = _place_name(
        base_name,
        mentions,
        places,
        target,
        counted,
    )
    name = _one_of_joined(name)
    whole_table = _whole_table(plan, dims, region_dim)
    by_group = counted and display_unit in ("명", "천명") and _is_group(group)
    by_group = by_group and (whole_table or _norm(group) not in _norm(name))
    if by_group:
        name = _group_name(group, name, tbl_nm, whole_table)
    if base := PER_UNITS.get(unit):
        display_unit = f"{base} {'건' if re.search(r'혼인|이혼', name) else '명'}"
    spec = {
        "name": name,
        "unit": display_unit,
        "kind": "count" if counted else "value",
        "method": "lookup",
        "dynamic": True,
        "note": OTHER_TABLE_NOTE if indicators.canonical_name(name) else NOTE,
        "sources": [src],
        **projection,
        **({"couple": True} if plan.couple else {}),
        **({"elsewhere": elsewhere} if (elsewhere := _elsewhere(parsed, places, mentions)) else {}),
        **({"ages_in_filters": True} if item_ages else {}),
    }
    if len(child_counts := agegroup.child_counts(question)) == 1:
        spec["child_count"] = list(next(iter(child_counts)))
    axis = next((d.name for d in dims if d.no == region_dim), "")
    if cell_name.needs(joined, axis) and not by_group:
        # 칸 이름을 이어 붙인 이름 · 역할이 있는 지역 분류: _try_once 가 HCX-DASH-002 로 다시 짓는다
        spec["name_cells"] = {"rule": name, "table": tbl_nm, "axis": axis, "unit": display_unit}
    kind = parsed.get("type")
    if plan.split_sex and (plan.multi or kind == "composition" or PCT_ASK.search(question)):
        return None, f"{plan.sex_dim.name}에서 칸을 고르지 못함"
    if plan.multi:
        made, why = _parts_spec(spec, src, plan, dims, tbl_nm)
        if made and answers:
            # 조사 문항의 응답 비율: 이름은 고른 표 이름이다 (문항과 물은 대상이 표 이름에 있음)
            made["name"] = tbl_nm
            made["parts_op"].update(survey=True, others=answers["others"])
        return made, why
    if kind == "composition" or PCT_ASK.search(question):
        made = _composition(spec, src, plan, dims, question) if kind == "composition" else None
        if made is None and kind == "composition":
            if axis := _asked_axis(question):
                return None, f"{axis}별 구성비를 이 표로 낼 수 없음"
            if not PCT_ASK.search(question):
                return None, "구성비를 낼 분류를 표에서 찾지 못함"
        if made is None:
            made, why = _ratio(spec, src, plan, dims, parsed, tbl_nm, question=question)
            if made is None:
                return None, why
        spec = made
    else:
        # 비율은 구간이 분자라 이름(전체)에 넣지 않는다 ('출생 중 저체중아(2.5kg 미만) 비율')
        spec["name"] = _with_bands(spec["name"], plan, dims, tbl_nm)
        if plan.split_sex:
            src["by_sex"] = {
                s: {**_sex_override(plan, s), "label": label} for s, label in plan.split_sex.items()
            }
        elif plan.sex_dim is not None:
            src["by_sex"] = {s: _sex_override(plan, s) for s in ("계", "남", "여")}
        if plan.age_dim is not None and parsed.get("ages") and not ignore_ages:
            try:
                codes = lookup._age_codes(src, tuple(parsed["ages"][0]))
            except lookup.AgeMismatch:
                codes = None
            if codes and not counted and len(codes) > 1:
                return None, "비율 · 평균 칸은 연령 구간 여럿을 더할 수 없음"
            # 칸 여럿을 더하는 건수만 부분 ≤ 전체를 본다: 비율 칸 하나(65~69세 사망률)는 전체
            # 연령 비율보다 클 수 있다
            if (
                codes
                and counted
                and (why := part_within_whole(src, src["age_dim"] + "_id", codes, src["age_total"]))
            ):
                return None, why
            if codes:
                # 연령 구간은 칸 고르기 뒤 따로 칸 여러 개를 묶어 더한다: 계산 줄(_cells)에
                # 안 나오므로 판정 요약에 연령 줄을 적게 남긴다 ('30대'를 남자 전체로 읽지 않게)
                spec["age_cells"] = {"band": list(parsed["ages"][0]), "count": len(codes)}
    spec["fixed"] = {"sex": parsed.get("sex") or "계"} if "by_sex" not in src else {}
    if spec["kind"] == "ratio" and not ignore_ages:
        # 연령 분류가 없는 표라 연령 말을 뺐으면(ignore_ages) 적지 않는다: 질문에 남은 연령과
        # 달라 _dynamic_fits 가 이 계산을 버린다 ('미성년 자녀가 없는 비율'의 '미성년')
        spec["fixed"]["ages"] = parsed.get("ages") or None
    if spec["kind"] == "composition":
        spec["fixed"]["type"] = "composition"
    if plan.defaults:
        spec["note"] += (
            f". 말하지 않은 구분은 합계·기본값으로 계산했습니다 ({', '.join(plan.defaults)})"
        )
    if ignore_ages:
        spec["ignore_ages"] = True
    if not spec.get("formula") and (cells := _cells(plan, dims)):
        spec["formula"] = f"KOSIS 공표 값 ({cells})"
    spec["cells"] = _cells(plan, dims)
    if plan.settled:
        spec["settled"] = settled_options(plan, dims)
    if preset := (slots or {}).get("preset_settled"):
        # 칸잇기 · 칸 고르기 LLM 이 못 고른 분류를 첫 후보로 답한 것 (first_option): 후보를 남긴다
        spec["settled"] = [*spec.get("settled", []), *preset]
    pair_unit = spec.get("unit") == "쌍" or "(쌍)" in spec["cells"]
    if PAIRS_ASKED.search(question) and not pair_unit:
        return None, "질문은 '쌍' 단위인데 표의 칸은 다른 단위"
    return spec, None


def _says_table(question: str, tbl_nm: str) -> bool:
    """질문이 표 이름의 낱말을 모두 말했는가. 낱말 하나짜리 이름('연령')은 표를 말한 것이 아니다"""
    words = [w for w in map(_norm, tbl_nm.split()) if w]
    return len(words) >= 2 and all(w in _norm(question) for w in words)


SHOWN_ANSWERS = 20


def _answer_cells(
    tbl_id: str, dims: list[Dim], region_dim: int | None, settled: set[int]
) -> dict | None:
    """고른 표의 조사 문항 분류(합계 칸 없이 응답마다 비율이 있는 분류)와 그 응답 칸들.
    단위가 다른 칸(사례수 · 평균)은 others로 나눈다. 그런 분류가 하나가 아니거나 질문의 말로
    칸이 정해진 분류면 None"""
    others = [d for d in dims if d.no != region_dim and len(d.codes) > 1]
    open_dims = [d for d in others if not (d.total() or d.default() or d.sex_codes())]
    if len(open_dims) != 1 or open_dims[0].no in settled:
        return None
    d = open_dims[0]
    whole = {o.no: o.total() or o.default() for o in others if o is not d}
    if None in whole.values():
        return None
    item = whole.get(0) or next(iter(dims[0].codes))
    units = {
        code: _unit(tbl_id, code if d.no == 0 else item, {} if d.no == 0 else {d.no: [code]})[0]
        for code in d.codes
    }
    codes = [c for c, u in units.items() if u == "%"]
    if len(codes) < 2:
        return None
    return {
        "dim": d.no,
        "codes": codes,
        "others": [[c, d.codes[c], u or ""] for c, u in units.items() if u != "%"],
    }


def _parts_spec(spec: dict, src: dict, plan: Plan, dims: list[Dim], tbl_nm: str):
    dim_no, codes, op = plan.multi
    d = plan.multi_dim or next(x for x in dims if x.no == dim_no)
    whole = d.total()
    if op == "sum" and whole and whole not in codes:
        if why := part_within_whole(src, d.col, codes, whole):
            return None, why
    if plan.multi_word and (why := _leaves_overlap(src, d, tbl_nm)):
        return None, why
    if plan.sex_dim is not None and d is not plan.sex_dim:
        src["by_sex"] = {s: _sex_override(plan, s) for s in ("계", "남", "여")}
    if plan.age_dim is not None and d.no == plan.age_dim.no:
        # 연령대끼리 견준다: 연령 합계 조건이 남으면 칸마다 값이 비어 나온다
        for key in AGE_KEYS:
            src.pop(key, None)
    words = [
        _label_name(x.codes[plan.matched[x.no]])
        for x in dims
        if x.no in plan.matched and x.no != dim_no and plan.matched[x.no] != x.total()
    ]
    # 표의 일부만 세는 칸을 골랐나 (칸이 하나뿐인 분류는 표 전체다)
    narrowed = any(
        len(x.codes) > 1 and plan.matched[x.no] != x.total()
        for x in dims
        if x.no in plan.matched and x.no != dim_no
    )
    subject = " ".join(words) or plan.multi_name or table_subject(tbl_nm)
    if plan.multi_word:
        # 한 낱말을 가진 칸들의 합: 그 말이 이름이다 ('개 보유 가구'). 이름이 '가구'뿐이면
        # 무엇을 센 값인지 알 수 없다
        held = "보유" if "보유" in tbl_nm else ""
        subject = " ".join(x for x in (plan.multi_word, held, subject) if x)
    elif (
        not words
        and not plan.multi_name
        and any(_norm(subject) in _norm(d.codes[c]) for c in codes)
    ):
        subject = ""
    labels = [d.codes[c] for c in codes]
    if plan.multi_name:
        # 한 값의 남 · 여 칸: 이름은 그 값, 칸은 성별로 ('기대수명은 여자가 남자보다 …')
        labels = ["남자" if _sex_tail(d.codes[c])[1] == "남" else "여자" for c in codes]
    spec.update(
        name=subject or spec["name"],
        parts_op={"op": op, "col": d.col, "dim": d.name, "codes": codes, "subject": subject,
                  "labels": labels,
                  **({"total": plan.share_total, "counted": _share_subject(plan, dims)}
                     if plan.share_total else {}),
                  **({"whole": True} if not narrowed and not plan.multi_name else {}),
                  **({"word": plan.multi_word} if plan.multi_word else {})},
        fixed={"type": "parts"},
        cells=f"{d.name} {', '.join(d.codes[c] for c in codes[:5])}",
    )  # fmt: skip
    return spec, None


def _share_subject(plan: Plan, dims: list[Dim]) -> str:
    """구성비가 나눈 전체의 이름: 항목을 나눴으면 합계 칸, 분류를 나눴으면 고른 항목"""
    item = next(d for d in dims if d.no == 0)
    code = plan.share_total if plan.multi[0] == 0 else plan.pick[0]
    name = _label_name(item.codes[code])
    return re.sub(r"\s+가구$", "", name) if name.endswith("가구 가구") else name


def _leaves_overlap(src: dict, d: Dim, tbl_nm: str) -> str | None:
    """한 낱말을 가진 끝 칸들을 더해도 되는가: 끝 칸 전부의 합이 이 분류의 합계를 넘지 않아야
    끝 칸끼리 겹치지 않는다 (복수응답처럼 한 대상이 여러 칸에 들어가면 넘는다).
    합계 칸이 없으면 확인할 수 없어 더하지 않는다"""
    counted = _norm(table_subject(tbl_nm))
    whole = d.total() or next(
        (
            c
            for c, n in d.codes.items()
            if is_subtotal(n) and TOTAL_SUFFIX.sub("", _norm(n)) == counted
        ),
        None,
    )
    if whole is None:
        return f"{d.name}의 칸을 더해도 되는지 확인할 합계 칸이 없음"
    if part_within_whole(src, d.col, _leaf_codes(d), whole):
        return f"{d.name}의 칸이 서로 겹쳐 더할 수 없음"
    return None


def table_subject(tbl_nm: str) -> str:
    """표가 세는 대상 ('거처의종류별/반려동물보유유형별가구-시도' → '가구')"""
    return re.sub(r"\(.*$|-[^-]*$", "", (tbl_nm or "").split("별")[-1]).strip()


def _measure_item(d: Dim, plan: Plan, parsed: dict, src: dict) -> str | None:
    """항목 축 구간('35-39세' · '40-44세')의 전체. 합계 표시('-계')가 없는 항목 축의 비율 분모.
    물은 측정과 이름이 같은 항목 칸('출생아 수' → '출생아수(명)')이 먼저고, 없으면 구간 칸이 아닌
    칸 가운데 구간 칸을 모두 품는 칸(값으로 확인)이 하나뿐일 때 그 칸"""
    if d.no != 0 or 0 not in plan.bands:
        return None
    said = {_norm(x) for x in (parsed.get("indicator"), parsed.get("term")) if x}
    inside = list(plan.bands[0][0])
    others = [c for c in d.codes if c not in inside]
    named = [c for c in others if _norm(UNIT_TAIL.sub("", _label_name(d.codes[c]))) in said]
    if named:
        return named[0]
    holds = [
        c
        for c in others
        if band.parse_label(d.codes[c]) is None
        and not is_subtotal(d.codes[c])
        and part_within_whole(src, d.col, inside, c) is None
    ]
    return holds[0] if len(holds) == 1 else None


def _item_whole(d: Dim, tbl_nm: str) -> str | None:
    if d.no != 0 or not tbl_nm:
        return None
    code, name = next(iter(d.codes.items()), (None, ""))
    for n in {_norm(name), _norm(_label_name(name))}:
        if len(n) >= 4 and n in _norm(tbl_nm):
            return code
    marked = [c for c, n in d.codes.items() if TOTAL_SUFFIX.search(_norm(n)) and "-" in n]
    return code if marked == [code] else None


# 평균 값을 묻는 말 ('평균 연령'). '전국 평균보다 많은'처럼 견줄 기준으로 쓴 평균은 아니다
AVERAGE_ASK = re.compile(r"평균(?!\s*(?:보다|이상|이하|미만|초과|대비|치|과|와|을|를|에|의))")
PER_AVERAGE = re.compile(
    r"(가구|세대)\s*당\s*(평균\s*)?(가구원|세대원)|평균\s*(가구원|세대원)\s*수"
)
MEMBER_CELL = re.compile(r"^(.*?)_?(가구원|세대원)(_?계)?$")
# 표가 평균을 공표한 칸 ('가구당 평균인원수'): 나누지 않고 그 칸을 쓴다
PUBLISHED_AVERAGE = re.compile(r"^(가구|세대)당평균(인원수|가구원수|세대원수)$")


def _per_average(tbl_id: str, dims: list[Dim], region_dim: int | None, level: str) -> dict | None:
    names = {re.sub(r"\s", "", n): c for c, n in dims[0].codes.items()}
    filters = {}
    for d in dims:
        if d.no in (0, region_dim):
            continue
        if not (code := d.total()):
            return None
        filters[d.col] = code
    if published := next((n for n in names if PUBLISHED_AVERAGE.match(n)), None):
        unit = PUBLISHED_AVERAGE.match(published)[1]
        src = {"table": tbl_id, "level": level, "item_id": names[published]}
        if level == "전국":
            src["national_only"] = True
        if filters:
            src["filters"] = filters
        return {
            "name": f"{unit}당 평균 {unit}원 수",
            "unit": "명",
            "kind": "value",
            "method": "lookup",
            "dynamic": True,
            "note": NOTE,
            "formula": f"KOSIS 공표 값 (항목 {dims[0].codes[names[published]]})",
            "cells": f"항목 {dims[0].codes[names[published]]}",
            "sources": [src],
            "fixed": {"sex": "계"},
        }
    pair = None
    for name, code in names.items():
        m = MEMBER_CELL.match(name)
        if not m:
            continue
        prefix = m[1].rstrip("_")
        household = "가구" if m[2] == "가구원" else "세대"
        den = names.get(f"{prefix}_{household}" if prefix else household)
        if den is None and prefix.endswith(household):
            den = names.get(prefix)
        if den is None and not prefix:
            den = names.get(f"일반{household}")  # '가구원' ÷ '일반가구' (일반가구 표)
        if den and (pair is None or prefix.startswith("일반")):
            pair = (code, den, dims[0].codes[code], dims[0].codes[den])
    if pair is None:
        return None
    num, den, num_nm, den_nm = pair
    num_nm, den_nm = num_nm.replace("_", " "), den_nm.replace("_", " ")
    src = {"table": tbl_id, "level": level, "item_id": num, "den_item_id": den, "den_scale": 1}
    if level == "전국":
        src["national_only"] = True
    if filters:
        src["filters"] = filters
        src["den_filters"] = filters
    member = "가구원" if "가구원" in num_nm else "세대원"
    return {
        "name": f"{'가구' if member == '가구원' else '세대'}당 평균 {member} 수",
        "unit": "명",
        "kind": "value",
        "method": "lookup",
        "dynamic": True,
        "note": NOTE,
        "formula": f"{num_nm} ÷ {den_nm}",
        "cells": f"항목 {num_nm} ÷ {den_nm}",
        "sources": [src],
        "fixed": {"sex": "계"},
    }


def _merged_age_bands(bands):
    merged = []
    for lo, hi in sorted(bands, key=lambda band: band[0]):
        if not merged or (merged[-1][1] is not None and lo > merged[-1][1] + 1):
            merged.append((lo, hi))
        else:
            start, end = merged[-1]
            merged[-1] = (start, None if end is None or hi is None else max(end, hi))
    return merged


def _age_intersection(parts, population):
    bands = []
    for part_lo, part_hi in parts:
        for pop_lo, pop_hi in population:
            start = max(part_lo, pop_lo)
            ends = [hi for hi in (part_hi, pop_hi) if hi is not None]
            end = min(ends) if ends else None
            if end is None or start <= end:
                bands.append((start, end))
    return _merged_age_bands(bands)


def _ratio(spec, src, plan, dims, parsed, tbl_nm="", *, question=""):
    sex = parsed.get("sex") or "계"
    parts = []
    scope = WITHIN.split(question, maxsplit=1)
    population_ages = qa.resolved_ages(scope[0]) if len(scope) == 2 else []
    ages = (parsed.get("ages") or [])[:1]
    age_dim = plan.age_dim
    population_label = ""
    if population_ages:
        if age_dim is None:
            return None, "표에 모집단을 제한할 연령 구분이 없음"
        population_ages = _merged_age_bands(population_ages)
        population_label = "·".join(map(indicators.age_label, population_ages))
        requested_ages = qa.resolved_ages(scope[1])
        ages = _age_intersection(requested_ages, population_ages)
        if requested_ages and not ages:
            return None, "분자의 연령이 모집단의 연령 범위에 포함되지 않음"
        try:
            population_codes = [
                code for band in population_ages for code in lookup._age_codes(src, band)
            ]
        except lookup.AgeMismatch:
            return None, "모집단의 연령 구간을 표의 연령 칸으로 만들 수 없음"
        if not ages:
            src = _without_age(src)
            src["filters"] = {**src.get("filters", {}), age_dim.col: population_codes}
    population_sex = False
    if plan.sex_dim is not None and sex in ("남", "여"):
        d = plan.sex_dim
        population_sex = (
            len(scope) == 2
            and bool(qa.GENDER_WORDS[sex].search(scope[0]))
            and not any(pattern.search(scope[1]) for pattern in qa.GENDER_WORDS.values())
        )
        if population_sex:
            override = _sex_override(plan, sex)
            src = {
                **src,
                **override,
                "filters": {**src.get("filters", {}), **override.get("filters", {})},
            }
        else:
            word = "남자" if sex == "남" else "여자"
            parts.append((d.col, [d.sex_codes()[sex]], plan.pick[d.no], word))
    if age_dim is not None and ages:
        try:
            codes = [code for band in ages for code in lookup._age_codes(src, tuple(band))]
        except lookup.AgeMismatch:
            return None, "질문한 연령 구간을 표의 연령 칸으로 만들 수 없음"
        den = population_codes if population_ages else age_dim.total()
        parts.append((age_dim.col, codes, den, "·".join(map(indicators.age_label, ages))))
    said_parts = len(parts)  # 성별 · 연령 말로 만든 분자 (아래는 질문이 고른 칸의 분자)
    for d in dims:
        whole = d.total() or _item_whole(d, tbl_nm) or _measure_item(d, plan, parsed, src)
        if d.no in plan.bands and whole:
            codes, label = plan.bands[d.no]
            parts.append((d.col, list(codes), whole, label))
        elif d.no in plan.matched and whole and plan.matched[d.no] != whole:
            if d is not plan.sex_dim:
                code = plan.matched[d.no]
                if indicators.find_regions(d.codes[code]):
                    continue
                parts.append((d.col, [code], whole, d.codes[code]))
    if len(parts) > 1 and not said_parts and not population_ages and not population_sex:
        return _joint_ratio(spec, src, plan, dims, parts, tbl_nm, question)
    if len(parts) != 1:
        return None, "비율의 분자·분모를 정하지 못함"
    _, num_codes, den_code, _ = parts[0]
    if isinstance(den_code, str) and [den_code] == list(num_codes):
        return None, "비율의 분자와 분모가 같은 칸"
    col, num, den, part = parts[0]
    if why := part_within_whole(src, col, num, den):
        return None, why
    num_src = _without_age(src) if plan.age_dim and col == plan.age_dim.col else dict(src)
    filters = dict(src.get("filters", {}))
    if col == "item_id":
        num_src["item_id"] = num if len(num) > 1 else num[0]
        num_src["den_item_id"] = den
        num_src["den_filters"] = filters
    else:
        num_src["filters"] = {**filters, col: num if len(num) > 1 else num[0]}
        num_src["den_item_id"] = src["item_id"]
        num_src["den_filters"] = {**filters, col: den}
    if plan.sex_dim is not None and plan.sex_dim.no != 0 and sex == "계" and not population_sex:
        # 성별 '계' 칸을 분자 · 분모 조회에 붙인다. 건수 경로는 by_sex 로 붙지만 비율 경로는 빠지면
        # 계 + 남 + 여가 합산된다 (보이는 분자 · 분모가 2배)
        whole_sex = {plan.sex_dim.col: plan.pick[plan.sex_dim.no]}
        num_src["filters"] = {**whole_sex, **num_src.get("filters", {})}
        num_src["den_filters"] = {**whole_sex, **num_src.get("den_filters", {})}
    whole = next(d.codes for d in dims if d.col == col)
    name = spec["name"]
    if population_label:
        name = f"{population_label} {_without_age_words(name)}"
    if population_sex and not qa.GENDER_WORDS[sex].search(name):
        name = f"{'남성' if sex == '남' else '여성'} {name}"
    whole_label = population_label if age_dim and col == age_dim.col and population_label else None
    whole_name = _whole_name(whole_label, whole, den)
    # '계산: A ÷ B' 줄의 이름 · 단위 (없으면 칸 코드 · '명'이 나온다: 'T2 49,404명 ÷ T1 88,130명')
    num_src.setdefault("num_label", _label_name(part))
    if whole_name:
        num_src.setdefault("den_label", whole_name)
    if spec.get("unit") and spec["unit"] != "%":
        num_src.setdefault("operand_unit", spec["unit"])
    out = {
        **spec,
        "name": _ratio_name(name, _label_name(part), whole_name),
        "unit": "%",
        "kind": "ratio",
        "formula": f"{part} ÷ {whole_label or whole.get(den, '합계')} × 100",
        "sources": [num_src],
    }
    if population_ages or (age_dim is not None and col == age_dim.col):
        out["ages_in_filters"] = True
    return out, None


def _joint_ratio(spec, src, plan, dims, parts, tbl_nm, question):
    """질문이 고른 칸이 여러 분류에 걸친 비율: 그 칸들을 함께 만족하는 값 ÷ 그 분류들의 합계.
    '혼인 중 남녀 모두 초혼인 비율' = (남편 초혼 · 아내 초혼) ÷ (남편 총계 · 아내 총계).
    '초혼 남편 중 …'처럼 고른 칸이 모집단('~ 중' 앞)에 있으면 분자 · 분모를 정하지 못한다"""
    cols = [col for col, _, _, _ in parts]
    if len(set(cols)) != len(cols) or any(isinstance(den, list) for _, _, den, _ in parts):
        return None, "비율의 분자·분모를 정하지 못함"
    scope = WITHIN.split(question, maxsplit=1)
    if len(scope) == 2 and any(_norm(label) in _norm(scope[0]) for *_, label in parts):
        return None, "비율의 분자·분모를 정하지 못함"
    for col, num, den, _ in parts:
        if why := part_within_whole(src, col, num, den):
            return None, why
    by_col = {d.col: d for d in dims}
    num_src = dict(src)
    filters = dict(src.get("filters", {}))
    num_filters, den_filters = dict(filters), dict(filters)
    den_item = src["item_id"]
    labels = []
    for col, num, den, label in parts:
        if col == "item_id":
            num_src["item_id"] = num if len(num) > 1 else num[0]
            den_item = den
        else:
            num_filters[col] = num if len(num) > 1 else num[0]
            den_filters[col] = den
        # 분류 이름의 주인을 붙인다 ('남편의 혼인종류별' → '남편 초혼')
        axis = re.sub(r"(별|구분)$", "", by_col[col].name.strip()).split("의 ")[0]
        labels.append(f"{axis} {_label_name(label)}" if col != "item_id" else _label_name(label))
    num_src.update(filters=num_filters, den_item_id=den_item, den_filters=den_filters)
    part = " · ".join(labels)
    subject = table_subject(tbl_nm)
    whole_name = f"{subject} 전체" if subject else "전체"
    num_src.setdefault("num_label", part)
    num_src.setdefault("den_label", whole_name)
    if spec.get("unit") and spec["unit"] != "%":
        num_src.setdefault("operand_unit", spec["unit"])
    return {
        **spec,
        "name": f"{subject or spec['name']} 중 {part} 비율",
        "unit": "%",
        "kind": "ratio",
        "formula": f"{part} ÷ {whole_name} × 100",
        "sources": [num_src],
    }, None


def _whole_name(whole_label: str | None, whole: dict, den: str | list[str]) -> str:
    """비율 분모의 이름 ('계산: A ÷ B' 줄 · 답 이름). 모집단을 연령으로 좁힌 비율('65세 이상 인구 중
    80세 이상')은 분모가 연령 칸 목록이라 칸 이름이 없다: 그때는 모집단 이름(whole_label)을 쓴다.
    괄호 없이 `whole_label or 칸이름 if 칸 하나 else ""` 로 쓰면 `(whole_label or 칸이름) if …` 로
    읽혀, 분모가 목록이면 whole_label 이 있어도 ""이 되어 계산 줄 분모가 칸 코드로 나왔다 (12/01)"""
    return whole_label or (_label_name(whole.get(den, "")) if isinstance(den, str) else "")


def _ratio_name(name: str, part: str, whole: str = "") -> str:
    if re.search(r"비율|비중|%", name):
        # 이름이 분자를 말하지 않으면 넣는다 ('1인 가구 비율' → '1인 가구 중 70세 이상 비율'):
        # 그대로 두면 1인 가구 전체의 비율로 읽힌다
        core = _norm(re.sub(r"\(.*?\)", "", part))
        if not core or core in _norm(name):
            return name
        subject = re.sub(r"\s*(?:의\s*)?(?:비율|비중)$", "", name.strip())
        return f"{subject} 중 {part} 비율" if subject and subject != name.strip() else name
    subject = re.sub(r"\s*수$", "", name)
    # 부분 칸 이름을 빼면 남는 말이 없으면('미성년자녀-없음' 칸 하나를 고름) 합계 칸 이름을 쓴다
    # ('미성년자녀-없음 중 미성년자녀-없음 비율'이 되지 않게)
    # 칸 이름이 여러 낱말이면('가구원 모두 65세이상') 그 낱말들을 뺀다
    part_words = {_norm(w) for w in part.split()} | {_norm(part)}
    rest = " ".join(w for w in subject.split() if _norm(w) not in part_words)
    subject = rest or whole or subject
    return f"{subject} 중 {part} 비율"


CHECKS = MemoryCache("dynamic_checks", maxsize=1024, ttl=86400)


def _rounding_slack(num: float, den: float, cells: int, summed: int) -> float:
    """더한 칸의 합이 합계를 넘어도 되는 크기. 가중값으로 낸 표본 조사의 건수는 칸마다 따로 반올림해
    값 하나가 0.5까지 어긋난다 (6칸과 합계면 3.5). 소수 값은 반올림 단위를 몰라 0.5만 둔다"""
    if cells > 1 and float(num).is_integer() and float(den).is_integer():
        return 0.5 * max(summed, cells + 1)
    return 0.5


def part_within_whole(src: dict, col: str, num: list[str], den: str | list[str]) -> str | None:
    if partial_table.active(src["table"]) is not None:
        return partial_table.CHECK_REASON
    fixed = {k: v for k, v in (src.get("filters") or {}).items() if k != col}
    if src.get("age_dim") and f"{src['age_dim']}_id" != col:
        fixed[f"{src['age_dim']}_id"] = src["age_total"]
    item = None if col == "item_id" else src["item_id"]
    fixed_key = tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in sorted(fixed.items()))
    den_key = (den,) if isinstance(den, str) else tuple(den)
    key = (src["table"], col, tuple(num), den_key, fixed_key, str(item))
    cached = CHECKS.get(key)
    if cached is not MISSING:
        return cached
    pairs = [
        (n, d, sum(summed))
        for n, d, *summed in _part_rows(src["table"], col, num, den, fixed, item)
        if n is not None and d is not None
    ]
    if not pairs:
        why = "분자·분모 값이 함께 있는 칸이 없음"
    else:
        bad = sum(
            1
            for n, d, summed in pairs
            if n > d + max(_rounding_slack(n, d, len(num), summed), abs(d) * 1e-6)
        )
        why = (
            f"분자가 분모보다 큰 지역·연도가 {bad}곳 (분자·분모 관계가 맞지 않음)" if bad else None
        )
    CHECKS.set(key, why)
    return why


def _part_rows(tbl_id, col, num, den, fixed, item) -> list[tuple]:
    """지역·연도마다 (분자 합, 분모 합, 더한 값의 수)"""
    dim_no = lookup._dim_no(col)
    column = "v.item_key" if dim_no == 0 else f"v.c{dim_no}"
    known = lookup._codes(tbl_id, dim_no)
    num_keys = [known[c][0] for c in num if c in known]
    den_codes = [den] if isinstance(den, str) else den
    if not num_keys or not den_codes or any(code not in known for code in den_codes):
        return []
    den_keys = [known[code][0] for code in den_codes]
    conds, params = [], []
    if item is not None:
        cond, keys = lookup._in("v.item_key", tbl_id, 0, [item])
        conds.append(cond)
        params += keys
    for fcol, val in fixed.items():
        n = lookup._dim_no(fcol)
        cond, keys = lookup._in(
            "v.item_key" if n == 0 else f"v.c{n}",
            tbl_id,
            n,
            val if isinstance(val, list) else [val],
        )
        conds.append(cond)
        params += keys
    region = lookup._region_dim(tbl_id)
    group = f"v.period, v.c{region}" if region else "v.period"
    marks = ", ".join("?" for _ in num_keys)
    den_marks = ", ".join("?" for _ in den_keys)
    rows = _rows(
        f"select sum(v.value) filter (where {column} in ({marks}))::float8 as num,"
        f" sum(v.value) filter (where {column} in ({den_marks}))::float8 as den,"
        f" count(v.value) filter (where {column} in ({marks}, {den_marks})) as summed"
        f" from stat_value v where v.tbl_key = ? and v.{lookup.YEARLY}"
        + "".join(f" and {c}" for c in conds)
        + f" group by {group}",
        [*num_keys, *den_keys, *num_keys, *den_keys, lookup._tbl_key(tbl_id), *params],
    )
    return [(r["num"], r["den"], r["summed"]) for r in rows]


AGE_KEYS = ("age_dim", "age_total", "age_min")


def _without_age(src: dict) -> dict:
    return {k: v for k, v in src.items() if k not in AGE_KEYS}


AXIS_WORD = re.compile(r"([가-힣]{2,})별(?=로|\s|$|[?.!,]|의|은|는|구성|비중|비율)")
OTHER_AXES = {"남녀", "연령", "연령대", "나이", "시도", "시군구", "지역", "읍면동", "연도", "년도"}


def _asked_axis(question: str) -> str | None:
    for m in AXIS_WORD.finditer(question):
        if m.group(1) not in OTHER_AXES:
            return m.group(1)
    return None


def _composition(spec: dict, src: dict, plan: Plan, dims: list[Dim], question: str) -> dict | None:
    q = _norm(question)
    for d in dims:
        if d.no == 0 or not d.total():
            continue
        stem = _norm(re.sub(r"(별|구분)$", "", d.name))
        if len(stem) >= 2 and stem in q:
            out = _without_age(src) if d is plan.age_dim else dict(src)
            out["filters"] = {k: v for k, v in src.get("filters", {}).items() if k != d.col}
            out.update(parts_dim=f"c{d.no}", parts_total=d.total())
            rest = [c for c in d.codes if c != d.total()]
            if part_within_whole(src, d.col, rest, d.total()):
                return None
            return {
                **spec,
                "unit": "%",
                "kind": "composition",
                "formula": "항목별 값 ÷ 합계 × 100",
                "sources": [out],
            }
    return None


LAST_YEAR_KINDS = ("value", "compare", "rank", "composition")


MAX_TABLES = 3
# 칸 고르기 LLM 이 한 분류의 칸 여럿을 고른 계산: 저장해 둘 칸 하나(forced)로는 다시 만들 수 없어
# 계산 방법 캐시에 남기지 않는다
TOGETHER_BY = "cell_llm_together"
TOGETHER_OPS = ("compare", "sum")


async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    recs = (found.get("recommendations") or [])[:MAX_TABLES]
    if found.get("together"):
        return None
    if found.get("status") != "ok":
        misses = [[k for k, ok in (c.get("checks") or {}).items() if not ok] for c in recs]
        if found.get("status") != "partial_match" or not any(
            m and all(_age_check(k, parsed) for k in m) for m in misses
        ):
            return None
    steps = trace.setdefault("dynamic", [])
    slots, first_ask = found.get("parsed") or {}, None
    population_mismatch = None
    for card in recs:
        tbl_id = card.get("tbl_id")
        if not tbl_id:
            continue
        checks = (card.get("checks") or {}).items()
        failed = [k for k, ok in checks if not ok and not _age_check(k, parsed)]
        if failed:
            steps.append(
                {
                    "tbl_id": tbl_id,
                    "skip": f"통계표 찾기 조건 불충족 ({', '.join(failed)})",
                    "skip_kind": SKIP_CHECKS,
                }
            )
            continue
        res, ask = await _try(
            tbl_id,
            card.get("org_id"),
            question,
            parsed,
            trace,
            {},
            {**slots, "table_name": card.get("tbl_nm")},
            search_answer.without_failed(found.get("notice")),
        )
        if res is not None:
            if (res.get("result") or {}).get("population_limit"):
                population_mismatch = population_mismatch or res
                continue
            await _remember(parsed, tbl_id, {}, res)
            return res
        if ask is not None and first_ask is None:
            first_ask = (card, ask)
    if first_ask is None:
        return population_mismatch
    card, ask = first_ask
    return ask_answer(question, parsed, card["tbl_id"], card.get("tbl_nm") or card["tbl_id"], ask)


def _age_check(key: str, parsed: dict) -> bool:
    if not parsed.get("ages"):
        return False
    word = key.split(":", 1)[1] if ":" in key else key
    return "연령" in word or "나이" in word or bool(qa.extract_ages(word) or lookup.parse_age(word))


MAX_ATTEMPTS = 5
MAX_FETCH_AT_ONCE = 3
MAX_CELL_LLM = 3
MAX_RECELL = 1
SPLIT_OPS = ("rank", "compare", "list")
_cell_llm_budget: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "cell_llm_budget", default=None
)
_recell_budget: contextvars.ContextVar[list[int] | None] = contextvars.ContextVar(
    "recell_budget", default=None
)
HANDOFF_STATUSES = ("ok", "partial_match")
WHOLE_COUNTRY = {"전국", "우리나라", "한국", "대한민국", "국내"}


def spouse_not_sex(parsed: dict, understanding: dict) -> bool:
    """표 찾기가 배우자 조건(spouse: 외국인 아내 · 외국인 남편)을 읽었고 성별은 비워 뒀는데
    질문 이해가 성별을 남 · 여로 둔 경우, 질문 단위 조건(parsed)의 성별을 '계'로 되돌린다.
    '외국인 여성과 결혼한 사람들'의 '여성'은 배우자이지 성별 조건이 아니다.

    표 계산 조건(to_parsed) · 지표별 계산 · 나누기(cross_indicator) · 화면의 조건 표시가 모두
    parsed 를 다시 읽으므로, 한 곳만 고치면 다음 단계가 '여'를 되살린다. 그래서 표 계산의
    입구에서 parsed 를 한 번 고친다 (제자리에서 바꾼다)"""
    cond = understanding.get("conditions") or {}
    spouse = understanding.get("spouse")
    if (
        not spouse
        or cond.get("sex") not in (None, "", "계")
        or parsed.get("sex") not in ("남", "여")
    ):
        return False
    before = parsed["sex"]
    parsed["sex"] = "계"
    parsed.pop("split_sex", None)
    parsed.setdefault("corrections", []).append(
        f"sex: '{before}' → '계' (배우자 조건 '{spouse}'의 성별 낱말)"
    )
    return True


def to_parsed(understanding: dict, parsed: dict, *, question: str = "") -> tuple[dict, dict]:
    cond = understanding.get("conditions") or {}
    q = dict(parsed)
    diff: dict = {}

    def put(key, value):
        before = parsed.get(key)
        if before not in (None, [], "") and before != value:
            diff[key] = [before, value]
        q[key] = value

    kind = parsed.get("type")
    if kind in (None, "other", "parse_error"):
        kind = q["type"] = "trend" if cond.get("year_end") else "value"
    region = cond.get("region")
    if region and len(parsed.get("regions") or []) <= 1:
        if _norm(region) in WHOLE_COUNTRY:
            put("regions", ["전국"])
        else:
            found = indicators.resolve_region(region)
            if found.get("status") == "ok":
                put("regions", [found["display"]])
    year, year_end = cond.get("year"), cond.get("year_end")
    if year is not None:
        if kind == "trend":
            if year_end:
                put("start_year", year)
                put("end_year", year_end)
            elif (understanding.get("time_ref") or {}).get("open_end"):
                put("start_year", year)
        else:
            put("year", year_end or year)
    if cond.get("sex") in ("남", "여") and not qa.HOUSEHOLD_MEMBER_GENDER.search(question):
        put("sex", cond["sex"])
    age = understanding.get("age")
    bands = (
        (age.get("bands") or [[age["lo"], age.get("hi")]])
        if age and age.get("lo") is not None
        else None
    )
    if bands and qa.correction._generation_read_as_age(question, bands):
        age = None  # 'N세대'(세대구성)를 N세로 읽었다 ('1세대 가구' → 1세)
    if age and age.get("lo") is not None:
        put("ages", bands)
        if age.get("basis"):
            q["age_group"] = {
                "expr": age.get("expr"),
                "range": " · ".join(
                    indicators.age_label(tuple(b))
                    for b in (age.get("bands") or [[age["lo"], age.get("hi")]])
                ),
                "basis": age["basis"],
            }
    if not parsed.get("level") and cond.get("region_level") in ("시도", "시군구"):
        q["level"] = cond["region_level"]
    return q, diff


def drop_guessed_year(question: str, understanding: dict, q: dict) -> bool:
    cond = understanding.get("conditions") or {}
    if cond.get("year") is not None or cond.get("year_end") is not None:
        return False
    if not q.get("year") or qa._says_year(question):
        return False
    q["year"] = None
    return True


def without_regions(words: list[str]) -> list[str]:
    return [w for w in words if not indicators.find_regions(w)]


def attempt_list(target: dict, q: dict) -> list[dict]:
    cands = target.get("candidates") or []
    picked = next((c for c in cands if c.get("picked")), None)
    years = [y for y in (q.get("year"), q.get("start_year"), q.get("end_year")) if y]
    out: list[dict] = []

    def add(entry: dict) -> None:
        if entry["tbl_id"] not in {e["tbl_id"] for e in out}:
            out.append(entry)

    def covers(e: dict) -> bool:
        lo, hi = e.get("start_year"), e.get("end_year")
        return lo is not None and hi is not None and lo <= min(years) and max(years) <= hi

    if picked:
        add({**picked, "kind": "picked"})
        if years and not covers(picked):
            checks = {k: v for k, v in picked["checks"].items() if k not in ("year", "period")}
            for e in picked.get("editions") or []:
                if covers(e):
                    add({**picked, **e, "checks": checks, "editions": [], "kind": "edition"})
    for c in cands:
        if c is not picked:
            add({**c, "kind": "other"})
    return out[:MAX_ATTEMPTS]


PAIRS_ASKED = re.compile(r"(쌍둥이|쌍태아)\S*\s*(\S+\s*){0,2}몇\s*쌍")
NOW_ASKED = re.compile(r"지금|현재|요즘|최근")
NOW_YEARS = 1
RECENT_YEARS = 5
OLD_SKIP = "old_table"  # 계산 기록: 최근 자료가 아니라서만 건너뛴 표 (_latest_old_table)


def _recent_floor() -> int | None:
    try:
        return indicators._data_years()[1] - RECENT_YEARS
    except Exception:
        return None


ITEM_CHECK = "item:"


EXACT_SKIP = "검토가 고른 표를 '모두 충족'으로 봄"
NO_CHECKS_SKIP = "고른 표가 아닌데 확인한 조건이 없음"
# 계산 기록(trace["dynamic"])의 실패 종류 (step["skip_kind"]). 값 없는 실패 입구
# (ask_session.failed_retryable)가 다시 할 행동을 고를 때 본다 (문장만으로는 칸과 무관한 실패도
# '칸 다시'로 간다). 종류가 없는 실패는 칸 실패로 본다
SKIP_CHECKS = "checks"  # 통계표 찾기 조건 ✘
SKIP_CELLS = "cells"  # 질문 조건을 표 칸에 잇지 못함
SKIP_MISSING = "missing"  # 칸은 이었는데 값이 비공개 · 결측
SKIP_TABLE = "table"  # 표가 질문과 맞지 않음 (추계 · 기간 · 여러 표 · 모집단)
SKIP_PLAN = "plan"  # 계산 계획 문제 (거를 지표가 없음)


def _band_on_table(tbl_id: str, question: str) -> bool:
    """질문의 구간 · 정의어를 이 표의 칸으로 만들 수 있는가"""
    try:
        dims, region_dim, _ = schema(tbl_id)
        title = lookup._table(tbl_id).get("tbl_nm") or ""
    except Exception:
        return False
    return bool(band.find([question], dims, region_dim, title))


AVERAGE_ITEM = re.compile(r"^평균|률$|율$|비$|지수$")


def _asked_in_items(tbl_id: str, question: str) -> bool:
    """질문이 말한 통계가 이 표의 항목 이름 그대로인가. 물은 가구의 수('다문화가구 수' ↔
    '다문화가구_계')이거나 평균 · 비율처럼 이름만으로 무엇인지 정해지는 값('평균 가구원 수')"""
    households = HOUSEHOLD_ASK.search(question) and not PERSON_ASK.search(question)
    try:
        dims, _, _ = schema(tbl_id)
    except Exception:
        return False
    items = dims[0].codes.values() if dims and dims[0].no == 0 else ()
    names = {_norm(TOTAL_TAIL.sub("", UNIT_TAIL.sub("", name).strip())) for name in items}
    said = _norm(question)
    return any(
        len(n) >= 4
        and n in said
        and bool((households and n.endswith("가구")) or AVERAGE_ITEM.search(n))
        for n in names
    )


def skip_reason(
    entry: dict, picked_exact: bool, parsed: dict | None = None, multi: bool = False
) -> str | None:
    failed = [
        k
        for k, ok in (entry.get("checks") or {}).items()
        if not ok and not _age_check(k, parsed or {}) and not k.startswith(ITEM_CHECK)
    ]
    if failed:
        return f"통계표 찾기 조건 불충족 ({', '.join(failed)})"
    if multi:
        return None
    if entry["kind"] == "other":
        if not entry.get("checks"):
            return NO_CHECKS_SKIP
        if picked_exact:
            return EXACT_SKIP
    return None


# handoff_notice 가 붙이는 연령 안내 한 문장
# ("'미성년'은(는) 0~18세으로 계산했습니다 (민법 19세 미만)")
AGE_NOTICE = re.compile(r"(?:^|\.\s*)'[^']+'은\(는\) [^.]*?으로 계산했습니다 \([^)]*\)")


def handoff_notice(entry: dict, understanding: dict, combine: dict, found_notice) -> str | None:
    found_notice = search_answer.without_failed(found_notice)
    lines = [found_notice] if entry["kind"] == "picked" and found_notice else []
    lines += list(entry.get("notes") or [])
    age = understanding.get("age") or {}
    if age.get("basis") and age.get("lo") is not None:
        label = " · ".join(
            indicators.age_label(tuple(b))
            for b in (age.get("bands") or [[age["lo"], age.get("hi")]])
        )
        lines.append(f"'{age.get('expr')}'은(는) {label}으로 계산했습니다 ({age['basis']})")
    if oos := combine.get("out_of_scope"):
        lines.append(f"{', '.join(oos)}은(는) 인구 통계가 아니라 답하지 못했습니다")
    return ". ".join(line.rstrip(". ") for line in lines if line) or None


def answered_scope(h: dict) -> dict:
    """안내에 쓸 계획의 combine. 계획이 지표를 모두 범위 밖으로 봤는데 표를 찾아 질문 전체를
    계산하면 그 판단이 틀렸다: 답한 지표를 '인구 통계가 아니라 답하지 못했다'고 적지 않는다"""
    combine = h.get("combine") or {}
    planned = (h.get("plan") or {}).get("indicators") or []
    if planned and all(i.get("scope") == "out" for i in planned):
        return {**combine, "out_of_scope": []}
    return combine


async def compute_from_handoff(
    question: str, parsed: dict, found: dict, trace: dict, repick: dict | None = None
) -> dict | None:
    """꾸러미(표 찾기 결과)로 계산한 답. 못 하면 None.

    repick: 판정 고리의 '같은 표에서 칸 다시' {"entry": 후보 표 하나, "hint": 판정 지적,
    "llm": recell 을 불러도 되나, "same": 결과가 앞 답과 같은 값인가(선택)}.
    주면 그 표 하나만, 규칙 칸 고르기 없이 칸 잇기 → recell 순서로 계산한다
    (_compute_target 의 repick_one). recell 은 표 경로의 질문당 상한(_recell_budget)을 쓰지 않는다:
    판정 고리 몫은 repick 한 번에 1회 (docs/agent_redesign_2026-11-26.md 2-2)"""
    progress.now(progress.COMPUTE)
    spouse_not_sex(parsed, (found.get("handoff") or {}).get("understanding") or {})
    if repick is not None:
        trace.setdefault("dynamic", [])
        h = found.get("handoff") or {}
        entry = {"checks": {}, **repick["entry"], "picked": True}
        target = {"candidates": [entry]}
        one = {**found, "handoff": {**h, "status": "ok", "targets": [target]}}
        return await _compute_target(question, parsed, one, target, trace, repick=repick)
    h = found.get("handoff")
    if not h:
        return await answer(question, parsed, found, trace)
    trace.setdefault("dynamic", [])
    if h.get("status") not in HANDOFF_STATUSES or not h.get("targets"):
        return None
    _cell_llm_budget.set([MAX_CELL_LLM])
    _recell_budget.set([MAX_RECELL])
    targets = h["targets"]
    target = targets[0]
    if len(targets) > 1:
        if not parsed.get("scoped_age_ratio"):
            return await multi_answer(question, parsed, found, trace)
        target = {
            "candidates": [
                candidate
                for side in targets
                if not side.get("together")
                for candidate in side.get("candidates") or []
            ]
        }
    res = await _compute_target(question, parsed, found, target, trace)
    from app.services.calculation import multi_indicator

    if res and _share_answered_as_count(question, res):
        # 비중(%)을 물었는데 건수로 낸 답은 다른 지표다 (답 판정을 못 받아도 내보내지 않는다)
        unit = (res.get("result") or {}).get("unit")
        why = f"비중을 물었는데 건수({unit})로 계산됨"
        trace["dynamic"].append({"skip": why, "skip_kind": SKIP_PLAN})
        flow.add("표 칸으로 계산", "버림", why)
        return None
    if res and multi_indicator.TOP_REGION_OF.search(question):
        if "value" in (res.get("result") or {}) and "ranking" not in (res.get("result") or {}):
            trace["dynamic"].append(
                {"skip": "'가장 많은 지역의 값'인데 거르는 지표가 없음", "skip_kind": SKIP_PLAN}
            )
            return None
    return res


SHARE_WORDS = re.compile(r"차지하")
COUNT_WORDS = re.compile(
    r"몇\s*(?:명|건|가구|쌍|개|곳)(?!\s*꼴)"
    r"|(?:수|인구|건수|가구)\s*(?:는|가|를|은)?\s*(?:몇|얼마|\?|$)"
)


def _share_answered_as_count(question: str, res: dict) -> bool:
    """비율 · 비중(%)만 묻고 수는 묻지 않았는데 답의 단위가 건수인가"""
    if res.get("status") != "ok" or res.get("clarification"):
        return False
    unit = re.sub(r"[\s()]", "", str((res.get("result") or {}).get("unit") or ""))
    if unit not in COUNT_UNITS:
        return False
    asks_share = PCT_ASK.search(question) or SHARE_WORDS.search(question)
    return bool(asks_share) and not COUNT_WORDS.search(question)


async def multi_answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    from app.services.calculation import multi_indicator

    res = await multi_indicator.answer(question, parsed, found, trace)
    out = [
        str(t.get("span") or t.get("search") or "")
        for t in (found.get("handoff") or {}).get("targets") or []
        if t.get("scope") == "out"
    ]
    if res and res.get("status") == "ok" and (out := [s for s in out if s]):
        # 계획이 범위 밖으로 둔 대상은 계산하지 않는다. 말없이 빼지 않고 알린다 (질문 분해 2단계)
        from app.services.qa import asked

        res["answer"] = f"{res.get('answer') or ''}\n※ {asked.out_note(out)}"
        res["also_missing"] = res.get("also_missing") or out[0]
        if isinstance(res.get("result"), dict):
            res["result"]["left_out"] = out
    return res


def _target_understanding(u: dict, target: dict) -> dict:
    cond = dict(u.get("conditions") or {})
    own = target.get("conditions") or {}
    for key in ("region", "region_level", "year", "year_end", "sex"):
        if own.get(key) not in (None, "", []):
            cond[key] = own[key]
    # 질문 전체의 항목 · 분류 중 이 지표의 말에 든 것만 이 지표의 조건이다
    # ('강아지나 고양이 키우는 집'의 '강아지'는 '강아지 키우는 집'의 조건)
    said = _norm(f"{target.get('span') or ''} {target.get('question') or ''}")
    for key in ("items", "classes"):
        cond[key] = [v for v in cond.get(key) or [] if _norm(str(v)) in said]
    out = {**u, "conditions": cond}
    if target.get("unsaid_age") and not own.get("age_text"):
        out["age"] = None
    if text := own.get("age_text"):
        bands = qa.extract_ages(str(text))
        if bands:
            lo, hi = bands[0]
            out["age"] = {"expr": str(text), "lo": lo, "hi": hi, "basis": None}
    return out


def _mark_broader(res: dict | None, broad: list[tuple[str, str]]) -> dict | None:
    """질문 조건보다 넓은 칸(조정 이혼 → 재판이혼)으로 답하고 밝혔음을 답에 남긴다.
    판정 고리가 이것을 밝힌 대안으로 본다 (ask_session._disclosed_change)"""
    if broad and res and res.get("status") == "ok" and isinstance(res.get("result"), dict):
        res["result"]["broader"] = [{"asked": a, "cell": c} for a, c in broad]
    return res


async def _compute_target(
    question: str,
    parsed: dict,
    found: dict,
    target: dict,
    trace: dict,
    multi: bool = False,
    repick: dict | None = None,
) -> dict | None:
    h = found["handoff"]
    trace.setdefault("dynamic", [])
    if target.get("together"):
        trace["dynamic"].append(
            {"skip": "한 통계가 여러 표로 나뉨 (함께 볼 표)", "skip_kind": SKIP_TABLE}
        )
        return None
    u = h.get("understanding") or {}
    if multi:
        u = _target_understanding(u, target)
    try:
        q, diff = await run_in_threadpool(to_parsed, u, parsed, question=question)
    except Exception:
        logger.exception("탐색 해석 바꿔 담기 실패 → 수치 해석으로 계산")
        q, diff = dict(parsed), {}
    trace["handoff"] = {"parsed_from": "search", "mismatch": diff}
    if (guessed := q.get("year")) and drop_guessed_year(question, u, q):
        trace["handoff"]["year_dropped"] = guessed
    try:
        exclude = await run_in_threadpool(without_regions, list(u.get("exclude") or []))
    except Exception:
        logger.exception("제외 대상의 지역 이름 확인 실패 → 제외 대상 그대로")
        exclude = list(u.get("exclude") or [])
    entries = attempt_list(target, q)
    picked = next((e for e in entries if e["kind"] == "picked"), None)
    picked_exact = bool(picked and (picked.get("review") or {}).get("match") == "exact")
    combine = answered_scope(h)
    sem = asyncio.Semaphore(MAX_FETCH_AT_ONCE)
    budget = _cell_llm_budget.get()
    if budget is None:
        budget = [MAX_CELL_LLM]
        _cell_llm_budget.set(budget)

    def context(entry: dict) -> tuple[dict, str | None]:
        conditions = u.get("conditions") or {}
        if swap_items := entry.get("swap_items"):  # 대안 답변: ✘였던 말을 바꾼 조건으로
            items = [swap_items.get(i, i) for i in conditions.get("items") or []]
            conditions = {**conditions, "items": list(dict.fromkeys(items))}
        slots = {
            "conditions": conditions,
            "exclude": exclude,
            "target": u.get("target"),
            "check_target": (entry.get("review") or {}).get("match") != "exact",
            "table_name": entry.get("tbl_nm"),
            "table_words": [entry.get("tbl_nm"), entry.get("target")],
            "topic": u.get("topic"),
        }
        if cover := entry.get("band_cover"):  # 대안 답변: 가장 가까운 구간의 칸 묶음
            slots["band_cover"] = cover
        slots.update(table_scope(entry, conditions))
        if found.get("table_chosen") and entry.get("picked"):
            slots["table_chosen"] = True
        return slots, handoff_notice(entry, u, combine, found.get("notice"))

    def wants_llm(res, ask, sub: dict) -> bool:
        rule = next((x for x in reversed(sub["dynamic"]) if not x.get("by")), None)
        return (
            res is None
            and ask is None
            and rule is not None
            and cell_pick.needs_llm(rule.get("skip"))
        )

    async def compute(entry: dict, q_used: dict, sub: dict, llm: bool = True):
        slots, notice = context(entry)
        res, ask = await _try(
            entry["tbl_id"], entry.get("org_id"), question, q_used, sub, {}, slots, notice, sem
        )
        if wants_binding(entry, res, ask, sub):
            res, ask = await with_binding(entry, q_used, sub, slots, notice)
        if llm and wants_llm(res, ask, sub):
            res, ask = await with_cell_llm(entry, q_used, sub, slots, notice)
        if sub["dynamic"]:
            sub["dynamic"][0]["kind"] = entry["kind"]
        return res, ask

    def wants_binding(entry: dict, res, ask, sub: dict) -> bool:
        from app.core.config import get_settings

        return (
            get_settings().binding_use
            and res is None
            and ask is None
            and entry.get("kind") == "picked"
            and bool(sub["dynamic"])
            and bool(sub["dynamic"][-1].get("skip"))
            # 질문한 칸이 비공개(X)면 그 표의 답은 비공개 안내다: 다른 칸을 이어 더하지 않는다
            and sub["dynamic"][-1].get("flag") != "X"
        )

    async def with_binding(entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        from app.services.table_binding import binding

        tbl_id = entry["tbl_id"]
        forced = {int(k): v for k, v in (sub["dynamic"][-1].get("forced") or {}).items()}
        try:
            b = await run_in_threadpool(binding.bind, tbl_id, question, q_used, slots, forced)
            plan = await run_in_threadpool(binding.retry_plan, b, question, q_used)
        except Exception:
            logger.exception("잇기로 다시 계산할 칸 만들기 실패: %s", tbl_id)
            return None, None
        if plan is not None and only_counted_unit(b, entry.get("tbl_nm") or ""):
            # (12/01) 잇기가 이은 것이 표가 세는 대상의 합계 칸뿐이다 ('가구 수'의 '가구' →
            # '가구-계'). 무엇을 세는지 말했을 뿐 질문의 조건을 이은 것이 아니다: 이 칸으로 답하면
            # 조건을 버린 전체 값이 나간다. 규칙 칸 고르기와 같은 기준으로 칸 고르기 LLM 에 넘긴다
            sub["dynamic"][-1]["binding_skip"] = "세는 대상의 합계 칸만 이어짐"
            return None, None
        if plan is None:
            sub["dynamic"][-1]["binding_skip"] = (
                b.status if b.status != binding.BOUND else "연산 둘"
            )
            if (ask := binding.ask_of(b)) is not None:
                return await first_option(entry, q_used, sub, slots, notice, ask, "binding+first")
            if b.status == binding.PARTIAL:
                sub["_partial"] = (b, sub["dynamic"][-1])
            return None, None
        return await run_binding(entry, plan, q_used, sub, slots, notice, "binding")

    async def run_binding(entry, plan, q_used, sub, slots, notice, by):
        slots_b = {
            **slots,
            "cells_by_binding": True,
            "binding_multi": plan.multi,
            "binding_quiet": plan.quiet,
        }
        res, ask = await _try(
            entry["tbl_id"],
            entry.get("org_id"),
            question,
            plan.parsed,
            sub,
            plan.forced,
            slots_b,
            notice,
            sem,
        )
        sub["dynamic"][-1]["by"] = by
        sub["dynamic"][-1]["binding_plan"] = plan.to_dict()
        said_sex = q_used.get("sex")
        if res is not None and said_sex in ("남", "여") and plan.parsed.get("sex") != said_sex:
            res["parsed"] = {**(res.get("parsed") or {}), "sex": said_sex}
        return res, ask

    async def first_option(entry, q_used, sub, slots, notice, ask: Ask, by: str):
        """칸을 못 골랐을 때 되묻지 않는다: 첫 후보 칸으로 답하고 후보를 settled 에
        남긴다. 판정이 거절하면 repick(ask_session._repick_compute)이 나머지 후보를 하나씩 계산한다.
        표를 건너뛰면 정답 표를 두고 떠나는 것이라 그렇게도 하지 않는다"""
        if slots.get("table_chosen"):
            # 통계표를 찾던 질문이다: 아무 칸 값이나 내지 않고 고른 표를 안내한다
            sub["dynamic"][-1]["first_skip"] = f"고른 표의 {ask.dim_name}을 정하지 못함 → 표 안내"
            return None, None
        code, name = ask.options[0]
        names = " · ".join(n for _, n in ask.options[:MAX_ASK_OPTIONS])
        preset = [
            {
                "dim_no": ask.dim_no,
                "col": "item_id" if ask.dim_no == 0 else f"c{ask.dim_no}_id",
                "dim_name": ask.dim_name,
                "chosen": code,
                "options": [[c, n] for c, n in ask.options],
            }
        ]
        note = f"{ask.dim_name}의 '{names}' 중 {name}으로 답했습니다 (정하지 못함)"
        res, _ask = await _try(
            entry["tbl_id"],
            entry.get("org_id"),
            question,
            q_used,
            sub,
            {**ask.forced, ask.dim_no: code},
            {**slots, "preset_settled": preset},
            ". ".join(n for n in (notice, note) if n),
            sem,
        )
        sub["dynamic"][-1]["by"] = by
        sub["dynamic"][-1]["first_option"] = f"{ask.dim_name}: {name} (후보 {len(ask.options)})"
        return res, None  # 되묻기는 내지 않는다

    async def with_recell(entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        from app.core.config import get_settings
        from app.services.table_binding import binding, recell

        partial = sub.pop("_partial", None)
        if partial is None:
            return None, None
        b, step = partial
        # recell이 뜻으로도 잇지 못하면, 남은 조건이 모두 칸 고르기일 때 첫 후보로 답한다
        # (되묻지 않음)
        fallback = binding.ask_of(b, unsaid=True)

        async def no_recell():
            if fallback is None:
                return None, None
            return await first_option(entry, q_used, sub, slots, notice, fallback, "recell+first")

        if not get_settings().binding_recell:
            return await no_recell()
        left = _recell_budget.get()
        if left is None:
            left = [MAX_RECELL]
            _recell_budget.set(left)
        if left[0] <= 0:
            step["recell_skip"] = f"질문당 recell 상한({MAX_RECELL}회)"
            return await no_recell()
        left[0] -= 1
        try:
            fixed = await recell.fix(question, entry.get("tbl_nm"), b, u.get("topic"), step)
            plan = None
            if fixed is not None:
                plan = await run_in_threadpool(
                    binding.retry_plan, fixed.binding, question, q_used, True
                )
        except Exception:
            logger.exception("recell 실패: %s", entry["tbl_id"])
            return await no_recell()
        if plan is None:
            if fallback is not None:
                step["recell_skip"] = f"뜻으로도 잇지 못함 → 첫 후보 ({fallback.dim_name})"
            return await no_recell()
        notice = ". ".join(n for n in (notice, fixed.notice) if n) or None
        res, ask = await run_binding(entry, plan, q_used, sub, slots, notice, "binding+recell")
        return _mark_broader(res, fixed.broad), ask

    async def llm_then_binding(entry, q_used, sub, slots_llm, lines, picked):
        from app.services.table_binding import binding

        tbl_id = entry["tbl_id"]
        try:
            b = await run_in_threadpool(
                binding.bind, tbl_id, question, q_used, slots_llm, picked.forced
            )
            plan = await run_in_threadpool(binding.retry_plan, b, question, q_used)
        except Exception:
            logger.exception("칸 고르기 LLM 뒤 잇기 실패: %s", tbl_id)
            return None, None
        if plan is None:
            ask = binding.ask_of(b)
            if ask is not None:
                notice_llm = ". ".join(lines) or None
                return await first_option(
                    entry, q_used, sub, slots_llm, notice_llm, ask, "cell_llm+binding+first"
                )
            if sub["dynamic"]:
                sub["dynamic"][-1]["binding_skip"] = b.status
            return None, None
        slots_b = {
            **slots_llm,
            "cells_by_binding": True,
            "binding_multi": plan.multi,
            "binding_quiet": plan.quiet,
        }
        res, ask = await _try(
            tbl_id,
            entry.get("org_id"),
            question,
            plan.parsed,
            sub,
            plan.forced,
            slots_b,
            ". ".join(lines) or None,
            sem,
        )
        sub["dynamic"][-1]["by"] = "cell_llm+binding"
        sub["dynamic"][-1]["binding_plan"] = plan.to_dict()
        sub["dynamic"][-1]["read_as"] = [list(p) for p in picked.read_as]
        said_sex = q_used.get("sex")
        if res is not None and said_sex in ("남", "여") and plan.parsed.get("sex") != said_sex:
            res["parsed"] = {**(res.get("parsed") or {}), "sex": said_sex}
        return res, ask

    async def with_cell_llm(entry: dict, q_used: dict, sub: dict, slots: dict, notice):
        if budget[0] <= 0:
            if sub["dynamic"]:
                sub["dynamic"][-1]["cell_llm_skip"] = f"질문당 칸 고르기 LLM 상한({MAX_CELL_LLM}회)"
            return None, None
        tbl_id = entry["tbl_id"]
        try:
            dims, region_dim, _ = await run_in_threadpool(schema, tbl_id)
            groups = llm_groups(question, dims, region_dim)
        except Exception:
            logger.exception("칸 고르기 LLM에 보낼 칸 만들기 실패: %s", tbl_id)
            return None, None
        from app.core.config import get_settings

        if groups and get_settings().handoff_cell_llm:
            budget[0] -= 1
        picked = await cell_pick.choose(
            question, u, entry.get("tbl_nm"), groups, sub["dynamic"][-1]
        )
        if picked is None:
            return None, None
        if dropped := drop_unasked_picks(question, picked, groups, entry.get("tbl_nm") or ""):
            sub["dynamic"][-1]["cell_llm_dropped"] = dropped
        together = None
        if picked.together is not None:
            # 한 분류의 칸 여럿을 함께 골랐다 ('낮 인구가 밤 인구의 몇 배' → 주간 · 상주 인구):
            # 질문의 말이 견주기 · 더하기일 때만 그 칸들로 계산한다
            op = _multi_op(question)
            if op not in TOGETHER_OPS:
                sub["dynamic"][-1]["cell_llm_skip"] = "칸 여럿을 골랐는데 견주거나 더하는 말이 없음"
                return None, None
            together = (picked.together[0], list(picked.together[1]), op)
        preset: list[dict] = []
        first_notes: list[str] = []
        if slots.get("table_chosen") and any(len(g.cells) > 1 for g in picked.unsure):
            sub["dynamic"][-1]["cell_llm_skip"] = "고른 표의 칸을 정하지 못함 → 표 안내"
            return None, None
        if picked.unsure:
            # 칸 고르기 LLM 이 못 고른 분류: 묻지 않고 표도 버리지 않는다.
            # 합계로 채우면 비율의 분자까지 합계가 되어 100%가 되므로(통근 중 자가용) 합계가
            # 아니라 첫 후보 칸으로 답하고 후보를 settled 에 남긴다. 후보가 없는 분류면 건너뛴다
            cut = (sub["dynamic"][-1].get("cell_llm") or {}).get("result") == cell_pick.UNSURE_CUT
            if cut or any(not g.cells for g in picked.unsure):
                # 응답이 잘려 아무 정보도 없거나 후보가 없는 분류: 첫 후보를 고를 근거가 없다
                sub["dynamic"][-1]["cell_llm_skip"] = "정하지 못한 분류: " + ", ".join(
                    g.name for g in picked.unsure
                )
                return None, None
            for g in picked.unsure:
                code, name = g.cells[0]
                picked.forced[g.no] = code
                names = " · ".join(n for _, n in g.cells[:MAX_ASK_OPTIONS])
                preset.append(
                    {
                        "dim_no": g.no,
                        "col": "item_id" if g.no == 0 else f"c{g.no}_id",
                        "dim_name": g.name,
                        "chosen": code,
                        "options": [[c, n] for c, n in g.cells],
                    }
                )
                first_notes.append(f"{g.name}의 '{names}' 중 {name}으로 답했습니다 (정하지 못함)")
            sub["dynamic"][-1]["cell_llm_first"] = [g.name for g in picked.unsure]
        slots_llm = {
            **slots,
            "read_as": picked.read_as,
            "check_target": False,
            "cells_by_llm": True,
            **({"preset_settled": preset} if preset else {}),
            **({"binding_multi": together} if together else {}),
        }
        lines = [n for n in (notice, picked.notice(), *first_notes) if n]
        if get_settings().binding_use and together is None:
            res, ask = await llm_then_binding(entry, q_used, sub, slots_llm, lines, picked)
            if res is not None and res.get("status") == "ok":
                return res, ask
        res, ask = await _try(
            tbl_id,
            entry.get("org_id"),
            question,
            q_used,
            sub,
            picked.forced,
            slots_llm,
            ". ".join(lines) or None,
            sem,
        )
        sub["dynamic"][-1]["by"] = TOGETHER_BY if together else "cell_llm"
        sub["dynamic"][-1]["read_as"] = [list(p) for p in picked.read_as]
        return res, ask

    said_year = any(q.get(k) for k in ("year", "start_year", "end_year"))
    now_asked = bool(NOW_ASKED.search(question)) and not q.get("year")
    recent = None if said_year and not now_asked else await run_in_threadpool(_recent_floor)
    if recent and now_asked:
        recent += RECENT_YEARS - NOW_YEARS
    if recent and now_asked and not any((e.get("end_year") or 0) >= recent for e in entries):
        recent = None

    banded = bool(band.asked_words([question]) or band.parse_ask(question))

    async def attempt(entry: dict, exact: bool):
        sub: dict = {"dynamic": []}
        tbl_id = entry["tbl_id"]
        why = skip_reason(entry, exact, q, multi)
        if why == NO_CHECKS_SKIP and banded:
            # 질문의 구간 · 정의어('황혼이혼' = 동거기간 20년 이상)를 이 표의 칸으로 만들 수 있으면
            # 표 구조로 맞는 표다: 고른 표가 그 칸을 못 만들 때 이 표로 답한다 (확인한 조건 대신)
            if await run_in_threadpool(_band_on_table, tbl_id, question):
                why = None
        if why == NO_CHECKS_SKIP and await run_in_threadpool(_asked_in_items, tbl_id, question):
            why = None  # 고른 표가 사람 수만 셌거나 옛 조사면 물은 값이 항목인 이 표로 답한다
        if why:
            step = {"tbl_id": tbl_id, "kind": entry["kind"], "skip": why}
            if why != EXACT_SKIP:
                step["skip_kind"] = SKIP_TABLE if why == NO_CHECKS_SKIP else SKIP_CHECKS
            sub["dynamic"].append(step)
            return None, None, sub
        if recent and entry.get("end_year") and entry["end_year"] < recent:
            said = "지금을 물었는데" if now_asked else "연도를 말하지 않았는데"
            why = f"{said} {entry['end_year']}년까지인 표"
            sub["dynamic"].append(
                {
                    "tbl_id": tbl_id,
                    "kind": entry["kind"],
                    "skip": why,
                    "skip_kind": SKIP_TABLE,
                    OLD_SKIP: True,
                }
            )
            return None, None, sub
        if u.get("projection"):
            try:
                projection = await run_in_threadpool(is_projection, tbl_id)
            except Exception:
                projection = True
            if not projection:
                sub["dynamic"].append(
                    {
                        "tbl_id": tbl_id,
                        "skip": "장래 추계를 물었는데 추계 표가 아님",
                        "skip_kind": SKIP_TABLE,
                    }
                )
                return None, None, sub
        res, ask = await compute(entry, q, sub, llm=False)
        return res, ask, sub

    def merge(sub: dict) -> None:
        trace["dynamic"].extend(sub["dynamic"])
        if sub.get("fetched"):
            trace.setdefault("fetched", []).extend(sub["fetched"])

    def is_ok(res) -> bool:
        return bool(res) and res.get("status") == "ok"

    async def run_round(idx: list[int], exact: bool) -> list:
        with partial_table.shared_tables():
            outs = list(await asyncio.gather(*(attempt(entries[i], exact) for i in idx)))
            first_ok = next((k for k, (res, _, _) in enumerate(outs) if is_ok(res)), len(outs))
            for k in range(first_ok):
                res, ask, sub = outs[k]
                if not wants_llm(res, ask, sub):
                    continue
                slots, notice = context(entries[idx[k]])
                res, ask = await with_cell_llm(entries[idx[k]], q, sub, slots, notice)
                outs[k] = (res, ask, sub)
                if is_ok(res):
                    break
            if not any(is_ok(res) for res, _, _ in outs):
                for k, (_res, ask, sub) in enumerate(outs):
                    if ask is None and sub.get("_partial"):
                        slots, notice = context(entries[idx[k]])
                        got = await with_recell(entries[idx[k]], q, sub, slots, notice)
                        if got[0] is not None or got[1] is not None:
                            outs[k] = (got[0], got[1], sub)
                        break
        return outs

    async def repick_one(entry: dict) -> dict | None:
        """판정 고리 repick: 이 표 하나에서 칸만 다시 고른 답. 칸 잇기가 앞 답과 다른 칸으로
        계산하면 그 답, 아니면(못 이음 · 같은 칸 · 값 없음) 판정 지적을 넘겨 recell 1회.
        규칙 칸 고르기는 건너뛴다: 앞 답이 규칙으로 고른 칸이 틀렸다고 판정됐다"""
        from app.core.config import get_settings
        from app.services.table_binding import binding, recell

        hint = repick.get("hint") or {}
        wrong = str(hint.get("wrong") or "")
        record: dict = {"tbl_id": entry["tbl_id"]}
        trace["repick"] = record
        sub: dict = {"dynamic": []}
        slots, notice = context(entry)

        def fresh(res, by: str) -> bool:
            last = sub["dynamic"][-1] if sub["dynamic"] else {}
            if not is_ok(res) or not has_values(res.get("result") or {}):
                record[by] = (res or {}).get("status") or last.get("skip") or "못 함"
                return False
            if wrong and (cells := last.get("cells")):
                if cells == wrong:
                    record[by] = "앞 답과 같은 칸"
                    return False
            elif (same := repick.get("same")) and same(res.get("result")):
                record[by] = "앞 답과 같은 값"  # 칸 기록이 없을 때만 값으로 견준다
                return False
            record[by] = "ok"
            return True

        try:
            try:
                b = await run_in_threadpool(binding.bind, entry["tbl_id"], question, q, slots, {})
            except StatsTableMissing:
                # 큰 표는 첫 계산 때 칸만 받았고 그 범위가 끝났다: 한 번 받아 온 뒤 다시 잇는다
                await _try(
                    entry["tbl_id"], entry.get("org_id"), question, q, sub, {}, slots, notice, sem
                )
                b = await run_in_threadpool(binding.bind, entry["tbl_id"], question, q, slots, {})
            plan = await run_in_threadpool(binding.retry_plan, b, question, q)
        except Exception:
            logger.exception("repick 칸 잇기 실패: %s", entry["tbl_id"])
            record["binding"] = "잇기 실패"
            return None
        record["bound"] = b.status
        if plan is not None:
            res, _ = await run_binding(entry, plan, q, sub, slots, notice, "repick")
            if fresh(res, "binding"):
                merge(sub)
                return res
        else:
            record["binding"] = f"다시 계산할 칸 없음 ({b.status})"

        def ask_or_none() -> dict | None:
            """칸을 다시 고르지 못했다: 못 이은 조건이 모두 칸 고르기면 되묻기 (판정 고리가
            다른 행동도 실패하면 이 되묻기를 낸다. 고리 끝 경우 3), 아니면 None"""
            merge(sub)
            ask = binding.ask_of(b, unsaid=True)
            if ask is None:
                return None
            record["ask"] = ask.dim_name
            name = entry.get("tbl_nm") or entry["tbl_id"]
            return ask_answer(question, q, entry["tbl_id"], name, ask)

        if not repick.get("llm", True) or not get_settings().binding_recell:
            record["recell"] = "LLM 상한" if not repick.get("llm", True) else "꺼짐"
            return ask_or_none()
        step: dict = {}
        record["recell_log"] = step
        try:
            fixed = await recell.fix(question, entry.get("tbl_nm"), b, u.get("topic"), step, hint)
            plan = None
            if fixed is not None:
                plan = await run_in_threadpool(binding.retry_plan, fixed.binding, question, q, True)
        except Exception:
            logger.exception("repick recell 실패: %s", entry["tbl_id"])
            record["recell"] = "오류"
            return ask_or_none()
        if plan is None:
            record["recell"] = "뜻으로도 잇지 못함"
            return ask_or_none()
        notice = ". ".join(n for n in (notice, fixed.notice) if n) or None
        res, _ = await run_binding(entry, plan, q, sub, slots, notice, "repick+recell")
        res = _mark_broader(res, fixed.broad)
        merge(sub)
        return res if fresh(res, "recell") else None

    if repick is not None:
        entry = entries[0]
        trace["handoff"]["tried"] = 1
        with partial_table.shared_tables():
            res = await repick_one(entry)
        if is_ok(res):
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": "repick"}
        return res

    outcomes = await run_round(list(range(len(entries))), picked_exact)
    if picked_exact and not any(is_ok(res) or ask is not None for res, ask, _ in outcomes):
        again = [
            i
            for i, (_, _, sub) in enumerate(outcomes)
            if (sub["dynamic"] or [{}])[0].get("skip") == EXACT_SKIP
        ]
        for i, out in zip(again, await run_round(again, False), strict=True):
            if out[2]["dynamic"]:
                out[2]["dynamic"][0]["retry"] = "고른 표가 계산되지 않아 다시 계산"
            outcomes[i] = out
    for _, _, sub in outcomes:
        merge(sub)
    trace["handoff"]["tried"] = len(entries)
    for entry, (res, _, sub) in zip(entries, outcomes, strict=True):
        hidden = next((s for s in sub["dynamic"] if s.get("flag") == "X"), None)
        if hidden and not is_ok(res):
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            trace["handoff"]["suppressed"] = entry["tbl_id"]
            return await run_in_threadpool(_suppressed_from, q, entry["tbl_id"], hidden)
        if res is not None and res.get("status") == "ok":
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            last = sub["dynamic"][-1] if sub["dynamic"] else {}
            by_llm = last.get("by") == "cell_llm"
            forced = (last.get("forced") or {}) if by_llm else {}
            words = (last.get("read_as") or []) if by_llm else []
            if last.get("by") not in ("binding", "cell_llm+binding", TOGETHER_BY):
                await _remember(parsed, entry["tbl_id"], forced, res, words)
            return res
    for entry, (_, ask, _) in zip(entries, outcomes, strict=True):
        if ask is not None:
            name = entry.get("tbl_nm") or entry["tbl_id"]
            return ask_answer(question, q, entry["tbl_id"], name, ask)

    limited = next(
        (r for r, _, _ in outcomes if r and (r.get("result") or {}).get("population_limit")), None
    )
    if limited is not None and (multi or _population_swap(question, limited) is None):
        return limited

    if multi:
        for entry, (res, _, _) in zip(entries, outcomes, strict=True):
            if res is not None:
                trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
                return res
        return None

    # 최근 자료가 아니라서만 건너뛴 표: 다른 표로 답하지 못했으면 그 표의 마지막 해로 답하고
    # 첫 문장에 밝힌다 (반려동물처럼 한 해만 조사한 통계를 '지금' 물은 경우). 최근 표가 있으면
    # 그 표가 먼저 답했으니 여기까지 오지 않는다
    old = [
        i
        for i, (res, ask, sub) in enumerate(outcomes)
        if res is None and ask is None and any(s.get(OLD_SKIP) for s in sub["dynamic"])
    ]
    if old:
        recent = None  # attempt 가 보는 최근 기준을 푼다
        for i, out in zip(old, await run_round(old, False), strict=True):
            res, _, sub = out
            for step in sub["dynamic"]:
                step["retry"] = "최근 표로 답하지 못해 가장 최근 조사로 다시 계산"
            merge(sub)
            outcomes[i] = out
            if is_ok(res):
                entry = entries[i]
                trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
                swap = _latest_old_table(entry, now_asked, (q.get("asked") or {}).get("recent"))
                flow.add("대안 답변", "ok", f"{entry['tbl_id']} 연도 {swap.before} → {swap.after}")
                return substitute.mark_response(res, swap)

    async def run(entry: dict, q_alt: dict) -> dict | None:
        sub: dict = {"dynamic": []}
        res, _ = await compute(entry, q_alt, sub)
        for step in sub["dynamic"]:
            step["alternative"] = True
        merge(sub)
        return res

    computed = {e["tbl_id"]: res for e, (res, _, _) in zip(entries, outcomes, strict=True)}
    if (swapped := await _substituted(entries, q, run, trace, computed, question)) is not None:
        return swapped
    if limited is not None:
        return limited

    attempts = [
        {"entry": e, "res": res, "skip": (sub["dynamic"] or [{}])[0].get("skip")}
        for e, (res, _, sub) in zip(entries, outcomes, strict=True)
    ]
    try:
        offered = await alternative.offer(
            question, q, attempts, (picked or {}).get("tbl_nm"), run, trace
        )
    except Exception:
        logger.exception("대안 만들기 실패 → 표 안내")
        offered = None
    if offered is not None:
        return offered
    for entry, (res, _, _) in zip(entries, outcomes, strict=True):
        if res is not None:
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            return res
    return None


MAX_SUBSTITUTE = 3  # 대안 답변을 찾아볼 후보 표 수 (순위 순)


def _population_swap(question: str, res: dict | None) -> "substitute.Swap | None":
    """표가 일정 나이 이상만 집계해 막힌 비율. 질문이 모집단을 말하지 않았으면('… 중' · '전체' ·
    나이가 없음) 표가 집계하는 사람 안의 비율로 답하고 첫 문장에 밝힌다 ('출퇴근할 때 자가용 쓰는
    사람 비율' → 15세 이상 통근 인구 중). 모집단을 말했으면 그 모집단이 아니라 답변 불가로 둔다"""
    result = (res or {}).get("result") or {}
    limit = result.get("population_limit")
    if not limit or not PCT_ASK.search(question or ""):
        return None
    if (
        len(WITHIN.split(question, maxsplit=1)) == 2
        or WHOLE_POPULATION.search(question)
        or qa.resolved_ages(question)
    ):
        return None
    name = result.get("source") or "이 통계"
    lead = f"'{name}' 표는 {limit}만 집계해 {limit} 기준으로 답합니다."
    return substitute.Swap(
        "모집단", "전체", limit, {"population_ok": True}, lead, because="population_limit"
    )


def _band_mismatch_swap(q: dict, res: dict | None):
    """물은 조건 그대로 계산한 답이 구간 불일치면 가장 가까운 구간. 연령은 사전 경로와 같은 규칙,
    단위 있는 구간(체중 · 기간)은 계산이 고른 가장 가까운 칸 묶음 (band_cover)"""
    result = (res or {}).get("result") or {}
    if (res or {}).get("status") != "band_mismatch":
        return None
    if cover := result.get("band_cover"):
        return _band_swap(cover["asked"], cover["label"])
    if not result.get("available_band_ranges"):
        return None
    swap = substitute.band_swap(q, result)
    if swap is None or swap.before == swap.after:
        return None
    return swap


def _province_only(tbl_id: str) -> bool:
    """표의 지역이 시도 단위까지만 있는가"""
    try:
        return schema(tbl_id)[2] == "시도"
    except Exception:
        logger.exception("표의 지역 단위 확인 실패: %s", tbl_id)
        return False


def _age_bands(tbl_id: str) -> list[tuple[int, int | None]]:
    dims, region_dim, _ = schema(tbl_id)
    for d in dims:
        if d.no not in (0, region_dim) and d.is_age():
            return sorted(
                {b for n in d.codes.values() if (b := lookup.parse_age(n))}, key=lambda b: b[0]
            )
    return []


def _latest_old_table(entry: dict, now_asked: bool, recent: int | None) -> "substitute.Swap":
    """최근 자료가 없는 통계를 가장 최근 조사 해로 답한 대안 (연도 하나를 바꿈).
    recent: '최근 N년'을 물었으면 그 N (마지막 해까지의 N개 해로 답했다)"""
    end = entry["end_year"]
    name = entry.get("tbl_nm") or "이 통계"
    asked = "지금" if now_asked else "최신"
    used = f"{end}년까지의 {recent}년" if recent else f"가장 최근인 {end}년 값"
    lead = f"'{name}' 통계는 {end}년 자료까지만 있어 {used}으로 답합니다."
    return substitute.Swap("연도", asked, f"{end}년", {"year": end}, lead, because="old_table")


async def _substituted(
    entries: list[dict],
    q: dict,
    run,
    trace: dict,
    computed: dict | None = None,
    question: str = "",
) -> dict | None:
    """후보 표가 조건 하나(연령 구간 · 단위 있는 구간 · 지역 단위 · 나이 제한 모집단)만 못
    맞추면 그 조건을 가장 가까운 것으로 바꿔 계산한다 (대안 답변,
    docs/clarify_refusal_spec_2026-11-27.md). computed: 표마다 물은 조건 그대로 계산한 답 —
    검사는 통과했는데 계산이 구간 불일치(band_mismatch)로 끝난 표도 본다"""
    from app.core.config import get_settings

    if not get_settings().alternative_answer or q.get("substituted"):
        return None
    log: list[dict] = []
    # 계산해 보니 구간만 안 맞은 표가 먼저다: 다른 조건은 다 맞았으니 가장 가까운 대안이다
    # (순위 밖 후보라도 '30~33세'가 표의 '30-34세'로 바로 이어진다). 나머지는 원래 순위
    ordered = sorted(
        entries,
        key=lambda e: ((computed or {}).get(e["tbl_id"]) or {}).get("status") != "band_mismatch",
    )
    for entry in ordered[:MAX_SUBSTITUTE]:
        checks = entry.get("checks") or {}
        name = entry.get("tbl_nm") or ""
        swap = substitute.table_region_swap(q, checks, indicators.resolve_region, name)
        if swap is None and not checks and await run_in_threadpool(_province_only, entry["tbl_id"]):
            # 통계표 찾기가 조건을 확인하지 않은 후보(검토가 '주제 없음'이라 했지만 이유가 지역
            # 단위였다): 표가 시도까지만 있으면 시군구 질문은 지역 단위만 ✘로 본다
            no_level = {"region_level": False}
            swap = substitute.table_region_swap(q, no_level, indicators.resolve_region, name)
        age_items = substitute.age_band_items(checks)
        if swap is None and age_items:
            bands = await run_in_threadpool(_age_bands, entry["tbl_id"])
            swap = substitute.table_band_swap(q, checks, bands, name)
        computed_res = (computed or {}).get(entry["tbl_id"])
        if swap is None:
            swap = _population_swap(question, computed_res)
        if swap is None and (swap := _band_mismatch_swap(q, computed_res)):
            # 검사는 연령 ✔였는데 계산해 보니 표 구간과 안 맞음 ('23~27세' · 5세 구간 표).
            # 사전 경로처럼 표 경로도 가까운 구간으로 대안을 낸다
            age_items = [
                k.removeprefix("item:")
                for k in checks
                if k.startswith("item:") and substitute.is_age_item(k.removeprefix("item:"))
            ]
        if swap is None:
            continue
        fixed = {**entry, "checks": {**checks}}
        if swap.name == "연령":
            fixed["checks"].update((f"item:{item}", True) for item in age_items)
            fixed["swap_items"] = dict.fromkeys(age_items, swap.after)
        elif swap.name == "구간":
            # 단위 있는 구간: 계산이 고른 가장 가까운 칸 묶음으로, 그 조건을 말한 검색 항목은 새
            # 구간 이름으로 바꿔 칸 잇기에 넘긴다
            cover = computed_res["result"]["band_cover"]
            fixed["band_cover"] = {cover["dim_no"]: (cover["codes"], cover["label"])}
            asked = _unit_norm(cover["asked"].removesuffix(" 이내"))
            items = [k.removeprefix("item:") for k in checks if k.startswith("item:")]
            changed = [i for i in items if asked in _unit_norm(i)]
            fixed["checks"].update((f"item:{item}", True) for item in changed)
            fixed["swap_items"] = dict.fromkeys(changed, cover["label"])
        elif swap.name == "지역":
            fixed["checks"]["region_level"] = True
        before = len(trace.get("dynamic") or [])
        res = await run(fixed, {**q, **swap.change, "substituted": True})
        ok = bool(res) and res.get("status") == "ok"
        log.append({"tbl_id": entry["tbl_id"], "what": f"{swap.before} → {swap.after}", "ok": ok})
        hidden = next(
            (s for s in (trace.get("dynamic") or [])[before:] if s.get("flag") == "X"), None
        )
        if not ok and hidden and len(log) == 1:
            # (12/01) 조건을 바꿔 본 첫 표의 그 칸이 비공개(X)다: 순위가 낮은 표(다른 조사 ·
            # 옛 판)로 넘어가 대안 값을 내지 않고 비공개 안내로 끝낸다. 0b7932c 가 후보 계산 중의
            # 사전 대안을 끈 뒤, 1위 표의 가까운 구간이 X 인데 옛 총조사 표의 값으로 답하던 것
            trace["substitute"] = log
            trace.setdefault("handoff", {})["suppressed"] = entry["tbl_id"]
            flow.add(
                "대안 답변", "비공개", f"{entry['tbl_id']} {swap.before} → {swap.after} 칸이 X"
            )
            res = await run_in_threadpool(
                _suppressed_from, {**q, **swap.change}, entry["tbl_id"], hidden
            )
            return _swapped_before_suppressed(res, swap)
        if ok:
            trace["substitute"] = log
            trace.setdefault("handoff", {})["used"] = {
                "tbl_id": entry["tbl_id"],
                "kind": entry["kind"],
            }
            flow.add(
                "대안 답변", "ok", f"{entry['tbl_id']} {swap.name} {swap.before} → {swap.after}"
            )
            return substitute.mark_response(res, swap)
    if log:
        trace["substitute"] = log
        flow.add("대안 답변", "실패", "; ".join(f"{x['tbl_id']} {x['what']}" for x in log)[:200])
    return None


AGE_LIMIT = re.compile(r"(\d+)\s*세\s*이상")
WHOLE_POPULATION = re.compile(
    r"전\s*연령|모든\s*연령|연령\s*(?:제한|구분)\s*없이"
    r"|\b전체\b(?!\s*(?:기간|연도|시점|지역|시도|시군구))"
)


def _checks_population(question: str, kind: str | None) -> bool:
    return kind == "composition" or bool(
        PCT_ASK.search(question) or WHOLE_POPULATION.search(question)
    )


def age_limit(tbl_nm: str, question: str, kind: str | None = None) -> str | None:
    if not _checks_population(question, kind):
        return None
    m = AGE_LIMIT.search(tbl_nm or "")
    if m is None:
        return None
    scope = WITHIN.split(question, maxsplit=1)
    population = scope[0] if len(scope) == 2 else "" if PCT_ASK.search(question) else question
    if bands := qa.resolved_ages(population):
        return None if all(lo >= int(m[1]) for lo, _ in bands) else m[0]
    # 연령을 말하지 않았으면: 모집단이 표가 집계하는 대상 그 자체인지
    return None if _table_population(population, tbl_nm) else m[0]


def counts_below_age(tbl_id: str, limit: str) -> bool:
    """표 이름은 '고령자(65세이상) 가구'여도 칸에 '65세미만' · '65세이상 없음'이 있으면 그 나이
    아래까지 센 표다 (일반가구_계 · 가구원 65세이상 없음): 이름만 보고 모집단이 다르다고
    막지 않는다"""
    if not (m := AGE_LIMIT.search(limit)):
        return False
    try:
        dims, region_dim, _ = schema(tbl_id)
    except Exception:
        logger.exception("연령 제한 표의 칸 확인 실패: %s", tbl_id)
        return False
    below = (f"{m[1]}세미만", f"{m[1]}세이상없음")
    return any(
        any(b in _norm(name) for b in below)
        for d in dims
        if d.no != region_dim
        for name in d.codes.values()
    )


POPULATION_GENERIC = {"인구", "사람", "사람들", "가구", "주민", "전체", "세대", "국민", "우리나라"}


def _table_population(population: str, tbl_nm: str) -> bool:
    """'통근·통학 인구 중'처럼 모집단을 말한 낱말이 모두 표 이름에 있으면 그 표가 집계하는
    모집단 자체다 (통근 · 통학 인구는 12세 이상으로 정의). 일반 말('1인 가구', '전체 인구')이나
    지역만 남으면 아니다: 표의 연령 제한이 질문의 모집단을 줄인다.
    표 이름에는 낱말 그대로 있어야 한다: '외국인 중'은 '외국인주민' 표, '여성 인구 중'은
    '여성인구(15세이상)' 표의 모집단이 아니다"""
    try:
        places = {_norm(p) for p in indicators.find_regions(population)}
    except Exception:
        places = set()
    words = []
    for token in re.findall(r"[가-힣]+", population):
        w = _norm(JOSA_TAIL.sub("", token))
        if len(w) >= 2 and w not in POPULATION_GENERIC and w not in places:
            words.append(w)
    return bool(words) and all(_as_word(w, tbl_nm) for w in words)


async def answer_choice(question: str, context: dict, code: str, trace: dict) -> dict | None:
    forced = {**{int(k): v for k, v in (context.get("forced") or {}).items()}}
    forced[int(context["dim_no"])] = code
    parsed = context.get("parsed") or {}
    tbl_id = context["tbl_id"]
    trace.setdefault("dynamic", [])
    res, ask = await _try(tbl_id, None, question, parsed, trace, forced)
    if res is None and ask is None:
        res, ask = await _choice_by_binding(question, parsed, tbl_id, forced, trace)
    if res is None and ask is not None:
        return ask_answer(question, parsed, tbl_id, context.get("tbl_nm") or tbl_id, ask, forced)
    if res is not None:
        await _remember(parsed, tbl_id, {}, res)
    return res


async def _choice_by_binding(question: str, parsed: dict, tbl_id: str, forced: dict, trace: dict):
    """칸잇기가 낸 되묻기는 규칙이 못 고른 표다. 고른 칸을 고정하고 칸잇기로 한 번 더 계산."""
    from app.core.config import get_settings
    from app.services.table_binding import binding

    if not get_settings().binding_use:
        return None, None
    try:
        b = await run_in_threadpool(binding.bind, tbl_id, question, parsed, None, forced)
        plan = await run_in_threadpool(binding.retry_plan, b, question, parsed)
    except Exception:
        logger.exception("되묻기 답을 잇기로 계산 실패: %s", tbl_id)
        return None, None
    if plan is None:
        return None, binding.ask_of(b, unsaid=True)
    slots = {"cells_by_binding": True, "binding_multi": plan.multi, "binding_quiet": plan.quiet}
    res, ask = await _try(tbl_id, None, question, plan.parsed, trace, plan.forced, slots)
    trace["dynamic"][-1]["by"] = "binding"
    return res, ask


async def cached_answer(question: str, parsed: dict, trace: dict) -> dict | None:
    from app.core.config import get_settings

    if not get_settings().plan_cache:
        return None
    try:
        found = await run_in_threadpool(plan_cache.key_of, parsed)
        plans = await plan_cache.find(found[0]) if found else []
    except Exception:
        logger.exception("계산 방법 캐시 읽기 실패")
        return None
    trace["plan_cache"] = "miss" if found else "skip"
    if not plans:
        flow.add("계산 방법 캐시", "없음" if found else "건너뜀", (found or ["", ""])[1])
    steps = trace.setdefault("dynamic", [])
    for plan in plans:
        saved = {int(k): v for k, v in (plan.get("forced") or {}).items()}
        forced = saved
        if saved:
            try:
                dims, region_dim, _ = await run_in_threadpool(schema, plan["tbl_id"])
            except Exception:
                logger.exception("캐시한 표의 칸 목록 읽기 실패: %s", plan["tbl_id"])
                continue
            forced = reusable_forced(question, saved, plan.get("words") or [], dims, region_dim)
        res, ask = await _try(plan["tbl_id"], None, question, parsed, trace, forced)
        step = steps[-1]
        if dropped := {k: v for k, v in saved.items() if k not in forced}:
            step["cache_dropped"] = dropped
        if step.get("flag") == "X":
            res = await run_in_threadpool(_suppressed_from, parsed, plan["tbl_id"], step)
            res["trace"] = trace
        elif res is not None and res.get("status") != "ok":
            step.setdefault("skip", f"캐시한 표로 답하지 못함 ({res.get('status')})")
            continue
        if res is None and ask is not None:
            res = ask_answer(question, parsed, plan["tbl_id"], plan["tbl_id"], ask, forced)
        if res is not None:
            trace["plan_cache"] = {"hit": plan["id"], "tbl_id": plan["tbl_id"]}
            used = f"전에 계산한 표 {plan['tbl_id']} (통계표 찾기 건너뜀)"
            flow.add("계산 방법 캐시", "씀", used)
            res.setdefault("trace", trace)
            return res
    return None


def reusable_forced(
    question: str, forced: dict[int, str], words, dims: list[Dim], region_dim: int | None
) -> dict[int, str]:
    by_no = {d.no: d for d in dims}
    hits = _drop_region_words(question, _text_hits(question, dims, {region_dim}), dims, region_dim)
    q = _norm(question)
    out = {}
    for no, code in forced.items():
        d = by_no.get(no)
        if d is None or code not in d.codes:
            continue
        if _place_cell_unasked(question, d, code, region_dim):
            continue
        said = hits.get(no) or []
        if said and code not in said:
            continue
        name = _norm(d.codes[code])
        grounded = any(
            len(_norm(a)) >= 2 and _norm(a) in q and _norm(b) in name for a, b in words or []
        )
        if code in (d.total(), d.default()) or code in said or grounded:
            out[no] = code
    return out


async def _remember(parsed: dict, tbl_id: str, forced: dict, res: dict, words=()) -> None:
    """계산 방법을 바로 저장하지 않고 답 판정이 통과할 때까지 보류한다.

    status=ok 은 표에서 숫자를 계산했다는 뜻일 뿐, 질문한 지표·조건을 맞게 골랐다는 뜻은 아니다.
    바로 저장하면 답 판정이 틀렸다고 찾아낸 표·칸도 다음 질문에서 재사용된다.
    """
    spec = (res.get("parsed") or {}).get("dynamic_spec")
    from app.core.config import get_settings

    if res.get("status") != "ok" or not spec or not get_settings().plan_cache:
        return
    try:
        found = await run_in_threadpool(plan_cache.key_of, parsed)
        if found:
            trace = res.setdefault("trace", {})
            candidates = trace.setdefault("plan_cache_candidates", [])
            candidate = {
                "key": found[0],
                "term": found[1],
                "tbl_id": tbl_id,
                "forced": dict(forced or {}),
                "spec": dict(spec),
                "words": list(words or []),
            }
            if candidate not in candidates:
                candidates.append(candidate)
    except Exception:
        logger.exception("계산 방법 캐시 후보 만들기 실패")


async def finish_plan_cache(res: dict, verdict: str | None) -> None:
    """최종 답 판정에 따라 보류한 계산 방법을 저장하거나, 틀린 캐시 항목을 폐기한다.

    verdict=None 은 판정 불가/미실행: 새 항목은 저장하지 않고 기존 검증 항목도 유지한다.
    """
    trace = res.get("trace") or {}
    candidates = trace.pop("plan_cache_candidates", [])
    hit = trace.get("plan_cache")
    hit_id = hit.get("hit") if isinstance(hit, dict) else None
    if verdict not in ("ok", "retry", "refuse"):
        return
    from app.core.config import get_settings

    if not get_settings().plan_cache:
        return
    try:
        if verdict == "ok":
            if hit_id is not None:
                await plan_cache.used(hit_id)
            for candidate in candidates:
                await plan_cache.save(**candidate)
                flow.add(
                    "계산 방법 캐시",
                    "답 판정 통과 후 저장",
                    f"{candidate['tbl_id']} · {candidate['term']}",
                )
        elif hit_id is not None:
            # 판정기가 캐시 경로의 답을 틀렸다고 판단했다. 저장 경로 자체를 지워 다음번에
            # 같은 잘못된 표·칸을 다시 내지 않게 하고, 일반 표 검색/재계획으로 보낸다.
            removed = await plan_cache.drop(hit_id)
            flow.add(
                "계산 방법 캐시",
                "판정 불통과 항목 폐기",
                f"항목 {hit_id} · 삭제 {'완료' if removed else '이미 없음'}",
            )
    except Exception:
        logger.exception("답 판정 뒤 계산 방법 캐시 정리 실패")


async def _try(
    tbl_id, org_id, question, parsed, trace, forced, slots=None, notice=None, fetch_sem=None
):
    res, ask = await _try_once(
        tbl_id, org_id, question, parsed, trace, forced, slots, notice, fetch_sem
    )
    step = (trace.get("dynamic") or [{}])[-1]
    if res is not None:
        outcome = res.get("status")
    else:
        outcome = "되묻기" if ask is not None else "못 함"
    if (slots or {}).get("cells_by_llm") and not (slots or {}).get("cells_by_binding"):
        how = "칸 고르기 LLM"
    elif (slots or {}).get("cells_by_binding"):
        how = "칸 고르기 LLM + 잇기" if (slots or {}).get("cells_by_llm") else "잇기"
    else:
        how = "규칙"
    parts = [tbl_id, f"칸={step['cells']} ({how})" if step.get("cells") else ""]
    if got := step.get("partial"):
        parts.append(f"칸만 바로 받음 (요청 {got['requests']}번)")
    if changed := step.get("band_changed"):
        parts.append(f"구간 {changed}")
    parts.append(step.get("skip") or "")
    flow.add("표 칸으로 계산", outcome, " · ".join(p for p in parts if p))
    return res, ask


async def _try_once(
    tbl_id, org_id, question, parsed, trace, forced, slots=None, notice=None, fetch_sem=None
):
    step = {"tbl_id": tbl_id, **({"forced": forced} if forced else {})}
    trace["dynamic"].append(step)
    kind = parsed.get("type")
    # population_ok: 표의 나이 제한을 밝히고 그 모집단으로 답하는 대안 답변 (_population_swap)
    if not parsed.get("population_ok") and _checks_population(question, kind):
        tbl_nm = (slots or {}).get("table_name")
        if not tbl_nm:
            try:
                tbl_nm = (await run_in_threadpool(lookup._table, tbl_id))["tbl_nm"]
            except Exception:
                tbl_nm = ""
        if (limit := age_limit(tbl_nm, question, kind)) and not await run_in_threadpool(
            counts_below_age, tbl_id, limit
        ):
            step["skip"] = f"{limit}만 집계해 질문의 모집단과 다름"
            step["skip_kind"] = SKIP_TABLE
            return population_limit_answer(parsed, tbl_id, org_id, tbl_nm, limit), None
    extra = {"fetch_sem": fetch_sem} if fetch_sem is not None else {}
    table_sex = (slots or {}).get("table_sex")
    if table_sex and parsed.get("sex") == table_sex:
        parsed = {**parsed, "sex": None}  # 표가 이미 그 성별만 세었다: 칸에서 찾지 않는다
    target = (slots or {}).get("table_target")
    if await run_in_threadpool(_unasked_area, question, parsed, slots):
        step["skip"] = f"지역을 말하지 않았는데 '{target}'만 담은 통계표"
        step["skip_kind"] = SKIP_TABLE
        return None, None
    if not parsed.get("regions") and (
        region := await run_in_threadpool(only_region, tbl_id, target)
    ):
        parsed = {**parsed, "regions": [region]}
    spec, why = await _build(tbl_id, org_id, question, parsed, step, forced, slots, **extra)
    band_changed = None
    if spec is not None:
        # 고른 칸(규칙 · 칸 고르기 LLM · 잇기)이 질문의 단위 있는 구간 조건과 맞는지 한 곳에서 본다
        try:
            fit = await run_in_threadpool(band_fit, question, tbl_id, spec)
        except Exception:
            logger.exception("구간 조건 확인 실패: %s", tbl_id)
            fit = None
        if isinstance(fit, substitute.Swap):
            band_changed = fit
        elif fit is not None:
            spec, why = None, fit
    if isinstance(why, BandMiss):
        step["skip"] = str(why)
        return await run_in_threadpool(band_answer, parsed, tbl_id, why), None
    if spec is None:
        step["skip"] = str(why)
        step["skip_kind"] = SKIP_CELLS
        return None, why if isinstance(why, Ask) else None
    step["cells"] = spec["cells"]
    if (nc := spec.pop("name_cells", None)) and spec.get("name") == nc["rule"]:
        # 이름이 그사이 비율 · 구성비 이름으로 바뀌지 않았을 때만
        region = (parsed.get("regions") or [None])[0]
        spec["name"] = await cell_name.name(
            nc["table"], spec["cells"], nc["axis"], nc["unit"], nc["rule"], region
        )
        if spec["name"] != nc["rule"]:
            step["named"] = {"rule": nc["rule"], "llm": spec["name"]}
    if spec.get("ignore_ages") and notice:
        notice = AGE_NOTICE.sub("", notice).strip(" .") or None  # 연령 칸 없는 표라 연령을 뺐다
    if band_changed and notice:
        # 바꾼 구간은 첫 문장이 밝힌다: 표 찾기의 '그 조건을 충족하지 않습니다' 안내는 뺀다
        kept = [s for s in notice.split(". ") if band_changed.before not in s]
        notice = ". ".join(kept) or None
    notice = table_notice(notice, bool(spec.get("couple")))
    if notice and (notice := notice.strip(" .")):
        spec["note"] = f"{spec['note'].rstrip(' .')}. {notice}"
    if area := await run_in_threadpool(search.table_area, (slots or {}).get("table_target")):
        spec["area"] = area
    if spec.get("parts_op"):
        res = await run_in_threadpool(parts_answer, parsed, spec, question)
        # parts_answer 는 독립 실행도 되도록 빈 trace 를 돌려준다. 요청 처리 중에는 빈 trace 로
        # 덮지 말고, 질문 해석 · 캐시 후보 · LLM 기록이 담긴 현재 요청 trace 를 연결한다.
        res["trace"] = trace
        step["status"] = res["status"]
        if res["status"] == "ok":
            return _band_marked(res, band_changed, step), None
        step["skip"] = res.get("answer", "")[:60]
        step["skip_kind"] = SKIP_MISSING if res["status"] == "missing_data" else SKIP_CELLS
        if (got := res.get("result") or {}).get("suppressed"):
            # 칸 여럿 중 비공개(X) 칸이 있어 값을 못 냄: 칸 하나가 X 일 때처럼 비공개 안내로 끝낸다
            step["flag"] = "X"
            step["hidden_cells"] = got.get("hidden_cells")
            if got.get("visible"):
                step["wider"] = "공표된 칸의 값: " + ", ".join(got["visible"]) + "."
            if got.get("reason"):
                step["x_reason"] = got["reason"]
        return None, None
    spec = await with_sex_tables(spec, tbl_id)
    if table_sex:
        spec, parsed = _one_sex_table(spec, table_sex), {**parsed, "sex": table_sex}
    flags: list = []
    flag_scope = lookup.EMPTY_FLAGS.set(flags)
    try:
        res = await qa.answer(_with_spec(parsed, spec), trace, question)
    finally:
        lookup.EMPTY_FLAGS.reset(flag_scope)
    step["status"] = res["status"]
    if spec.get("settled") and res.get("result"):
        res["result"]["settled"] = spec["settled"]  # 판정 요약 · 후보 칸 다시 계산이 읽는다
    if spec.get("age_cells") and res.get("result"):
        for part in [res["result"], *(res["result"].get("split") or [])]:
            part.setdefault("age_cells", spec["age_cells"])
    if res["status"] == "ok" and not has_values(res.get("result") or {}):
        step["skip"] = "값이 없음 (비공개·결측)"
        step["skip_kind"] = SKIP_MISSING
        # 값 없는 칸이 모두 비공개일 때만 (lookup._empty_marks: 없는 행 · 표시 없는 빈 칸은 None).
        # X 칸과 그냥 빈 칸이 섞이면 비공개 안내를 내지 않는다 (qa._suppressed 와 같은 규칙)
        if flags and all(f == "X" for f in flags):
            step["flag"] = "X"
            try:
                step["wider"] = await run_in_threadpool(wider_text, parsed, spec) or None
            except Exception:
                logger.exception("비공개 칸의 더 넓은 구분 값 읽기 실패: %s", tbl_id)
        return None, None
    if res["status"] == "ok":
        return _band_marked(res, band_changed, step), None
    if res["status"] in ("out_of_range", "band_mismatch"):
        return res, None
    return None, None


def _band_marked(res: dict, swap: "substitute.Swap | None", step: dict) -> dict:
    """질문의 구간과 다른 칸으로 계산했으면 바꾼 조건을 첫 문장에 밝힌다 (대안 답변)"""
    if swap is None:
        return res
    step["band_changed"] = f"{swap.before} → {swap.after}"
    return substitute.mark_response(res, swap)


TOP_N = re.compile(r"(?:top|상위)\s*(\d+)|(\d+)\s*(?:위|개|가지)까지", re.I)


def _set_code(spec: dict, col: str, code: str) -> dict:
    src = dict(spec["sources"][0])
    if col == "item_id":
        src["item_id"] = code
        if any("item_id" in over for over in (src.get("by_sex") or {}).values()):
            src.pop("by_sex")
    else:
        src["filters"] = {**(src.get("filters") or {}), col: code}
    return {**spec, "sources": [src]}


def _decimals(v) -> int:
    text = repr(v)
    return (
        len(text.split(".")[1]) if isinstance(v, float) and "." in text and "e" not in text else 0
    )


SPOUSE_WORD = re.compile(r"배우자")
SPOUSE_SIDE = re.compile(r"(?:외국인\s*)?(아내|남편)")


def _spouse_side(question: str, dim_name: str) -> dict | None:
    """'배우자'를 물었는데 표가 아내 · 남편 한쪽 기준일 때 (DT_1B85B21 외국인 아내의 국적별 이혼):
    그 쪽으로 답했다는 바꾼 조건. 질문이 아내 · 남편을 직접 말했거나 한쪽 표가 아니면 None"""
    if not SPOUSE_WORD.search(question) or SPOUSE_SIDE.search(question):
        return None
    if not (m := SPOUSE_SIDE.search(dim_name)):
        return None
    side = m[0].replace(" ", "")
    side = side.replace("외국인", "외국인 ") if side.startswith("외국인") else side
    other = side.replace(m[1], "남편" if m[1] == "아내" else "아내")
    return {
        "name": "배우자",
        "from": "배우자 (아내 · 남편)",
        "to": side,
        "others": [],
        "applied": {},
        "because": "one_side_table",
        "lead": f"이 통계표는 {side} 기준이라 {dim_name}로 답합니다. "
        f"{other} 기준은 따로 물어 주세요.",
    }


MAX_YEARS_BACK = 3


def _latest_filled_year(
    spec: dict, op: dict, region: str | indicators.RegionSet, sex: str, last: int
) -> int:
    """연도를 말하지 않은 칸 비교 · 합: 표의 마지막 해에 고른 칸 값이 아직 없으면(같은 표의 다른
    항목만 먼저 공표됨) 고른 칸 모두에 값이 있는 가장 최근 해. 없으면 마지막 해 그대로"""
    for y in range(last, last - MAX_YEARS_BACK - 1, -1):
        got = [lookup.value(_set_code(spec, op["col"], c), region, y, sex) for c in op["codes"]]
        if any(r.get("status") != "ok" for r in got):
            return last
        if all(r.get("value") is not None for r in got):
            return y
    return last


def survey_by_sex(spec: dict | None) -> bool:
    """조사 문항의 응답 비율을 남 · 여로도 낼 수 있는 계산 방법인가"""
    return bool(
        spec
        and (spec.get("parts_op") or {}).get("survey")
        and {"남", "여"} <= set(spec["sources"][0].get("by_sex") or {})
    )


def _survey_sexes(parsed: dict, spec: dict) -> dict:
    """조사 문항의 남녀 응답 비율을 나란히. 한쪽이라도 값이 없으면 그 결과를 그대로 돌려준다"""
    both = []
    for sex in ("남", "여"):
        one = parts_answer({**parsed, "sex": sex, "split_sex": False}, spec, "")
        if one["status"] != "ok":
            return one
        both.append(one["result"])
    unit, names = both[0]["unit"], ("남성", "여성")
    value = [{c["label"]: c["value"] for c in r["categories"]} for r in both]
    labels = [c["label"] for c in both[0]["categories"] if c["label"] in value[1]]

    def shown(x, u=unit):
        return "자료 없음" if x is None else qa._val(x, u)

    tops = [max((v, k) for k, v in one.items() if v is not None) for one in value]
    said = ", ".join(f"{n}은 '{k}'({shown(v)})" for n, (v, k) in zip(names, tops, strict=True))
    lines = [f"- {k}: 남성 {shown(value[0][k])}, 여성 {shown(value[1][k])}" for k in labels]
    for (label, men, u), (_, women, _) in zip(both[0]["aside"], both[1]["aside"], strict=False):
        lines.append(f"- {label}: 남성 {shown(men, u)}, 여성 {shown(women, u)}")
    result = {
        **{k: v for k, v in both[0].items() if k not in ("sex", "aside", "source_cell")},
        "categories": [
            {"label": k, "value": None, "values": [v[k] for v in value]} for k in labels
        ],
    }
    result["parts_op"] = {**result["parts_op"], "sexes": list(names)}
    tail = [f"※ {spec['note']}"] if spec.get("note") else []
    tail += [f"출처: {result['source']} ({result['basis']})", f"통계표: {result['url']}"]
    text = f"{result['year']}년 '{spec['name']}'에서 응답 비율이 가장 높은 것은 {said}입니다."
    return {
        "status": "ok",
        "answer": "\n".join([text, "", *lines, *tail]),
        "parsed": {**parsed, "sex": "계", "dynamic_spec": spec, "indicator": spec["name"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def parts_answer(parsed: dict, spec: dict, question: str) -> dict:
    regions = parsed.get("regions") or []
    if len(regions) < 2 or spec["parts_op"]["op"] not in ("sum", "compare"):
        return _parts_answer_one(parsed, spec, question)
    if parsed.get("type") == "trend" or parsed.get("pairs"):
        why = "연도와 지역을 함께 나눈 항목 합계·비교는 이 표에서 바로 계산할 수 없습니다."
        return {"status": "unsupported", "answer": why, "result": {"status": "unsupported"}}
    if parsed.get("aggregate") == "sum":
        name = parsed.get("group") or " + ".join(regions)
        return _parts_answer_one(parsed, spec, question, indicators.RegionSet(name, tuple(regions)))
    results = [
        (region, _parts_answer_one({**parsed, "regions": [region]}, spec, question))
        for region in regions
    ]
    return _parts_by_region(results, parsed, spec)


def _parts_by_region(results: list, parsed: dict, spec: dict) -> dict:
    done = [(region, answer) for region, answer in results if answer["status"] == "ok"]
    if not done:
        return results[0][1]
    first = done[0][1]["result"]
    parts = [answer["result"] for _, answer in done]
    unit = first.get("unit") or ""
    name = first.get("indicator") or spec["name"]
    summed = spec["parts_op"]["op"] == "sum"
    labels = (first.get("parts_op") or {}).get("labels") or []
    if summed and not spec["parts_op"].get("word") and len(labels) > 1:
        name = f"{'·'.join(labels)} {name}"
    periods = {
        tuple((part.get("parts_op") or {}).get("years") or [part.get("year")]) for part in parts
    }
    period = next(iter(periods)) if len(periods) == 1 else ()
    when = (
        f"{period[0]}~{period[-1]}년 " if len(period) > 1 else f"{period[0]}년 " if period else ""
    )
    pairs = [
        (part.get("region") or region, part.get("value"))
        for (region, _), part in zip(done, parts, strict=True)
    ]
    if summed and period and all(value is not None for _, value in pairs):
        listed = ", ".join(f"{region} {qa._val(value, unit)}" for region, value in pairs)
        lead = f"{when}지역별 {name}: {listed}입니다."
        if len(pairs) == 2:
            (high, highest), (low, lowest) = sorted(pairs, key=lambda item: -item[1])
            if highest == lowest:
                lead += " 두 지역의 값이 같습니다."
            else:
                gap = round(highest - lowest, max(_decimals(highest), _decimals(lowest)))
                times = f" ({round(highest / lowest, 2)}배)" if lowest > 0 else ""
                lead += f" {qa._josa(high, '이가')} {low}보다 {qa._val(gap, unit)} 많습니다{times}."
    else:
        lead = f"{when}지역별 {name} 결과입니다."
    if missing := [region for region, answer in results if answer["status"] != "ok"]:
        lead += f" {qa._josa(', '.join(missing), '은는')} 요청한 값을 계산하지 못했습니다."
    blocks, footers = [], []
    for region, answer in done:
        lines = answer["answer"].splitlines()
        footers.extend(line for line in lines if line.startswith(("출처:", "통계표:")))
        body = [line for line in lines if line and not line.startswith(("출처:", "통계표:"))]
        blocks.append("\n".join([f"[{region}]", *body]))
    result = qa._combine(parts, by="region")
    result.update(indicator=first.get("indicator"), unit=unit, method="dynamic")
    return {
        "status": "ok",
        "answer": "\n\n".join([lead, *blocks, "\n".join(dict.fromkeys(footers))]).strip(),
        "parsed": {**done[0][1]["parsed"], "regions": parsed["regions"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def _parts_answer_one(
    parsed: dict, spec: dict, question: str, region: str | indicators.RegionSet | None = None
) -> dict:
    op = spec["parts_op"]
    if op["op"] == "share":
        return _share_answer(parsed, spec, question)
    both = parsed.get("split_sex") or qa.slots.BOTH_SEX.search(question)
    if both and survey_by_sex(spec):
        return _survey_sexes({**parsed, "split_sex": True}, spec)
    region = region or (parsed.get("regions") or ["전국"])[0]
    year = parsed.get("year") or lookup._years(spec["sources"][0])[1]
    sex = parsed.get("sex") or "계"
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if op["op"] == "list" and (len(parsed.get("regions") or []) > 1 or (y0 and y1 and y0 < y1)):
        # 분류별 목록은 지역 하나 · 한 해만 센다. 지역 여럿 · 여러 해를 물었는데 첫 지역 · 한 해로
        # 말없이 답하지 않고 이 경로를 넘긴다 (#291 리뷰: 2020~2022년 서울 · 부산이 서울 2025년으로)
        why = "분류별 목록은 지역 하나 · 한 해만 계산함"
        return {"status": "unsupported", "answer": why, "result": {"status": "unsupported"}}
    years = list(range(y0, y1 + 1)) if op["op"] == "sum" and y0 and y1 and y0 < y1 else [year]
    filled_note = ""
    if not parsed.get("year") and len(years) == 1 and op["op"] in ("compare", "sum"):
        filled = _latest_filled_year(spec, op, region, sex, year)
        if filled != year:
            filled_note = f"{year}년 값이 아직 없는 칸이 있어 {filled}년 값으로 계산했습니다"
            year, years = filled, [filled]
    rows, first = [], None
    code_of: dict[int, str] = {}  # 줄 → 칸 코드 (순위에서 묶음 합계를 표 전체로 다시 확인할 때)
    cells = []  # 계산에 쓴 칸 (lookup 의 source_cell): 지표끼리 같은 칸으로 계산했는지 견준다
    outer = lookup.EMPTY_FLAGS.get()
    for code, label in zip(op["codes"], op["labels"], strict=True):
        total_of_code = 0
        hidden = False
        for y in years:
            # 칸마다 값 없는 까닭(비공개 X)을 따로 모은다: 어느 칸이 비공개인지 답에 밝힌다
            marks: list = []
            token = lookup.EMPTY_FLAGS.set(marks)
            try:
                r = lookup.value(_set_code(spec, op["col"], code), region, y, sex)
            finally:
                lookup.EMPTY_FLAGS.reset(token)
            if outer is not None:
                outer += marks
            if r.get("status") != "ok" and op["op"] in ("rank", "list"):
                total_of_code = None
                break
            if r.get("status") != "ok":
                return {"status": r.get("status"), "answer": r.get("reason") or "", "result": r}
            first = first or r
            cells.append(r.get("source_cell"))
            if r.get("value") is None:
                total_of_code = None
                hidden = bool(marks) and all(m == lookup.HIDDEN for m in marks)
                break
            total_of_code += r["value"]
        rows.append(
            {"label": label, "value": total_of_code, **({"hidden": True} if hidden else {})}
        )
        code_of[id(rows[-1])] = code
    # 표에 이름이 같은 칸이 둘 있고 한쪽만 값이 있으면 빈 쪽을 뺀다 (DT_1B85B21 '몽골' 1928 · 1929:
    # "몽골: 자료 없음"과 "몽골: 54건"이 함께 나갔다, 11/30 S-40)
    filled = {x["label"] for x in rows if x["value"] is not None}
    rows = [x for x in rows if x["value"] is not None or x["label"] not in filled]
    if first is None:
        return {"status": "missing_data", "answer": "", "result": {"status": "missing_data"}}
    if spec.get("area") and first.get("region") == "전국":
        first = {**first, "region": spec["area"]}
    unit, name = first.get("unit") or "", spec["name"]
    if op.get("whole") and _counts_indicator(parsed.get("indicator"), spec):
        name = parsed["indicator"]  # 표 전체를 그 지표로 센 값: 표 이름 대신 지표 이름으로 부른다
    when = f"{years[0]}~{years[-1]}년" if len(years) > 1 else f"{year}년"
    where = f"{when} {first.get('region') or region}"
    valid = [x for x in rows if x["value"] is not None]
    hidden = [x for x in rows if x.get("hidden")]

    def val(v):
        return qa._val(v, unit)

    def shown(x):
        return HIDDEN_TEXT if x.get("hidden") else val(x["value"])

    if op["op"] == "sum" and len(valid) != len(rows):
        gone = [x for x in rows if x["value"] is None]
        missing = ", ".join(x["label"] for x in gone)
        reason = f"{where}의 {missing} 자료가 없어 요청한 합계를 계산할 수 없습니다."
        result = {
            **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
            "status": "missing_data",
            "indicator": name,
            "reason": reason,
        }
        if all(x.get("hidden") for x in gone):
            # 더할 칸이 비공개(X)다: 나머지만 더하면 실제보다 작은 합이 된다. 공표된 칸은 보여 준다
            result.update(
                reason=f"{where}의 {missing} 칸은 값이 'X'로 표시되어 요청한 합계를 계산할 수 "
                f"없습니다. {SUPPRESSED_WHY}",
                suppressed=True,
                hidden_cells=f"{op['dim']} {missing}",
                visible=[f"{x['label']} {val(x['value'])}" for x in valid],
            )
        return {"status": result["status"], "answer": result["reason"], "result": result}
    if not valid:
        result = {"status": "missing_data"}
        if hidden and len(hidden) == len(rows):
            names = ", ".join(x["label"] for x in hidden)
            result.update(suppressed=True, hidden_cells=f"{op['dim']} {names}")
        return {"status": "missing_data", "answer": "", "result": result}

    lines: list[str] = []
    aside: list[list] = []  # 조사 문항에서 응답 비율이 아닌 칸의 값 (사례수 · 평균)
    if op["op"] == "sum":
        total = sum(x["value"] for x in valid)
        names = "·".join(x["label"] for x in valid)
        text = f"{where}의 {names} {qa._josa(name, '은는')} 합해서 {val(total)}입니다."
        if op.get("word"):
            # 한 낱말을 가진 칸들의 합 ('고양이 보유 가구'): 이름이 그 대상이라 칸 이름은 목록에만
            text = f"{where}의 {qa._josa(name, '은는')} {val(total)}입니다."
        lines = ["합계에 포함된 구분:"]
        lines += [f"- {x['label']}: {val(x['value'])}" for x in rows]
        lines.append(f"- 합계: {val(total)}")
        value = total
        done = {"op": "sum", "labels": [x["label"] for x in valid]}
    elif op["op"] == "compare" and len(valid) < 2:
        # 견줄 값이 하나뿐이면 비교가 아니다 ('A가 A보다 0 많습니다'가 되지 않게): 그 값을 답한다
        only = valid[0]
        text = f"{where}의 {qa._josa(only['label'], '은는')} {val(only['value'])}입니다."
        if hidden:
            # 견줄 상대가 비공개(X)다: 한쪽 값만 내고 비교할 수 없다고 밝힌다
            names = ", ".join(x["label"] for x in hidden)
            text += f" {qa._josa(names, '은는')} 값이 'X'(비밀보호로 비공개)라 비교할 수 없습니다."
        lines = [f"- {x['label']}: {shown(x)}" for x in rows]
        value = only["value"]
        done = {"op": "value", "labels": [only["label"]]}
    elif op["op"] == "compare":
        hi, lo = (
            sorted(valid, key=lambda x: -x["value"])[0],
            sorted(valid, key=lambda x: x["value"])[0],
        )
        places = max(_decimals(hi["value"]), _decimals(lo["value"]))
        diff = round(hi["value"] - lo["value"], places)
        times = f" ({round(hi['value'] / lo['value'], 2)}배)" if lo["value"] else ""
        about = f"{qa._josa(name, '은는')} " if op.get("subject", name) else ""
        more = "많습니다" if spec.get("kind") == "count" or unit in COUNT_UNITS else "높습니다"
        if unit in ("년", "세"):  # 수명 · 나이는 몇 배인지 말하지 않는다
            more, times = "깁니다" if unit == "년" else more, ""
        text = (
            f"{where}의 {about}{qa._josa(hi['label'], '이가')} "
            f"{lo['label']}보다 {val(diff)} {more}{times}."
        )
        lines = [f"- {x['label']}: {val(x['value'])}" for x in rows]
        value = diff
        done = {"op": "compare", "higher": hi["label"], "lower": lo["label"], "diff": val(diff)}
        if lo["value"]:
            done["times"] = round(hi["value"] / lo["value"], 2)
    elif op["op"] == "list":
        # 분류를 통째로 물은 답 ('국적별 이혼 통계'): 칸마다 값을 표 순서대로 보여 준다. 대표 값은
        # 두지 않는다: 가장 큰 칸을 두면 보고서 대표 수치에 칸 이름 없이 전체 값처럼 들어갔다
        # (#291 리뷰). 값이 있는지는 categories 로 본다 (has_values)
        text = f"{where}의 {op['dim']} {qa._josa(name, '은는')} 다음과 같습니다."
        lines = [f"- {x['label']}: {shown(x)}" for x in rows]
        if op.get("survey"):
            top = max(valid, key=lambda x: x["value"])
            who = {"남": "남성 ", "여": "여성 "}.get(sex, "")
            text = (
                f"{when} '{name}'에서 {who}응답 비율이 가장 높은 것은 "
                f"'{top['label']}'({val(top['value'])})입니다."
            )
            if len(rows) > SHOWN_ANSWERS:
                shares = sorted(valid, key=lambda x: -x["value"])[:SHOWN_ANSWERS]
                lines = [f"- {x['label']}: {shown(x)}" for x in shares]
                lines.append(f"- 그 밖의 응답 {len(rows) - len(shares)}개")
            for code, label, other in op["others"]:
                r = lookup.value(_set_code(spec, op["col"], code), region, year, sex)
                if r.get("value") is not None:
                    lines.append(f"- {label}: {qa._val(r['value'], other)}")
                    aside.append([label, r["value"], other])
        value = None
        done = {"op": "list", "dim": op.get("dim"), "labels": [x["label"] for x in rows]}
        if op.get("survey"):
            done["survey"] = True
    else:
        m = TOP_N.search(question)
        n = int(m[1] or m[2]) if m else (parsed.get("top") or 3)
        nested = _confirmed_totals(spec, op["col"], rows, code_of)
        valid = [x for x in valid if not any(x is t for t in nested)]
        kinds = [x for x in valid if not _not_a_category(x["label"], op.get("dim") or "")]
        outside = [x for x in valid if x not in kinds] if len(kinds) >= 2 else []
        valid = kinds if len(kinds) >= 2 else valid
        rest = sum(x["value"] for x in valid[1:])
        if len(valid) > 2 and valid[0] is rows[0] and rest and valid[0]["value"] >= rest * 0.95:
            valid = valid[1:]
        low = bool(qa.patterns.said_order(question))
        top = sorted(valid, key=lambda x: x["value"] if low else -x["value"])[:n]
        shares = unit == "%"
        most = ("낮은" if shares else "적은") if low else ("높은" if shares else "많은")
        what = axis_label(op.get("dim") or "")
        names_top = [f"{x['label']}({val(x['value'])})" for x in top]
        about = qa._josa(name, "이가")
        if m and len(top) > 1:
            text = (
                f"{where}의 {what} 가운데 {about} 가장 {most} {len(top)}개는 "
                f"{', '.join(names_top)}입니다."
            )
        else:
            text = f"{where}에서 {about} 가장 {most} {qa._josa(what, '은는')} {names_top[0]}입니다."
            if len(top) > 1:
                text += f" 그다음은 {', '.join(names_top[1:])}입니다."
        lines = [f"{i}. {x['label']}: {val(x['value'])}" for i, x in enumerate(top, 1)]
        if nested:
            names = ", ".join(x["label"] for x in nested)
            lines.append(f"※ {names}: 다른 칸들의 합계라 순위에서 뺐습니다.")
        if outside:
            names = ", ".join(x["label"] for x in outside)
            lines.append(f"※ {names}: {op.get('dim')}의 갈래가 아니라 순위에서 뺐습니다.")
        if hidden:
            names = ", ".join(x["label"] for x in hidden)
            lines.append(f"※ {names}: 값이 'X'(비밀보호로 비공개)라 순위에서 뺐습니다.")
        value = top[0]["value"]
        done = {"op": "rank", "dim": op.get("dim"), "top": len(top), "of": len(valid)}
        done["labels"] = [x["label"] for x in top]
        done["values"] = [val(x["value"]) for x in top]
        done["ranked"] = [x["label"] for x in valid]  # 순위에 넣은 칸 (합계 · 미상은 뺀 것)
        if low:
            done["low"] = True
    if spec.get("answer_note"):
        text += " " + spec["answer_note"]
    spouse = _spouse_side(question, op.get("dim") or "")
    if spouse:
        # 11/30 S-40: '외국인 배우자'를 물었는데 아내 표 하나로 답했다. 첫 줄에 밝히고 바꾼 조건으로
        # 남겨, 판정이 "남편 국적 누락"으로 걸어도 다시 계산하지 않고 밝힌 대안으로 본다
        text = f"{spouse.pop('lead')}\n{text}"
    result = {
        "status": "ok",
        "method": "dynamic",
        "indicator": name,
        "unit": unit,
        "year": year,
        "region": first.get("region"),
        "value": value,
        "categories": rows,
        # 판정 요약에 무슨 계산을 했는지 보인다: categories 만 있으면 합 · 비교 답도 "구분별 값"으로
        # 보여 판정이 "더해야 · 차이를 구해야"로 걸었다 (11/27 분석 10건, 11/29 세진)
        "parts_op": {
            **done,
            "axis": "응답" if op.get("survey") else axis_label(op.get("dim") or ""),
            **({"years": [years[0], years[-1]]} if len(years) > 1 else {}),
        },
        **{k: first.get(k) for k in ("source", "basis", "tbl_id", "url", "is_projection")},
        **({"changed_condition": spouse} if spouse else {}),
        **({"sex": sex, "aside": aside} if op.get("survey") else {}),
    }
    if cells and all(cells):
        # 칸 여럿으로 계산한 값의 칸: 칸 하나 값(lookup)처럼 남겨 두 지표가 같은 칸들을 더했으면
        # 같은 값을 두 지표의 답으로 내지 않게 한다 (multi_indicator._distinct_cells)
        result["source_cell"] = {"op": op["op"], "cells": cells}
    notes = [spec.get("note")] if spec.get("note") else []
    notes += [filled_note] if filled_note else []
    tail = [f"※ {n}" for n in notes]
    tail += [f"출처: {result['source']} ({result['basis']})", f"통계표: {result['url']}"]
    return {
        "status": "ok",
        "answer": "\n".join([text, "", *lines, *tail]),
        "parsed": {**parsed, "dynamic_spec": spec, "indicator": name},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def _share_answer(parsed: dict, spec: dict, question: str) -> dict:
    """한 분류를 빠짐없이 나눈 칸마다의 비중 (구성비). 분모는 그 표의 합계 칸이다"""
    op = spec["parts_op"]
    region = (parsed.get("regions") or ["전국"])[0]
    sex = parsed.get("sex") if parsed.get("sex") in ("남", "여") else "계"
    year = parsed.get("year") or parsed.get("end_year") or lookup._years(spec["sources"][0])[1]
    whole = lookup.value(_set_code(spec, op["col"], op["total"]), region, year, sex)
    if whole.get("status") != "ok" or not whole.get("value"):
        result = whole if whole.get("status") != "ok" else {"status": "missing_data"}
        return {"status": result["status"], "answer": result.get("reason") or "", "result": result}
    parts = []
    for code, label in zip(op["codes"], op["labels"], strict=True):
        value = lookup.value(_set_code(spec, op["col"], code), region, year, sex).get("value")
        if value is not None:
            parts.append({"label": _share_label(label, op["labels"]), "count": int(value)})
    total = int(whole["value"])
    for p in parts:
        p["share"] = round(p["count"] / total * 100, 2)
    if len(parts) < 2:
        return {"status": "missing_data", "answer": "", "result": {"status": "missing_data"}}
    if not all(re.match(r"\s*\d", p["label"]) for p in parts):
        parts.sort(key=lambda p: -p["count"])  # 차례가 없는 칸은 큰 것부터
    what = axis_label(op.get("dim") or "")
    subject = op["counted"]
    result = {
        **{
            k: whole.get(k) for k in ("source", "basis", "tbl_id", "url", "notes", "region", "year")
        },
        "status": "ok",
        "method": "dynamic",
        "indicator": f"{what}별 {subject} 구성",
        "kind": "composition",
        "unit": "%",
        "count_unit": spec.get("unit") or whole.get("unit") or "명",
        "formula": "항목별 값 ÷ 합계 × 100",
        "sex": sex,
        "by": what,
        "subject": f"{what}별 {subject}",
        "total": total,
        "parts": parts,
        "asked": parsed.get("asked") or {},
    }
    return {
        "status": "ok",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": {**parsed, "dynamic_spec": spec, "indicator": result["indicator"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def _share_label(label: str, labels: list[str]) -> str:
    """모든 칸에 똑같이 붙은 꼬리('총가구_가구' · '일반가구_가구'의 '_가구')를 뗀 이름"""
    tails = {x.rsplit("_", 1)[-1] for x in labels if "_" in x}
    if len(tails) == 1 and all("_" in x for x in labels):
        label = label.rsplit("_", 1)[0]
    head, _, rest = label.partition("_")
    alone = sum(x.endswith(f"_{rest}") or x == rest for x in labels) == 1
    if rest and alone and not is_subtotal(label) and _norm(head) in _norm(rest):
        return _label_name(rest)  # '주택_단독주택' → '단독주택': 묶음 이름이 칸 이름에 이미 있다
    return _label_name(label)


def _counts_indicator(name: str | None, spec: dict) -> bool:
    """이 표가 사전 지표를 세는 표인가"""
    known = indicators.spec(name or "") or {}
    return spec["sources"][0]["table"] in {s.get("table") for s in known.get("sources") or []}


AXIS_LABELS = {"연령": "연령대", "나이": "연령대", "각세": "나이"}


def axis_label(dim: str) -> str:
    """분류 이름을 문장에 쓰는 말로: '국적(지역)별' → '국적', '연령별' → '연령대'"""
    stem = re.sub(r"(별|구분)$", "", re.sub(r"\(.*?\)", "", dim).strip()).strip()
    return AXIS_LABELS.get(_norm(stem), stem) or "구분"


def _not_a_category(label: str, axis: str) -> bool:
    """분류 순위에 넣지 않는 칸: 값을 모르는 칸('미상')과 그 분류를 갖지 않은 칸('종교' 순위의
    '종교없음'). 둘 다 그 분류의 갈래가 아니다"""
    name = _norm(label)
    stem = _norm(re.sub(r"(별|구분)$", "", re.sub(r"\(.*?\)", "", axis)))
    return name == "미상" or (bool(stem) and name == f"{stem}없음")


def _nested_totals(rows: list[dict]) -> list[tuple[int, list[int]]]:
    """뒤따르는 칸들을 더한 값과 같은 칸(묶음 합계)의 자리와 그 칸들의 자리. 합계 이름이 없는
    분류는 이름으로 가릴 수 없어 값으로 가린다 ('내국인' = 종교있음 + 종교없음 + 미상, '종교있음' =
    불교 + … + 기타). 뒤에서부터 보며 묶음으로 확인한 칸은 그 칸들 대신 묶음 하나로 센다. 칸 둘
    이상의 합과 같아야 묶음으로 본다"""
    top: list[int] = []  # 뒤쪽 칸 가운데 아직 어느 묶음에도 들지 않은 칸 (앞에서부터)
    totals = []
    for i in range(len(rows) - 1, -1, -1):
        v = rows[i]["value"]
        if v is not None and v > 0:
            tol = max(0.5, abs(v) * 1e-6)
            run = 0.0
            for k, j in enumerate(top):
                if rows[j]["value"] is None:
                    break
                run += rows[j]["value"]
                if k >= 1 and abs(run - v) <= tol:
                    totals.append((i, top[: k + 1]))
                    top = top[k + 1 :]
                    break
                if run > v + tol:
                    break
        top.insert(0, i)
    return sorted(totals)


def _confirmed_totals(spec: dict, col: str, rows: list[dict], code_of: dict[int, str]) -> list:
    """_nested_totals 가 고른 묶음 합계 가운데 표 전체(모든 지역 · 연도)에서도 합이 맞는 줄.
    작은 값끼리는 한 곳에서 우연히 합이 맞을 수 있다 ('태국 5 = 중국 3 + 베트남 2').
    표 전체를 볼 수 없으면(칸만 받은 표) 이 한 곳의 합으로 본다"""
    src = spec["sources"][0]
    fixed = {k: v for k, v in (src.get("filters") or {}).items() if k != col}
    item = None if col == "item_id" else src.get("item_id")
    out = []
    for i, members in _nested_totals(rows):
        num = [code_of[id(rows[j])] for j in members]
        pairs = []
        if partial_table.active(src["table"]) is None:
            try:
                got = _part_rows(src["table"], col, num, code_of[id(rows[i])], fixed, item)
            except Exception:
                logger.exception("묶음 합계 확인 실패: %s", src["table"])
                continue
            pairs = [(n, d) for n, d, *_ in got if n is not None and d is not None]
        if all(abs(n - d) <= max(0.5, abs(d) * 1e-6) for n, d in pairs):
            out.append(rows[i])
    return out


def population_limit_answer(
    parsed: dict, tbl_id: str, org_id: str | None, tbl_nm: str, limit: str
) -> dict:
    reason = (
        f"'{tbl_nm}' 표는 {limit}만 집계합니다. "
        "질문의 모집단을 모두 포함하는 자료를 확인할 수 없어 값을 계산할 수 없습니다."
    )
    result = {
        "status": "band_mismatch",
        "reason": reason,
        "population_limit": limit,
        "source": tbl_nm,
        "basis": f"{limit} 집계",
        "tbl_id": tbl_id,
        "url": indicators.KOSIS_URL.format(org_id=org_id, tbl_id=tbl_id) if org_id else None,
        "method": "dynamic",
    }
    return {
        "status": result["status"],
        "answer": reason,
        "result": result,
        "parsed": parsed,
        "sources": qa.sources(result),
        "trace": {},
    }


def band_answer(parsed: dict, tbl_id: str, miss: BandMiss) -> dict:
    tbl = lookup._table(tbl_id)
    labels = miss.labels[:10]
    result = {
        "status": "band_mismatch",
        "indicator": tbl["tbl_nm"],
        "reason": f"'{tbl['tbl_nm']}' 표의 {miss.dim_name} 구간 중에 질문한 '{miss.item}' 조건과 "
        "맞는 구간이 없어 그 값을 낼 수 없습니다.",
        "available_bands": labels,
        "alternative": f"대신 볼 수 있는 구간: {', '.join(labels)}",
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({tbl_id})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": tbl_id,
        "url": indicators.kosis_url(tbl_id),
        "method": "dynamic",
    }
    if miss.cover:
        result["band_cover"] = {"dim_no": miss.dim_no, **miss.cover}
    if miss.ranges:
        result["available_band_ranges"] = miss.ranges
        # 비율인지(가장 가까운 구간을 하나만 고를지)는 표 이름이 아니라 물은 지표로 본다
        result["indicator"] = parsed.get("indicator") or tbl["tbl_nm"]
    return {
        "status": "band_mismatch",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": parsed,
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def suppressed_answer(
    parsed: dict, tbl_id: str, cells: str, guide: str = "", reason: str = ""
) -> dict:
    """질문한 칸이 비공개(X)라 값을 낼 수 없다는 답. guide 는 대신 볼 수 있는 값의 안내
    (wider_text · 합에서 공표된 칸), reason 은 칸 여럿의 합을 못 낸 까닭"""
    tbl = lookup._table(tbl_id)
    where = f" ({cells})" if cells else ""
    head = reason or (
        f"'{tbl['tbl_nm']}' 표에서 질문한 조건의 칸{where}은 값이 'X'로 표시되어 "
        f"알 수 없습니다. {SUPPRESSED_WHY}"
    )
    result = {
        "status": "missing_data",
        "indicator": tbl["tbl_nm"],
        "reason": head,
        "guide": guide or SUPPRESSED_GUIDE,
        "suppressed": True,
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({tbl_id})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": tbl_id,
        "url": indicators.kosis_url(tbl_id),
        "method": "dynamic",
    }
    return {
        "status": "missing_data",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": parsed,
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


MAX_WIDER = 2


def _wider_code(d: Dim, code: str) -> tuple[str, int] | None:
    """칸 하나를 한 단계 넓힌 칸과 그 가까운 순서: 그 칸이 든 묶음의 계 (0, '1세대가구_부부+
    미혼형제자매' → '1세대가구_계'), 없으면 그 분류의 계 (1), 그것도 없으면 연령 범위가 그 칸을
    덮는 소계 (2, '85세이상' → '60세 이상 - 계')"""
    name = d.codes[code]
    parts = re.split(r"[_\-]", name.strip())
    if len(parts) >= 2 and not is_subtotal(name):
        group = _norm(" ".join(parts[:-1]))
        totals = [
            c
            for c, n in d.codes.items()
            if c != code and is_subtotal(n) and _norm(_label_name(n)) == group
        ]
        if len(totals) == 1:
            return totals[0], 0
    if (total := d.total()) is not None:
        return (total, 1) if total != code else None
    span = lookup.parse_age(name)
    if span is None:
        return None
    covers = []
    for c, n in d.codes.items():
        wide = lookup.parse_age(_label_name(n)) if is_subtotal(n) and c != code else None
        if wide and wide[0] <= span[0] and (wide[1] is None or (span[1] or 999) <= wide[1]):
            covers.append(c)
    return (covers[0], 2) if len(covers) == 1 else None


def wider_text(parsed: dict, spec: dict) -> str:
    """비공개(X) 칸 대신 같은 표에서 볼 수 있는 값: 질문이 고른 칸 하나만 한 단계 넓히고
    (_wider_code) 다른 조건은 그대로 둔 값. 넓힐 칸이 없거나 넓혀도 값이 없으면 빈 말"""
    src = spec["sources"][0]
    dims, region_dim, _ = schema(src["table"])
    region = (parsed.get("regions") or ["전국"])[0]
    year = parsed.get("year") or lookup._years(src)[1]
    sex = parsed.get("sex") or "계"
    # 연령 칸 축(age_dim)으로 고른 연령은 lookup 이 ages 로 받는다 (qa 의 계산과 같게)
    ages = parsed.get("ages") if src.get("age_dim") else None
    if spec.get("ages_in_filters") or spec.get("ignore_ages") or len(ages or []) > 1:
        ages = None
    options = []
    for d in dims:
        code = src.get("item_id") if d.no == 0 else (src.get("filters") or {}).get(d.col)
        if d.no == region_dim or not isinstance(code, str) or code not in d.codes:
            continue
        if (wider := _wider_code(d, code)) is not None:
            options.append((wider[1], d, wider[0]))
    age_dim = next((d for d in dims if d.col == f"{src.get('age_dim')}_id"), None)
    if ages and age_dim is not None and src.get("age_total") in age_dim.codes:
        options.append((1, age_dim, None))  # 연령 조건을 뺀 값 (그 축의 합계 칸)
    found = []
    for _, d, wide in sorted(options, key=lambda x: x[0]):
        if wide is None:
            r = lookup.value(spec, region, year, sex)
            wide = src["age_total"]
        else:
            r = lookup.value(_set_code(spec, d.col, wide), region, year, sex, ages)
        if r.get("status") == "ok" and r.get("value") is not None:
            unit = r.get("unit") or spec.get("unit") or ""
            found.append(f"{d.codes[wide]}({d.name}) {qa._val(r['value'], unit)}")
        if len(found) >= MAX_WIDER:
            break
    if not found:
        return ""
    return "다른 조건은 그대로 두고 구분 하나만 넓힌 값: " + ", ".join(found) + "."


def _suppressed_from(parsed: dict, tbl_id: str, step: dict) -> dict:
    """비공개(X)로 끝난 계산 단계(_try_once 의 step)의 비공개 안내"""
    cells = step.get("hidden_cells") or step.get("cells") or ""
    extra = {"guide": step["wider"]} if step.get("wider") else {}
    if step.get("x_reason"):
        extra["reason"] = step["x_reason"]
    return suppressed_answer(parsed, tbl_id, cells, **extra)


def _swapped_before_suppressed(res: dict, swap: "substitute.Swap") -> dict:
    """조건을 가장 가까운 칸으로 바꿔 봤는데 그 칸도 비공개(X)다: 바꿔 본 사실을 첫 줄에 밝힌다
    ('17~19세' → '15~19세' 칸이 X). 밝히지 않으면 안내의 칸이 질문과 다른 까닭을 알 수 없다"""
    lead = f"표에 {swap.before} 칸이 없어 가장 가까운 {swap.after} 칸을 보았습니다."
    res["answer"] = f"{lead} {res.get('answer') or ''}".strip()
    if isinstance(res.get("result"), dict):
        res["result"]["tried_instead"] = {"name": swap.name, "from": swap.before, "to": swap.after}
    return res


def ask_answer(question, parsed, tbl_id, tbl_nm, ask: Ask, forced=None) -> dict:
    names = [name for _, name in ask.options]
    forced = forced or ask.forced
    prompt = f"'{tbl_nm}' 표에서 {ask.dim_name} 중 어느 것을 볼까요?"
    return {
        "status": "clarify_question",
        "answer": prompt,
        "parsed": parsed,
        "result": {"status": "clarify_question"},
        "sources": [],
        "chart": None,
        "trace": {},
        "question": question,
        "clarification": {
            "kind": "table_cell",
            "prompt": prompt,
            "options": names,
            "context": {
                "tbl_id": tbl_id,
                "tbl_nm": tbl_nm,
                "dim_no": ask.dim_no,
                "codes": {name: code for code, name in ask.options},
                "forced": {str(k): v for k, v in (forced or {}).items()},
                "parsed": parsed,
            },
        },
    }


ORDINAL = re.compile(r"^\s*(\d+)\s*번?\s*$")


def pick_option(reply: str, clarification: dict) -> str | None:
    codes = (clarification.get("context") or {}).get("codes") or {}
    names = clarification.get("options") or []
    if m := ORDINAL.match(reply):
        i = int(m[1]) - 1
        return codes.get(names[i]) if 0 <= i < len(names) else None
    key = _norm(reply)
    exact = [n for n in names if _norm(n) == key]
    if exact:
        return codes.get(exact[0])
    inside = [n for n in names if _norm(n) and _norm(n) in key]
    return codes.get(inside[0]) if len(inside) == 1 else None


def has_values(result: dict) -> bool:
    for r in qa._leaves(result):
        if r.get("value") is not None or r.get("parts"):
            return True
        rows = [
            *(r.get("series") or []),
            *(r.get("values") or []),
            *(r.get("ranking") or []),
            *(r.get("categories") or []),  # 분류별 목록 (parts_answer list: 대표 값 없음)
        ]
        if any(x.get("value") is not None for x in rows):
            return True
    return False


PARTIAL_OUTCOMES = ("too_big", "busy")


async def _build(tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None):
    seen: dict = {}
    made = await _build_once(tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, seen)
    from app.core.config import get_settings

    if get_settings().binding_shadow:
        from app.services.table_binding import binding

        rec = await run_in_threadpool(
            binding.shadow,
            tbl_id,
            question,
            parsed,
            slots,
            seen.get("plan"),
            made[0] is not None,
            forced,
        )
        if rec is not None:
            step["binding"] = rec
    return made


async def _build_once(tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, seen):
    def run():
        return build(tbl_id, question, parsed, forced, {**(slots or {}), "seen": seen})

    if partial_table.active(tbl_id) is not None:
        return await _build_partial(
            tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem
        )

    try:
        return await run_in_threadpool(run)
    except StatsTableMissing:
        pass
    except Exception:
        logger.exception("동적 지표 계획 만들기 실패: %s", tbl_id)
        return None, "오류"
    try:
        org_id = org_id or (await load_queue.table_info(tbl_id))["org_id"]
        if fetch_sem is None:
            outcome = await table_cache.fetch_now(tbl_id, org_id, step)
        else:
            async with fetch_sem:
                outcome = await table_cache.fetch_now(tbl_id, org_id, step)
        if outcome != "loaded":
            await load_queue.enqueue(tbl_id, "question")
            queued = f"적재 안 됨 ({outcome}, 대기열에 넣음)"
            if outcome in PARTIAL_OUTCOMES and table_cache.PARTIAL_FETCH:
                return await _build_partial(
                    tbl_id, org_id, question, parsed, step, forced, slots, fetch_sem, queued
                )
            return None, queued
    except Exception:
        logger.exception("동적 지표 표 받기 실패: %s", tbl_id)
        return None, "표를 받지 못함"
    try:
        return await run_in_threadpool(run)
    except Exception:
        logger.exception("동적 지표 계획 만들기 실패: %s", tbl_id)
        return None, "오류"


async def _build_partial(
    tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None, queued=""
):
    start = time.perf_counter()
    queued = queued or "적재 안 됨"
    try:
        part = partial_table.active(tbl_id)
        if part is None:
            org_id = org_id or (await load_queue.table_info(tbl_id))["org_id"]
            meta = await table_cache.table_meta(tbl_id, org_id)
            part = await run_in_threadpool(partial_table.from_meta, tbl_id, org_id, meta)
            partial_table.register(part)
        spec, why = await run_in_threadpool(build, tbl_id, question, parsed, forced, slots)
        if spec is None:
            return None, why
        planning = parsed
        if parsed.get("type") == "trend" and not parsed.get("year") and not spec.get("parts_op"):
            _, latest = await run_in_threadpool(indicators._data_years)
            planning = {**parsed, "year": latest}
        fetch = partial_table.requests_for(part, spec, planning)
        if fetch is None:
            return None, f"{queued} · 칸이 많아 칸만 받지 못함"
        async with fetch_sem or contextlib.nullcontext():
            sent = await table_cache.fetch_cells(part, fetch)
        spec, why = await run_in_threadpool(build, tbl_id, question, parsed, forced, slots)
    except partial_table.Unsupported as e:
        return None, f"{queued} · 칸만 받지 못함 ({e})"
    except Exception as e:  # noqa: BLE001 - 칸만 받기가 실패해도 지금처럼 표 안내로 끝낸다
        from app.services.statistics.kosis_client import mask_key

        step["partial_error"] = mask_key(f"{type(e).__name__}: {e}")[:300]
        logger.warning("%s: 칸만 받기 실패: %s", tbl_id, step["partial_error"])
        return None, f"{queued} · 칸만 받기 실패"
    ms = round((time.perf_counter() - start) * 1000)
    step["partial"] = {"requests": sent, "rows": len(part.rows), "ms": ms}
    return spec, why


def table_scope(entry: dict, conditions: dict) -> dict:
    """표 전체가 한 성별 · 한 대상만 센 것 (칸으로는 나뉘지 않는다): 칸 고르기 · 이름에 쓴다"""
    out = {"table_target": entry.get("target")}
    if entry.get("sex") in ("남", "여") and entry["sex"] == conditions.get("sex"):
        out["table_sex"] = entry["sex"]
    return out


def _unasked_area(question: str, parsed: dict, slots: dict | None) -> bool:
    """전국을 물었는데 일부 지역만 담은 표인가. 사용자가 고른 표나 그 지역을 말한 질문은 아니다"""
    target = (slots or {}).get("table_target")
    if (slots or {}).get("table_chosen") or parsed.get("regions") or parsed.get("sido"):
        return False
    said = _norm(question)
    if any(_norm(p) in said for p in search.TARGET_PARTS.split(target or "") if p.strip()):
        return False
    return search.table_area(target) is not None


def only_region(tbl_id: str, target: str | None) -> str | None:
    """한 지역만 담은 표('서울특별시 총조사인구 총괄')의 그 지역. 전국 합계 줄이 있으면 None"""
    if (
        not target
        or len(search.TARGET_PARTS.split(target)) != 1
        or search.table_area(target) is None
    ):
        return None
    try:
        dims, region_dim, _ = schema(tbl_id)
    except StatsTableMissing:
        return None
    here = next((d for d in dims if d.no == region_dim), None)
    return target if here is not None and here.total() is None else None


def _is_group(group: str | None) -> bool:
    """표가 한 대상('기타 외국인')만 센 것인가 (전체 · 지역이 아닌 대상)"""
    return bool(group) and group != "전체" and search.table_area(group) is None


def _group_name(group: str, name: str, tbl_nm: str, whole: bool) -> str:
    """한 대상만 센 표의 지표 이름. 칸 이름('외국인')만 쓰면 전체를 센 값으로 읽힌다"""
    person = bool(PERSON_SUBJECT.search(_norm(group)))
    if whole:
        return f"{group} 수" if person else f"{table_subject(tbl_nm)} 중 {group} 수"
    return f"{group if person else f'{table_subject(tbl_nm)}({group})'} 중 {name}"


async def with_sex_tables(spec: dict, tbl_id: str) -> dict:
    """성별마다 표가 따로인 통계('…(남)' · '…(여)')의 계산 방법에 성별마다 읽을 표를 적는다.
    성별 칸이 있는 표처럼 남녀 비교와 성별 바꾸기를 같은 칸으로 계산한다.
    짝이 되는 표나 같은 이름의 칸이 없으면 그대로 둔다"""
    sources = spec.get("sources") or []
    if len(sources) != 1 or sources[0].get("by_sex") or spec["kind"] not in ("count", "value"):
        return spec
    tables = await search.load_tables()
    here = next((t for t in tables if t["tbl_id"] == tbl_id), None)
    if here is None or not here.get("sex_tables"):
        return spec
    by_sex = {}
    for sex, other in here["sex_tables"].items():
        try:
            over = await run_in_threadpool(_same_cells, sources[0], other)
        except StatsTableMissing:
            over = None
        if over is None:
            return spec
        by_sex[sex] = over
    fixed = {k: v for k, v in (spec.get("fixed") or {}).items() if k != "sex"}
    return {**spec, "sources": [{**sources[0], "by_sex": by_sex}], "fixed": fixed}


def _same_cells(src: dict, tbl_id: str) -> dict | None:
    """src가 읽는 칸과 이름이 같은 칸을 다른 표에서. 하나라도 없으면 None"""
    if src["table"] == tbl_id:
        return {}
    here = {d.col: d for d in schema(src["table"])[0]}
    there = {d.col: d for d in schema(tbl_id)[0]}
    if age := src.get("age_dim"):  # 연령 칸은 물은 연령에 따라 여럿을 더한다: 통째로 같아야 한다
        if f"{age}_id" not in there or there[f"{age}_id"].codes != here[f"{age}_id"].codes:
            return None

    def same(col: str, codes):
        if col not in here or col not in there:
            return None
        if isinstance(codes, (list, tuple)):
            got = [same(col, c) for c in codes]
            return None if None in got else got
        name = here[col].codes.get(codes)
        if name is None:
            return None
        names = there[col].codes
        return (
            codes
            if names.get(codes) == name
            else next((c for c, n in names.items() if n == name), None)
        )

    out: dict = {"table": tbl_id, "filters": {}}
    for col, codes in (src.get("filters") or {}).items():
        out["filters"][col] = same(col, codes)
    if src.get("item_id"):
        out["item_id"] = same("item_id", src["item_id"])
    return None if None in (*out["filters"].values(), out.get("item_id", "")) else out


def _one_sex_table(spec: dict, sex: str) -> dict:
    """한 성별만 센 표('…(여)')의 계산 방법: 성별 칸이 없어도 값이 그 성별의 것임을 남긴다.
    남기지 않으면 성별을 나누지 못한 전체 값으로 안내된다. 다른 성별에는 쓰지 않는다"""
    if any(sex in (s.get("by_sex") or {}) for s in spec["sources"]):
        return spec
    sources = [{**s, "by_sex": s.get("by_sex") or {sex: {}}} for s in spec["sources"]]
    return {**spec, "sources": sources, "fixed": {**(spec.get("fixed") or {}), "sex": sex}}


def _with_spec(parsed: dict, spec: dict) -> dict:
    q = {**parsed, "indicator": spec["name"], "unsupported": False, "dynamic_spec": spec}
    if elsewhere := spec.get("elsewhere"):
        q["regions"] = [r for r in q.get("regions") or [] if r not in elsewhere]
        if q.get("type") == "compare" and len(q["regions"]) == 1:
            q["type"] = "value"
    if spec["kind"] == "ratio" and q.get("type") == "composition":
        q["type"] = "value"
    if q.get("type") in (None, "other"):
        q["type"] = "value"
    if not q.get("year") and q.get("type") in LAST_YEAR_KINDS:
        try:
            q["year"] = lookup._years(spec["sources"][0])[1]
            q["year_filled"] = True
        except Exception:
            logger.exception("동적 지표 수록 기간 확인 실패")
    return q
