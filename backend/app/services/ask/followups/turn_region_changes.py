"""후속 질문이 바꾸는 지역 범위와 지역 묶음을 읽는다."""

from __future__ import annotations

import re
from typing import Any

from app.services import qa
from app.services.ask import ask_followup, ask_session, chart_views, periods, rephrase
from app.services.ask import conditions as ask_conditions
from app.services.ask.followups import turn_inheritance
from app.services.ask.turns.turn_request_kinds import FOLLOW_LEAD
from app.services.language import timeref
from app.services.statistics import indicators

ALTERNATIVE_REPLY_MAX = 40


AGREE = re.compile(r"^\s*(응|네|예|그래|좋아|그걸로|그거로|그것으로|그거)\b")


REPLY_TAIL = re.compile(r"(이랑|랑|하고|까지|으로요|로요|으로|로|이요|요|도|만|을|를|은|는|이|가)$")


def alternative_by_words(reply: str, answers: list[dict]) -> str | None:
    if len(reply.strip()) > ALTERNATIVE_REPLY_MAX or not answers:
        return None
    if len(answers) == 1 and AGREE.match(reply):
        return "0"
    words = [REPLY_TAIL.sub("", w) for w in re.findall(r"[가-힣]{2,}", reply)]
    words = [w for w in words if len(w) >= 2 and w not in {"포함", "포함해서", "기준"}]

    def text(a: dict) -> str:
        notes = " ".join(map(str, ((a.get("result") or {}).get("notes") or [])))
        return f"{a.get('answer') or ''} {notes}"

    hits = [i for i, a in enumerate(answers) if words and any(w in text(a) for w in words)]
    return str(hits[0]) if len(hits) == 1 else None


def pick_region(reply: str, options: list[str]) -> str | None:
    reply = reply.strip()
    if len(reply) > ask_session.REPLY_MAX_CHARS:
        return None
    if m := re.match(r"\s*([1-9])\s*번?", reply):
        index = int(m.group(1)) - 1
        return options[index] if index < len(options) else None
    said = re.sub(r"(이요|요|으로|로|입니다|이에요|예요)\s*[.!]?$", "", reply).replace(" ", "")
    if not said:
        return None
    exact = [o for o in options if o.replace(" ", "") == said]
    partial = [o for o in options if said in o.replace(" ", "")]
    for found in (exact, partial):
        if len(found) == 1:
            return found[0]
    return None


# 되물은 지역을 모두 고른 말: 나머지에는 보는 방식(비교 · 합계)과 요청 말만 남는다
ALL_OF_THEM = re.compile(
    r"(?<![가-힣])(?:둘|두\s*(?:곳|지역|군데|개)|양쪽|모두|전부|전체|각각|다)"
    r"(?:\s*다)?(?:요|를|을|의|은|는|로|으로)?(?![가-힣])"
)


SHOW_WORDS = re.compile(
    r"비교|차이|합계|합쳐서?|합친|합산|더해서?|더한|나란히|따로|같이|함께|그래프|차트|막대|표"
    r"|인구\s*수?|값|수치|(?:보여|알려|말해|해)\s*(?:줘|주세요|줄래|서)?|해서|하고|해|로|으로|요|줘"
    r"|의|를|을|은|는|좀"
)


def picks_all(reply: str) -> bool:
    """되물은 지역 후보를 모두 고른 답인가 ('둘 다 비교해서' · '합계로' · '각각')"""
    rest = ALL_OF_THEM.sub(" ", reply.strip())
    chosen = rest != reply.strip() or qa.patterns.SUM_WORDS.search(reply) or "비교" in reply
    return bool(chosen) and not re.sub(r"[\s.,!?]", "", SHOW_WORDS.sub(" ", rest))


# 묶어 답한 지역을 한 곳씩 보려는 말
APART = re.compile(
    r"(?<![가-힣])(?:각각|각자|각\s*지역(?:별로?)?|따로(?:\s*따로)?|하나씩|한\s*곳씩"
    r"|(?:지역|시도|시군구|구)\s*별로?|나눠서?|풀어서?)"
)


