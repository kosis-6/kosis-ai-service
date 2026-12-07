"""연산 목록: 계획(LLM)이 고를 수 있는 연산과 그 규칙.

연산마다 받을 입력 수, 받을 수 있는 값 종류, 인자, 결과 종류를 적는다. 검사(validate.py)가
이 표로 계획을 확인한다. 지표별 공식은 여기 없다 — 공식은 계획이 아래 연산을 엮어 적는다.

값 종류(kind)
  count   건수 · 인원 · 가구 수 (더할 수 있음)
  amount  금액 · 면적 등 (더할 수 있음)
  ratio   비율 · 율 (% · 천 명당 등) — 더하거나 단순 평균하면 안 됨
  index   지수 (노령화지수 · 성비 등) — 더하거나 단순 평균하면 안 됨
  average 평균값 (평균 연령 · 가구원수 등) — 더하면 안 됨
  number  단위 없는 수 (몇 배 · 상관계수 등)
  labels  지역 · 분류 이름 목록, label 이름 하나, bool 참/거짓, pairs 짝 비교 결과
"""

import os
from dataclasses import dataclass, field

NUMERIC = frozenset({"count", "amount", "ratio", "index", "average", "number"})
ADDITIVE = frozenset({"count", "amount"})
VALUE_KINDS = frozenset({"count", "amount", "ratio", "index", "average"})
SCALES = (1, 100, 1000, 10000, 100000)
# 순위 · 고르기 공통 인자: over = 순위를 매기는 축(region · period · label),
# by = 따로 순위를 매길 묶음 (예: 시도마다 국적 상위 3 → by region),
# order = desc | asc, exclude = 뺄 칸 이름, ties = 공동 포함
RANK_ARGS = ("ties", "exclude", "over", "by", "order")
AXES = ("region", "period", "label")


@dataclass(frozen=True)
class Op:
    n_in: tuple[int, int]  # 입력 수 (최소, 최대)
    accepts: frozenset[str] = NUMERIC  # 받을 수 있는 값 종류
    required: tuple[str, ...] = ()  # 꼭 있어야 하는 인자
    optional: tuple[str, ...] = ()
    result: str = "same"  # 결과 종류: same(첫 입력과 같음) 또는 종류 이름
    same_kind: bool = False  # 입력들의 종류가 같아야 하나
    note: str = ""
    shape: str = "any"  # series(한 지역 여러 시점) · collection(여러 지역 · 분류) · any
    extra: dict = field(default_factory=dict)


