from __future__ import annotations

from typing import Any

from app.services.statistics import indicators

COMBINE_OP = {"ratio": "ratio", "diff": "diff", "sum": "sum", "which_larger": "which_larger"}


REF_KEYS = ("of", "a", "b", "numerator", "denominator")


def to_handoff(result: dict, parsed: dict) -> dict:
    """make_plan 의 결과를 계산 단계와 맞춘 전달 형식으로 바꾼다.

    get 은 lookup(table_id · item_id · filters)으로, 단계 번호는 id 로 바꾼다. 인구 지표는 표의
    칸 하나로 나타낼 수 없어 population(indicator: 지표 이름)으로 넘기고, 계산 단계가 기존 인구
    계산(indicators.value 등)으로 낸다. 사전 비율 지표처럼
    두 칸을 나눠 내는 조회는 분자 · 분모 lookup 둘과 ratio 단계로 푼다. 모든 조회가 같은 지역 ·
    연도면 common 에 한 번만 적고, 다르면 조회마다 적는다.

    Args:
        result: plan_maker.finish 의 결과 (status · plan · failed · usable).
        parsed: 질문 조건 (asked.survey).

    Returns:
        status 와 common · steps · answer_step. 못 하면 status cannot 과 reason. 일부만 되면
        status partial 과 계산할 수 있는 단계만, 못 채운 조회는 failed 에 담는다.
    """
    status = result["status"]
    failed = [{**f, "id": _id(f["step"])} for f in result.get("failed") or []]
    if status == "cannot":
        return {"status": "cannot", "reason": result["reason"], "failed": failed}
    plan = result["plan"]
    steps = plan.get("steps") or []
    keep = set(result.get("usable") or range(len(steps)))
    out_steps: list[dict] = []
    for i, s in enumerate(steps):
        if i in keep:
            out_steps += _convert(i, s)
    common = _common(out_steps, parsed)
    answer = (plan.get("answer") or {}).get("step", len(steps) - 1)
    out = {"status": status, "common": common, "steps": out_steps}
    if status == "ok":
        out["answer_step"] = _id(answer)
    if failed:
        out["failed"] = failed
    return out


def official(name: str) -> str:
    """지역의 정식 이름 (부산 → 부산광역시, 해운대구 → 부산광역시 해운대구). 모르면 그대로."""
    reg = indicators.resolve_region(name, None, sigungu=True)
    return (reg.get("display") or name) if reg.get("status") == "ok" else name


def _id(i: int) -> str:
    return f"s{i}"


def _convert(i: int, s: dict) -> list[dict]:
    op = s.get("op")
    if op == "get":
        return _lookups(i, s)
    out: dict[str, Any] = {"id": _id(i)}
    if op == "combine":
        out["op"] = COMBINE_OP.get(s.get("how"), s.get("how"))
        if out["op"] != "ratio":
            out.update(a=_ref(s.get("a")), b=_ref(s.get("b")))
    else:
        out["op"] = op
    for k, v in s.items():
        if k in ("op", "a", "b", "why") or (op == "combine" and k == "how"):
            continue
        if k in REF_KEYS or (k == "base" and op == "combine"):
            out[k] = _ref(v)
        elif k in ("regions", "cond", "base"):
            out[k] = _refs_in(v)
        else:
            out[k] = v
    if op == "combine" and s.get("how") == "ratio":
        out.setdefault("scale", 1)
    return [out]