def members_apart(question: str, conditions: dict) -> dict | None:
    """'수도권 인구' 뒤의 '각각 보여줘': 묶음을 풀어 지역마다 답할 조건. 그런 말이 아니면 None"""
    regions = conditions.get("regions") or []
    if not conditions.get("group") or len(regions) < 2 or conditions.get("region_share"):
        return None
    rest = APART.sub(" ", question)
    if rest == question or re.sub(r"[\s.,!?]", "", SHOW_WORDS.sub(" ", rest)):
        return None
    c = {k: v for k, v in conditions.items() if k not in ("group", "groups", "aggregate")}
    return {**c, "type": "trend" if c.get("type") == "trend" else "compare"}


def members_together(question: str, conditions: dict) -> dict | None:
    """나란히 견준 지역 뒤의 '합계로' · '합쳐서 보여줘': 지역들을 한 덩어리로 답할 조건"""
    regions = conditions.get("regions") or []
    if conditions.get("type") not in ("compare", "trend") or len(regions) < 2:
        return None
    if conditions.get("groups") or conditions.get("region_share"):
        return None
    if not qa.patterns.SUM_WORDS.search(question):
        return None
    rest = ALL_OF_THEM.sub(" ", SHOW_WORDS.sub(" ", question))
    if re.sub(r"[\s.,!?]", "", qa.patterns.SUM_WORDS.sub(" ", rest)):
        return None
    named = (n for n, m in qa.REGION_GROUPS.items() if set(m) == set(regions))
    name = next(named, None) or " + ".join(regions)
    if conditions["type"] == "trend":
        return {**conditions, "group": name, "groups": [{"label": name, "members": regions}]}
    return {**conditions, "type": "value", "group": name, "aggregate": "sum"}


COMPOSITION_REQUEST = re.compile(r"구성비|구성\s*으로|비중\s*으로")


def composition_request(question: str) -> bool:
    q = question.strip()
    return (
        len(q) <= ask_session.REPLY_MAX_CHARS
        and bool(COMPOSITION_REQUEST.search(q) and chart_views.CHART_REQUEST.search(q))
        and not ask_followup.has_explicit_year(q)
        and not indicators.find_in_text(q)
    )


def region_sex_changes(question: str, conditions: dict) -> dict | None:
    """직전 지표를 지역별 · 남녀로 함께 나누라는 말의 지역 변경 ('시도별로 남녀 비교해줘')"""
    if not (by_region := REGION_SPLIT.search(question)):
        return None
    if not chart_views.only_sex_view_words(REGION_SPLIT.sub(" ", question)):
        return None
    return region_split_changes(by_region[0], conditions)


BY_GU = re.compile(r"(시군구|구|군)\s*(별|마다)")


BY_SIDO = re.compile(r"(시도|지역)\s*(별|마다)")


REGION_SPLIT = re.compile(r"(?<![가-힣])(?:시군구|구|군|시도|지역)\s*(?:별|마다)(?:로)?")


REGION_SPLIT_ONLY = re.compile(
    r"(?:시군구|구|군|시도|지역)\s*(?:별|마다)(?:로)?\s*"
    r"(?:(?:더\s*)?(?:자세히|자세하게|상세히|상세하게|구체적으로)\s*)?"
    r"(?:(?:보여|알려)\s*(?:줘요?|주세요|줄래요?)?)?\s*[?.!~]*"
)


def region_split_changes(question: str, conditions: dict) -> dict | None:
    q = question.strip()
    if (
        not REGION_SPLIT_ONLY.fullmatch(q)
        or len(q) > ask_session.REPLY_MAX_CHARS
        or indicators.find_in_text(q)
        or ask_followup.has_explicit_year(q)
        or turn_inheritance.said_region(q)
    ):
        return None
    regions = list(conditions.get("regions") or [])
    changes: dict[str, Any] = {"type": "rank"}
    if regions:
        changes["regions"] = {"op": "remove", "value": regions}
    if BY_GU.search(q):
        sido = conditions.get("sido") or turn_inheritance.sido_of(regions)
        return {**changes, "level": "시군구", "sido": sido} if sido else None
    if BY_SIDO.search(q):
        return {**changes, "level": "시도", "sido": None}
    return None


