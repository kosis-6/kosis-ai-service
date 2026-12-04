import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date

from app.prompts import rephrase as prompt
from app.services.calculation import computing
from app.services.language import agegroup, timeref
from app.services.llm import llm_calls, llm_json, search_llm
from app.services.observability import flow
from app.services.qa import grounding, parsing, patterns
from app.services.statistics import indicators
from app.services.table_binding import dict_binding

logger = logging.getLogger(__name__)

MODEL = "HCX-007"
MAX_TOKENS = 200
FOLLOWUP = "followup"
RELATIONS = ("new", FOLLOWUP)

MALE = re.compile(r"남자|남성|남편|남아|남녀|성별|성비")
FEMALE = re.compile(r"여자|여성|아내|여아|남녀|성별|성비")
YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
ENDING = (
    r"알려|보여|그려|찾아|정리|해|줘요?|주세요|줄래요?|싶어요?|궁금해요?|바꿔"
    r"|몇|얼마나?|무엇|뭐|언제|명|건|가구|세|살|개|년|월|말"
    r"|그럼|그러면|그렇다면|그리고|혹시|좀|이?야|이에요|예요|인가요?|입니까|되나요|돼요?|어때요?|보면"
    r"|으로|로|에서|에는|에|까지|부터|이랑|랑|하고|과|와|의|은|는|이|가|을|를|도|만|대|간|중|요"
    r"|\d+|[~∼\-·,.?!%()]"
)
PLAIN_WORD = re.compile(
    r"(?:(?:시도|시군구|지역|연도|연령대?|나이|성|남녀|구|군)별|추이|변화량?|증감|비교|순위"
    r"|가장|제일|높은|낮은|많은|적은|상위|하위|시도|시군구|지역|곳|어디"
    r"|총|전체|현재|기준|최신|통계|수치|현황|그래프|차트|지도|막대|꺾은|선|표|모두|각각"
    rf"|{ENDING})*"
)
CONDITION_WORD = re.compile(rf"(?:상위|하위|시도|시군구|기준|최신|{ENDING})*")
BIRTH_YEARS = re.compile(r"(?:(?:19|20)?\d{2})\s*년대?\s*생")
RATE_WORD = re.compile(rf"(?:비율|비중|퍼센트|프로|%){CONDITION_WORD.pattern}")


@dataclass(frozen=True)
class Reading:
    """풀어 쓴 질문.

    followup: 앞 대화의 조건을 이어받은 말인가.
    """

    question: str
    followup: bool


def _leftover(question: str) -> tuple[list[str], bool]:
    """통계 이름과 조건을 뺀 낱말과, 통계 이름이 있었는지를 준다.

    조건은 지역, 기간, 성별, 연령, 태어난 해다.
    """
    text = agegroup.native_to_digits(question)
    chars = list(text)
    where = [i for i, char in enumerate(text) if not char.isspace()]
    names = indicators.find_in_text(text)
    spans = [(where[start], where[end - 1] + 1) for start, end, _ in names]
    spans += [(start, end) for start, end, _ in indicators.region_mentions(text)]
    spans += [(start, end) for start, end, _ in agegroup.spans(text)]
    spans += [(start, end) for start, end, _ in parsing.age_spans(text)]
    spans += [m.span() for m in indicators.NATIONAL_WORDS.finditer(text)]
    spans += [m.span() for m in re.finditer(r"남녀|남자|여자|남성|여성", text)]
    spans += [m.span() for m in BIRTH_YEARS.finditer(text)]
    for ref in timeref.find(text):
        spans += [m.span() for m in re.finditer(re.escape(ref["expr"]), text)]
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars).split(), bool(names)


def plain(question: str) -> bool:
    """통계 이름과 조건만으로 된 분명한 말인가 ('2025년 서울 출생아 수 알려줘')."""
    rest, named = _leftover(question)
    return named and all(PLAIN_WORD.fullmatch(word) for word in rest)


def only_conditions(question: str) -> bool:
    """통계 이름 없이 바꿀 조건만 말했나 ('2020년 부산 남자는?')."""
    rest, named = _leftover(question)
    return not named and all(CONDITION_WORD.fullmatch(word) for word in rest)


def bare_rate(question: str) -> bool:
    """비율로 바꿔 달라는 말뿐인가 ('비율로 알려줘').

    무엇의 비율인지는 앞 대화를 봐야 안다.
    """
    rest, named = _leftover(question)
    words = [word for word in rest if not CONDITION_WORD.fullmatch(word)]
    return bool(not named and words and all(RATE_WORD.fullmatch(word) for word in words))


TO_USER = re.compile(
    r"명확하지\s*않|(?:제공|말씀|입력|알려)해?\s*(?:주세요|주시)|구체적(?:인|으로)"
)


def _relative_periods(text: str) -> set[frozenset[tuple]]:
    return {
        frozenset((key, value) for key, value in ref.items() if key != "expr")
        for ref in timeref.find(text)
    }


