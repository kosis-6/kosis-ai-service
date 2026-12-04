import json
import re
from datetime import date
from typing import Any

from app.prompts.plan import SCHEMA, SYSTEM, SYSTEM_GEMMA
from app.services.language import agegroup, timeref
from app.services.llm import llm_calls, search_llm
from app.services.retrieval import search
from app.services.retrieval import slots as slot_parser

MODEL = "HCX-007"
MAX_TOKENS = 512

Plan = dict[str, Any]
# 지표 한 칸의 내용 (계획 → 꾸러미 → 재계획으로 그대로 옮기는 칸)
IND_KEYS = ("span", "search", "dict", "scope", "role", "override", "no_inherit")


@llm_calls.staged("plan")
async def call(question: str) -> Plan:
    result, _ = await search_llm.ask_json(
        MODEL, lambda llm: SYSTEM_GEMMA if llm == "gemma" else SYSTEM, question, SCHEMA, MAX_TOKENS
    )
    return parse(result.content)


def parse(content: str) -> Plan:
    try:
        p = json.loads(content)
    except (TypeError, ValueError):
        p = None
    if not isinstance(p, dict):
        p = {"_raw": content}
    if not isinstance(p.get("shared"), dict):
        p["shared"] = {}
    inds = p.get("indicators")
    p["indicators"] = [i for i in inds if isinstance(i, dict)] if isinstance(inds, list) else []
    if not isinstance(p.get("combine"), dict):
        p["combine"] = {"op": "none"}
    return p


def correct(question: str, p: Plan, today: date | None = None) -> Plan:
    p["_dropped"] = ground_plan(question, p)
    p["_fixed"] = fix_periods_and_level(question, p, today) + fix_indicators(question, p)
    p["_fixed"] += merge_sexes(question, p)
    p["_fixed"] += merge_same_measure(question, p) + count_within_whole(question, p)
    fill_dict(p)
    return p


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


def merge_sexes(question: str, p: Plan) -> list[tuple]:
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


def merge_same_measure(question: str, p: Plan) -> list[tuple]:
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


def count_within_whole(question: str, p: Plan) -> list[tuple]:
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


def fill_dict(p: Plan) -> None:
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


def _conditions(p: Plan) -> list[dict[str, Any]]:
    shared = p.get("shared")
    overrides = [(i.get("override") or {}) for i in p.get("indicators") or []]
    return [shared if isinstance(shared, dict) else {}, *overrides]


MALE = re.compile(r"남성|남자|남녀|남편|아버지|부(?![가-힣])")
FEMALE = re.compile(r"여성|여자|남녀|아내|어머니|산모|모(?![가-힣])")
RELATIVE_TIME = re.compile(r"최근|작년|올해|재작년|\d+\s*년\s*(간|사이|동안|전)")
AGE_NUMBER = re.compile(r"\d+\s*(세|대|살)")
AGE_GROUP = re.compile(r"청년|노인|고령|미성년|아동|청소년|초고령")
AGE_HINT = re.compile(r"\d+\s*(세|대|살)|청년|노인|고령|미성년|아동|청소년")


def ground_plan(question: str, p: Plan) -> list[tuple[str, Any]]:
    years = {int(y) for y in re.findall(r"(?:19|20)\d\d", question)}
    relative = bool(RELATIVE_TIME.search(question))
    male, female = bool(MALE.search(question)), bool(FEMALE.search(question))
    both = male and female or "성별" in question or "성비" in question
    dropped: list[tuple[str, Any]] = []
    for ind in p.get("indicators") or []:
        cond = ind.get("override") or {}
        if (age := cond.get("age")) and not _is_age(str(age)):
            # 나이가 아닌 말('강아지')은 age 가 아니다: 프롬프트 규칙대로 search 에 남긴다
            dropped.append(("age", age))
            cond.pop("age")
            text = str(ind.get("search") or "")
            if search.norm(str(age)) not in search.norm(text):
                ind["search"] = f"{age} {text}".strip()
    shared = p.get("shared") or {}
    if (age := shared.get("age")) and not _is_age(str(age)):
        dropped.append(("age", age))
        shared.pop("age")
    for cond in _conditions(p):
        for k in ("year_from", "year_to"):
            v = cond.get(k)
            if v and v not in years and not relative:
                dropped.append((k, v))
                cond.pop(k)
        sex = cond.get("sex")
        if sex == "남" and not male or sex == "여" and not female or sex == "남녀" and not both:
            dropped.append(("sex", sex))
            cond.pop("sex")
        age = cond.get("age")
        if age and not _age_grounded(str(age), question):
            dropped.append(("age", age))
            cond.pop("age")
    return dropped


def _is_age(age: str) -> bool:
    """age 칸의 말이 나이인가 ('30대' · '65세 이상' · '청년' · '고령'). '강아지'는 아니다"""
    return bool(agegroup.span(age) or AGE_NUMBER.search(age) or AGE_GROUP.search(age))


