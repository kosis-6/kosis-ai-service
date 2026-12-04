"""계산 계획의 분자·분모와 같은 지표의 조건을 정리한다."""

from __future__ import annotations

import json
import re

from app.agent import plan
from app.services.retrieval import search
from app.services.retrieval import slots as slot_parser

YEAR_KEYS = ("year_from", "year_to")


YEAR_WORDS = re.compile(r"(?:19|20)\d{2}\s*년도?\s*")


SCALAR_OPERATIONS = {
    "ratio": re.compile(r"몇\s*(?:배|퍼센트|%)|배율|나눈\s*값|나눠|나누면|÷"),
    "sum": re.compile(r"합산|합쳐|더한\s*값|더하면|합계(?:는|를|가|\s|[?？]|$)"),
    "diff": re.compile(r"차이(?:는|를|가|[?？]|$)|빼면|뺀\s*값"),
}


def _bare_span(span: str) -> str:
    """구절에서 연도와 앞의 범위 말(전국 · 시도별 …)을 뗀 측정 구절 ('2016년 인구' → '인구')"""
    return _LEVEL_PREFIX.sub("", YEAR_WORDS.sub("", span or "").strip()).strip()


def explicit_operand_years(question: str, spans: list[str], op: str) -> tuple[int, int] | None:
    """같은 지표의 두 절대 연도를 지정하고 두 값에 적용할 연산을 물었는가."""
    pattern = SCALAR_OPERATIONS.get(op)
    if len(spans) != 2 or not pattern or not pattern.search(question):
        return None
    names = [search.norm(_bare_span(span)) for span in spans]
    if not names[0] or names[0] != names[1] or not all(span in question for span in spans):
        return None
    left, right = [re.findall(r"((?:19|20)\d{2})\s*년", span) for span in spans]
    if len(left) == len(right) == 1 and left != right:
        return int(left[0]), int(right[0])
    return None


SEX_HEAD = re.compile(r"^\s*(?:남성|여성|남자|여자)\s+")


def merge_sexes(question: str, p: plan.Plan) -> list[tuple]:
    """'남녀 ○○'를 '남성 ○○' · '여성 ○○' 두 지표로 나눈 계획을 ○○ 한 지표로 합친다.
    둘로 두면 성별마다 따로 표를 찾아 서로 다른 통계의 값이 섞인다"""
    inds = p.get("indicators") or []
    if (p.get("combine") or {}).get("op") not in (None, "none") or not slot_parser.BOTH_SEX.search(
        question
    ):
        return []
    groups: dict[str, list[dict]] = {}
    for ind in inds:
        span = ind.get("span") or ""
        if ind.get("scope") != "out" and (bare := SEX_HEAD.sub("", span)) != span:
            groups.setdefault(bare.strip(), []).append(ind)
    fixes: list[tuple] = []
    for bare, same in groups.items():
        rest = [{k: v for k, v in (i.get("override") or {}).items() if k != "sex"} for i in same]
        if len(same) != 2 or rest[0] != rest[1] or bare not in question:
            continue
        spans = [i.get("span") for i in same]
        same[0].update(span=bare, override=rest[0])
        p["indicators"] = inds = [i for i in inds if i is not same[1]]
        p["shared"] = {**(p.get("shared") or {}), "sex": "남녀"}
        fixes.append(("남녀 합침", spans, bare))
    return fixes


def merge_same_measure(question: str, p: plan.Plan) -> list[tuple]:
    """연도나 범위(전국 · 시도별)만 달리해 같은 구절을 나눈 지표는 한 지표다 ('2016년 인구' ·
    '2025년 인구', '전국 고령인구 비율' · '시도별 고령인구 비율'). 둘로 두면 계산 단계가 지표 둘로
    읽어 두 시점의 변화나 전국과의 비교를 한 지표 안에서 하지 못한다: 한 지표로 합치고 연도는 그
    범위로 둔다. 연령 · 성별 · 지역은 구절에 남으므로('노인 인구' · '어린이 인구') 구절이 다르면
    합치지 않는다"""
    op = (p.get("combine") or {}).get("op")
    if (
        isinstance(op, str)
        and (explicit := SCALAR_OPERATIONS.get(op))
        and explicit.search(question)
    ):
        # '두 시점의 몇 배'처럼 별도 값에 적용할 연산을 물으면 두 관측값을 남긴다.
        return []
    if op == "which_larger":
        # 큰 쪽 비교는 견줄 것(pair: 성별 · 시점)을 남겨야 해 재계획의 _collapse_split 이 맡는다
        return []
    shared = p.get("shared") or {}
    inds = p.get("indicators") or []
    groups: dict[tuple, list[dict]] = {}
    for ind in inds:
        bare = _bare_span(ind.get("span") or "")
        if ind.get("scope") == "out" or not bare:
            continue
        rest = {k: v for k, v in (ind.get("override") or {}).items() if k not in YEAR_KEYS}
        key = (search.norm(bare), json.dumps(rest, sort_keys=True, default=str))
        groups.setdefault(key, []).append(ind)
    fixes: list[tuple] = []
    for same in groups.values():
        if len(same) < 2:
            continue
        years = [
            y
            for ind in same
            for k in YEAR_KEYS
            if (y := (ind.get("override") or {}).get(k) or shared.get(k))
        ]
        keep, spans = same[0], [i.get("span") for i in same]
        bare = _bare_span(keep.get("span") or "")
        if bare in question:
            keep["span"] = bare
        if len(set(years)) > 1:
            override = keep.get("override") or {}
            keep["override"] = {**override, "year_from": min(years), "year_to": max(years)}
        p["indicators"] = inds = [i for i in inds if i is keep or i not in same]
        combine = p.get("combine") or {}
        if {combine.get("num"), combine.get("den")} <= set(spans) | {None} and len(inds) == 1:
            p["combine"] = {"op": "none", "num": None, "den": None, "note": "한 지표"}
        fixes.append(("같은 측정 합침", spans, keep["span"]))
    return fixes


