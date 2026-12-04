"""통계표의 자료 수록 시점과 사용자가 요청한 기간을 확인한다."""

from __future__ import annotations

import re
from functools import lru_cache

from app.services.statistics import indicators, lookup, partial_table
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer


def _filled_years(src: dict, multi: tuple | None = None) -> tuple[int, int] | None:
    """고른 칸에 값이 있는 기간이 표의 기간보다 먼저 끝나면 그 기간을 찾는다.

    같은 항목 아래에서도 칸마다 공표 시점이 다르다. 연도를 말하지 않은 질문이 표의 마지막 해를
    고르면 이 칸에는 값이 없다.

    견주는 칸 여럿은 그 칸들로 잰다. 순위와 목록은 칸들 가운데 가장 늦은 해까지, 비교와 합계는 모든
    칸에 값이 있는 해까지 본다.

    Args:
        src: 고른 칸의 출처 정의.
        multi: 견주거나 더하는 칸 여럿.

    Returns:
        (시작, 끝). 표의 기간과 같으면 None.
    """
    if partial_table.active(src["table"]) is not None:
        return None
    try:
        _, last = lookup._years(src)
        spans = [_filled_span(probe) for probe in _period_probes(src, multi)]
    except Exception:
        dynamic_schema.logger.exception("칸의 값이 있는 기간 확인 실패: %s", src.get("table"))
        return None
    spans = [(lo, hi) for lo, hi in spans if lo is not None and hi is not None]
    if not spans:
        return None
    lo, hi = max(lo for lo, _ in spans), min(hi for _, hi in spans)
    return (lo, hi) if lo <= hi and last and hi < last else None


def _filled_span(src: dict) -> tuple[int | None, int | None]:
    return dynamic_indicator._filled_years_db(
        src["table"],
        lookup._items(src),
        tuple(sorted((k, tuple(v) if isinstance(v, list) else v)
                     for k, v in (src.get("filters") or {}).items())),
    )  # fmt: skip


def _period_probes(src: dict, multi: tuple | None) -> list[dict]:
    """값이 있는 기간을 잴 칸들을 고른다.

    칸 하나의 값과 항목은 고른 칸 그대로 잰다. 비교와 합계는 겹치는 기간을 내려고 칸마다 따로 재고,
    순위와 분류별 목록은 보이는 칸 전체를 한 번에 잰다.
    """
    if not multi or multi[0] == 0 or not src.get("filters") or not multi[1]:
        return [src]
    col = f"c{multi[0]}_id"
    if multi[2] in NEEDS_EVERY_CELL:
        return [{**src, "filters": {**src["filters"], col: code}} for code in multi[1]]
    return [{**src, "filters": {**src["filters"], col: list(multi[1])}}]


NEEDS_EVERY_CELL = ("compare", "sum")


@lru_cache(maxsize=1024)
def _filled_years_db(tbl_id: str, items: tuple, filters: tuple) -> tuple[int | None, int | None]:
    src = {"table": tbl_id, "item_id": list(items)}
    cells = {k: list(v) if isinstance(v, tuple) else v for k, v in filters}
    conds, params = lookup._conds(src, "item_id", cells, None)
    row = dynamic_indicator._rows(
        "select min(v.period) as lo, max(v.period) as hi from stat_value v"
        f" where v.tbl_key = ? and v.{lookup.YEARLY} and v.value is not null"
        + "".join(f" and {c}" for c in conds),
        [lookup._tbl_key(tbl_id), *params],
    )[0]
    return row["lo"], row["hi"]


PAIRS_ASKED = re.compile(r"(쌍둥이|쌍태아)\S*\s*(\S+\s*){0,2}몇\s*쌍")


NOW_ASKED = re.compile(r"지금|현재|요즘|최근")


NOW_YEARS = 1


RECENT_YEARS = 5


OLD_SKIP = "old_table"


def _recent_floor() -> int | None:
    try:
        return indicators._data_years()[1] - RECENT_YEARS
    except Exception:
        return None


MAX_YEARS_BACK = 3


def _latest_filled_year(
    spec: dict, op: dict, region: str | indicators.RegionSet, sex: str, last: int
) -> int:
    """칸 비교나 합에서 고른 칸 모두에 값이 있는 가장 최근 해를 찾는다.

    같은 표의 다른 항목만 먼저 공표되면 마지막 해에는 값이 없을 수 있다.

    Returns:
        가장 최근 해. 없으면 표의 마지막 해.
    """
    for y in range(last, last - MAX_YEARS_BACK - 1, -1):
        got = [
            lookup.value(dynamic_answer._set_code(spec, op["col"], c), region, y, sex)
            for c in op["codes"]
        ]
        if any(r.get("status") != "ok" for r in got):
            return last
        if all(r.get("value") is not None for r in got):
            return y
    return last
