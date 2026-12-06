from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsNotLoadedError
from app.services.calculation.plans.plan_validation import PlanError, Table
from app.services.statistics import indicators, lookup, partial_table
from app.services.table_binding.dynamic import dynamic_periods, dynamic_schema

YEAR = re.compile(r"\d{4}|latest(?:-\d+)?")


@dataclass
class BoundLookup:
    steps: list[dict]
    parsed: dict
    sources: list[dict] = field(default_factory=list)

    async def __call__(self, index: int, regions: Any, years: list[str], sex: str | None) -> Table:
        step = self.steps[index]
        try:
            result, source = await run_in_threadpool(
                read, step, regions, years, sex or self.parsed.get("sex") or "계", self.parsed
            )
        except StatsNotLoadedError as exc:
            raise PlanError(
                "not_loaded", None, "선택한 통계표 자료가 아직 적재되지 않았습니다."
            ) from exc
        if source and source not in self.sources:
            self.sources.append(source)
        return result


def _codes(selection: Any, dim: dynamic_schema.Dim) -> list[str]:
    chosen = selection if isinstance(selection, list) else [selection]
    if not chosen or any(not isinstance(c, str) or c not in dim.codes for c in chosen):
        raise PlanError("category_unsupported", None, f"{dim.name}에 조회할 분류 코드가 없습니다.")
    return list(dict.fromkeys(chosen))


def _source(step: dict, sex: str) -> dict:
    table = step.get("table_id")
    if not table:
        raise PlanError("no_table", None, "계획에 조회할 통계표가 없습니다.")
    dims, region_dim, level = dynamic_schema.schema(table)
    filters = step.get("filters") or {}
    by_column = {d.col: d for d in dims if d.no not in (0, region_dim)}
    if "item_id" in filters or set(filters) - by_column.keys():
        raise PlanError("category_unsupported", None, "선택한 표에 사용할 수 없는 분류가 있습니다.")
    selected, complete = {}, []
    sex_matches = False
    for d in dims:
        if d.no == region_dim:
            continue
        selected_code = step.get("item_id") if d.no == 0 else filters.get(d.col)
        if selected_code is None and d.no != 0 and len(d.codes) == 1:
            selected_code = next(iter(d.codes))
        codes = _codes(selected_code, d)
        if len(codes) > 1:
            complete.append(d.no)
        selected[d.col] = codes if len(codes) > 1 else codes[0]
        sex_code = d.sex_codes().get(sex)
        sex_matches |= bool(sex_code and codes == [sex_code])
    if sex in ("남", "여") and not sex_matches:
        raise PlanError(
            "category_unsupported", None, "선택한 칸에서 요청한 성별을 확인할 수 없습니다."
        )
    if "item_id" not in selected:
        raise PlanError("no_table", None, "계획에 조회할 항목이 없습니다.")
    return {
        "table": table,
        "level": level,
        "national_only": region_dim is None,
        "item_id": selected.pop("item_id"),
        "filters": selected,
        "complete_dims": complete,
    }


def _years(expressions: list[str], source: dict | None, regions: Any, sex: str) -> list[int]:
    if any(not YEAR.fullmatch(expr) for expr in expressions):
        raise PlanError("bad_plan", None, "연간 통계에서 조회할 수 없는 시점입니다.")
    latest = None
    if any(expr.startswith("latest") for expr in expressions):
        if source is None:
            latest = indicators.latest_year(regions if isinstance(regions, list) else [], sex)
        else:
            lo, latest = lookup._years(source)
            if lo is not None and (filled := dynamic_periods._filled_years(source)):
                latest = filled[1]
        if latest is None:
            raise PlanError("missing_data", None, "선택한 칸에서 최신 연도를 확인할 수 없습니다.")
    return list(
        dict.fromkeys(
            int(expr) if expr.isdigit() else latest - int(expr.partition("-")[2] or 0)
            for expr in expressions
        )
    )