def _age_grounded(age: str, question: str) -> bool:
    if search.norm(age) in search.norm(question):
        return True
    if AGE_NUMBER.search(age) and AGE_HINT.search(question):
        return True
    return bool(AGE_GROUP.search(age) and AGE_GROUP.search(question))


YEAR_MARK = re.compile(r"(?:19|20)\d\d(?=\s*년)")
RANGE_WORD = re.compile(r"~|부터|까지|사이|대비|동안|와\s*(?:19|20)\d\d년\s*(?:비교|사이)")
PRESENT = re.compile(r"지금|현재|요즘|최신")


def _level(question: str) -> str | None:
    return next((lv for lv, pat in slot_parser.LEVEL_WORDS if pat.search(question)), None)


def fix_periods_and_level(question: str, p: Plan, today: date | None = None) -> list[tuple]:
    today = today or date.today()
    shared = p["shared"] = p.get("shared") or {}
    fixes: list[tuple] = []

    years = re.findall(r"(?:19|20)\d\d", question)
    ref = None
    if not years:
        ref = timeref.recent_period(question, today) or timeref.resolve(question, today)
    if ref:
        lo, hi = ref.year, (today.year if ref.open_end else ref.year)
        for cond in _conditions(p):
            cond.pop("year_from", None)
            cond.pop("year_to", None)
        shared["year_from"], shared["year_to"] = lo, hi
        fixes.append(("상대시점", ref.expr, lo, hi))

    marks = [(m.start(), int(m[0])) for m in YEAR_MARK.finditer(question)]
    inds = [i for i in p.get("indicators") or [] if i.get("scope") != "out"]
    found = [question.find(i.get("span") or "@@") for i in inds]
    span_at = sorted(at for at in found if at >= 0)
    interleaved = any(
        any(a < at < b for at in span_at) for (a, _), (b, _) in zip(marks, marks[1:], strict=False)
    )
    several_years = len({y for _, y in marks}) >= 2
    if several_years and not RANGE_WORD.search(question) and len(inds) >= 2 and interleaved:
        for ind in inds:
            at = question.find(ind.get("span") or "@@")
            before = [y for pos, y in marks if 0 <= at and pos < at]
            if before:
                override = ind["override"] = ind.get("override") or {}
                override["year_from"] = override["year_to"] = before[-1]
        shared.pop("year_from", None)
        shared.pop("year_to", None)
        by_indicator = [(i.get("span"), (i.get("override") or {}).get("year_from")) for i in inds]
        fixes.append(("지표별 연도", by_indicator))

    if shared.get("year_from") or shared.get("year_to"):
        for ind in inds:
            if (ind.get("override") or {}).get("year_from"):
                continue
            span = ind.get("span") or ""
            at = question.find(span) if span else -1
            before = question[max(0, at - 6) : at] if at > 0 else ""
            if PRESENT.search(span) or PRESENT.search(before):
                keep = list(ind.get("no_inherit") or [])
                ind["no_inherit"] = [*keep, *(k for k in ("year_from", "year_to") if k not in keep)]
                fixes.append(("현재 시점 지표", span))

    level = _level(question)
    if level:
        if shared.get("region_level") != level:
            fixes.append(("지역단위", shared.get("region_level"), level))
        shared["region_level"] = level
    elif shared.get("region_level") not in (None, "", "없음"):
        fixes.append(("지역단위 지움", shared.pop("region_level")))

    for cond in _conditions(p):
        if cond.get("year_to") and not cond.get("year_from"):
            cond["year_from"] = cond["year_to"]
        if cond.get("year_from") and not cond.get("year_to"):
            cond["year_to"] = cond["year_from"]
    return fixes


DERIVED = [
    (r"고용률|취업률|일하는 (?:사람|비율)|실업률", "성 연령 경제활동상태별 인구"),
    (r"성비|성별 불균형|성비 불균형", "성별 인구"),
    (r"황혼\s*이혼", "혼인지속기간별 이혼 건수"),
    (r"자연\s*(?:감소|증가)", "자연증가 출생 사망 건수"),
    (r"순유출|순유입|순이동|빠져나가", "순이동자수 이동자수"),
    (r"사유", "전입사유별 이동자수"),
    (r"노령화\s*지수|부양비|중위\s*연령", "주요 인구지표 노령화지수"),
    (r"고령\s*산모|35세 이상 산모|출산 연령", "모의 연령별 출생"),
    (r"저체중|출생아 체중|체중별", "출생아 체중별 출생"),
    (r"다태아|쌍둥이", "다태아 출생"),
    (r"미혼율|미혼 (?:비율|인구)", "혼인상태별 인구"),
    (r"본관|성씨", "본관별 인구"),
    (r"미혼모|미혼부|미혼 부모", "미혼모 미혼부"),
]
POPULATION_WORD = re.compile(
    r"인구|가구|출생|출산|사망|혼인|결혼|이혼|재혼|초혼|이동|전입|전출|외국인|다문화|이주배경"
    r"|장애|본관|성씨|노령|고령|산모|미혼|청년|노인|아동|학생|기대\s*(?:여명|수명)|생명표"
)
NOT_POPULATION = re.compile(r"가격|집값|전세|임금|소득|병원|의사")
REGION_ASK = re.compile(r"지역|어디|곳|시도|시군구|상위\s*\d+\s*개|하위\s*\d+")
INDICATOR_TERMS = re.compile(
    r"합계출산율|조출생률|조혼인율|조이혼율|출생아\s*수|사망자\s*수|혼인\s*건수|이혼\s*건수"
    r"|자연\s*(?:감소|증가)|순이동|순유출|평균\s*초혼\s*연령|초혼\s*연령|평균\s*출산\s*연령"
    r"|노령화\s*지수|중위\s*연령|외국인\s*(?:수|인구)|\d+\s*~\s*\d+\s*세\s*남성\s*외국인"
    r"|1인\s*가구|총인구|이주배경|장애인|미혼모|미혼부"
)
WHOLE_BEFORE = re.compile(r"전체\s*$")


