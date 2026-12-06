"""계산 계획 검사 (실행 전). 틀린 곳을 말로 돌려주고, 계획을 고쳐 쓰지는 않는다.

검사 8가지 (계산계획 스키마 초안 4절)
 1 모양(필드 · 종류)  2 참조(앞에 있는 id만)  3 입력 수 · 인자
 4 값 종류 안전장치(비율 합 · 단순 평균 금지)  5 %p 입력은 비율  6 미래 시점은 장래추계만
 7 한도  8 질문에 없는 연도 숫자 금지(날짜 계산은 코드)
 + 쓰는 표가 고른 표 · 후보 표 안에 있는지 (없는 표를 지어내지 않게, 12/05)
"""

import re
from datetime import date
from typing import Any

from app.askflow.plan import period as P
from app.askflow.plan.ops import AXES, CONDITION_OPS, OPS, SCALES, STATS, VALUE_KINDS

SHAPES = (
    "value",
    "compare",
    "rank",
    "trend",
    "share",
    "distribution",
    "yes_no",
    "classify",
    "direction",
) + (("test", "forecast") if STATS else ())  # 통계 검정 · 예측 (12/06 실험)
STATUSES = ("ready", "clarify")
CLARIFY_KINDS = ("region", "metric_definition", "pick_cell")
PICK_OPS = ("top_n", "bottom_n", "top_pct", "argmax", "argmin")
DEFAULT_LIMITS = {"steps": 16, "values": 12, "digits": 6}  # 값 12: 복합 문항(12/05)
YEAR4 = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
YEAR2 = re.compile(r"(?<!\d)(\d{2})\s*년")


def mentioned_years(question: str) -> set[int]:
    """질문에 사용자가 직접 쓴 연도 ('2020년', '78년도', '55년')"""
    years = {int(y) for y in YEAR4.findall(question)}
    for yy in YEAR2.findall(question):
        n = int(yy)
        years.add(1900 + n if n >= 30 else 2000 + n)
    return years


def validate(
    plan: Any,
    question: str,
    today: date,
    limits: dict | None = None,
    tables: set[str] | None = None,
) -> list[str]:
    """tables: 계획이 쓸 수 있는 표(고른 표 + 다음 후보).
    주면 values[].table 이 그 안에 있는지 본다."""
    lim = {**DEFAULT_LIMITS, **(limits or {})}
    if not isinstance(plan, dict):
        return ["계획은 JSON 객체여야 함"]
    errors: list[str] = []
    if plan.get("shape") not in SHAPES:
        errors.append(f"shape는 {SHAPES} 중 하나")
    if plan.get("status") not in STATUSES:
        errors.append(f"status는 {STATUSES} 중 하나")
    if plan.get("status") == "clarify":
        c = plan.get("clarify")
        if not isinstance(c, dict) or not c.get("ask") or c.get("kind") not in CLARIFY_KINDS:
            errors.append(
                f"내용 없는 되묻기: 되물을 것(kind {CLARIFY_KINDS} · ask)이 없으면 되묻지 말 것 — "
                "status 를 ready 로 바꾸고 values · steps 를 그대로 쓴다 "
                "(표가 모자라면 다음 단계가 다른 후보 표 · 다시 검색으로 찾는다)"
            )
        return errors  # 되묻는 계획은 values/steps 가 초안이라 더 보지 않는다

    asked = mentioned_years(question)
    kinds: dict[str, str] = {}
    values = plan.get("values")
    if not isinstance(values, list) or not values:
        errors.append("values는 비어 있지 않은 목록")
        values = []
    if len(values) > lim["values"]:
        errors.append(f"values는 {lim['values']}개까지")
    for i, v in enumerate(values):
        errors += _value_errors(v, i, asked, today)
        if tables and isinstance(v, dict) and v.get("table") and v["table"] not in tables:
            errors.append(
                f"values[{i}].table '{v['table']}'는 고른 표 · 후보 표가 아님"
                f" — 쓸 수 있는 표: {', '.join(sorted(tables))}"
            )
        if isinstance(v, dict) and isinstance(v.get("id"), str):
            if v["id"] in kinds:
                errors.append(f"id '{v['id']}' 중복")
            kinds[v["id"]] = v.get("unit_kind", "?")

    steps = plan.get("steps")
    if not isinstance(steps, list):
        errors.append("steps는 목록 (계산 없으면 [])")
        steps = []
    if len(steps) > lim["steps"]:
        errors.append(f"steps는 {lim['steps']}개까지")
    made_by: dict[str, str] = {}  # 단계 id → 연산 이름
    for i, s in enumerate(steps):
        errs, kind = _step_errors(s, i, kinds)
        if isinstance(s, dict) and s.get("op") in PICK_OPS:
            if any(made_by.get(x) == "rank" for x in s.get("in") or []):
                errs.append(
                    f"steps[{i}] {s['op']}: 순위 번호(rank 결과)에 걸면 순서가 거꾸로 나옴 — "
                    "rank 를 거치지 말고 값에 바로 쓸 것 (12/05 점검)"
                )
        if isinstance(s, dict) and isinstance(s.get("id"), str):
            made_by[s["id"]] = str(s.get("op"))
        errs += _step_year_errors(s, i, asked, today)
        errs += _same_period_errors(s, i, values)
        errs += _reduce_period_errors(s, i, values)
        errs += _single_into_test_errors(s, i, made_by)
        errors += errs
        if isinstance(s, dict) and isinstance(s.get("id"), str):
            if s["id"] in kinds:
                errors.append(f"id '{s['id']}' 중복")
            kinds[s["id"]] = kind

    output = plan.get("output")
    if (
        not isinstance(output, dict)
        or not isinstance(output.get("show"), list)
        or not output["show"]
    ):
        errors.append("output.show는 비어 있지 않은 목록")
    else:
        for item in output["show"]:
            if not isinstance(item, dict) or item.get("from") not in kinds:
                errors.append(
                    f"output.show의 from '{(item or {}).get('from')}'가 values/steps에 없음"
                )
        digits = output.get("user_digits")
        if digits is not None and (not isinstance(digits, int) or not 0 <= digits <= lim["digits"]):
            errors.append(f"user_digits는 0~{lim['digits']} 정수")
    errors += _metric_errors(plan.get("metrics"))
    return errors


