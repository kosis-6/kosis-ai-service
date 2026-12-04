"""질문의 두 지표와 비교 또는 비율 조건을 해석한다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.calculation import cross_indicator
from app.services.language.josa import josa
from app.services.statistics import indicators

# 기준 수: '100' · '1,000' · '천' · '1천' · '10만' (숫자와 자릿수 말을 섞어 쓴 것까지)
NUM = r"(?:[\d,]+(?:십|백|천|만)*|(?:십|백|천|만)+)"


PER = re.compile(rf"^(?P<n>{NUM})?(?:명|세대|건|가구)?당$")


# 'A 인구 100명당 (몇 명)': 분자가 분모 바로 앞에 오고 기준 수가 뒤에 온다
PER_AFTER = re.compile(rf"^(?P<n>{NUM})(?:명|세대|건|가구)?당")


VERSUS = re.compile(r"^(?:의|에)?대비$")


WITHIN = re.compile(r"^(?:중|중에|가운데|중에서|에서)$")


# 'A 중 B 비율' · 'A에서 B가 차지하는 비중' · 'A 중 B가 몇 % 차지해'
RATE_AFTER = re.compile(
    r"^(?:이|가|은|는)?(?:차지하는|차지한|차지하고있는)?(?:의)?"
    r"(?:비율|비중|퍼센트|몇퍼센트|몇프로|몇%|%)"
)


NUMBERS = {"천": 1000, "만": 10000, "백": 100, "십": 10}


RATE_ANYWHERE = re.compile(r"비율|비중|퍼센트|몇프로|%")


LEADING_NUMBER = re.compile(rf"({NUM})$")


BARE_HOUSEHOLD = re.compile(r"세대(?!\s*수)(?=\s*(?:[\d,]+|천|만|백)?\s*(?:세대)?\s*당)")


AFTER_VERSUS = re.compile(r"^(?:에|의)?대비")


DIVIDE_MARKER = re.compile(r"^(?:으)?로$")


DIVIDE_AFTER = re.compile(r"^(?:으)?로나(?:누|눈|눠|눌|눴)")


DIVIDE_NUMERATOR = re.compile(r"^(?:을|를)?나(?:누|눈|눠|눌|눴)")


OBJECT = re.compile(r"^(?:을|를)?$")


AND_BETWEEN = re.compile(r"^(?:와|과|하고|랑|이랑|및|,|그리고)$")


SUM_TAIL = re.compile(r"^(?:의|을|를)?(?:합계|합친것|합친|합해서|합하면|합|더한것|더한|더하면)")


DEN_LABEL = {"총인구": "인구", "세대수": "세대"}


@dataclass
class Cross:
    num: str
    den: str
    scale: int
    form: str = "per"
    official: str | None = None
    dynamic: str | None = None
    units: dict | None = None
    plus: str | None = None
    operand_years: tuple[int, int] | None = None

    @property
    def verb(self) -> str:
        return {"diff": "뺄", "sum": "더할"}.get(self.form, "나눌")

    @property
    def num_names(self) -> list[str]:
        return [self.num, self.plus] if self.plus else [self.num]

    @property
    def num_label(self) -> str:
        if self.operand_years:
            return f"{self.operand_years[0]}년 {self.num}"
        return f"{josa(self.num, '과와')} {self.plus}" if self.plus else self.num

    @property
    def den_label(self) -> str:
        return f"{self.operand_years[1]}년 {self.den}" if self.operand_years else self.den

    def unit_of(self, name: str) -> str:
        return (self.units or {}).get(name) or _unit(name)

    @property
    def name(self) -> str:
        den = self.den_label if self.operand_years else DEN_LABEL.get(self.den, self.den)
        num = self.num_label
        if self.form == "diff":
            return f"{josa(num, '과와')} {self.den_label}의 차이"
        if self.form == "sum":
            return f"{josa(num, '과와')} {self.den_label}의 합"
        if self.form == "within":
            return f"{self.den} 중 {num} 비율"
        if self.form == "versus":
            return f"{self.den_label} 대비 {num}" + (" 비율" if self.scale == 100 else "")
        if self.scale == 1:
            return f"{den}당 {num}"
        return f"{den} {self.scale:,}{self.unit_of(self.den)}당 {num}"

    @property
    def unit(self) -> str:
        if self.form in ("diff", "sum"):
            return self.unit_of(self.num)
        if self.scale == 100:
            return "%"
        if self.form == "versus":
            return "배"
        return self.unit_of(self.num)

    @property
    def formula(self) -> str:
        times = f" × {self.scale:,}" if self.scale != 1 else ""
        num = f"({self.num} + {self.plus})" if self.plus else self.num_label
        if self.form == "diff":
            return f"{num} − {self.den_label}"
        if self.form == "sum":
            return f"{num} + {self.den_label}"
        return f"{num} ÷ {self.den_label}{times}"

    def as_dict(self) -> dict:
        out = {"num": self.num, "den": self.den, "scale": self.scale, "form": self.form}
        if self.dynamic:
            out["dynamic"] = self.dynamic
        if self.units:
            out["units"] = self.units
        if self.plus:
            out["plus"] = self.plus
        if self.operand_years:
            out["operand_years"] = list(self.operand_years)
        return out

    @property
    def unknown(self) -> str | None:
        return {"num": self.num, "den": self.den}.get(self.dynamic or "")


def _unit(name: str) -> str:
    return (indicators.spec(name) or {}).get("unit") or ""


def _countable(name: str) -> bool:
    sp = indicators.spec(name) or {}
    return sp.get("unit") in cross_indicator.COUNT_UNITS and sp.get("kind") != "composition"


BARE_PER_PEOPLE = re.compile(
    r"(?<![가-힣\d,])((?:[\d,]+\s*(?:십|백|천|만)*|(?:십|백|천|만)+)\s*명\s*당)"
)


def _bare_per_people(question: str) -> str:
    m = BARE_PER_PEOPLE.search(question)
    if not m or indicators.find_in_text(question[: m.start()]):
        return question
    return f"{question[: m.start()]}인구 {question[m.start() :]}"


SUBJECT = re.compile(r"^(?:은|는|이|가)$")


DIFF_AFTER = re.compile(r"^(?:의)?(?:차이|격차)")


MORE_AFTER = re.compile(r"^보다\S*?몇\S*?(?:많|적|높|낮|더)")


MINUS = (re.compile(r"^에서$"), re.compile(r"^(?:을|를)?(?:빼|뺀)"))


TIMES_AFTER = re.compile(r"^의?몇배")


INCLUDE_AFTER = re.compile(
    r"^(?:도|까지|을|를|와|과)?(?:다|모두|전부)?(?:포함|합쳐|합친|합하면|합치면|더해|더하면)"
)


LIVING_PEOPLE = re.compile(r"(?:사는|살고\s*있는)\s*사람(?:들)?")


INCLUDE_WORDS = re.compile(r"까지\s*(?:다|모두|전부)?\s*(?:포함|합쳐|합치|합하|더해|더하)")


OFFICIAL_DIFF = {("출생아 수", "사망자 수"): "자연증가 건수"}


YEAR_BEFORE = re.compile(r"((?:19|20)\d{2})년(?:도)?$")


YEAR_SUM = re.compile(r"^(?:의|을|를)?(?:합계|합산)")


def _diff_or_times(a: str, b: str, between: str, after: str, plus) -> Cross | None:
    if plus:
        return None
    if SUBJECT.match(between) and TIMES_AFTER.match(after):
        return Cross(num=a, den=b, scale=1, form="versus")
    if INCLUDE_AFTER.match(after) and _unit(a) == _unit(b):
        return Cross(num=a, den=b, scale=1, form="sum")
    diff = (
        (AND_BETWEEN.match(between) and DIFF_AFTER.match(after))
        or (SUBJECT.match(between) and MORE_AFTER.match(after))
        or (MINUS[0].match(between) and MINUS[1].match(after))
    )
    if not diff or _unit(a) != _unit(b):
        return None
    return Cross(num=a, den=b, scale=1, form="diff", official=OFFICIAL_DIFF.get((a, b)))


def detect(question: str) -> Cross | None:
    question = BARE_HOUSEHOLD.sub("세대 수", question)
    question = _bare_per_people(question)
    if INCLUDE_WORDS.search(question):
        question = LIVING_PEOPLE.sub("인구", question, count=1)
    spans = sorted(indicators.find_in_text(question) or [])
    names = list(dict.fromkeys(name for _, _, name in spans))
    text = indicators._norm(question)
    plus = None
    if len(spans) == 2 and len(names) == 1:
        (a_start, a_end, name), (b_start, b_end, _) = spans
        prefix, space, tail = text[:a_start], text[a_end:b_start], text[b_end:]
        first, second = YEAR_BEFORE.search(prefix), YEAR_BEFORE.search(space)
        if first and second and first[1] != second[1] and _countable(name):
            between = space[: second.start()]
            found = _diff_or_times(name, name, between, tail, None)
            if found is None and AND_BETWEEN.match(between) and YEAR_SUM.match(tail):
                found = Cross(name, name, 1, "sum")
            if found:
                found.operand_years = (int(first[1]), int(second[1]))
                return found
    if len(spans) == 3 and len(names) == 3:
        (_, b_end, b_name), (c_start, c_end, c_name) = spans[1], spans[2]
        if not AND_BETWEEN.match(text[b_end:c_start]) or _unit(c_name) != _unit(b_name):
            return None
        plus, spans = c_name, spans[:2]
        text = text[:b_end] + SUM_TAIL.sub("", text[c_end:])
    elif len(spans) != 2 or len(names) != 2:
        return None
    (a_start, a_end, a), (b_start, b_end, b) = spans
    if not (_countable(a) and _countable(b)) or (plus and not _countable(plus)):
        return None
    between, after = text[a_end:b_start], text[b_end:]
    if OBJECT.fullmatch(between) and DIVIDE_AFTER.match(after) and not plus:
        return _division(a, b, after)
    if DIVIDE_MARKER.fullmatch(between) and DIVIDE_NUMERATOR.match(after) and not plus:
        return _division(b, a, after)
    if found := _diff_or_times(a, b, between, after, plus):
        return found
    if not between and not plus and (m := PER_AFTER.match(after)):
        # '이사한 사람 인구 100명당 몇 명': 앞이 분자, 바로 뒤가 기준(분모)
        scale = _number(m.group("n"))
        if scale <= 0:
            return None
        return Cross(
            num=a,
            den=b,
            scale=scale,
            form="per",
            official=cross_indicator.OFFICIAL.get((a, b, scale)),
        )
    if not between and not plus and (m := AFTER_VERSUS.match(after)):
        scale = 100 if RATE_ANYWHERE.search(after[m.end() :]) else 1
        official = cross_indicator.OFFICIAL.get((a, b, scale))
        return Cross(num=a, den=b, scale=scale, form="versus", official=official)
    form = "per"
    if m := PER.match(between):
        n = m.group("n")
        if not n and between == "당" and (pre := LEADING_NUMBER.search(text[:a_start])):
            n = pre.group(1)
        scale = _number(n)
        if scale <= 0:
            return None
    elif VERSUS.match(between):
        rate = RATE_AFTER.match(after) or a == "총인구"
        scale, form = (100 if rate else 1), "versus"
    elif WITHIN.match(between) and RATE_AFTER.match(after):
        scale, form = 100, "within"
    else:
        return None
    if plus:
        return Cross(num=b, den=a, scale=scale, form=form, plus=plus)
    return Cross(
        num=b, den=a, scale=scale, form=form, official=cross_indicator.OFFICIAL.get((b, a, scale))
    )


def _division(num: str, den: str, after: str) -> Cross:
    scale = 100 if RATE_ANYWHERE.search(after) else 1
    form = "versus" if scale == 100 or _unit(num) == _unit(den) else "per"
    return Cross(num=num, den=den, scale=scale, form=form)


MARKER = re.compile(rf"^(?P<stem>.*?)(?P<n>{NUM})?(?P<unit>명|세대|가구|건)?당$")


NUMBER_TOKEN = re.compile(rf"^{NUM}$")


# 'A 중 B가 차지하는 비중'의 '가 차지하는': B 이름이 아니다
SHARE_VERB = re.compile(r"\s*(?:이|가)?\s*차지하(?:는|고\s*있는)\s*(?=(?:의\s*)?(?:비율|비중)$)")


VERSUS_TOKEN = re.compile(r"^(?P<stem>.*?)(?:의|에)?대비$")


WITHIN_TOKENS = {"중", "중에", "가운데", "중에서"}


ENDING = re.compile(
    r"(?:은|는|이|가|을|를|의)?\s*(?:몇|얼마|어떻게|어때|알려|인가요|이에요|예요|입니까|일까|\?).*$"
)


JOSA_END = re.compile(r"(?:은|는|이|가|을|를|의)$")


YEAR_TOKEN = re.compile(r"^(?:\d{2,4}년(?:도)?|올해|작년|지난해|금년|최근|현재)(?:의|에|기준)?$")


PLAIN_WORDS = {"남자", "여자", "남성", "여성", "총", "전체", "주민등록"}


PEOPLE_WORDS = {"사람", "사람들", "주민", "주민들", "인구"}


COUNT_PHRASE = re.compile(r"(?:수|인구|가구|건수|건|사람|세대)$")


def _number(n: str | None) -> int:
    """'1천' → 1000, '10만' → 100000, '천' → 1000, '1,000' → 1000"""
    if not n:
        return 1
    text = re.sub(r"[\s,]", "", n)
    digits = re.match(r"\d*", text).group()
    value = int(digits) if digits else 1
    for unit in text[len(digits) :]:
        value *= NUMBERS[unit]
    return value


def _left_phrase(tokens: list[str]) -> str:
    out: list[str] = []
    for t in reversed(tokens):
        bare = JOSA_END.sub("", t)
        if YEAR_TOKEN.match(t) or (bare and indicators.find_regions(bare)):
            break
        out.insert(0, t)
    return JOSA_END.sub("", " ".join(out)).strip()


def _right_phrase(tokens: list[str]) -> str:
    return JOSA_END.sub("", ENDING.sub("", " ".join(tokens)).strip()).strip()


def _names_ratio(phrase: str) -> bool:
    """말 전체가 사전의 비율 지표 이름인가 ("혼자 사는 집 비율" → 1인 가구 비율).
    'A 중 B 비율'에서 A가 사전 지표가 아니고 B 비율이 비율 지표면 B를 떼어 A로 나누지 않는다:
    "전체 가구 중 혼자 사는 집 비율"을 1인 가구 수 ÷ 가구(총가구, 집단가구 포함)로 나누면
    지표 정의와 다른 값이 된다. A가 사전 지표면("인구 중 외국인주민 비율") 말한 분모로 나눈다"""
    spans = indicators.find_in_text(phrase) or []
    if len(spans) != 1:
        return False
    start, end, name = spans[0]
    text = indicators._norm(phrase)
    rest = re.sub(r"의", "", text[:start] + text[end:])
    return (not rest or rest in PLAIN_WORDS) and (indicators.spec(name) or {}).get("unit") == "%"


def _side(phrase: str) -> tuple[str | None, str | None]:
    if not phrase:
        return None, None
    if indicators._norm(phrase) in PEOPLE_WORDS:
        return "총인구", None
    spans = indicators.find_in_text(phrase) or []
    if len(spans) > 1:
        return None, None
    if spans:
        start, end, name = spans[0]
        text = indicators._norm(phrase)
        rest = re.sub(r"(수|의|명)", "", text[:start] + text[end:])
        if not rest or rest in PLAIN_WORDS:
            return (name, None) if _countable(name) else (None, None)
    if not COUNT_PHRASE.search(phrase) or len(indicators._norm(phrase)) < 2:
        return None, None
    return None, phrase


def _per_base_tail(phrase: str) -> tuple[tuple[str | None, str | None], str] | None:
    """'이사 다닌 사람 인구' → (분자 쪽, 분모 지표). 마지막 말이 사전 건수 지표(인구 · 사람)이고
    그 앞말이 센 대상일 때만"""
    words = phrase.split()
    if len(words) < 2:
        return None
    den, _ = _side(words[-1])
    num = _side(" ".join(words[:-1]))
    if den is None or num == (None, None) or num[0] == den:
        return None
    return num, den


def detect_partial(question: str, both: bool = False) -> Cross | None:
    if detect(question) is not None:
        return None
    tokens = BARE_HOUSEHOLD.sub("세대 수", question).replace("?", " ").split()
    for i, t in enumerate(tokens):
        left, right = tokens[:i], tokens[i + 1 :]
        if (m := MARKER.match(t)) and t != "당" or t == "당":
            stem, n = (m["stem"], m["n"]) if m else ("", None)
            if stem:
                left = [*left, stem]
            if not n and left and NUMBER_TOKEN.match(left[-1]):
                n = left.pop()
            form, scale = "per", _number(n)
        elif m := VERSUS_TOKEN.match(t):
            if m["stem"]:
                left = [*left, m["stem"]]
            rate = bool(RATE_ANYWHERE.search(indicators._norm(" ".join(right))))
            form, scale = "versus", 100 if rate else 1
        elif t in WITHIN_TOKENS:
            text = indicators._norm(" ".join(right))
            if not RATE_ANYWHERE.search(text):
                continue
            form, scale = "within", 100
        else:
            continue
        right_phrase = SHARE_VERB.sub(" ", _right_phrase(right)).strip()
        left_phrase = _left_phrase(left)
        den_name, den_new = _side(left_phrase)
        if form == "per" and not right_phrase and (split := _per_base_tail(left_phrase)):
            # '이사 다닌 사람 인구 100명당 몇 명꼴': 뒤에 센 대상이 없으면 기준 앞말이 분자다
            (num_name, num_new), den_name = split
            if num_new:
                return Cross(num=num_new, den=den_name, scale=scale, form=form, dynamic="num")
            official = cross_indicator.OFFICIAL.get((num_name, den_name, scale))
            return Cross(num=num_name, den=den_name, scale=scale, form=form, official=official)
        if form != "per":
            if not den_name and _names_ratio(right_phrase):
                # "전체 가구 중 1인 가구 비율": 분모가 사전 지표가 아니면 비율 지표 자체를 물은 것.
                # 분모를 사전 지표로 말하면("인구 중 외국인주민 비율") 그 분모로 나눈다
                return None
            right_phrase = re.sub(r"\s*(?:의\s*)?(?:비율|비중)$", "", right_phrase).strip()
        num_name, num_new = _side(right_phrase)
        if den_name and num_new:
            return Cross(num=num_new, den=den_name, scale=scale, form=form, dynamic="num")
        if num_name and den_new:
            return Cross(num=num_name, den=den_new, scale=scale, form=form, dynamic="den")
        if num_name and den_name and num_name != den_name:
            official = cross_indicator.OFFICIAL.get((num_name, den_name, scale))
            return Cross(num=num_name, den=den_name, scale=scale, form=form, official=official)
        if both and num_new and den_new:
            return Cross(num=num_new, den=den_new, scale=scale, form=form, dynamic="both")
        return None
    return None
