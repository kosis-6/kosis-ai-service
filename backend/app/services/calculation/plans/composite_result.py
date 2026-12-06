from __future__ import annotations

from typing import Any

from app.services.calculation import composite, plan_exec
from app.services.calculation.plan_exec import Table
from app.services.language.josa import josa

COND_WORDS = {
    "ge": "{v} 이상", "gt": "{v} 초과", "le": "{v} 이하", "lt": "{v} 미만",
    "above": "{v}보다 높은", "below": "{v}보다 낮은",
    "top_pct": "상위 {v}%", "bottom_pct": "하위 {v}%",
}  # fmt: skip


def _cond_text(cond: dict, unit: str | None, base: tuple | None = None, every: bool = False) -> str:
    from app.services import qa

    key, val = next(iter(cond.items()))
    if key in ("ge", "gt", "le", "lt"):
        val = qa._val(float(val), unit or "")
    elif key in ("above", "below") and base and base[1] is not None:
        val = f"{base[0]}({_num(base[1], unit)})"
    text = COND_WORDS.get(key, "{v}").format(v=val)
    return f"매년 {text}" if every else text


def _assumed(steps: list[dict], tables: list[Table]) -> list[str]:
    """'많은 편 · 적은 축'처럼 기준 숫자가 없어 계획이 정한 기준을 밝히는 문장."""
    out = []
    for step, t in zip(steps, tables, strict=False):
        if step.get("op") != "rank" or not step.get("assumed"):
            continue
        side = "적은" if step.get("ascending") else "많은"
        total = t.meta.get("total_regions")
        among = f"{total}곳 중 " if total else ""
        out.append(f"질문에 정해진 기준이 없어 {among}값이 {side} {len(t.rows)}곳으로 보았습니다")
    return out


def _is_sido(name: str) -> bool:
    from app.services.statistics import indicators

    return name == composite.NATION or indicators.resolve_region(name).get("kind") == "시도"


def up_region(name: str) -> str | None:
    """지역이 속한 시도 이름 (시도면 그대로, 모르면 None).

    plan_exec 의 parent 연산이 쓴다.
    """
    from app.services.statistics import indicators

    r = indicators.resolve_region(name)
    if r.get("status") != "ok":
        return None
    return r.get("region_name") if r.get("kind") == "시도" else r.get("sido_name")


def _listed(steps: list[dict], k: Any) -> dict | None:
    """앞 단계가 고른 지역들의 값이면 무엇으로 고른 지역인지 찾는다.

    답 단계가 regions에 from_step을 쓴 get일 때다. 값을 물은 질문의 답이 순위로 보이지 않게 한다.
    """
    if not isinstance(k, int) or not (0 <= k < len(steps)):
        k = len(steps) - 1
    s = steps[k]
    regs = s.get("regions")
    if s.get("op") != "get" or not isinstance(regs, dict):
        return None
    src = steps[regs["from_step"]]
    if src.get("op") == "parent" and isinstance(src.get("of"), int):
        what = str(steps[src["of"]].get("why") or "앞에서 고른 지역")
        return {"by": f"{josa(what, '이가')} 속한 시도"}
    return {"by": str(src.get("why") or "앞에서 고른 지역")}


def _parents(tables: list[Table]) -> list[str]:
    """시군구를 속한 시도로 묶은 내용을 문장으로 만든다."""
    out = []
    for t in tables:
        if members := t.meta.get("parent"):
            each = ", ".join(f"{s}({' · '.join(m[:5])})" for s, m in members.items())
            out.append(f"속한 시도: {each}")
    return out


def _times(tables: list[Table]) -> list[str]:
    """시점 맞추기 안내 (plan_exec 의 meta aligned · mixed)."""
    out = []
    for t in tables:
        if a := t.meta.get("aligned"):
            each = ", ".join(f"{k} {v}년" for k, v in a["latest"].items())
            out.append(
                f"두 자료가 함께 있는 가장 최근 해인 {a['year']}년 값으로 맞춰 계산했습니다 "
                f"(가장 최근 자료: {each})"
            )
        if m := t.meta.get("mixed"):
            each = ", ".join(f"{josa(k, '은는')} {v}년" for k, v in m.items())
            out.append(f"두 자료에 함께 있는 해가 없어 {each} 값으로 계산했습니다")
    return out


def _years(years) -> list[str]:
    """계획의 years (구간 "2016~2020" 은 그 사이 해로).

    틀린 구간은 검증이 따로 잡는다.
    """
    try:
        return plan_exec.expand_years(list(years or []))
    except ValueError:
        return list(years or [])