OPS: dict[str, Op] = {
    # 기본 산술
    "add": Op((2, 8), ADDITIVE, result="same", same_kind=True, note="더하기 (건수 · 금액만)"),
    "subtract": Op((2, 2), same_kind=True, note="A − B"),
    "multiply": Op((2, 2), result="number"),
    "divide": Op((2, 2), result="number", note="A ÷ B (0으로 나누면 못 냄)"),
    "ratio": Op((2, 2), required=("scale",), result="ratio", note="분자 ÷ 분모 × scale"),
    "diff": Op((2, 2), same_kind=True, note="A − B. 비율이면 %p, 지수면 포인트"),
    "pct_change": Op(
        (1, 2),
        optional=("from", "to"),
        result="ratio",
        note="(나중−이전)÷이전×100. 입력 둘이면 [이전, 나중]",
    ),
    "pp_change": Op(
        (1, 2),
        frozenset({"ratio"}),
        optional=("from", "to"),
        result="ratio",
        note="비율의 차이(%p) = 나중 − 이전. 입력 둘이면 [이전, 나중]",
    ),
    "multiple": Op((2, 2), result="number", note="A ÷ B (배)"),
    "scale": Op(
        (1, 1),
        required=("factor",),
        optional=("unit",),
        note="값 × factor (예: 100으로 나누기 = 0.01). 단위가 바뀌면 unit 에 새 단위 이름만"
        " (예: 천명당 → 100명당이면 factor 0.1 · unit '100명당'). 자릿수는 코드가 맞춘다",
    ),
    "change": Op(
        (1, 2),
        optional=("from", "to"),
        same_kind=True,
        note="증감 = 나중 − 이전. 입력 하나면 from → to 시점, 입력 둘이면 [이전, 나중]",
    ),
    "cagr": Op(
        (1, 1),
        frozenset({"count", "amount", "index", "average"}),
        optional=("from", "to"),
        result="ratio",
        shape="series",
        note="연평균 증감률, 지수는 실제 기간",
    ),
    "cumulative": Op((1, 1), ADDITIVE, shape="series", note="누적 합"),
    "yoy_change": Op(
        (1, 1),
        optional=("pct",),
        shape="series",
        note="해마다 직전 시점 대비 증감을 시점마다 줄로 (첫 시점은 빠짐). pct=true 면 증감률(%)."
        " '연도별 전년 대비 증감'을 다른 값과 짝짓거나 검정할 때"
        " — change 는 처음 → 끝 값 하나만 낸다",
    ),
    "index": Op((1, 1), required=("base",), result="index", shape="series", note="기준 시점=100"),
    # 묶어 세기
    "sum": Op((1, 1), ADDITIVE, optional=("over",), note="합 (비율 · 지수 · 평균은 안 됨)"),
    "mean": Op((1, 1), optional=("over", "weights"), note="평균, weights 있으면 가중평균"),
    "median": Op(
        (1, 1), optional=("over", "grouped"), note="grouped=[[하한, 상한], …] 구간 자료(근사)"
    ),
    "quantile": Op((1, 1), required=("q",), optional=("over", "grouped")),
    "mode": Op((1, 1), optional=("over",), result="label"),
    "min": Op((1, 1), optional=("over",)),
    "max": Op((1, 1), optional=("over",)),
    "range": Op((1, 1), optional=("over",)),
    "max_min_ratio": Op((1, 1), optional=("over",), result="number"),
    "variance": Op((1, 1), optional=("over", "kind")),
    "std": Op((1, 1), optional=("over", "kind")),
    "cv": Op((1, 1), optional=("over", "kind"), result="number"),
    "count": Op((1, 1), frozenset(NUMERIC | {"labels"}), result="count", note="개수"),
    # 순위 · 고르기
    "rank": Op(
        (1, 1),
        optional=("order", "exclude", "over", "by"),
        shape="collection",
        note="순위 번호(공동 1,1,3), order=desc|asc",
    ),
    "top_n": Op(
        (1, 1), required=("n",), optional=RANK_ARGS, shape="collection", note="공동이면 모두"
    ),
    "bottom_n": Op((1, 1), required=("n",), optional=RANK_ARGS, shape="collection"),
    "top_pct": Op((1, 1), required=("pct",), optional=RANK_ARGS, shape="collection"),
    "argmax": Op(
        (1, 1), optional=RANK_ARGS, result="labels", shape="collection", note="공동이면 모두"
    ),
    "argmin": Op((1, 1), optional=RANK_ARGS, result="labels", shape="collection"),
    "filter": Op(
        (1, 1),
        required=("conditions",),
        optional=("match", "every_period"),
        shape="collection",
        note="조건 여러 개, match=all|any. 조건 값은 숫자 또는 다른 값 · 단계 id(예: 전국 평균)",
    ),
    "intersect": Op((2, 4), frozenset(NUMERIC | {"labels"}), result="labels"),
    "union": Op((2, 4), frozenset(NUMERIC | {"labels"}), result="labels"),
    "pick": Op((2, 2), frozenset(NUMERIC | {"labels"}), note="첫 입력에서 둘째 입력의 지역만 남김"),
    # 추이
    "trend_summary": Op((1, 1), shape="series", result="same", note="처음·끝·증감량·증감률·연평균"),
    "direction": Op((1, 1), optional=("tolerance",), shape="series", result="label"),
    "peaks": Op((1, 1), shape="series", result="labels"),
    "streak": Op(
        (1, 1), optional=("direction",), shape="series", result="labels", note="direction=up|down"
    ),
    "crossover": Op((2, 2), shape="series", result="labels", note="A가 B를 처음 넘은 시점"),
    "moving_average": Op((1, 1), required=("window",), shape="series"),
    "slope": Op((1, 1), shape="series", result="number", note="추세 기울기, 미래로 늘리지 않음"),
    # 관계 · 방향
    "correlation": Op((2, 2), result="number", note="상관 (인과 아님)"),
    "compare_pairs_direction": Op(
        (2, 2), required=("pair_on",), result="pairs", note="합칠 수 없는 비교: 짝마다 A>B 수를 셈"
    ),
    # 판정
    "classify": Op(
        (1, 1), required=("thresholds", "labels"), result="label", note="기준 구간 이름 (범용)"
    ),
    "yes_no": Op(
        (1, 1), required=("condition",), result="bool", note="조건 값은 숫자 또는 다른 값 · 단계 id"
    ),
}

