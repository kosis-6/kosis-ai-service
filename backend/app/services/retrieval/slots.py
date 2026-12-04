from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import date as date
from importlib import import_module
from typing import Any

from app.prompts.search import SLOT_SYSTEM as SLOT_SYSTEM
from app.prompts.search import SLOT_SYSTEM_GEMMA as SLOT_SYSTEM_GEMMA
from app.services.llm import llm_calls, prefetch, search_llm
from app.services.llm.hcx_client import HcxError
from app.services.qa import understand_merged
from app.services.retrieval.query import slot_correction

MODEL = "HCX-007"


QUERY_TYPES = {"find_table", "ambiguous", "not_statistics"}


REGION_LEVELS = ("시도", "시군구", "읍면동")


SIDO = {
    "서울특별시": ["서울"],
    "부산광역시": ["부산"],
    "대구광역시": ["대구"],
    "인천광역시": ["인천"],
    "광주광역시": ["광주"],
    "대전광역시": ["대전"],
    "울산광역시": ["울산"],
    "세종특별자치시": ["세종"],
    "경기도": ["경기"],
    "강원특별자치도": ["강원", "강원도"],
    "충청북도": ["충북"],
    "충청남도": ["충남"],
    "전북특별자치도": ["전북", "전라북도"],
    "전라남도": ["전남"],
    "경상북도": ["경북"],
    "경상남도": ["경남"],
    "제주특별자치도": ["제주", "제주도"],
}


SIDO_ALIAS = {alias: name for name, aliases in SIDO.items() for alias in [name, *aliases]}


for _name, _aliases in SIDO.items():
    if _name.endswith(("특별시", "광역시", "특별자치시")) and _aliases[0] != "광주":
        SIDO_ALIAS.setdefault(_aliases[0] + "시", _name)


COUNT_UNIT = r"(?:명|가구|개월|개|건|원|곳|채|톤|평|달러|회|번|위|배|시간|일|마리|권|호)"


LATIN_UNIT = r"(?:%|㎡|㎢|km|kg|ha|m²)"


COMPARE_WORD = r"(?:이상|이하|미만|초과|이내|넘|정도|가량|남짓|안팎|내외|쯤|보다|가까이)"


COUNT_SUFFIX = r"(?:당|씩|짜리|규모|수준|대|째)"


COUNT_JOSA = r"(?:이나|에서|으로|에게|까지|부터|보다|[이을은의도가인를에만로과와])"


UNIT_END = rf"(?:{COUNT_SUFFIX}?{COUNT_JOSA}?(?![가-힣])|{COMPARE_WORD})"


COUNT_PREFIX = r"(?:[만천여]\s*){0,2}"


ATTACHED_COUNT = rf"(?:{COUNT_PREFIX}{COUNT_UNIT}{UNIT_END}|\s*{LATIN_UNIT}|여(?![가-힣]))"


SPACED_COUNT = (
    rf"\s+{COUNT_PREFIX}"
    rf"(?:명{UNIT_END}|{COUNT_UNIT}(?:이|을|은|가|를)?\s*{COMPARE_WORD})"
)


COUNT_RANGE = rf"\s*(?:~|-|에서|부터)\s*\d[\d,]*\s*{COUNT_PREFIX}(?:{COUNT_UNIT}|{LATIN_UNIT})"


BARE_COMPARE = r"\s*(?:이상|이하|미만|초과|넘)"


COHORT_TAIL = r"\s*년(?:대(?!비)|생)"


NOT_YEAR_TAIL = (
    rf"(?!\d|\s*세대|{ATTACHED_COUNT}|{SPACED_COUNT}|{COUNT_RANGE}|{BARE_COMPARE}|{COHORT_TAIL})"
)


YEAR = re.compile(rf"(?<!\d)((?:19|20)\d{{2}}){NOT_YEAR_TAIL}")


SHORT_YEAR = re.compile(
    r"(?<![\d~])'?(\d{2})\s*년(?!\s*(?:전|후|뒤|간|동안|생|대|째|만|마다|이상|이하|이내|미만|차|넘|넘게|넘는|넘은|가까이|정도|쯤|남짓))"
)


DECADE_PART = (
    r"(?:\s*(초반|중반|후반|말기|초|말)"
    r"(?=$|[^가-힣]|에|의|부터|까지|은|는|도|을|를|이|가|과|와|쯤|무렵))?"
)


DECADE = re.compile(rf"(?<!\d)((?:19|20)\d0)\s*년대(?!비|생){DECADE_PART}")


SHORT_DECADE = re.compile(rf"(?<![\d~])'?(\d0)\s*년대(?!비|생){DECADE_PART}")


DECADE_PARTS = {
    "초반": (0, 3), "초": (0, 3), "중반": (4, 6), "후반": (7, 9), "말": (7, 9), "말기": (7, 9),
}  # fmt: skip


BIRTH_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*년(대)?생")