def _value_errors(v: Any, i: int, asked: set[int], today: date) -> list[str]:
    where = f"values[{i}]"
    if not isinstance(v, dict):
        return [f"{where}는 객체여야 함"]
    errors = []
    for key in ("id", "measure"):
        if not isinstance(v.get(key), str) or not v[key].strip():
            errors.append(f"{where}.{key} 필요")
    if v.get("unit_kind") not in VALUE_KINDS:
        errors.append(f"{where}.unit_kind는 {sorted(VALUE_KINDS)} 중 하나")
    if not isinstance(v.get("region"), dict | str):
        errors.append(f"{where}.region 필요 ({{'names': [...]}} | {{'level': ...}} | 'all')")
    specs = v.get("period")
    specs = specs if isinstance(specs, list) else [specs]
    for spec in specs:
        errors += [f"{where}.period: {e}" for e in P.spec_errors(spec)]
        if isinstance(spec, dict):
            errors += _year_errors(spec, where, asked, today, bool(v.get("projection")))
    return errors


def _year_errors(
    spec: dict, where: str, asked: set[int], today: date, projection: bool
) -> list[str]:
    """검사 6 · 8: 연도 숫자는 사용자가 쓴 것만, 미래는 장래추계만"""
    years = [spec[k] for k in ("year", "from", "to") if isinstance(spec.get(k), int)]
    errors = []
    for y in years:
        if y not in asked:
            errors.append(
                f"{where}.period: 질문에 없는 연도 {y} — '작년' · 'N년 전' · '최근 N년'은 "
                "last_year · years_ago · last_n_years 꼴로 적고 연도는 계산하지 말 것"
            )
        if y > today.year and not projection:
            errors.append(f"{where}.period: 미래 연도 {y}는 장래추계 표(projection=true)만")
    return errors


TWO_POINT_OPS = ("change", "pct_change", "pp_change")
REDUCE_OPS = ("sum", "mean", "median", "min", "max", "range", "std", "variance", "cv")
SINGLE_KINDS = ("latest", "year", "month", "this_year", "last_year", "years_ago", "month_of",
                "last_month", "same_month_last_year")  # fmt: skip