def _selected_units(source: dict, years: list[int]) -> set[str | None]:
    """합산 대상에 기록된 단위 전체를 읽어 서로 다른 단위를 섞지 않게 한다."""
    table = source["table"]
    if (part := partial_table.active(table)) is not None:
        return partial_table.selected_units(part, source, years)
    conditions, params = lookup._conds(source, "item_id", source["filters"], None)
    placeholders = ", ".join("?" for _ in years)
    rows = lookup._rows(
        "select distinct u.name as unit from stat_value v left join stat_unit u using (unit_key)"
        f" where v.tbl_key = ? and v.{lookup.YEARLY} and v.period in ({placeholders})"
        " and v.value is not null and " + " and ".join(conditions),
        [lookup._tbl_key(table), *years, *params],
    )
    return {r["unit"] or None for r in rows}


def read(
    step: dict, regions: Any, expressions: list[str], sex: str, parsed: dict
) -> tuple[Table, dict]:
    """계획에 적힌 코드로 연간 값을 읽고 계산기가 쓰는 지역×연도 표로 바꾼다."""
    population = step["op"] == "population"
    name = step.get("label") or step.get("indicator") or "통계값"
    source = None if population else _source(step, sex)
    years = _years(expressions, source, regions, sex)
    unit = step.get("unit")
    if source is not None and source["complete_dims"]:
        units = _selected_units(source, years)
        if len(units) > 1 or None in units:
            raise PlanError("unit_mismatch", None, "합산할 칸의 단위가 다르거나 확인되지 않습니다.")
        if not units:
            raise PlanError("missing_data", None, "선택한 칸에서 합산할 값을 찾지 못했습니다.")
        unit = next(iter(units))
    elif source is not None:
        item = source["item_id"]
        one = item[0] if isinstance(item, list) else item
        cells = {
            int(k[1:-3]): v if isinstance(v, list) else [v] for k, v in source["filters"].items()
        }
        actual_unit, _ = dynamic_schema._unit(source["table"], one, cells or None)
        unit = actual_unit or unit
    spec = {"name": name, "unit": unit or "", "sources": [source]}
    level = parsed.get("level") or "시도"
    rows: dict[str, dict[str, float | None]] = {}
    used: dict = {}
    first_failure: dict = {}
    for year in years:
        if regions == "all":
            get = indicators.rank if population else lookup.rank
            raw = get(
                step["indicator"] if population else spec,
                year,
                level=level,
                sido=parsed.get("sido"),
                sex=sex,
                ages=step.get("ages"),
            )
            values = raw.get("ranking") or []
            if raw.get("status") == "ok" and parsed.get("need_national"):
                get_value = indicators.value if population else lookup.value
                nation = get_value(
                    step["indicator"] if population else spec, "전국", year, sex, step.get("ages")
                )
                if nation.get("value") is not None:
                    values = [*values, nation]
            results = [(raw, values)]
        else:
            get = indicators.value if population else lookup.value
            results = []
            for region in regions:
                raw = get(
                    step["indicator"] if population else spec, region, year, sex, step.get("ages")
                )
                results.append((raw, [raw]))
        for raw, values in results:
            if raw.get("status") != "ok":
                first_failure = first_failure or raw
                continue
            for row in values:
                value = row.get("value")
                if value is None:
                    continue
                rows.setdefault(row["region"], {})[str(year)] = value
                used = raw
    if not rows:
        raise PlanError(
            first_failure.get("status") or "missing_data",
            None,
            first_failure.get("reason") or "요청한 지역·기간·분류 조합에 조회할 값이 없습니다.",
        )
    if isinstance(regions, list) and any(len(points) != len(years) for points in rows.values()):
        raise PlanError("missing_data", None, "요청한 기간 중 일부 연도의 자료가 없습니다.")
    if isinstance(regions, list) and len(rows) != len(regions):
        raise PlanError("missing_data", None, "요청한 지역 중 일부의 자료가 없습니다.")
    out = Table(rows, indicator=name, unit=used.get("unit") or unit, label=name)
    out.meta["source_cell"] = used.get("source_cell")
    return out, {k: used[k] for k in ("source", "basis", "tbl_id", "url") if used.get(k)}