COUNT_ASKED = re.compile(r"몇\s*(?:명|가구|건|쌍|세대|호)|수(?:는|가|를|도)?(?=\s|[?？.]|$)")


SHARE_ASKED = re.compile(
    r"[%÷]|퍼센트|프로|비율|비중|몇\s*배|배율|대비|나누|나눈|나눠|차지|[가-힣]율|당\s"
)


def count_within_whole(question: str, p: plan.Plan) -> list[tuple]:
    """'1인가구 중 월세로 사는 가구 수'는 비율이 아니라 조건이 둘인 건수 하나다. 나눗셈 계획이면
    분모를 조건으로 되돌려 한 지표로 둔다 (그대로 두면 0.45배로 답한다)"""
    combine = p.get("combine") or {}
    num, den = combine.get("num"), combine.get("den")
    if combine.get("op") != "ratio" or not (num and den) or len(p.get("indicators") or []) != 2:
        return []
    if SHARE_ASKED.search(question) or not COUNT_ASKED.search(question):
        return []
    whole = re.search(rf"{re.escape(den)}\s*(?:중|가운데)(?:에서|에)?\s*{re.escape(num)}", question)
    keep = next((i for i in p["indicators"] if i.get("span") == num), None)
    if whole is None or keep is None:
        return []
    keep.update(span=whole[0], search=whole[0], dict=None)
    p["indicators"] = [keep]
    p["combine"] = {"op": "none", "num": None, "den": None, "note": "조건이 둘인 건수"}
    return [("나눗셈을 건수로", [num, den], whole[0])]


# search 앞의 지역 단위 말과 분류 축 말 ("시도별 노년부양비", "국적별 결혼이민자 수"): 사전 이름을
# 찾을 때 뗀다
_LEVEL_PREFIX = re.compile(
    r"^(?:전국|지역별|시도별|시군구별|읍면동별|행정구역별/?|시도|시군구|구별|시별)\s*"
)


_AXIS_PREFIX = re.compile(r"^[가-힣]{2,6}별\s+")


def dict_name(text: str | None) -> str | None:
    """search · span → 사전 지표 이름. 글자 그대로, 지역 단위 말을 뗀 것, 괄호 밖 · 안, 분류 축 말을
    뗀 것 순으로 맞춘다. 포함 매칭은 하지 않는다 ("다문화가정 출생아 수"가 출생아 수로 붙는 위험)"""
    from app.services.statistics import indicators

    if not text:
        return None
    base = _LEVEL_PREFIX.sub("", text).strip()
    tries = [text, base, re.sub(r"\(.*?\)", "", base).strip(), _AXIS_PREFIX.sub("", base)]
    tries += re.findall(r"\((.*?)\)", base)
    for t in tries:
        if t and (name := indicators.canonical_name(t)):
            return name
    return None


def fill_dict(p: plan.Plan) -> None:
    """지표마다 search · span이 지표 사전의 이름 · 별칭이면 dict 칸에 사전 이름을 적는다.
    사전 목록을 프롬프트에 넣는 대신 코드가 맞춘다.
    받는 쪽(multi_indicator._one)은 dict가 있으면 사전으로 바로 계산한다"""
    for ind in p.get("indicators") or []:
        if ind.get("dict"):
            continue
        for text in (ind.get("search"), ind.get("span")):
            if name := dict_name(text):
                ind["dict"] = name
                break