def _lookups(i: int, s: dict) -> list[dict]:
    base = {"op": "lookup", "label": s.get("label")}
    if s.get("unit") and not s.get("ratio"):
        base["unit"] = s["unit"]
    years = s.get("resolved_years") or s.get("years")
    where = {k: v for k, v in (("regions", s.get("regions")), ("years", years)) if v}
    if isinstance(where.get("regions"), dict):
        where["regions"] = _refs_in(where["regions"])
    elif isinstance(where.get("regions"), list):
        where["regions"] = [official(n) for n in where["regions"]]
    if s.get("sex") and s["sex"] != "계":
        where["sex"] = s["sex"]
    if s.get("population"):
        ages = {"ages": s["ages"]} if s.get("ages") else {}
        return [{"id": _id(i), "op": "population", "indicator": s["population"],
                 **{k: v for k, v in base.items() if k != "op"}, **ages, **where}]  # fmt: skip
    if not s.get("table"):
        route = (s.get("bind") or {}).get("route")
        return [{"id": _id(i), **base, "table_id": None, "path": route, **where}]
    filters = _with_age(dict(s.get("filters") or {}), s)
    item = _age_item(s) or s.get("item")
    ratio = s.get("ratio")
    if not ratio:
        return [{"id": _id(i), **base, "table_id": s["table"], "item_id": item,
                 "filters": filters, **where}]  # fmt: skip
    part_unit = {"unit": ratio["part_unit"]} if ratio.get("part_unit") else {}
    num = {
        "id": f"{_id(i)}_num",
        "op": "lookup",
        "label": ratio.get("num_label") or "분자",
        "table_id": s["table"],
        "item_id": item,
        "filters": filters,
        **part_unit,
        **where,
    }
    den = {
        "id": f"{_id(i)}_den",
        "op": "lookup",
        "label": ratio.get("den_label") or "분모",
        "table_id": s["table"],
        "item_id": ratio["den_item"],
        "filters": _with_age(dict(ratio.get("den_filters") or {}), s),
        **part_unit,
        **where,
    }
    share = {"id": _id(i), "op": "ratio", "label": s.get("label"), "numerator": num["id"],
             "denominator": den["id"], "scale": ratio.get("scale") or 100,
             **({"unit": s["unit"]} if s.get("unit") else {})}  # fmt: skip
    return [num, den, share]


def _with_age(filters: dict, s: dict) -> dict:
    dim, codes = s.get("age_dim"), s.get("age_codes")
    if not (dim and codes) or dim == "item":
        return filters
    return {**filters, f"{dim}_id": codes[0] if len(codes) == 1 else list(codes)}


def _age_item(s: dict) -> Any:
    codes = s.get("age_codes")
    if s.get("age_dim") == "item" and codes:
        return codes[0] if len(codes) == 1 else list(codes)
    return None


def _ref(v: Any) -> Any:
    return _id(v) if isinstance(v, int) and not isinstance(v, bool) else v


def _refs_in(v: Any) -> Any:
    """{"from_step": k} 꼴을 {"from_step": "sk"} 로 바꾼다 (cond 안쪽 포함)."""
    if isinstance(v, dict):
        return {k: _ref(x) if k == "from_step" else _refs_in(x) for k, x in v.items()}
    return v


def _common(steps: list[dict], parsed: dict) -> dict:
    """모든 조회가 같은 지역 · 연도 · 단위면 common 으로 올리고 조회에서는 지운다."""
    lookups = [s for s in steps if s["op"] in ("lookup", "population")]
    common: dict[str, Any] = {}
    regions = {_key(s.get("regions")) for s in lookups}
    if len(regions) == 1 and isinstance(lookups[0].get("regions"), list):
        names = [official(n) for n in lookups[0]["regions"]]
        common["region"] = names[0] if len(names) == 1 else names
        for s in lookups:
            s.pop("regions", None)
    years = {_key(s.get("years")) for s in lookups}
    if len(years) == 1 and lookups and (ys := lookups[0].get("years")):
        common["year"] = int(ys[0]) if len(ys) == 1 and str(ys[0]).isdigit() else list(ys)
        for s in lookups:
            s.pop("years", None)
    if survey := (parsed.get("asked") or {}).get("survey"):
        common["survey"] = survey
    units = {s.get("unit") for s in lookups}
    if len(units) == 1 and None not in units:
        common["unit"] = units.pop()
        for s in lookups:
            s.pop("unit", None)
    return common


def _key(v: Any) -> Any:
    return tuple(v) if isinstance(v, list) else repr(v)
