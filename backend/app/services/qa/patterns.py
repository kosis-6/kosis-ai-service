"""질문 문장에서 뜻을 읽는 데 쓰는 낱말·정규식과 작은 판별 함수."""

import re
from importlib import import_module

from app.services.language.josa import josa, ro

GENDER_WORDS = {"여": re.compile(r"여성|여자"), "남": re.compile(r"남성|남자")}


HOUSEHOLD_MEMBER_GENDER = re.compile(r"(?:여성|여자|남성|남자)\s*(?:이|가)\s*(?:있|없)는\s*가구")


SEX_WORD = r"(?<![구특])성별"


SEX_SPLIT = re.compile(rf"남녀|{SEX_WORD}|(남성|남자).*(여성|여자)|(여성|여자).*(남성|남자)")


SEX_TOTAL = re.compile(
    rf"(?:남녀|{SEX_WORD}|(?:남성|남자).*(?:여성|여자)|(?:여성|여자).*(?:남성|남자))"
    r"\s*(?:인구\s*)?(?:합계|전체|합산|합쳐|합치|합한|모두|통틀어)"
    rf"|{SEX_WORD}\s*(?:구분\s*없이|상관\s*없이)"
)


# 연령대별 남녀 인구 = 인구 피라미드. parsed["by"] 값
AGE_SEX = "age_sex"


PYRAMID = re.compile(r"피라미드")


PYRAMID_WORDS = re.compile(r"(?:인구\s*)?피라미드(?:\s*(?:그래프|차트))?(?:으로|로|를)?")


# 그림으로 보여 달라는 말 ('누적 막대그래프로 그려줘'). 지표 이름이 아니다
DRAW_WORDS = re.compile(
    r"(?:(?:누적|쌓은|묶음|묶은|꺾은\s*선|막대|선|원|원형|도넛|파이)\s*)*(?:그래프|차트|막대|산점도|지도)"
    r"(?:으로|로|를)?|(?<![가-힣])(?:그려|보여)\s*(?:줘요?|주세요|줄래요?)?"
)


# 인구를 나눠 보는 말 ('구별' · '연령별 성별 … 분포'). 인구를 좁히지 않는다.
# 나누는 축 없이 '인구 구조 · 분포'만 말한 것은 해당하지 않는다
PEOPLE_SPLIT = re.compile(
    r"(?<![가-힣])(?:(?:연령|나이)\s*대?|성|남녀|시군구|시도|지역|구|군)\s*별(?:로)?(?![가-힣])"
    r"|(?<![가-힣])남녀(?![가-힣])"
)


DISTRIBUTION = re.compile(r"(?<![가-힣])(?:분포|구조)(?:를|을|는|은|로)?(?![가-힣])")


BY_AGE = re.compile(r"(?:연령|나이)\s*대?\s*(?:별|마다)")


AGE_STEP = re.compile(r"(?<!\d)(5|10)\s*(?:세|살)\s*(?:단위|간격|별|씩)")


SEX_IMPLIED = re.compile(
    r"남편|신랑|아버지|아빠|부친|아들|(?<!청)소년|할아버지|남아"
    r"|아내|부인|와이프|신부|어머니|엄마|모친|딸|소녀|할머니|여아|미혼모|산모|임산부|임신부"
)


NO_REGION_TYPES = {"rank", "other", "parse_error"}


AGE_RANGE = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)?\s*[~\-]\s*(\d+)\s*(?:세|살)")


AGE_UNDER = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)\s*(?:미만|[이도]?\s*안\s*(?:된|되는))")


AGE_UNDER_EQ = re.compile(r"(?:만\s*)?(\d+)\s*(?:세|살)\s*이하")


AGE_SPAN = re.compile(
    r"(?:만\s*)?(\d{1,3})\s*(?:세|살)?\s*"
    r"(?:(?:에서|부터)\s*(?:만\s*)?(\d{1,3})\s*(?:세|살)|(?:와|과|하고)\s*(?:만\s*)?(\d{1,3})\s*(?:세|살)\s*사이)"
)


AGE_DECADE_SPAN = re.compile(r"(\d+)\s*대\s*(?:에서|부터)\s*(\d+)\s*대(?!\s*(광역시|도시))")


AGE_DECADE_OVER = re.compile(r"(\d+)\s*대\s*이상")