def _text(ind: dict[str, Any]) -> str:
    return f"{ind.get('span') or ''} {ind.get('search') or ''}"


def _inside_span(question: str, term: re.Match, inds: list[dict[str, Any]]) -> bool:
    """찾은 지표 말이 더 긴 대상의 끝부분인가 ('기타 외국인 수'의 '외국인 수'): 빠진 지표가 아님"""
    for ind in inds:
        span = SEX_HEAD.sub("", ind.get("span") or "").strip()
        at = question.find(span) if span else -1
        if 0 <= at < term.start() < at + len(span):
            return True
    return False


def fix_indicators(question: str, p: Plan) -> list[tuple]:
    fixes: list[tuple] = []
    shared = p["shared"] = p.get("shared") or {}
    inds: list[dict[str, Any]] = p.setdefault("indicators", [])

    covered = " ".join(_text(i) for i in inds)
    for m in INDICATOR_TERMS.finditer(question):
        term = m[0]
        if search.norm(term) not in search.norm(covered) and not _inside_span(question, m, inds):
            inds.append(
                {"span": term, "search": term, "scope": "in", "role": "measure", "override": {}}
            )
            covered += " " + term
            fixes.append(("빠진 지표 추가", term))

    in_scope = [i for i in inds if i.get("scope") != "out"]
    for ind in inds:
        text = _text(ind)
        if (
            ind.get("scope") == "out"
            and POPULATION_WORD.search(text)
            and not NOT_POPULATION.search(text)
        ):
            ind["scope"] = "in"
            fixes.append(("범위 안으로", ind.get("search")))
        only_one = len(in_scope) == 1
        add = [
            canon
            for pattern, canon in DERIVED
            if re.search(pattern, text) or (only_one and re.search(pattern, question))
        ]
        if add:
            ind["search"] = " ".join([ind.get("search") or "", *dict.fromkeys(add)]).strip()

    for ind in in_scope:
        span = ind.get("span") or ""
        at = question.find(span)
        after_whole = at > 0 and WHOLE_BEFORE.search(question[max(0, at - 4) : at])
        if after_whole or span.startswith("전체"):
            keep = list(ind.get("no_inherit") or [])
            ind["no_inherit"] = [*keep, *(k for k in ("sex", "age") if k not in keep)]
            fixes.append(("전체 지표는 성별·연령 안 물려받음", span))

    asks_region = REGION_ASK.search(question)
    if (
        not _level(question)
        and asks_region
        and shared.get("region_level")
        in (
            None,
            "",
            "없음",
            "읍면동",
        )
    ):
        fixes.append(("지역 기본 시도", shared.get("region_level")))
        shared["region_level"] = "시도"
    return fixes


CONDITION_KEYS = ("region_level", "year_from", "year_to", "sex", "age")


def merged_conditions(
    shared: dict[str, Any] | None,
    override: dict[str, Any] | None,
    no_inherit: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in CONDITION_KEYS:
        for src in (override or {}, {} if k in no_inherit else (shared or {})):
            v = src.get(k)
            if v not in (None, "", "없음", 0):
                out[k] = v
                break
    return out


def render(ind: dict[str, Any], cond: dict[str, Any]) -> str:
    parts: list[str] = []
    year_from, year_to = cond.get("year_from"), cond.get("year_to")
    if year_from and year_to and year_from != year_to:
        parts.append(f"{year_from}~{year_to}년")
    elif year_from or year_to:
        parts.append(f"{year_from or year_to}년")
    text = ind["search"]
    if cond.get("region_level") and not re.search(r"시도|시군구|읍면동|구별|군별", text):
        parts.append(f"{cond['region_level']}별")
    if cond.get("age") and cond["age"] not in text:
        parts.append(cond["age"])
    if cond.get("sex") in ("남", "여") and not re.search("남|여", text):
        parts.append("남자" if cond["sex"] == "남" else "여자")
    elif cond.get("sex") == "남녀" and "성별" not in text:
        parts.append("성별")
    return " ".join([*parts, text])