REGION_ONLY_REST = re.compile(
    rf"\s*{FOLLOW_LEAD}"
    r"(?:이랑|[\s,·와과랑하고및])*(?:광역시|특별시|특별자치시|특별자치도|시|도|군|구)?\s*"
    r"(?:의\s*경우(?:에)?|쪽|에서|에선)?\s*(?:은|는|도|이면|면)?\s*요?\s*"
    r"(?:어때요?|어떤가요?|어떤데요?|어떻게\s*(?:돼요?|되나요?|돼\?))?\s*[?.!~]*\s*"
)


# 순위 뒤 '경기도 안에서는?': 그 시도 안의 시군구 순위로
IN_SIDO_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?P<place>[가-힣]+?)\s*(?:안에서|안에선|내에서|내에선|안|내)\s*"
    r"(?:만|는|은|도)?\s*(?:순위|순위는|순위로)?\s*(?:어때요?|보여\s*줘요?|알려\s*줘요?)?\s*[?.!~]*\s*"
)


# 순위 뒤 '낮은 순으로' · '많은 순서로' · '오름차순'
ORDER_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:(?P<low>낮은|적은|작은)\s*(?:순|순서|쪽)|(?P<high>높은|많은|큰)\s*(?:순|순서|쪽)"
    r"|(?P<asc>오름차순|꼴찌부터)|(?P<desc>내림차순))\s*(?:부터|으로|로)?\s*(?:정렬)?\s*"
    r"(?:해|보여|바꿔)?\s*(?:줘요?|주세요)?\s*[?.!~]*\s*"
)


PERIOD_LENGTH_REPLY = re.compile(
    rf"\s*{FOLLOW_LEAD}(?:기간을?\s*)?(?:최근\s*)?\d{{1,2}}\s*년\s*(?:치|간|동안)?\s*(?:으로|로)?\s*"
    r"(?:만|은|는|도)?\s*(?:늘려|줄여|바꿔|보여|해|봐)?\s*(?:줘요?|주세요|줄래요?|봐요?)?\s*[?.!~]*\s*"
)


ALSO = re.compile(rf"^\s*{FOLLOW_LEAD}도\s*요?\s*(?:어때요?)?\s*[?.!~]*\s*$")


def only_regions(question: str) -> tuple[list[str], str] | None:
    q = question.strip()
    if len(q) > ask_session.REPLY_MAX_CHARS:
        return None
    if indicators.find_in_text(q) or ask_followup.has_explicit_year(q):
        return None
    regions = indicators.find_regions(q)
    if not regions:
        return None
    rest = q
    for name in sorted(regions, key=len, reverse=True):
        rest = rest.replace(name, " ")
    if not REGION_ONLY_REST.fullmatch(rest):
        return None
    return regions, rest


def _several_places(regions: list[str], rest: str) -> bool:
    return len(regions) > 1 and bool(re.search(r"랑|와|과|하고|및|,|·", rest))


def region_only_changes(question: str, conditions: dict) -> dict | None:
    if conditions.get("type") in ("rank", None):
        return None
    if not (found := only_regions(question)):
        return None
    regions, rest = found
    if len(regions) > 1 and not _several_places(regions, rest):
        return None
    return {"regions": {"op": "add" if ALSO.match(rest) else "set", "value": regions}}


def compare_region_changes(question: str, conditions: dict, changes: dict) -> dict | None:
    """'부산 평균이랑 견줘 줘': 비교로 바꾸면서 말한 지역을 변경 추출이 빠뜨렸다.
    말한 지역을 더한다"""
    if changes.get("type") != "compare" or changes.get("regions"):
        return None
    current = list(conditions.get("regions") or [])
    said = [
        name
        for name in indicators.find_regions(question)
        if indicators.resolve_region(name).get("status") == "ok"
        and not any(ask_conditions._same_region(name, r) for r in current)
    ]
    if not said:
        return None
    if not current:
        said = ["전국", *said]  # 지역을 말하지 않은 앞 질문은 전국: 비교에 남긴다
    return {**changes, "regions": {"op": "add", "value": said}}