def settle(question: str, restated: str, talk: str) -> tuple[str | None, str]:
    """LLM이 풀어 쓴 문장이 사용자의 말을 지켰는지 본다.

    지어낸 연도는 지우고, 말한 조건이 빠졌거나 없던 지역이 생겼으면 버린다.

    Args:
        question: 사용자가 한 말.
        restated: LLM이 풀어 쓴 문장.
        talk: 앞 대화의 질문, 조건, 답.

    Returns:
        쓸 문장과, 고친 내용이나 버린 이유. 버리면 문장은 None.
    """
    restated = " ".join(restated.split())
    if TO_USER.search(restated) and not TO_USER.search(question):
        return None, "질문이 아니라 사용자에게 하는 말"
    said_years = set(YEAR.findall(question))
    known_years = said_years | set(YEAR.findall(talk))
    if resolved := timeref.resolve(question, date.today()):
        known_years.add(str(resolved.year))
    made_up = sorted({year for year in YEAR.findall(restated) if year not in known_years})
    if len(made_up) > 1:
        return None, f"없던 기간 {made_up[0]}~{made_up[-1]}"
    if made_up:
        restated = re.sub(
            rf"{made_up[0]}\s*년\s*(?:\d{{1,2}}\s*월\s*)?(?:말\s*)?(?:기준\s*)?(?:에는|에|의)?\s*",
            "",
            restated,
        ).strip()
    if missing := said_years - set(YEAR.findall(restated)):
        return None, f"말한 연도 {', '.join(sorted(missing))} 빠짐"
    if (months := computing.months_asked(question)) and months != computing.months_asked(restated):
        return None, "말한 월 또는 월 범위가 달라짐"
    if (periods := _relative_periods(question)) and periods != _relative_periods(restated):
        return None, "말한 상대 기간이 달라짐"
    texts = (question, restated, talk)
    said, wrote, before = (set(indicators.find_regions(t)) - {"전체"} for t in texts)
    places = {t: _places(t) for t in said | wrote | before}
    if missing := [r for r in said if not any(places[r] & places[w] for w in wrote)]:
        return None, f"말한 지역 {', '.join(missing)} 빠짐"
    if lost := [word for word, _ in grounding.said_groups(question) if word not in restated]:
        return None, f"말한 묶음 {', '.join(lost)} 빠짐"
    known = set().union(*(places[k] for k in said | before), _group_places(f"{question} {talk}"))
    if added := [r for r in wrote if not places[r] & known]:
        return None, f"없던 지역 {', '.join(added)}"
    if narrowed := _narrowed(question, restated):
        return None, f"말하지 않은 {narrowed}까지 좁힘"
    for sex, pattern in (("남자", MALE), ("여자", FEMALE)):
        if pattern.search(question) and not pattern.search(restated):
            return None, f"말한 성별 {sex} 빠짐"
    ages = {tuple(band) for band in parsing.extract_ages(question)}
    if not ages <= {tuple(band) for band in parsing.resolved_ages(restated)}:
        return None, "말한 연령 빠짐"
    rewritten_rate = _asks_rate(restated)
    if patterns.asks_rate(question) and not rewritten_rate:
        return None, "비율을 물었는데 비율이 아님"
    if patterns.COUNT_ASK.search(question) and rewritten_rate and not _asks_rate(question):
        return None, "개수를 물었는데 비율로 바뀜"
    asked_indicators = {name for *_, name in indicators.find_in_text(question)}
    rewritten_indicators = {name for *_, name in indicators.find_in_text(restated)}
    if missing := asked_indicators - rewritten_indicators:
        return None, f"말한 지표 {', '.join(sorted(missing))} 빠짐"
    return restated or None, f"없던 연도 {made_up[0]} 지움" if made_up else ""


MEASURE = {"수", "비율", "비중", "건수", "인구", "평균", "율", "률", "명", "가구"}
JOSA = re.compile(r"(?<=[가-힣])(?:은|는|이|가|을|를|의)$")


def _narrowed(question: str, restated: str) -> str | None:
    """말한 대상에 말하지 않은 대상을 둘 이상 붙였는지 본다.

    Returns:
        덧붙은 통계 이름. 없으면 None.
    """
    said = "".join(question.split())
    known = {name for *_, name in indicators.find_in_text(question)}
    for *_, name in indicators.find_in_text(restated):
        words = [w for w in name.split() if w not in MEASURE]
        extra = [w for w in words if w not in said]
        if name not in known and len(extra) >= 2 and len(extra) < len(words):
            return " ".join(extra)
    return None