AGE_DECADE_RANGE = re.compile(r"(\d+)\s*[~\-]\s*(\d+)\s*대(?!\s*(광역시|도시))")


AGE_DECADE_PART = re.compile(r"(\d+)\s*대\s*(초반|중반|후반)")


DECADE_PART = {"초반": (0, 3), "중반": (4, 6), "후반": (7, 9)}


AGE_DECADE = re.compile(r"(\d+)\s*대(?!\s*(광역시|도시))")


# 까닭을 묻는 '원인'. '사망 원인'은 사망원인별 통계의 이름이다
CAUSE = r"(?<!사망)(?<!사망\s)(?<!사망의\s)원인"


WHY_WORDS = re.compile(rf"왜|이유|{CAUSE}|때문|탓|효과|영향")


CAUSAL = re.compile(rf"효과가?\s*(있|없|컸)|효과적|{CAUSE}|왜\s|영향을?\s*(줬|주|미쳤|끼쳤)")


UNSUPPORTED_MEASURE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:kg|킬로그램|킬로|키로|그램)|\d+(?:\.\d+)?\s*(?:cm|센티)|"
    r"\d+\s*년\s*반|\d+\s*개월|(?:결혼|혼인|동거|거주|근속|재직)\s*기간|체중|몸무게|키가|"
    r"임신\s*(?:기간|주수|\d+\s*주)|\d+\s*주\s*(?:차|에서|부터|\s*~|\s*사이|\s*만에|\s*미만|\s*이상)"
)


_josa, _ro = josa, ro


SUPPRESSED_WHY = (
    "값이 아주 작아(5 미만 등) 개인이 드러날 수 있을 때 통계 작성 기관이 공표하지 않는 칸입니다"
    "(비밀보호)."
)


SUPPRESSED_GUIDE = (
    "대신 더 넓은 구분(합계, 더 넓은 연령 구간, 시도 단위)의 값은 확인할 수 있습니다."
)