def _multi_period(v: dict) -> bool:
    """값이 여러 시점을 읽나 (시점 꼴 목록이거나 범위 꼴)"""
    p = v.get("period")
    if isinstance(p, list):
        return len(p) > 1 or any(
            isinstance(x, dict) and x.get("kind") not in SINGLE_KINDS for x in p
        )
    return isinstance(p, dict) and p.get("kind") not in SINGLE_KINDS


def _reduce_period_errors(s: Any, i: int, values: list) -> list[str]:
    """여러 시점을 읽은 값을 over 없이 묶어 세면 시점까지 하나로 합쳐진다 (12/07 8003: 연도별
    아동 인구를 sum 해 6개 연도가 317,873명 하나로 — 연령은 칸 고르기가 이미 더해 읽음).
    고쳐 쓰지 않고 이유를 붙여 다시 짜게 한다."""
    if (
        not isinstance(s, dict)
        or s.get("op") not in REDUCE_OPS
        or (s.get("args") or {}).get("over")
    ):
        return []
    by_id = {v.get("id"): v for v in values if isinstance(v, dict)}
    multi = [x for x in s.get("in") or [] if x in by_id and _multi_period(by_id[x])]
    if not multi:
        return []
    return [
        f"steps[{i}] {s['op']}: 여러 시점을 읽은 값 {multi}을 over 없이 묶으면"
        " 시점까지 하나로 합쳐짐"
        " — 연령 · 분류를 더하는 것이면 칸 고르기가 이미 더해 읽으므로 이 단계를 빼고,"
        " 지역 · 분류끼리 묶을 거면 over 를, 기간 합계를 원하면 over: 'period' 를 적을 것"
    ]


# 값 여러 개(시점 줄 · 지역 묶음)를 받아야 하는 검정 · 예측 연산 (12/07)
MANY_POINT_OPS = (
    "trend_test", "slope_compare", "group_test", "normality", "distribution_fit",
    "correlation_test", "structural_break", "forecast",
)  # fmt: skip
# 처음 → 끝 값 하나 · 묶어 센 값 하나를 내는 연산
SINGLE_OUT_OPS = (*TWO_POINT_OPS, "cagr")


def _single_into_test_errors(s: Any, i: int, made_by: dict[str, str]) -> list[str]:
    """증감(처음 → 끝 값 하나)을 상관 · 추세 · 묶음 검정에 넣으면 값 하나가 모든 시점에 붙어 계산이
    안 된다 (12/07 8003: '연도별 전년 대비 증감'을 change 로 내 상관 검정 nan). 이유만 돌려준다."""
    if not isinstance(s, dict) or s.get("op") not in MANY_POINT_OPS:
        return []
    single = [x for x in s.get("in") or [] if made_by.get(x) in SINGLE_OUT_OPS]
    if not single:
        return []
    return [
        f"steps[{i}] {s['op']}: 입력 {single}은 처음 → 끝을 비교한 값 하나라 검정에 쓸 수 없음"
        " — 해마다의 증감을 줄로 넣으려면 yoy_change, 수 자체의 줄이면 그 값을 그대로 넣을 것"
    ]


def _same_period_errors(s: Any, i: int, values: list) -> list[str]:
    """두 시점 비교(change · pct_change · pp_change)의 두 입력이 같은 시점 꼴이면 증감이 늘 0이다
    (12/06 세진 결정 · 8003 실측: 이전 · 나중 값을 둘 다 latest 로 적어 '변화량 0명').
    고쳐 쓰지 않고 이유를 붙여 다시 짜게 한다."""
    if not isinstance(s, dict) or s.get("op") not in TWO_POINT_OPS or len(s.get("in") or []) != 2:
        return []
    by_id = {v.get("id"): v for v in values if isinstance(v, dict)}
    a, b = (by_id.get(x) for x in s["in"])
    if not a or not b or a.get("period") is None or a.get("period") != b.get("period"):
        return []
    return [
        f"steps[{i}] {s['op']}: 두 입력 {s['in']}의 시점이 같은 꼴({a.get('period')})이라"
        " 증감이 늘 0"
        " — 이전 · 나중 시점을 다르게 적을 것 (기간을 말하지 않았으면 값 하나를 last_n_years n=5 로"
        " 읽고 입력 하나로 처음 → 끝을 비교)"
    ]


