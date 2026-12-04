"""통계 지표·조사와 건수·비율 표현."""

import re

from app.services.language import agegroup
from app.services.qa import patterns
from app.services.statistics import indicators

_HAP = r"합(?!계\s*출[산생])"

SUM_WORDS = re.compile(
    r"합계(?!\s*출[산생])|합친|합쳐|합하면|합치면|합산|총\s*몇|더하면|총합|총\s*인원"
    # '인구의 합' · '인구 합은'
    r"|(?<=[의\s])합(?=$|[은는이가을를도]|\s)"
    rf"|(?:모두|전부)\s*(?:몇|더|해서|{_HAP})|(?<![가-힣])다\s*(?:해서|더해|{_HAP})|통틀|누적"
)

COUNT_ASK = re.compile(r"몇\s*(명|건|가구|곳|개)|인구는|인구가|인구\s*수|수는|수가|건수")

PCT_ASK = re.compile(r"%|퍼센트|비율|비중|몇\s*프로")


# 기준 N명(가구 · 세대)마다의 값을 묻는 말: '인구 100명당' · '주민 1천 명당' · '일하는 연령 100명이
# 부양하는 노인 몇 명' · '여성 100명에 남성 몇 명꼴'. 건수가 아니라 기준에 견준 값이다.
# 1명당(평균)은 뜻이 달라 넣지 않는다
PER_BASE_NUMBER = r"(?:\d[\d,]*\d\s*(?:십|백|천|만)?|\d\s*(?:십|백|천|만)|십|백|천|만)"

PER_BASE = re.compile(rf"(?<![\d,]){PER_BASE_NUMBER}\s*(?:명|가구|세대)\s*(?:당|마다)")

PER_BASE_ASK = re.compile(rf"(?<![\d,]){PER_BASE_NUMBER}\s*명\s*(?:이(?!상|하|내)|에|중).*몇\s*명")

PER_BASE_ANY = re.compile(f"{PER_BASE.pattern}|{PER_BASE_ASK.pattern}")


# 'A에서 B가 차지하는 (몫)': 전체 가운데 부분의 비중을 묻는다
SHARE_ASK = re.compile(r"차지하")


def asks_per_base(question: str) -> bool:
    return bool(PER_BASE_ANY.search(question))


BASE_UNITS = {"십": 10, "백": 100, "천": 1000, "만": 10000}


def asked_base(question: str) -> int | None:
    """물은 기준 N ('인구 10만 명당' → 100000, '1천 명이' → 1000). 없으면 None"""
    m = PER_BASE_ANY.search(question)
    if not m:
        return None
    text = re.sub(r"[\s,]", "", re.match(PER_BASE_NUMBER, m.group().lstrip()).group())
    digits = re.match(r"\d*", text).group()
    value = int(digits) if digits else 1
    for unit in text[len(digits) :]:
        value *= BASE_UNITS[unit]
    return value


def asks_rate(question: str) -> bool:
    """건수가 아니라 비율 · 비중 · 기준 N명당 값을 묻는가"""
    return bool(PCT_ASK.search(question) or SHARE_ASK.search(question)) or asks_per_base(question)


REGISTERED_POPULATION = re.compile(r"주민\s*등록")

SURVEY_ASK = [
    (
        "장래인구추계",
        re.compile(r"장래\s*인구\s*추계|장래\s*추계|추계\s*인구|추계\s*(?:값|치|기준|자료|로)"),
    ),
    (
        "인구총조사",
        re.compile(
            r"인구\s*(?:주택\s*)?총조사|총조사|센서스|외국인\s*(?:까지\s*)?(?:포함|합쳐|넣어|더해)"
        ),
    ),
]

BIRTH_HOW_MANY = re.compile(
    r"(?:애|아이|아기|애기)(?:들)?(?:을|를)?\s*(?:얼마나|몇\s*명(?:씩)?|많이|적게)\s*(?:을|를)?"
    r"\s*(?:안\s*)?낳"
    r"|출산(?:을)?\s*(?:얼마나|많이)"
)

BIRTH_TOPIC = ("저출산", "저출생", "출산", "출생", "출산율", "출생률")

TFR_MEANING = indicators.spec("합계출산율")["definition"]

BIRTH_PAIR_NOTE = (
    f"{TFR_MEANING}. '얼마나 낳는지'는 합계출산율로 답하고, "
    "그해 태어난 아이 수(출생아 수)를 함께 보여 드립니다"
)

BIRTH_PER_WOMAN = re.compile(r"한\s*명(?:이|당)|평생")

