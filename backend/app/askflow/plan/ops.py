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
        note="값 × factor (예: 100으로 나누기 = 0.01, 단위가 바뀌면 unit)",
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