def _step_errors(s: Any, i: int, kinds: dict[str, str]) -> tuple[list[str], str]:
    where = f"steps[{i}]"
    if not isinstance(s, dict):
        return [f"{where}는 객체여야 함"], "?"
    op = OPS.get(s.get("op"))
    if not isinstance(s.get("id"), str):
        return [f"{where}.id 필요"], "?"
    if op is None:
        return [f"{where}.op '{s.get('op')}'는 연산 목록에 없음"], "?"
    ins = s.get("in")
    if not isinstance(ins, list) or not all(isinstance(x, str) for x in ins):
        return [f"{where}.in은 id 목록"], "?"
    errors = []
    lo, hi = op.n_in
    if not lo <= len(ins) <= hi:
        errors.append(f"{where} {s['op']}: 입력 {lo}~{hi}개 (지금 {len(ins)})")
    unknown = [x for x in ins if x not in kinds]
    if unknown:
        errors.append(f"{where}: 앞에 없는 id {unknown} (앞 단계 · values만 참조)")
    in_kinds = [kinds[x] for x in ins if x in kinds]
    args = s.get("args") or {}
    if not isinstance(args, dict):
        errors.append(f"{where}.args는 객체")
        args = {}
    for key in op.required:
        if key not in args:
            errors.append(f"{where} {s['op']}: 인자 '{key}' 필요")
    extra = set(args) - set(op.required) - set(op.optional)
    if extra:
        errors.append(f"{where} {s['op']}: 모르는 인자 {sorted(extra)}")
    errors += _guard(where, s["op"], op, in_kinds, args)
    errors += _arg_errors(where, s["op"], args)
    errors += _ref_errors(where, s["op"], args, kinds)
    result = in_kinds[0] if op.result == "same" and in_kinds else op.result
    return errors, result


def _guard(where: str, name: str, op, in_kinds: list[str], args: dict) -> list[str]:
    """검사 4 · 5: 값 종류 안전장치"""
    errors = []
    bad = [k for k in in_kinds if k not in op.accepts and k != "?"]
    if bad:
        why = {
            "sum": "비율 · 지수 · 평균은 더할 수 없음 — 분자 · 분모를 각각 더해 ratio로",
            "pp_change": "%p 변화는 비율에만",
            "add": "건수 · 금액만 더함",
        }.get(name, f"받는 종류 {sorted(op.accepts)}")
        errors.append(f"{where} {name}: {bad} 입력 불가 ({why})")
    if (
        name == "mean"
        and not args.get("weights")
        and any(k in ("ratio", "index", "average") for k in in_kinds)
    ):
        errors.append(
            f"{where} mean: 비율 · 지수 · 평균의 단순 평균 금지"
            " — 분자 · 분모 합으로 ratio, 또는 weights"
        )
    if op.same_kind and len(set(in_kinds) - {"?"}) > 1:
        errors.append(f"{where} {name}: 입력 종류가 같아야 함 ({in_kinds})")
    return errors


def _step_year_errors(s: Any, i: int, asked: set[int], today: date) -> list[str]:
    """변화 연산의 from · to 시점에도 검사 6 · 8을 똑같이"""
    if not isinstance(s, dict) or not isinstance(s.get("args"), dict):
        return []
    errors = []
    for key in ("from", "to", "base"):
        spec = s["args"].get(key)
        if isinstance(spec, dict) and not P.spec_errors(spec):
            errors += _year_errors(spec, f"steps[{i}].args.{key}", asked, today, False)
    to_year = s["args"].get("to_year")
    if "to_year" in s["args"] and (not isinstance(to_year, int) or to_year not in asked):
        errors.append(
            f"steps[{i}].args.to_year: 사용자가 말한 연도만 ({to_year}) — 'N년 뒤'는 ahead: N"
        )
    ahead = s["args"].get("ahead")
    if "ahead" in s["args"] and (not isinstance(ahead, int) or ahead < 1):
        errors.append(f"steps[{i}].args.ahead: 1 이상 정수")
    if s.get("op") == "structural_break" and not isinstance(s["args"].get("at"), int):
        errors.append(f"steps[{i}].args.at: 기준 연도(정수)")
    return errors