CONDITION_OPS = ("gt", "ge", "lt", "le", "eq", "ne", "above", "below")

# 통계 검정 · 예측 (12/06 밤 실험, 세진 지시). ASKFLOW_STATS=1 일 때만 계획에 보이고 실행된다.
# 앱 이미지에 scipy · statsmodels 가 없으면 실행 때 '못 냄'으로 돌아온다 (의존성 추가는 결정 대기)
STATS = os.environ.get("ASKFLOW_STATS", "0") == "1"
STATS_OPS: dict[str, Op] = {
    "trend_test": Op(
        (1, 1),
        optional=("alpha",),
        result="number",
        shape="series",
        note="추세 검정: 시점에 따라 유의하게 늘거나 주는가 (선형 t 검정 · 맨-켄달, 시점 5개 이상)",
    ),
    "slope_compare": Op(
        (2, 2),
        optional=("names", "alpha"),
        result="number",
        shape="series",
        note="변화 속도 비교: 두 값(같은 지역의 시점 줄)의 연간 변화 크기(기울기)가 다른가"
        " — 예: 출생아 감소 속도와 사망자 증가 속도 중 어느 쪽이 큰가. names=[값 이름 둘],"
        " 같은 시점 5개 이상",
    ),
    "group_test": Op(
        (2, 6),
        optional=("paired", "names", "alpha"),
        result="number",
        note="묶음 비교 검정: 입력마다 한 묶음(예: 수도권 시도들 vs 나머지 시도들), "
        "둘이면 웰치 t · 맨-휘트니, 셋 이상이면 분산분석 · 크루스칼. "
        "paired=true 는 같은 지역 · 시점끼리 짝(두 지역의 연도별 값 등). names=[묶음 이름]",
    ),
    "normality": Op(
        (1, 1),
        optional=("alpha",),
        result="number",
        note="정규성 검정: 여러 지역 · 항목의 값들(구별 인구 25개 등)이 정규분포인가"
        " (샤피로-윌크, 왜도 · 첨도)",
    ),
    "distribution_fit": Op(
        (1, 1),
        frozenset({"count"}),
        optional=("alpha",),
        result="number",
        note="분포 모양 검정(건수만): 순서 있는 구간별 건수(나이 1세 · 5세 구간별 인구 등,"
        " 계 제외)의 분포가 정규분포 모양(종 모양)인가 — 건수로 가중한 평균 · 표준편차,"
        " 겹침 비율, 카이제곱 적합도",
    ),
    "correlation_test": Op(
        (2, 2),
        optional=("names", "alpha"),
        result="number",
        note="상관 검정: 두 값(같은 지역 · 시점끼리 짝)의 피어슨 r · 신뢰구간 · p값, "
        "스피어만 (인과 아님)",
    ),
    "chi_square": Op(
        (1, 6),
        frozenset({"count"}),
        optional=("names", "alpha"),
        result="number",
        note="독립성 검정(건수만): 입력 하나면 달라지는 두 축의 교차표, 여럿이면 입력마다 한 줄 "
        "(예: 남자 혼인상태별 수 · 여자 혼인상태별 수). 크라메르 V 함께",
    ),
    "structural_break": Op(
        (1, 1),
        required=("at",),
        optional=("alpha",),
        result="number",
        shape="series",
        note="구조 변화 검정: at 연도 앞뒤로 추세가 바뀌었나 (차우 검정, 앞뒤 시점 3개 이상씩). "
        "at 은 사건 연도(예: 코로나 2020) — assumptions 에 적기",
    ),
    "rate_test": Op(
        (2, 2),
        optional=("scale", "alpha"),
        result="number",
        note="율 비교 검정: [사건 수(출생 · 사망 등 건수), 인구] 를 같은 지역끼리 짝지어 "
        "율이 같은지 (둘: 정확 검정 · 율비, 셋 이상: 포아송 동질성). "
        "조출생률 · 조사망률 비교에. scale=1000(천 명당)",
    ),
    "forecast": Op(
        (1, 1),
        optional=("to_year", "ahead", "alpha"),
        result="same",
        shape="series",
        note="추세 예측(공식 추계 아님): 연 자료를 to_year(사용자가 말한 연도) "
        "또는 ahead(N년 뒤)까지. 입력 값의 period 는 지난 자료 전체(all) 또는 last_n_years. "
        "장래추계 표가 있으면 그 표를 씀",
    ),
}
if STATS:
    OPS.update(STATS_OPS)
