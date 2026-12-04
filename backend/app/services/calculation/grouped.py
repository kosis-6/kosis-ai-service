"""묶어 부른 지역('수도권' · '충청도')을 한 덩어리로 계산하고, 덩어리끼리 견준다."""

from app.services.language.josa import josa
from app.services.qa import grounding
from app.services.statistics import indicators

NOT_COMMON = ("value", "region", "operands", "source_cell", "as_of", "area_km2", "population")


def units(q: dict, kind: str | None, regions: list[str]) -> list:
    """한 덩어리씩 계산할 지역들: 묶음은 RegionSet, 따로 든 지역은 이름 그대로."""
    if groups := q.get("groups"):
        wanted = [(g["label"], g["members"]) for g in groups]
        return [indicators.RegionSet(n, tuple(m)) if len(m) > 1 else m[0] for n, m in wanted]
    name = q.get("group")
    if kind == "value" and name and q.get("aggregate") == "sum" and len(regions) > 1:
        if not grounding._city_list(name):
            return [indicators.RegionSet(name, tuple(regions))]
    return []


def compute(found: list, q: dict, kind: str, calc, trend, diff_unit: str) -> dict:
    """지역 묶음마다 값, 추이, 비교를 계산한다.

    Args:
        found: 질문에서 읽은 지역 묶음.
        q: 질문 조건.
        kind: 질문 유형.
        calc: 지역 목록, 조건, 유형을 받아 묶음 하나를 계산하는 함수.
        trend: 지역 하나의 추이를 계산하는 함수.
        diff_unit: 차이를 나타낼 단위.

    Returns:
        묶음마다의 결과. 계산하지 못하면 status가 ok가 아니다.
    """
    if kind == "trend":
        parts = [_noted(trend(unit), unit) for unit in found]
        bad = next((p for p in parts if p.get("status") != "ok" or not p.get("series")), None)
        if bad or len(parts) == 1:
            return bad or parts[0]
        return {
            **{k: parts[0][k] for k in ("source", "basis", "tbl_id", "url") if k in parts[0]},
            "status": "ok",
            "split": parts,
            "split_by": "region",
        }
    at = {**q, "side_by_side": found} if len(found) > 1 else q
    parts = [calc([unit], at, "value") for unit in found]
    if bad := next((p for p in parts if p.get("status") != "ok" or p.get("value") is None), None):
        return bad if bad.get("status") != "ok" else {**bad, "status": "missing_data"}
    if len(parts) == 1:
        return _noted(parts[0], found[0])
    if len({p.get("year") for p in parts}) > 1:
        return {"status": "missing_data", "reason": "지역마다 값이 있는 해가 다릅니다."}
    return _versus(found, parts, diff_unit)


def _noted(result: dict, unit) -> dict:
    if result.get("status") == "ok" and isinstance(unit, indicators.RegionSet):
        result["notes"] = [_made_of(unit, result), *(result.get("notes") or [])]
        result["group_members"] = [_shown(m) for m in unit.members]
    return result


def _shown(name: str) -> str:
    return indicators.resolve_region(name).get("display") or name


def _made_of(unit, result: dict) -> str:
    """'수도권: 서울특별시, 인천광역시, 경기도의 합계'.

    비율은 더한 값이 아니라 합쳐 다시 나눈 값.
    """
    members = ", ".join(_shown(m) for m in unit.members)
    if result.get("kind") == "count":
        return f"{unit.name}: {members}의 합계"
    return f"{unit.name}: {josa(members, '을를')} 합쳐 한 지역처럼 계산한 값"


def _versus(found: list, parts: list[dict], diff_unit: str) -> dict:
    ranked = sorted(parts, key=lambda p: -p["value"])
    high, low = ranked[0], ranked[-1]
    gap = high["value"] - low["value"]
    out = {k: v for k, v in parts[0].items() if k not in NOT_COMMON}
    if as_of := {p.get("as_of") for p in parts} - {None}:
        out["as_of"] = sorted(as_of)[0]
    out.update(
        values=[{"region": p["region"], "value": p["value"]} for p in ranked],
        highest=high["region"],
        lowest=low["region"],
        gap=gap if isinstance(gap, int) else round(gap, 3),
        gap_unit=diff_unit,
        group_members={
            unit.name: [_shown(m) for m in unit.members]
            for unit in found
            if isinstance(unit, indicators.RegionSet)
        },
    )
    if len(parts) == 2 and parts[1]["value"]:
        a, b = parts
        times = round(a["value"] / b["value"], 2)
        out["ratio"] = {"a": a["region"], "b": b["region"], "value": times}
    made = [
        _made_of(unit, part)
        for unit, part in zip(found, parts, strict=True)
        if isinstance(unit, indicators.RegionSet)
    ]
    out["notes"] = list(dict.fromkeys([*made, *(n for p in parts for n in p.get("notes") or [])]))
    return out