def _arg_errors(where: str, name: str, args: dict) -> list[str]:
    errors = []
    if "scale" in args and args["scale"] not in SCALES:
        errors.append(f"{where} {name}: scale은 {SCALES} 중 하나")
    for key in ("n", "window"):
        if key in args and (not isinstance(args[key], int) or args[key] < 1):
            errors.append(f"{where} {name}: {key}는 1 이상 정수")
    for key in ("pair_on", "exclude", "labels", "thresholds", "conditions"):
        if key in args and not isinstance(args[key], list):
            errors.append(f"{where} {name}: {key}는 목록이어야 함")
    if "pct" in args and not (isinstance(args["pct"], int | float) and 0 < args["pct"] <= 100):
        errors.append(f"{where} {name}: pct는 0~100")
    if "q" in args and not (isinstance(args["q"], int | float) and 0 < args["q"] < 1):
        errors.append(f"{where} {name}: q는 0~1 사이")
    if name == "classify":
        th, lb = args.get("thresholds"), args.get("labels")
        ok = (
            isinstance(th, list)
            and all(isinstance(x, int | float) for x in th)
            and th == sorted(th)
        )
        if not ok:
            errors.append(f"{where} classify: thresholds는 오름차순 숫자 목록")
        elif not isinstance(lb, list) or len(lb) != len(th) + 1:
            errors.append(f"{where} classify: labels는 thresholds보다 하나 많아야 함")
    for cond in _conditions(name, args):
        if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in CONDITION_OPS:
            errors.append(f"{where} {name}: 조건은 {{연산: 값}} 하나씩, 연산은 {CONDITION_OPS}")
    if "from" in args or "to" in args:
        for key in ("from", "to"):
            if key in args:
                errors += [f"{where} {name}.{key}: {e}" for e in P.spec_errors(args[key])]
    return errors


def _ref_errors(where: str, name: str, args: dict, kinds: dict[str, str]) -> list[str]:
    """조건 값 · 가중치에 쓴 id 는 앞에 있는 값 · 단계여야 함 (결정 C5).
    축 이름 · 순서 · factor 모양도 본다."""
    errors = []
    refs = [next(iter(c.values())) for c in _conditions(name, args) if isinstance(c, dict) and c]
    if isinstance(args.get("weights"), str):
        refs.append(args["weights"])
    for r in refs:
        if isinstance(r, str) and r not in kinds:
            errors.append(f"{where} {name}: 조건 · 가중치의 '{r}'가 앞의 값 · 단계 id가 아님")
        elif not isinstance(r, str | int | float) or isinstance(r, bool):
            errors.append(f"{where} {name}: 조건 값은 숫자 또는 앞의 값 · 단계 id")
    for key in ("over", "by"):
        v = args.get(key)
        vs = v if isinstance(v, list) else [v] if v is not None else []
        if any(x not in AXES for x in vs):
            errors.append(f"{where} {name}: {key}는 {AXES} 중에서")
    if args.get("order") not in (None, "desc", "asc"):
        errors.append(f"{where} {name}: order는 desc 또는 asc")
    if "factor" in args and (not isinstance(args["factor"], int | float) or args["factor"] == 0):
        errors.append(f"{where} {name}: factor는 0이 아닌 숫자")
    return errors


def _conditions(name: str, args: dict) -> list:
    if name == "filter":
        conds = args.get("conditions")
        return conds if isinstance(conds, list) else [conds]
    if name == "yes_no":
        return [args.get("condition")]
    return []


def _metric_errors(metrics: Any) -> list[str]:
    if metrics is None:
        return []
    if not isinstance(metrics, list):
        return ["metrics는 목록"]
    return [
        f"metrics[{i}]: name · formula 필요"
        for i, m in enumerate(metrics)
        if not isinstance(m, dict) or not m.get("name") or not m.get("formula")
    ]