_MOVED = {
    "AND_WORDS": "app.services.qa.rules.indicator_patterns",
    "ASCENDING": "app.services.qa.rules.period_patterns",
    "AXIS_REGION": "app.services.qa.rules.region_patterns",
    "BABIES_BORN": "app.services.qa.rules.indicator_patterns",
    "BARE_FOREIGNER": "app.services.qa.rules.indicator_patterns",
    "BASE_UNITS": "app.services.qa.rules.indicator_patterns",
    "BIG_UNITS": "app.services.qa.rules.indicator_patterns",
    "BIRTHS_PER_WOMAN": "app.services.qa.rules.indicator_patterns",
    "BIRTH_CLEAR": "app.services.qa.rules.indicator_patterns",
    "BIRTH_GENDER_WORDS": "app.services.qa.rules.indicator_patterns",
    "BIRTH_HOW_MANY": "app.services.qa.rules.indicator_patterns",
    "BIRTH_PAIR_NOTE": "app.services.qa.rules.indicator_patterns",
    "BIRTH_PER_WOMAN": "app.services.qa.rules.indicator_patterns",
    "BIRTH_RATIO_COUNT": "app.services.qa.rules.indicator_patterns",
    "BIRTH_RATIO_OPPOSITE": "app.services.qa.rules.indicator_patterns",
    "BIRTH_RATIO_REFERENCE": "app.services.qa.rules.indicator_patterns",
    "BIRTH_SEX_RATIO": "app.services.qa.rules.indicator_patterns",
    "BIRTH_SEX_RATIO_WORDS": "app.services.qa.rules.indicator_patterns",
    "BIRTH_TOPIC": "app.services.qa.rules.indicator_patterns",
    "BIRTH_WORDS": "app.services.qa.rules.indicator_patterns",
    "BOTH_ENDS": "app.services.qa.rules.region_patterns",
    "BY_REGION": "app.services.qa.rules.region_patterns",
    "CHANGED": "app.services.qa.rules.period_patterns",
    "CHANGE_ASK": "app.services.qa.rules.period_patterns",
    "CHANGE_RANK": "app.services.qa.rules.period_patterns",
    "CITY_RANK": "app.services.qa.rules.region_patterns",
    "COMMON_WORD_REGIONS": "app.services.qa.rules.period_patterns",
    "COMPOSITION_WORDS": "app.services.qa.rules.region_patterns",
    "COUNT_ASK": "app.services.qa.rules.indicator_patterns",
    "CROSS_DYNAMIC": "app.services.qa.rules.indicator_patterns",
    "DECREASE": "app.services.qa.rules.period_patterns",
    "DECREASE_WORDS": "app.services.qa.rules.period_patterns",
    "DESCENDING": "app.services.qa.rules.period_patterns",
    "DIRECTION_WORDS": "app.services.qa.rules.period_patterns",
    "FEMALE_BIRTH_WORDS": "app.services.qa.rules.indicator_patterns",
    "FEW_YEARS": "app.services.qa.rules.period_patterns",
    "FOCUS_WORDS": "app.services.qa.rules.indicator_patterns",
    "FUTURE_WORDS": "app.services.qa.rules.period_patterns",
    "GUESS_TAIL": "app.services.qa.rules.period_patterns",
    "HAE_ATTACHED": "app.services.qa.rules.period_patterns",
    "HAE_SPACED": "app.services.qa.rules.period_patterns",
    "HALF": "app.services.qa.rules.period_patterns",
    "HOUSING_CONDITION": "app.services.qa.rules.indicator_patterns",
    "HOUSING_PEOPLE": "app.services.qa.rules.indicator_patterns",
    "INDICATOR_PATTERNS": "app.services.qa.rules.indicator_patterns",
    "JUDGE_CHANGE": "app.services.qa.rules.period_patterns",
    "KOREAN_NUMBER": "app.services.qa.rules.indicator_patterns",
    "LATEST": "app.services.qa.rules.period_patterns",
    "LATEST_KINDS": "app.services.qa.rules.period_patterns",
    "LEVEL_CITY": "app.services.qa.rules.period_patterns",
    "MALE_BIRTH_WORDS": "app.services.qa.rules.indicator_patterns",
    "MAX_INDICATORS": "app.services.qa.rules.indicator_patterns",
    "MONTH_ONE": "app.services.qa.rules.period_patterns",
    "MONTH_SPAN": "app.services.qa.rules.period_patterns",
    "MORE_SPECIFIC": "app.services.qa.rules.indicator_patterns",
    "MOVE_OTHER_TOPIC": "app.services.qa.rules.indicator_patterns",
    "MOVE_REASON": "app.services.qa.rules.indicator_patterns",
    "MOVE_REASONS": "app.services.qa.rules.indicator_patterns",
    "MOVE_REASON_SCOPE": "app.services.qa.rules.indicator_patterns",
    "MOVE_TO": "app.services.qa.rules.indicator_patterns",
    "MOVE_WORD": "app.services.qa.rules.indicator_patterns",
    "NATIONAL_NAMES": "app.services.qa.rules.region_patterns",
    "NATIONWIDE": "app.services.qa.rules.region_patterns",
    "NATIVE_NUMBER": "app.services.qa.rules.indicator_patterns",
    "NATIVE_PARTS": "app.services.qa.rules.indicator_patterns",
    "NATIVE_TOP_N": "app.services.qa.rules.period_patterns",
    "NOT_BARE_FOREIGNER": "app.services.qa.rules.indicator_patterns",
    "NOW_WORD": "app.services.qa.rules.period_patterns",
    "OTHER_AXIS": "app.services.qa.rules.region_patterns",
    "OTHER_PEOPLE": "app.services.qa.rules.indicator_patterns",
    "OUT_OF_WEDLOCK": "app.services.qa.rules.indicator_patterns",
    "PCT_ASK": "app.services.qa.rules.indicator_patterns",
    "PEOPLE_COUNT": "app.services.qa.rules.indicator_patterns",
    "PEOPLE_INDICATOR": "app.services.qa.rules.indicator_patterns",
    "PERIOD_KINDS": "app.services.qa.rules.period_patterns",
    "PER_BASE": "app.services.qa.rules.indicator_patterns",
    "PER_BASE_ANY": "app.services.qa.rules.indicator_patterns",
    "PER_BASE_ASK": "app.services.qa.rules.indicator_patterns",
    "PER_BASE_NUMBER": "app.services.qa.rules.indicator_patterns",
    "PER_WOMAN_BIRTH": "app.services.qa.rules.indicator_patterns",
    "PER_YEAR": "app.services.qa.rules.period_patterns",
    "PLAIN_POPULATION": "app.services.qa.rules.indicator_patterns",
    "POPULATION_NOUN": "app.services.qa.rules.indicator_patterns",
    "POPULATION_PARTICLE": "app.services.qa.rules.indicator_patterns",
    "PREDICT": "app.services.qa.rules.period_patterns",
    "PREDICT_GUESS": "app.services.qa.rules.period_patterns",
    "PREV_YEAR": "app.services.qa.rules.period_patterns",
    "QUARTER": "app.services.qa.rules.period_patterns",
    "RANK_ASK": "app.services.qa.rules.period_patterns",
    "RATIO_ASK": "app.services.qa.rules.period_patterns",
    "REBOUND": "app.services.qa.rules.period_patterns",
    "RECENT": "app.services.qa.rules.period_patterns",
    "REGION_GROUPS": "app.services.qa.rules.region_patterns",
    "REGISTERED_POPULATION": "app.services.qa.rules.indicator_patterns",
    "REVERSE_BIRTH_SEX_RATIO": "app.services.qa.rules.indicator_patterns",
    "SHARE_ASK": "app.services.qa.rules.indicator_patterns",
    "SHARE_BY": "app.services.qa.rules.region_patterns",
    "SINCE": "app.services.qa.rules.region_patterns",
    "SINO_DIGITS": "app.services.qa.rules.indicator_patterns",
    "SMALL_UNITS": "app.services.qa.rules.indicator_patterns",
    "SPAN": "app.services.qa.rules.period_patterns",
    "STATS_WORDS": "app.services.qa.rules.indicator_patterns",
    "STREAK": "app.services.qa.rules.period_patterns",
    "SUB_AREAS": "app.services.qa.rules.region_patterns",
    "SUB_AREA_NOT": "app.services.qa.rules.region_patterns",
    "SUM_WORDS": "app.services.qa.rules.indicator_patterns",
    "SURVEY_ASK": "app.services.qa.rules.indicator_patterns",
    "TFR_MEANING": "app.services.qa.rules.indicator_patterns",
    "THESE_DAYS": "app.services.qa.rules.period_patterns",
    "TOP_N": "app.services.qa.rules.period_patterns",
    "UNIT_SUFFIX": "app.services.qa.rules.period_patterns",
    "UNTIL": "app.services.qa.rules.region_patterns",
    "WHICH_LARGER": "app.services.qa.rules.period_patterns",
    "WILL_CHANGE": "app.services.qa.rules.period_patterns",
    "WITH_WORD": "app.services.qa.rules.period_patterns",
    "YEAR": "app.services.qa.rules.period_patterns",
    "YEAR_ARITH": "app.services.qa.rules.period_patterns",
    "YEAR_ASKED": "app.services.qa.rules.period_patterns",
    "YEAR_EXTREME": "app.services.qa.rules.period_patterns",
    "YEAR_NUMBER": "app.services.qa.rules.period_patterns",
    "YEAR_VS_NOW": "app.services.qa.rules.period_patterns",
    "YEAR_WORDS": "app.services.qa.rules.period_patterns",
    "_CHUNK": "app.services.qa.rules.indicator_patterns",
    "_COEF": "app.services.qa.rules.indicator_patterns",
    "_HAP": "app.services.qa.rules.indicator_patterns",
    "_NATIVE_MANY": "app.services.qa.rules.period_patterns",
    "_NATIVE_TENS": "app.services.qa.rules.indicator_patterns",
    "_NATIVE_UNITS": "app.services.qa.rules.indicator_patterns",
    "_NUMBER_CHARS": "app.services.qa.rules.indicator_patterns",
    "_SINO_DIGIT": "app.services.qa.rules.indicator_patterns",
    "_says_year": "app.services.qa.rules.period_patterns",
    "_year_word": "app.services.qa.rules.period_patterns",
    "asked_base": "app.services.qa.rules.indicator_patterns",
    "asks_guess": "app.services.qa.rules.period_patterns",
    "asks_per_base": "app.services.qa.rules.indicator_patterns",
    "asks_rate": "app.services.qa.rules.indicator_patterns",
    "find_sub_area": "app.services.qa.rules.region_patterns",
    "housing_population_condition": "app.services.qa.rules.indicator_patterns",
    "said_order": "app.services.qa.rules.period_patterns",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
