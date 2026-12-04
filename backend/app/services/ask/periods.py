"""이어 묻기에 쓰인 월, 연도, 상대 기간의 해석."""

import re
from datetime import date

from app.services import qa
from app.services.ask import rephrase
from app.services.language import timeref
from app.services.retrieval import slots

CONTEXT_YEAR = [
    (re.compile(r"전년도|전년|(?:그|직)\s*전\s*해|이전\s*해|직전\s*연도|한\s*해\s*전"), -1),
    (re.compile(r"다음\s*해|이듬해|다음\s*연도|익년|한\s*해\s*(?:뒤|후)"), 1),
    (rephrase.THAT_TIME, 0),
]
FULL_YEAR = re.compile(rf"(?:19|20)\d{{2}}{slots.NOT_YEAR_TAIL}")
YEAR_ONLY_REPLY = re.compile(
    rf"\s*{slots.YEAR.pattern}\s*(?:년도?\s*)?(?:(?:으로|로)\s*)?(?:은|는|도|만)?\s*(?:이?요)?"
    r"(?:\s*(?:보여|알려|바꿔)\s*(?:줘요?|주세요))?\s*[?.!]*"
)
# 기간 말을 빼고 남은 말이 이것뿐이면 기간만 바꾸는 말이다 ('12월은?', '2026년 상반기로 보여줘')
PERIOD_REPLY_REST = re.compile(
    r"(?:(?:으로|로)\s*)?(?:은|는|도|만)?\s*(?:이?요)?(?:\s*(?:보여|알려|바꿔)\s*(?:줘요?|주세요))?\s*[?.!]*"
)


def month_reply(question: str) -> dict | None:
    """달(과 연도)만 바꾸는 말 → 바꿀 조건 ('12월은?', '2026년 12월은?', '상반기는?', '3분기는?').
    새 질문의 달은 코드(qa.months_asked)가 읽는다: 이어 묻는 말도 같은 코드로 읽는다"""
    months = qa.months_asked(question)
    if not months:
        return None
    rest = qa.MONTH_SPAN.sub(" ", question)
    rest = qa.QUARTER.sub(" ", qa.MONTH_ONE.sub(" ", rest))
    for word in qa.HALF:
        rest = rest.replace(word, " ")
    changes: dict = {"months_each": months}
    if year := re.search(rf"{slots.YEAR.pattern}\s*년도?", rest):
        changes["year"] = int(year[1])
        rest = rest.replace(year[0], " ")
    return changes if PERIOD_REPLY_REST.fullmatch(" ".join(rest.split())) else None


def follow_year(question: str, conditions: dict, today: date | None = None) -> int | None:
    q = timeref.COMPARE_BASE.sub(" ", question)
    if FULL_YEAR.search(q) or slots.decades(q):
        return None
    base = conditions.get("end_year") or conditions.get("year")
    for pattern, step in CONTEXT_YEAR:
        if pattern.search(q):
            return int(base) + step if base else None
    ref = timeref.resolve(q, today)
    return ref.year if ref and not ref.open_end else None


# 'N년 전이랑 비교해줘' · 'N년 전보다 얼마나 늘었어?'에서 기간을 뺀 말
CHANGE_WORD = re.compile(
    r"(?:비교|차이|변화|변했|변한|바뀌었|달라졌|늘었|늘어났|줄었|줄어들었|증가|감소|많이|하면|했|됐|어|나|지"
    rf"|{rephrase.ENDING})*"
)


def years_before_changes(question: str, conditions: dict) -> dict | None:
    """앞 답의 해를 N년 전과 견주는 말이면 N년 전부터 그 해까지의 추이로. 다른 말이 있으면 None"""
    if conditions.get("type") not in ("value", "compare", "trend") or FULL_YEAR.search(question):
        return None
    refs = timeref.find(question)
    if len(refs) != 1 or refs[0]["kind"] != "compare_ago" or not refs[0].get("n"):
        return None
    if not all(CHANGE_WORD.fullmatch(w) for w in question.replace(refs[0]["expr"], " ").split()):
        return None
    last = conditions.get("end_year") or conditions.get("year") or timeref.data_end()
    return {"type": "trend", "start_year": last - refs[0]["n"], "end_year": last}


def recent_years(question: str) -> int | None:
    """숫자 연도 없는 후속 질문에서 '최근 N년'이나 'N년 동안'의 N을 찾는다."""
    if FULL_YEAR.search(question):
        return None
    for ref in timeref.find(question):
        if ref["kind"] in ("recent", "span") and ref.get("n"):
            return ref["n"]
    span = SPAN_TO.search(question)
    if span and PERIOD_CUE.search(question) and 1 < int(span[1]) <= 50:
        return int(span[1])
    return None


# 추이 뒤 '10년으로 늘려줘' · '기간을 3년으로': 기간 길이만 바꿈
SPAN_TO = re.compile(
    r"(?<![\d.])(\d{1,2})\s*년\s*(?:치|간|동안)?\s*(?:으로|로)(?=\s|$|[?.!~]|는|도|만)"
    r"(?!\s*(?:나눠|나누|나눈|묶어|묶은|끊어|단위))"
)
# 'N년으로'만으로는 기간 길이인지 줄여 말한 연도인지 모른다: '24년으로 바꿔줘'는 2024년이다.
# 기간을 말하는 낱말이 함께 있을 때만 길이로 본다 (나머지는 변경 추출이 읽는다)
PERIOD_CUE = re.compile(r"늘려|늘리|줄여|줄이|기간|최근|동안|\d\s*년\s*(?:치|간)")