BIRTH_CLEAR = re.compile(r"한\s*명(?:이|당)|평생|태어|낳았|낳은")

BIRTHS_PER_WOMAN = re.compile(
    r"(?:여자|여성|엄마|가임\s*여성)?\s*(?:한|1)\s*명\s*(?:당|이|이서|마다)|평균|평생|일생|몇\s*명\s*씩"
)

PER_WOMAN_BIRTH = re.compile(r"(낳|출산)")

BABIES_BORN = re.compile(r"(?:아이|아기|애|신생아)\S*\s*몇\s*명\S*\s*(?:\S+\s*){0,2}낳")

BARE_FOREIGNER = re.compile(
    r"(?<![가-힣])외국인(?!\s*(?:주민|아내|남편|며느리|사위|배우자|근로자|노동자|유학생|관광객|과의|와의|과|와\s|등록|비율|비중))"
)

NOT_BARE_FOREIGNER = re.compile(
    r"불법\s*체류|체류|등록|결혼|혼인|이민|귀화|유학|근로|국적|아내|남편|이혼|출생|다문화|비율|비중"
    r"|퍼센트|%|프로|입국|출국|들어왔|들어온|나갔|인구\s*조사|총조사|중에?\s*외국인"
)

INDICATOR_PATTERNS = [
    (re.compile(r"(아이|아기|신생아)\S*\s*(\S+\s*){0,3}태어"), "출생아 수"),
    (re.compile(r"결혼(을|한)?\s*(\S+\s*){0,2}(많이|적게)"), "혼인 건수"),
    (
        re.compile(
            r"(태어|출생)\S*\s*(\S+\s*){0,4}?(돌아가|사망|죽)"
            r"|(돌아가|사망|죽)\S*\s*(\S+\s*){0,4}?(태어|출생)"
        ),
        "자연증가 건수",
    ),
    (
        re.compile(
            r"(일할|일하는|생산\s*가능|생산\s*연령)\s*(나이\s*)?(인구|사람)\S*\s*"
            r"(?:(?:100|백)\s*명\s*)?당\s*(노인|어르신|고령)"
        ),
        "노년부양비",
    ),
    (
        re.compile(
            r"(노인|어르신|고령)\S*\s*(\S+\s*){0,2}부양"
            r"|(젊은|일할|일하는|생산\s*가능|생산\s*연령)\s*(나이\s*)?(인구|사람)?\S*\s*"
            r"(\S+\s*){0,3}?(노인|어르신|고령)\S*\s*(부양|부담)"
        ),
        "노년부양비",
    ),
    (re.compile(r"(아이|어린이|유소년|아동)\S*\s*(\S+\s*){0,2}부양"), "유소년부양비"),
    (
        re.compile(
            r"(노인|어르신|고령\S*)\s*(수|인구)?\s*(가|이)\s*(아이|어린이|유소년|애)\S*\s*"
            r"(수|인구)?\s*의\s*몇\s*배"
            r"|(아이|어린이|유소년|애)\S*\s*보다\s*(노인|어르신|고령\S*)\S*\s*(\S+\s*){0,2}몇\s*배"
        ),
        "노령화지수",
    ),
    (
        re.compile(r"(나이|연령)\s*순\S*\s*(줄|세우|정렬).*(가운데|중간)|(가운데|중간)\s*나이"),
        "중위연령",
    ),
    (re.compile(r"인구\s*(에\s*비해|대비|당)\S*\s*.*(태어|출생)"), "조출생률"),
    (re.compile(r"(이사\s*온|들어온|전입)\S*.*(떠난|나간|전출)\S*.*(빼|뺀|차감)"), "순이동"),
    (
        re.compile(r"(어르신|노인|고령자|노령)\S*\s*(인구\s*)?(몇\s*)?(비율|비중|%|퍼센트|프로)"),
        "고령인구 비율",
    ),
]

BIRTH_SEX_RATIO = "출생성비"

REVERSE_BIRTH_SEX_RATIO = "남아 100명당 여아 수"

BIRTH_RATIO_OPPOSITE = {
    BIRTH_SEX_RATIO: REVERSE_BIRTH_SEX_RATIO,
    REVERSE_BIRTH_SEX_RATIO: BIRTH_SEX_RATIO,
}

BIRTH_SEX_RATIO_WORDS = re.compile(r"(?:태어|출생|신생아|아기|아이)\S*\s*(?:\S+\s*){0,2}성비")

MALE_BIRTH_WORDS = r"남아|남자|아들"

FEMALE_BIRTH_WORDS = r"여아|여자|딸"