SHORT_BIRTH_YEAR = re.compile(r"(?<![\d~])'?(\d{2})\s*년(대)?생")


SHORT_YEAR_PIVOT = 50


PROJECTION = re.compile(r"앞으로|예측|전망|미래|추계|장래|될까|될지|예상")


NEGATION_WORDS = (
    r"(?:말고|빼고|빼면|뺀|제외하고|제외한|제외하면|제외|제하고|아닌|아니고|아니라|"
    r"이외의|이외에|외의)"
)


NEGATION = re.compile(
    r"([가-힣A-Za-z0-9]+(?:\s+[가-힣A-Za-z0-9]+)?)\s*(?:은|는|을|를|이|가)?\s*" + NEGATION_WORDS
)


NEG_LINK = r"(?:이랑|랑|하고|과|와|이나|나|및|또는)"


NEG_LINK_WORDS = {"및", "또는", "그리고", "혹은"}


NEG_CLAUSE_WORDS = {"단", "다만", "하지만", "그런데", "근데", "대신"}


NEG_LINK_TAIL = re.compile(NEG_LINK + r"$")


NEGATION_SKIP = {
    "사람", "것", "거", "분", "애들", "통계", "표", "자료", "이상", "이하", "미만",
    "한국", "우리나라", "국내", "중에", "중", "그", "이", "저", "다른", "같은",
}  # fmt: skip


MARRIAGE = re.compile(r"결혼|혼인|이혼|배우자|부부|신랑|신부")


FOREIGN_WIFE = re.compile(
    r"(?:외국인?|다문화)\s*(?:아내|부인|여자|여성|신부|와이프)|(?:한국인?|내국인)\s*(?:남편|남자|남성|신랑)"
)


FOREIGN_HUSBAND = re.compile(
    r"(?:외국인?|다문화)\s*(?:남편|남자|남성|신랑)|(?:한국인?|내국인)\s*(?:아내|부인|여자|여성|신부|와이프)"
)


LEVEL_WORDS = [
    ("읍면동", re.compile(r"읍면동|(?<![가-힣])(?:읍|면|동)별|(?<![가-힣])(?:읍|면|동)\s*단위")),
    (
        "시군구",
        re.compile(
            r"시군구|시·군·구|(?<![가-힣])(?:구|시군|군)별|(?<![가-힣])(?:구|군)\s*단위"
            r"|우리\s*(?:구|군)(?:(?![가-힣])|(?=(?:로|에서|에|는|은|의|가|를|도)(?![가-힣])))|동네"
        ),
    ),
    ("시도", re.compile(r"시도|시·도")),
]


MALE = re.compile(r"남자|남성|남아")


SPOUSE_PAIR = re.compile(
    r"(?:남자|남성|여자|여성)\S*\s+(?:\S+\s+){0,2}(?:여자|여성|남자|남성)\S*?"
    r"(?:랑|와|과|하고)\s*(?:결혼|혼인|재혼)"
)


FEMALE = re.compile(r"여자|여성|여아")


BOTH_SEX = re.compile(r"남녀|(?<![구특])성별")


TOTAL_SEX = re.compile(r"남녀\s*(?:합계|전체|합산)|(?<![구특])성별\s*(?:합계|전체)")


SEX_VALUES = {"남", "여", "남자", "여자", "남성", "여성", "계", "전체"}


REGION_CLASS = re.compile(
    r"(?:시도|시군구|읍면동|지역|행정구역|시·도|시·군·구|구|시군|군|읍|면|동)별?"
)


AGE = re.compile(r"\d+\s*세")


ANALYSIS = re.compile(
    r"비율|비중|순위|상위\s*\d*\s*(?:개국|개)?|하위\s*\d*\s*(?:개국|개)?|추이|변화|시점별|시계열|"
    r"가장\s*(?:많은|높은|낮은|적은)|(?<!\d)\d+\s*위\s*(?:까지|안|이내)?(?![가-힣])"
)


HOUSEHOLDER_SEX = re.compile(r"(?:남자|남성|여자|여성)\s*가구주")


def empty_slots(question: str) -> dict[str, Any]:
    return {
        "question": question.strip(),
        "topic": question.strip(),
        "target": None,
        "conditions": {
            "classes": [],
            "items": [],
            "sex": None,
            "region": None,
            "region_level": None,
            "year": None,
            "year_end": None,
        },
        "query_type": "find_table",
        "parse_error": False,
        "projection": False,
        "exclude": [],
        "llm_exclude": [],
        "spouse": None,
        "age": None,
        "search_query": None,
        "time_ref": None,
        "decades": [],
        "birth_years": [],
    }


TEMPERATURES = (0.1, 0.5)


@llm_calls.staged("slots")
async def _chat(question: str, temperature: float = TEMPERATURES[0]) -> str:

    def request(llm: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        system = SLOT_SYSTEM_GEMMA if llm == "gemma" else SLOT_SYSTEM
        messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]
        return messages, {
            "thinking": {"effort": "none"},
            "topP": 0.8,
            "topK": 0,
            "maxCompletionTokens": 512,
            "temperature": temperature,
            "repetitionPenalty": 1.1,
        }

    result, _ = await search_llm.ask(MODEL, request)
    return result.content


