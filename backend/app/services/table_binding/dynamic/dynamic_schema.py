"""표의 차원과 항목의 단위·합계 구조를 읽는다."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.services.retrieval import search
from app.services.statistics import lookup, partial_table
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.columns import dynamic_selection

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
        groups = {
            _norm(dynamic_selection._label_name(n))
            for n in self.codes.values()
            if dynamic_selection.is_subtotal(n)
        }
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
    counted = _norm(dynamic_ratio_values.table_subject(tbl_nm))
    words = [x for x in b.bound if x.by not in ("total", "forced", "table")]
    if not counted or not words:
        return False
    return all(
        x.cond == "word"
        and x.names
        and all(TOTAL_SUFFIX.sub("", _norm(n)).strip("-_ ") == counted for n in x.names)
        for x in words
    )


def _sex_group_total(d: Dim) -> str | None:
    """성별 칸이 '묶음_남자' · '묶음_여자' 꼴일 때 그 묶음의 계 칸 ('묶음_계'). 없으면 None"""
    codes = d.sex_codes()
    if not codes:
        return None
    parts = re.split(r"[_\-]", d.codes[codes["남"]].strip())
    if len(parts) < 2:
        return None
    group = _norm(" ".join(parts[:-1]))
    totals = [
        c
        for c, n in d.codes.items()
        if dynamic_selection.is_subtotal(n) and _norm(dynamic_selection._label_name(n)) == group
    ]
    return totals[0] if len(totals) == 1 else None


def _named_subtotal(d: Dim, question: str) -> str | None:
    """축 전체가 한 묶음('○○_계'와 '○○_갈래'들)이고 질문이 그 묶음 이름을 말했으면 그 계 칸.
    묶음이 여럿인 축(반려동물 종류처럼 갈래를 골라야 하는 표)은 해당 없음: 칸 고르기가 정한다"""
    totals = [c for c, n in d.codes.items() if dynamic_selection.is_subtotal(n)]
    if len(totals) != 1:
        return None
    members = [c for c in d.codes if c != totals[0]]
    if _group_total(d, members) != totals[0]:
        return None
    q = _norm(question)
    label = dynamic_selection._label_name(d.codes[totals[0]])
    return totals[0] if any(len(w) >= 2 and _norm(w) in q for w in label.split()) else None


def _group_total(d: Dim, codes: list[str]) -> str | None:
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
    totals = [
        c
        for c, n in d.codes.items()
        if dynamic_selection.is_subtotal(n) and _norm(dynamic_selection._label_name(n)) == group
    ]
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
        for r in dynamic_indicator._rows(
            "select dim_no, name from stat_dimension where tbl_key = ?", [key]
        )
    }
    dim_nos = [
        r["dim_no"]
        for r in dynamic_indicator._rows(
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
        longest = dynamic_indicator._rows(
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
    r = dynamic_indicator._rows(
        "select survey_name, table_name from table_meta where tbl_id = ?", [tbl_id]
    )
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
    r = dynamic_indicator._rows(
        "select mode() within group (order by u.name) as u,"
        " bool_and(v.value = trunc(v.value)) as whole"
        " from stat_value v join stat_unit u using (unit_key)"
        f" where v.tbl_key = ? and v.{lookup.YEARLY}" + "".join(f" and {c}" for c in conds),
        [lookup._tbl_key(tbl_id), *params],
    )
    if cells and (not r or r[0]["u"] is None):
        return dynamic_indicator._unit(tbl_id, item)
    if (not r or r[0]["u"] is None) and (named := _item_unit(tbl_id, item)):
        return named
    return (r[0]["u"], bool(r[0]["whole"])) if r else (None, False)


ITEM_UNIT = re.compile(r"\(\s*([가-힣]{1,3})\s*\)")


def _item_unit(tbl_id: str, item: str) -> tuple[str, bool] | None:
    """단위가 적재되지 않은 표는 항목 이름의 단위로 ('35-39세(명)', '출생아수(명):15-19세')"""
    dims, _, _ = dynamic_indicator.schema(tbl_id)
    m = ITEM_UNIT.search(dims[0].codes.get(item, "")) if dims and dims[0].no == 0 else None
    if m is None or m[1] not in COUNT_UNITS:
        return None
    cond, keys = lookup._in("v.item_key", tbl_id, 0, [item])
    r = dynamic_indicator._rows(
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
    name = dynamic_selection._label_name(dims[0].codes.get(plan.pick.get(0, ""), ""))
    if dynamic_ratio_values.MEMBER_CELL.match(name.replace(" ", "_")) and "당" not in name:
        return MEMBER_UNITS[unit]
    return unit


def _unit_cells(plan: Plan, dims: list[Dim], region_dim: int | None) -> dict[int, list[str]]:
    skip = {0, region_dim, plan.age_dim.no if plan.age_dim else None}
    cells = {d.no: [plan.pick[d.no]] for d in dims if d.no not in skip and d.no in plan.pick}
    if plan.multi and plan.multi[0] not in skip:
        cells[plan.multi[0]] = list(plan.multi[1])
    return cells


def axis_label(dim: str) -> str:
    """분류 이름을 문장에 쓰는 말로: '국적(지역)별' → '국적', '연령별' → '연령대'"""
    stem = re.sub(r"(별|구분)$", "", re.sub(r"\(.*?\)", "", dim).strip()).strip()
    return dynamic_indicator.AXIS_LABELS.get(_norm(stem), stem) or "구분"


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


def table_scope(entry: dict, conditions: dict) -> dict:
    """표 전체가 한 성별 · 한 대상만 센 것 (칸으로는 나뉘지 않는다): 칸 고르기 · 이름에 쓴다"""
    out = {"table_target": entry.get("target")}
    if entry.get("sex") in ("남", "여") and entry["sex"] == conditions.get("sex"):
        out["table_sex"] = entry["sex"]
    return out