# 태어난 아이의 성별은 '아들 · 딸 · 남아 · 여아'로도 말한다
BIRTH_GENDER_WORDS = {
    "여": re.compile(rf"여성|{FEMALE_BIRTH_WORDS}"),
    "남": re.compile(rf"남성|{MALE_BIRTH_WORDS}"),
}

SINO_DIGITS = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}

SMALL_UNITS = {"십": 10, "백": 100, "천": 1000}

BIG_UNITS = {"만": 10**4, "억": 10**8, "조": 10**12}

_SINO_DIGIT = f"[{''.join(SINO_DIGITS)}]"

_COEF = rf"(?:\d+|{_SINO_DIGIT})"


# 만 아래 한 덩어리: 1,000 · 이천오백 · 2천5백 · 2천 5백 · 2천 오백 (띄어 쓰기는 단위 뒤에만)
_CHUNK = (
    r"(?:\d{1,3}(?:,\d{3})+"
    rf"|(?:{_COEF}?천\s*)?(?:{_COEF}?백\s*)?(?:{_COEF}?십\s*)?{_COEF}?)"
)

_NUMBER_CHARS = f"\\d,{''.join(SINO_DIGITS)}{''.join(SMALL_UNITS)}{''.join(BIG_UNITS)}"


# 1,000 · 2천 · 이백오십 · 1억 5천만 · 삼조
# 숫자나 십 · 백 · 천 · 만 · 억 · 조 중 하나는 있어야 한다 ('이' 한 글자는 조사일 수 있음)
KOREAN_NUMBER = (
    rf"(?=[{_NUMBER_CHARS}\s]*[\d{''.join(SMALL_UNITS)}{''.join(BIG_UNITS)}])"
    + "".join(rf"(?:{_CHUNK}\s*{unit}\s*)?" for unit in reversed(BIG_UNITS))
    + _CHUNK
)

_NATIVE_TENS = "|".join(sorted(agegroup.NATIVE_TENS, key=len, reverse=True))

_NATIVE_UNITS = "|".join(sorted(agegroup.NATIVE_UNITS, key=len, reverse=True))

NATIVE_NUMBER = rf"(?:{_NATIVE_TENS})\s*(?:{_NATIVE_UNITS})?|(?:{_NATIVE_UNITS})"

NATIVE_PARTS = re.compile(rf"(?P<tens>{_NATIVE_TENS})?(?P<units>{_NATIVE_UNITS})?")

BIRTH_RATIO_COUNT = rf"[+-]?{KOREAN_NUMBER}|{NATIVE_NUMBER}"

BIRTH_RATIO_REFERENCE = re.compile(
    rf"(?<![가-힣])(?P<sex>{MALE_BIRTH_WORDS}|{FEMALE_BIRTH_WORDS})"
    # 조사 '이'는 수를 먼저 읽어 본 뒤에만 뗀다 ('남아 이백 명'의 '이'는 이백의 이)
    rf"\s*(?P<child>아기|아이|애기|애)?\s*[이가]??\s*(?P<count>{BIRTH_RATIO_COUNT})\s*명\s*"
    r"(?:당|[을를]?\s*기준(?:으로)?|[이가]?\s*(?:정도\s*)?"
    r"(?:태어날\s*(?:때|경우)|태어나면|출생할\s*(?:때|경우)|출생하면))"
)

OUT_OF_WEDLOCK = re.compile(
    r"(?:혼인|결혼)\s*신고\s*(?:를|도)?\s*(?:안|않|없|하지\s*않)"
    r"|결혼\s*(?:을|도)?\s*안\s*한\s*(?:부모|엄마|아빠)|혼인\s*외|혼외"
)

BIRTH_WORDS = re.compile(r"태어|출생|낳|아기|아이|애기")

MORE_SPECIFIC = {
    BIRTH_SEX_RATIO: {"출생아 수", "성비"},
    REVERSE_BIRTH_SEX_RATIO: {"출생아 수", "성비", BIRTH_SEX_RATIO},
    "혼인 외 출생아 비율": {"출생아 수", "혼인 외 출생아 수"},
    "혼인 외 출생아 수": {"출생아 수"},
    "조출생률": {"출생아 수"},
    "셋째 이상 출생아 수": {"출생아 수"},
    # '첫째 말고 둘째부터'의 '첫째'는 출산순위별 출생 구성(별칭 '첫째')을 물은 것이 아니다
    "둘째 이상 출생아 수": {"출생아 수", "출산순위별 출생 구성"},
    "삼태아 이상 출생아 수": {"출생아 수"},
    "다문화 출생아 수": {"출생아 수"},
    "첫째아 평균 출산연령": {"모의 평균 출산연령", "출산순위별 출생 구성"},
}