def renamed(question: str, restated: str, vocab: set[str]) -> str | None:
    """통계표 항목 이름 그대로 말한 통계를 다른 통계로 바꿨는지 본다.

    Args:
        question: 사용자가 한 말.
        restated: LLM이 풀어 쓴 문장.
        vocab: 통계표 항목 이름.

    Returns:
        바뀌기 전 통계 이름. 바뀌지 않았으면 None.
    """
    words = [JOSA.sub("", w) for w in re.findall(r"[가-힣0-9]+", question)]
    wrote = "".join(restated.split())
    for size in (4, 3, 2):
        for at in range(len(words) - size + 1):
            said = words[at : at + size]
            core = [w for w in said if w not in MEASURE]
            if said[-1] not in MEASURE or not core or "".join(said) not in vocab:
                continue
            if indicators.find_in_text(" ".join(said)) or agegroup.spans(" ".join(said)):
                continue
            if not all(w in wrote for w in core):
                return " ".join(said)
    return None


def _group_places(text: str) -> set[str]:
    """묶어 부른 이름('수도권' · '충청도')에 든 지역들."""
    group = grounding.region_group(text)
    return set().union(*(_places(r) for r in group[1])) if group else set()


def _places(name: str) -> set[str]:
    """같은 곳을 다르게 쓴 이름('서울' · '서울특별시' · '충청도'와 두 도)을 견줄 코드."""
    if name in patterns.REGION_GROUPS:
        return set().union(*(_places(r) for r in patterns.REGION_GROUPS[name]))
    found = indicators.resolve_region(name)
    return {found["region_code"]} if found.get("status") == "ok" else {name}


def _asks_rate(text: str) -> bool:
    if patterns.asks_rate(text) or re.search(
        r"(?:율|률|구성비)(?:[은는이가을를의]|\s|[?.!]|$)", text
    ):
        return True
    specs = indicators.specs()
    return any(
        (specs.get(name) or {}).get("unit") == "%" for *_, name in indicators.find_in_text(text)
    )


def _names() -> list[str]:
    return [name for name in indicators.specs() if name not in indicators.SET_BY_CODE]


def _system(talk: str) -> str:
    return (
        prompt.SYSTEM.replace("{TODAY}", date.today().isoformat())
        .replace("{INDICATORS}", ", ".join(_names()))
        .replace("{TALK}", talk or "(첫 질문)")
    )


@llm_calls.staged("rephrase")
async def _ask(question: str, talk: str) -> dict:
    result, _ = await search_llm.ask_json(MODEL, _system(talk), question, prompt.SCHEMA, MAX_TOKENS)
    return llm_json.loads(result.content)[0] or {}


UNNAMED = re.compile(
    r"(?<![가-힣])(?:(?:해당|이|그|앞|직전)\s*)?(?:지표|통계|수치)(?=[의를을는은가이]?\s)"
)


def _name_subject(question: str, restated: str, subject: str) -> str:
    """LLM이 통계 이름을 쓰지 않고 '지표'라고만 쓴 자리에 앞 대화의 통계 이름을 넣는다."""
    if not subject or UNNAMED.search(question) or indicators.find_in_text(restated):
        return restated
    return UNNAMED.sub(subject, restated, count=1)


THAT_TIME = re.compile(
    r"(?<![가-힣])(?:그때(?!그때)|그\s*(?:해|시기|당시|시점|연도)(?![가-힣]{2}))"
)


async def read(
    question: str, talk: str = "", subject: str = "", when: int | None = None
) -> Reading | None:
    """일상 표현이나 앞 대화에 기대는 말을 완전한 통계 질문으로 풀어 쓴다.

    Args:
        question: 사용자가 한 말.
        talk: 앞 대화의 질문, 조건, 답.
        subject: 앞 대화가 보던 통계 이름.
        when: 앞 답의 해.

    Returns:
        풀어 쓴 질문. 고칠 것이 없거나, 통계를 묻는 말이 아니거나, LLM이 실패하면 None.
    """
    original = question
    if when:
        question = THAT_TIME.sub(f"{when}년", question)
    try:
        out = await _ask(question, talk)
    except Exception as error:
        logger.warning("질문 풀어 쓰기 실패 → 사용자 말 그대로: %s", type(error).__name__)
        return None
    relation, restated = out.get("relation"), str(out.get("question") or "")
    if relation not in RELATIONS or not restated.strip():
        flow.add("질문 풀어 쓰기", str(relation or "실패"), "사용자 말 그대로")
        return None
    if relation == FOLLOWUP:
        restated = await asyncio.to_thread(_name_subject, question, restated, subject)
    text, note = await asyncio.to_thread(
        settle, question, restated, talk if relation == FOLLOWUP else ""
    )
    if text and (name := renamed(question, text, await dict_binding.vocabulary() or set())):
        text, note = None, f"말한 통계 이름 '{name}'을 바꿈"
    if text is None:
        flow.add("질문 풀어 쓰기", "버림", f"{restated} · {note}")
        return None
    flow.add("질문 풀어 쓰기", relation, " · ".join(filter(None, (text, note))))
    if "".join(text.split()) == "".join(original.split()):
        return None
    return Reading(text, relation == FOLLOWUP)