def _result(table: Table, getter: composite.Getter, level: str) -> dict:
    period = table.periods()[-1] if table.periods() else (table.meta.get("period") or "latest")
    src = getter.sources[0] if getter.sources else {}
    extra = [s for s in getter.sources[1:] if s.get("tbl_id") != src.get("tbl_id")]
    base: dict[str, Any] = {
        "status": "ok",
        "indicator": table.label or table.indicator or "",
        "unit": table.unit or "",
        "year": int(period) if period.isdigit() else None,
        "as_of": None if period.isdigit() else period.replace("→", "년→") + "년",
        "kind": "composite",
        "notes": [],
        **src,
    }
    seen = set()
    base["extra_sources"] = [
        s for s in extra if s.get("tbl_id") not in seen and not seen.add(s.get("tbl_id"))
    ]
    regions = table.regions()
    if table.meta.get("every") and len(ps := table.periods()) > 1:
        base["year"], base["as_of"] = None, f"{ps[0]}~{ps[-1]}년"
        base["notes"].append(
            "해마다 값: "
            + "; ".join(
                f"{r} " + ", ".join(f"{p}년 {_num(table.rows[r].get(p), table.unit)}" for p in ps)
                for r in regions[:10]
            )
        )
    if (cond := table.meta.get("cond")) is not None:
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
        return {
            **base,
            "filtered": {
                "cond": _cond_text(
                    cond, table.unit, table.meta.get("base"), bool(table.meta.get("every"))
                ),
                "count": len(regions),
                "total": table.meta.get("total_regions") or len(regions),
            },
            "ranking": [{"rank": None, "region": r, "value": table.single(r)} for r in regions],
            "order": "높은 순",
            "level": level,
            "total_regions": table.meta.get("total_regions") or len(regions),
        }
    if (pair := table.meta.get("scalar")) is not None:
        unit = pair.get("unit")
        base["notes"].append(
            " · ".join(f"{name} {_num(v, unit)}" for name, v in (pair["a"], pair["b"]))
        )
    if (agg := table.meta.get("agg")) and agg.get("over") == "regions" and not agg.get("single"):
        members = agg.get("members") or []
        base["notes"].append(f"{plan_exec.AGG_KO[agg['how']]}을 낸 지역: {', '.join(members)}")
        if skipped := agg.get("skipped"):
            base["notes"].append(f"자료가 없어 빼고 계산한 지역: {', '.join(skipped)}")
    if len(regions) == 1 and table.order is None:
        r = regions[0]
        if agg and agg.get("how") == "median" and agg.get("over") == "regions":
            return {**base, "region": f"{level} {len(agg['members'])}곳", "value": table.single(r)}
        return {**base, "region": r, "value": table.single(r)}
    if table.order is None:
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
    unranked = [r for r in regions if table.single(r) is None]
    items = _ranked(
        [r for r in regions if r not in unranked], table, bool(table.meta.get("ascending"))
    )
    out = {
        **base,
        "ranking": items,
        "order": "낮은 순" if table.meta.get("ascending") else "높은 순",
        "level": level,
        "total_regions": table.meta.get("total_regions") or len(items),
    }
    if unranked:
        out["unranked"] = unranked
    if agg and agg.get("over") == "years":
        out["listed"] = {"by": f"각 {level}", "count": len(items)}
    return out


def _ranked(regions: list[str], table: Table, ascending: bool) -> list[dict]:
    """순위 목록.

    값이 같은 지역은 같은 순위(공동)로: 격차 2.71세 두 곳이 1 · 2위로 갈리지 않게.
    """
    items = []
    for r in regions:
        v = table.single(r)
        better = [
            x for x in regions if (w := table.single(x)) is not None and v is not None
            and ((w < v) if ascending else (w > v))
        ]  # fmt: skip
        items.append({"rank": len(better) + 1, "region": r, "value": v})
    return items


def _lead(all_tables: list[Table], steps: list[dict], with_: list[int]) -> list[str]:
    out = []
    for k in with_:
        if not (0 <= k < len(all_tables)):
            continue
        t, s = all_tables[k], steps[k]
        regs = t.regions()
        if not regs or t.meta.get("parent"):
            continue
        what = plan_exec.describe_step(s, t)
        shown = ", ".join(f"{r}({_cell(t, r)})" for r in regs[:10])
        out.append(f"{what}: {shown}")
    return out


def _num(v: float | None, unit: str | None) -> str:
    if v is None:
        return "-"
    text = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
    return f"{text}{unit or ''}"


def _cell(t: Table, region: str) -> str:
    """지역 값 한 칸을 글로 만든다.

    변화 표면 앞 값, 뒤 값, 변화를 함께 적는다.
    """
    v = t.single(region)
    if (ft := t.meta.get("from_to", {}).get(region)) and v is not None:
        a, b = ft
        u = t.meta.get("from_to_unit")
        return f"{_num(a, u)} → {_num(b, u)} ({'+' if v > 0 else ''}{_num(v, t.unit)})"
    return _num(v, t.unit)