def _json_object(text: str) -> dict[str, Any] | None:
    decoder, i = json.JSONDecoder(), 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, _ = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            return obj
        i += 1
    return None


async def _ask(question: str) -> tuple[dict[str, Any] | None, list[str]]:
    """LLM에 검색 조건을 묻고 JSON을 읽는다.

    처음 온도로 읽지 못하면 다음 온도로 한 번 더 묻는다.

    Returns:
        읽은 JSON과 원문들. 읽지 못하면 JSON은 None.
    """
    raws: list[str] = []
    parsed = None
    try:
        for temperature in TEMPERATURES:
            raws.append(await _chat(question, temperature))
            parsed = _json_object(raws[-1])
            if parsed is not None:
                break
    except HcxError as e:
        raws.append(f"HcxError: {e}")
    return parsed, raws


def begin(question: str) -> None:
    """질문 이해(HCX)와 함께 슬롯 추출을 미리 시작한다 (prefetch).

    뽑은 JSON 이 없으면 받는 곳이 직접 다시 부른다.
    """

    async def ask() -> tuple[dict[str, Any], list[str]] | None:
        parsed, raws = await _ask(question)
        return (parsed, raws) if parsed is not None else None

    prefetch.begin(prefetch.SLOTS, question, ask)


async def extract(question: str, trace: dict[str, Any] | None = None) -> dict[str, Any]:
    if (kept := understand_merged.take(question)) is not None:
        if trace is not None:
            trace["hcx_raw"] = ["(질문 이해에서 함께 뽑음)"]
        return kept
    if (early := await prefetch.take(prefetch.SLOTS, question)) is not None:
        parsed, raws = early
        raws = ["(질문 이해와 함께 미리 뽑음)", *raws]
    else:
        parsed, raws = await _ask(question)
    if trace is not None:
        trace["hcx_raw"] = raws
    if parsed is None:
        slots = empty_slots(question)
        slots["parse_error"] = True
        return slot_correction.correct(question, slots)
    return slot_correction.correct(question, normalize(question, parsed))


def normalize(question: str, parsed: dict[str, Any]) -> dict[str, Any]:
    slots = empty_slots(question)
    cond = parsed.get("conditions") if isinstance(parsed.get("conditions"), dict) else {}
    slots["topic"] = slot_correction._text(parsed.get("topic")) or question.strip()
    slots["search_query"] = slot_correction._text(parsed.get("search_query"))
    slots["target"] = slot_correction._text(parsed.get("target"))
    slots["llm_exclude"] = slot_correction._texts(parsed.get("exclude"))
    if parsed.get("query_type") in QUERY_TYPES:
        slots["query_type"] = parsed["query_type"]
    c = slots["conditions"]
    c["classes"] = slot_correction._texts(cond.get("classes"))
    c["items"] = slot_correction._texts(cond.get("items"))
    c["sex"] = cond.get("sex") if cond.get("sex") in ("전체", "남", "여") else None
    c["region"] = slot_correction._text(cond.get("region"))
    c["region_level"] = (
        cond.get("region_level") if cond.get("region_level") in REGION_LEVELS else None
    )
    c["year"] = slot_correction._year(cond.get("year"))
    c["year_end"] = slot_correction._year(cond.get("year_end"))
    return slots


NEG_AFTER = re.compile(NEGATION_WORDS + r"|빼|제외")


NEG_WINDOW = 20


_SIDO_HEAD = re.compile(
    "^(?:" + "|".join(sorted({*SIDO_ALIAS, *SIDO_ALIAS.values()}, key=len, reverse=True)) + ")"
)

_MOVED = {
    "_misread_by_regex": "app.services.retrieval.query.slot_correction",
    "age_label": "app.services.retrieval.query.cohort_terms",
    "birth_ages": "app.services.retrieval.query.cohort_terms",
    "birth_expr": "app.services.retrieval.query.cohort_terms",
    "birth_spans": "app.services.retrieval.query.cohort_terms",
    "birth_years": "app.services.retrieval.query.cohort_terms",
    "correct": "app.services.retrieval.query.slot_correction",
    "decades": "app.services.retrieval.query.cohort_terms",
    "entry_cohort_years": "app.services.retrieval.query.cohort_terms",
    "negated_words": "app.services.retrieval.query.slot_correction",
    "our_district_misread": "app.services.retrieval.query.slot_correction",
    "short_years": "app.services.retrieval.query.cohort_terms",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    question = " ".join(sys.argv[1:]) or "2024년 부산 시군구별 혼인 귀화자 수"
    trace: dict[str, Any] = {}
    print(json.dumps(asyncio.run(extract(question, trace)), ensure_ascii=False, indent=2))
    print("\nHCX 원본:", trace["hcx_raw"])