MOVE_WORD = re.compile(r"이사|이주|이동|전입|전출|옮")

MOVE_TO = re.compile(r"\s*(?:으로|로)(?![가-힣])")

MOVE_OTHER_TOPIC = re.compile(r"통근|통학|출퇴근|출근|등교|교통|유동\s*인구")

MOVE_REASON = re.compile(r"직업|가족|주택|교육|주거\s*환경|자연\s*환경|기타")

MOVE_REASON_SCOPE = re.compile(r"사유|이유|때문|목적")

MOVE_REASONS = {
    "직업": "15",
    "가족": "20",
    "주택": "25",
    "교육": "30",
    "주거환경": "35",
    "자연환경": "40",
    "기타": "45",
}

PEOPLE_COUNT = re.compile(
    r"몇\s*(명|분)|얼마나\s*(살|계|있|돼|되|줄|늘)|(수|인구)\s*(는|가|를|합|얼마|좀)|사람|분\s*(이|들)"
)

OTHER_PEOPLE = re.compile(
    r"외국|등록|이사|전입|전출|이동|통근|통학|결혼|혼인|이혼|사망|돌아가|태어|출생|낳|가구|유학|귀화|"
    r"근로|이민|입국|출국|취업|학생(?!\s*나이)|"
    r"혼자|홀로|독거|장애|아파트|주택|단독|연립|다세대|오피스텔|거처|셋방|기숙사"
)

HOUSING_CONDITION = re.compile(
    r"(?:아파트|단독\s*주택|연립\s*주택|다세대\s*주택|다가구\s*주택|빌라|오피스텔|기숙사|고시원"
    r"|(?<![가-힣])(?:주택|전세|월세|자가))"
    r"(?=\s*(?:(?:에서?|으?로)(?:는|도|만)?\s*)?(?:살|사는|거주|인구|주민|사람|몇\s*명))"
)

HOUSING_PEOPLE = re.compile(r"인구(?!\s*(?:주택\s*)?총조사)|주민|사람|거주자|가구원|몇\s*명")


def housing_population_condition(question: str) -> str | None:
    if HOUSING_PEOPLE.search(question) and (match := HOUSING_CONDITION.search(question)):
        return match[0]
    return None


FOCUS_WORDS = {
    "일자리": "직업",
    "직장": "직업",
    "직업": "직업",
    "가족": "가족",
    "주택": "주택",
    "교육": "교육",
    "첫째": "첫째",
    "둘째": "둘째",
    "셋째": "셋째 이상",
    "결혼이민": "결혼이민자",
    "유학생": "유학생",
    "근로자": "외국인근로자",
    "귀화한 자녀": "귀화·인지 및 외국국적 자녀",
    "한국 출생": "국내출생 자녀",
}

STATS_WORDS = re.compile(
    r"인구|출생|출산|사망|혼인|결혼|이혼|이사|전입|전출|이동|외국인|다문화|가구|주민|아이|자녀|국적|귀화"
    r"|태어|돌아가"
    r"|몇\s*(명|건|가구|분)"
)

PEOPLE_INDICATOR = re.compile(rf"인구|사람|주민|남녀|{patterns.SEX_WORD}|연령|나이")

CROSS_DYNAMIC = "cross_dynamic"

AND_WORDS = re.compile(r"^(와|과|하고|랑|이랑|및|,|그리고|,그리고|와함께|과함께)$")

PLAIN_POPULATION = {
    "총", "전체", "주민등록", "우리나라", "대한민국", "한국", "국내", "전국", "남자", "여자",
    "남성", "여성", "남녀", "이상", "이하", "미만", "대", "세", "살", "노인", "고령", "노년",
    "청년", "청소년", "유소년", "어린이", "아동", "생산연령", "중장년", "현재", "작년", "올해",
    "지난해", "의",
    "수도권", "비수도권", "광역시", "특별시", "시군구", "시군", "시도", "지역", "구", "군",
    "시", "도", "나이", "연령", "연령대", "만",
    "합쳐서", "합친", "합하면", "더한", "중", "모두", "전부", "다", "사는",
    "개", "곳", "군데",
}  # fmt: skip

POPULATION_NOUN = re.compile(r"([가-힣]+)\s*인구")

POPULATION_PARTICLE = re.compile(r"(의|은|는|이|가|에서|에|별)$")

MAX_INDICATORS = 3
