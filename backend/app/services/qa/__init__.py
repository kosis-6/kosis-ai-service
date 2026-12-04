"""통계 질문 해석과 질의응답 진입점. 기존 `qa.이름` 호출은 정의된 모듈에 연결한다."""

from importlib import import_module

# 테스트·호출부가 qa.indicators 처럼 qa 를 거쳐 쓰는 모듈
from app.core.config import get_settings  # noqa: F401
from app.services.ask import ask_followup  # noqa: F401
from app.services.language import agegroup  # noqa: F401
from app.services.llm.hcx_client import HcxClient  # noqa: F401
from app.services.retrieval import slots as slots
from app.services.statistics import indicators, lookup  # noqa: F401

# 바깥(app·tests·scripts)에서 qa.이름 으로 쓰는 이름과 그 이름이 정의된 하위 모듈
_EXPORTS = {
    "understanding": (
        "MODEL",
        "UNDERSTAND_CACHE",
        "UNDERSTAND_MAX_TOKENS",
        "_chat",
        "_json_objects",
        "finish_understand_cache",
        "understand",
    ),
    "patterns": (
        "said_order",
        "NOW_WORD",
        "NATIVE_TOP_N",
        "ASCENDING",
        "BIRTH_PAIR_NOTE",
        "BIRTH_RATIO_COUNT",
        "BIRTH_RATIO_OPPOSITE",
        "BIRTH_SEX_RATIO",
        "BIRTH_SEX_RATIO_WORDS",
        "BIRTH_WORDS",
        "CHANGE_ASK",
        "CROSS_DYNAMIC",
        "GENDER_WORDS",
        "HALF",
        "HOUSEHOLD_MEMBER_GENDER",
        "MONTH_ONE",
        "MONTH_SPAN",
        "NATIONWIDE",
        "OUT_OF_WEDLOCK",
        "PCT_ASK",
        "PEOPLE_INDICATOR",
        "PREV_YEAR",
        "QUARTER",
        "REGION_GROUPS",
        "REGISTERED_POPULATION",
        "REVERSE_BIRTH_SEX_RATIO",
        "SEX_SPLIT",
        "SUB_AREAS",
        "SUM_WORDS",
        "TFR_MEANING",
        "UNSUPPORTED_MEASURE",
        "YEAR_ARITH",
        "_josa",
        "_says_year",
        "asks_guess",
        "find_sub_area",
        "housing_population_condition",
    ),
    "parsing": (
        "_blank_to_none",
        "_past_foreign_residents",
        "_ratio_sibling",
        "_within_after",
        "age_spans",
        "birth_ratio_count",
        "birth_ratio_label",
        "birth_sex_ratio_reference",
        "extract_ages",
        "resolved_ages",
        "set_survey",
        "survey_said",
        "without_survey",
    ),
    "correction": (
        "_one_region_years",
        "_cross",
        "_mean_of_regions",
        "_placed_sub_area",
        "correct",
    ),
    "measures": (
        "asked_indicators",
        "measure_question",
        "pair_period",
        "population_modifier",
        "scope_pairs",
        "separate_measures",
        "unsplit_condition",
    ),
    "grounding": (
        "_by_group_members",
        "_city_list",
        "_ground_regions",
        "_group_against_others",
        "_group_in",
        "_merge_regions",
        "_qualifies",
        "_with_named_regions",
        "region_group",
    ),
    "reading": ("_read_question",),
    "computing": (
        "CALC_ERROR_TEXT",
        "PAIR_KINDS",
        "_add_definition_note",
        "_add_latest_note",
        "_compute",
        "_month_label",
        "_splits_by_sex",
        "_substituted",
        "_with_months",
        "age_basis_note",
        "basis_note",
        "born_ages",
        "compute",
        "decade_part_note",
        "months_asked",
    ),
    "figures": (
        "_period_tail",
        "_add_trend_facts",
        "_add_yearly_change",
        "_cohort_trend",
        "_combine",
        "_common_year",
        "_compute_lookup",
        "_compute_population",
        "_difference",
        "_dynamic_fits",
        "_leaves",
        "_limit_result",
        "_lookup_span",
        "_lookup_trend",
        "_rank_by_change",
        "_sum_indicators",
        "_sum_pairs",
        "_sum_regions",
    ),
    "wording": (
        "SEX_WORDS",
        "_body",
        "_compare_text",
        "_composition_text",
        "_filtered_text",
        "_projection_text",
        "_rank_text",
        "_refusal_text",
        "_region_trend_end",
        "_signed",
        "_source_result",
        "_split_text",
        "_subject",
        "_tail",
        "_times",
        "_trend_answer",
        "_trend_text",
        "_year_text",
        "_turning_year",
        "_val",
        "_value_text",
        "_when",
        "cond_before",
        "meaning_text",
        "render",
        "sources",
        "summary",
    ),
    "service": (
        "_add_data_end_note",
        "_suppressed",
        "answer",
        "ask",
        "flow_result",
    ),
    "request_log": (
        "MISSING_LOG",
        "REQUEST_LOG",
        "log_missing",
        "log_request",
    ),
}
_HOME = {name: module for module, names in _EXPORTS.items() for name in names}
_MODULE_PATHS = {
    **{module: f"{__name__}.{module}" for module in _EXPORTS},
    "asked": f"{__name__}.asked",
    "computing": "app.services.calculation.computing",
    "figures": "app.services.calculation.indicator_values",
    "grouped": "app.services.calculation.grouped",
    "region_share": "app.services.calculation.region_share",
    "request_log": "app.services.observability.request_log",
    "understand_merged": f"{__name__}.understand_merged",
    "which_year": f"{__name__}.which_year",
    "wording": "app.services.presentation.wording",
}


def __getattr__(name):
    if path := _MODULE_PATHS.get(name):
        return import_module(path)
    module = _HOME.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(_MODULE_PATHS[module]), name)


def __dir__():
    return sorted(set(globals()) | set(_HOME) | set(_MODULE_PATHS))