# '송파구랑 비교하면 어디가 많아?'에서 지역을 뺀 말
VERSUS_WORD = re.compile(
    r"(?:비교|견주|견줘|차이|어디|어느|쪽|곳|누가|더|많|적|높|낮|크|커|작|큰|하면|아|어|나|지|보다"
    rf"|{rephrase.ENDING})*"
)


VERSUS = re.compile(r"비교|견[주줘]|차이|보다|어디|어느|누가")


def versus_changes(question: str, conditions: dict) -> dict | None:
    """앞 답의 지역을 말한 지역과 견주는 말이면 지역을 더한 비교로. 다른 조건이 있으면 None"""
    if conditions.get("type") not in ("value", "compare", "trend") or not VERSUS.search(question):
        return None
    if timeref.find(question) or periods.FULL_YEAR.search(question) or qa.extract_ages(question):
        return None
    if conditions.get("region_share") or re.search(r"남자|여자|남성|여성|남녀", question):
        return None
    rest, named = rephrase._leftover(question)
    if named or not all(VERSUS_WORD.fullmatch(word) for word in rest):
        return None
    return compare_region_changes(question, conditions, {"type": "compare"})


def out_of_range_period(changes: dict, state: dict) -> dict:
    """범위 밖이라 답하지 못한 연도 뒤 '있는 데까지만': 변경 추출은 끝 연도(자료 마지막 해)만
    준다. 앞 연도(2060)를 시작으로 이어받으면 2025~2060 기간이 되니, 끝 연도 한 해로 본다"""
    if (
        (state.get("last") or {}).get("status") != "out_of_range"
        or state["conditions"].get("start_year")
        or changes.get("year")
        or changes.get("start_year")
        or not changes.get("end_year")
    ):
        return changes
    rest = {k: v for k, v in changes.items() if k != "end_year"}
    return {**rest, "year": changes["end_year"]}


# 순위 답 뒤 앞 답의 지역을 가리키는 말 ('거기 사망자는?' · '그 지역 혼인 건수는?' · '1위 지역은?').
# '11위' · '21위'의 끝자리 1위는 아니다
POINTED_REGION = re.compile(
    r"거기|그곳|그\s*(?:지역|시도|도시|곳|동네)"
    r"|(?<!\d)1\s*위(?:\s*(?:지역|시도|한\s*곳|인\s*곳))?"
)


def ranked_regions(result: dict) -> list[str]:
    """순위 답의 1위 지역 이름. 값이 같아 공동 1위면 그 지역 모두"""
    rows = [
        r
        for r in result.get("ranking") or []
        if isinstance(r.get("region"), str) and r.get("region")
    ]
    if not rows:
        return []
    rows.sort(key=lambda r: r.get("rank") if r.get("rank") is not None else 10**9)
    first = rows[0].get("rank")
    if first is None:
        return [rows[0]["region"]]
    return [r["region"] for r in rows if r.get("rank") == first]


def pointed_region_changes(question: str, state: dict, changes: dict) -> dict | None:
    """순위 답 뒤 '거기 사망자는?': '거기'는 앞 답의 1위 지역(공동 1위면 그 지역 모두)이다.
    변경 추출이 [직전 답]에서 지역을 찾아 적어야 하는데 자주 비워 두어, 순위 유형이 남아 새 지표의
    순위로 답했다. 코드가 1위 지역으로 바꾸고, 순위 유형만 값으로 바꾼다 (변경 추출이 추이 ·
    비교로 적었으면 그 유형과 기간은 그대로)"""
    if state["conditions"].get("type") != "rank" or not POINTED_REGION.search(question):
        return None
    if indicators.find_regions(POINTED_REGION.sub(" ", question)):
        return None  # 지역을 직접 말했다
    ranked = (state.get("last") or {}).get("ranked") or []
    if not ranked:
        return None
    dropped = ("regions", "type", "top", "ascending", "level", "sido", "within")
    rest = {k: v for k, v in changes.items() if k not in dropped}
    kind = changes.get("type")
    if kind not in ask_conditions.TYPES or kind in ("value", "rank"):
        kind = "compare" if len(ranked) > 1 else "value"
    return {**rest, "regions": {"op": "set", "value": list(ranked)}, "type": kind}
