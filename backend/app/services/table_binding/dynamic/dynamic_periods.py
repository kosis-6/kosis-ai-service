"""통계표의 자료 수록 시점과 사용자가 요청한 기간을 확인한다."""

from __future__ import annotations

import re
from functools import lru_cache

from app.services.statistics import indicators, lookup, partial_table
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer


def _filled_years(src: dict, multi: tuple | None = None) -> tuple[int, int] | None:
    """고른 칸에 값이 있는 기간이 표(항목)의 기간보다 먼저 끝나면 그 기간. 아니면 None.
    같은 항목 아래 칸마다 공표 시점이 다른 표('사망자수'는 2025년, '기대수명'은 2024년까지):
    연도를 말하지 않으면 마지막 해를 고르는데, 표의 마지막 해로 고르면 이 칸은 값이 없다.
    칸 여럿을 견주는 분류(multi)는 그 분류에 자리만 채운 칸 하나로 재지 않고 견주는 칸들로
    잰다: 그 칸이 옛 자료뿐이면 표 전체가 그해까지인 것처럼 돼 마지막 해 값을 못 냈다
    (12/03). 견주지 않는 칸은 재지 않는다: 다른 칸에만 최근 값이 있으면 기간 제한이
    풀려, 견주는 칸에 값이 없는 해를 고른다.
    순위 · 목록은 칸마다 값이 있는 만큼 보이므로 칸들 가운데 가장 늦은 해까지, 비교 · 합계는
    모든 칸에 값이 있어야 하므로 칸마다 잰 기간이 겹치는 해까지"""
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
    """값이 있는 기간을 잴 칸들. 칸 하나 값 · 항목 축은 고른 칸 그대로. 비교 · 합계는 칸마다
    따로 (겹치는 기간을 내려고), 그 밖(순위 · 분류별 목록)은 보이는 칸 전체를 한 번에
    (가장 이른 해 ~ 가장 늦은 해): 칸마다 공표 시점이 달라도 최신 값이 있는 칸은 최신 해로 보인다"""
    if not multi or multi[0] == 0 or not src.get("filters") or not multi[1]:
        return [src]
    col = f"c{multi[0]}_id"
    if multi[2] in NEEDS_EVERY_CELL:
        return [{**src, "filters": {**src["filters"], col: code}} for code in multi[1]]
    return [{**src, "filters": {**src["filters"], col: list(multi[1])}}]


# 견주는 칸 모두에 값이 있어야 답이 되는 계산 (multi 의 세 번째 값)
NEEDS_EVERY_CELL = ("compare", "sum")


@lru_cache(maxsize=1024)
def _filled_years_db(tbl_id: str, items: tuple, filters: tuple) -> tuple[int | None, int | None]:
    src = {"table": tbl_id, "item_id": list(items)}
    # 캐시 키로 쓰려고 튜플로 바꾼 칸 목록을 목록으로 되돌린다: 튜플째로 넘기면 칸 코드 하나로
    # 읽혀 조건이 'false'가 되고 기간을 못 잰다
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


OLD_SKIP = "old_table"  # 계산 기록: 최근 자료가 아니라서만 건너뛴 표 (_latest_old_table)


def _recent_floor() -> int | None:
    try:
        return indicators._data_years()[1] - RECENT_YEARS
    except Exception:
        return None


MAX_YEARS_BACK = 3


def _latest_filled_year(
    spec: dict, op: dict, region: str | indicators.RegionSet, sex: str, last: int
) -> int:
    """연도를 말하지 않은 칸 비교 · 합: 표의 마지막 해에 고른 칸 값이 아직 없으면(같은 표의 다른
    항목만 먼저 공표됨) 고른 칸 모두에 값이 있는 가장 최근 해. 없으면 마지막 해 그대로"""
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
