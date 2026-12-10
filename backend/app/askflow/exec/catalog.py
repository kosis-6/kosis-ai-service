import json
import re
from dataclasses import dataclass
from functools import lru_cache

from app.askflow import table_detail, tables
from app.core.stats_db import rows
from app.services.statistics import lookup

REGION_AXIS = re.compile(r"행정구역|시도|시군구|읍면동|지역|전출지|전입지")


@dataclass(frozen=True)
class Code:
    key: int
    name: str
    path: str
    level: int


@dataclass(frozen=True)
class Axis:
    dim: int
    name: str
    is_region: bool
    codes: tuple[Code, ...]


@lru_cache(maxsize=512)
def tbl_key(tbl_id: str) -> int | None:
    got = rows("select tbl_key from catalog.stat_table where tbl_id = ?", (tbl_id,))
    return got[0]["tbl_key"] if got else None


@lru_cache(maxsize=512)
def axes(tbl_id: str) -> tuple[Axis, ...]:
    key = tbl_key(tbl_id)
    if key is None:
        return ()
    codes = rows(
        "select dim_no, code_key, name, level, path from catalog.stat_code"
        " where tbl_key = ? order by dim_no, code_key",
        (key,),
    )
    table_detail._nest_general_gu(tbl_id, codes)
    dims = rows("select dim_no, name from catalog.stat_dimension where tbl_key = ?", (key,))
    names = {r["dim_no"]: r["name"] for r in dims}
    out = []
    for dim in sorted({c["dim_no"] for c in codes}):
        cs = tuple(
            Code(c["code_key"], c["name"], c["path"] or c["name"], c["level"] or 1)
            for c in codes
            if c["dim_no"] == dim
        )
        name = "항목" if dim == 0 else names.get(dim, f"축{dim}")
        out.append(Axis(dim, name, dim != 0 and bool(REGION_AXIS.search(name)), cs))
    return tuple(out)


@lru_cache(maxsize=512)
def periods(tbl_id: str, item: int | None = None) -> dict[str, tuple[int, ...]]:
    """표의 시점. item 을 주면 그 항목의 시점을 준다 (항목마다 수록 기간이 다른 표가 있다)."""
    key = tbl_key(tbl_id)
    if item is None:
        item = next((a.codes[0].key for a in axes(tbl_id) if a.dim == 0 and a.codes), None)
    if key is None or item is None:
        return {}
    step = "select period from raw.stat_value where tbl_key = ? and item_key = ? and prd_se = ?"
    out = {}
    for se in ("A", "F", "M", "Q", "H", "IR"):
        got = rows(
            f"with recursive p as (({step} order by period limit 1) union all"
            f" select n.period from p, lateral ({step} and period > p.period"
            " order by period limit 1) n) select period from p",
            (key, item, se, key, item, se),
        )
        if got:
            out[se] = tuple(r["period"] for r in got)
    return out


@lru_cache(maxsize=512)
def region_names(tbl_id: str) -> dict[int, str]:
    """지역 칸 code_key → 표준 지역 이름 (mart.region_code_map → mart.regions).

    표마다 같은 지역을 다르게 적는다 (인구총조사 '세종시' · 주민등록 '세종특별자치시'). 분자 ·
    분모를 다른 표에서 읽으면 짝이 안 맞으므로 표준 이름으로 맞춘다. 표준 이름이 여러 지역에
    있으면('중구') 표준 경로('부산광역시 > 중구').
    """
    got = rows(
        "select m.src_dim, m.src_code,"
        " case when (select count(distinct r2.region_code) from mart.regions r2"
        "   where r2.region_name = r.region_name) > 1 then coalesce(r.path, r.region_name)"
        " else r.region_name end as region_name"
        " from mart.region_code_map m join mart.regions r using (region_code) where m.tbl_id = ?",
        (tbl_id,),
    )
    key_of = {
        (r["dim_no"], r["code"]): r["code_key"]
        for r in rows(
            "select c.dim_no, c.code, c.code_key from catalog.stat_code c"
            " join catalog.stat_table t using (tbl_key) where t.tbl_id = ?",
            (tbl_id,),
        )
    }
    out = {}
    for g in got:
        k = key_of.get((g["src_dim"], g["src_code"]))
        if k is not None and g["region_name"]:
            out[k] = g["region_name"]
    return out


@lru_cache(maxsize=512)
def units(tbl_id: str) -> dict[str, str]:
    """표의 항목마다 단위.

    항목 목록(table_meta.items)에 단위가 빈 표가 많아, 비어 있으면 값 데이터의 단위로 채운다.
    """
    got = rows("select items from catalog.table_meta where tbl_id = ?", (tbl_id,))
    if not got:
        return {}
    items = got[0]["items"]
    items = items if isinstance(items, list) else json.loads(items or "[]")
    out = {i["name"]: i.get("unit") or "" for i in items}
    if not all(out.values()):
        if fill := _raw_unit(tbl_id):
            out = {name: unit or fill for name, unit in out.items()}
    return out


def _raw_unit(tbl_id: str) -> str:
    """값 자체에 붙은 단위.

    표 전체가 한 단위일 때만 쓰고, 여럿이면 어느 항목 것인지 몰라 비워 둔다.
    """
    key = tbl_key(tbl_id)
    if key is None:
        return ""
    got = rows(
        "select u.name from (select distinct unit_key from raw.stat_value where tbl_key = ?) v"
        " join catalog.stat_unit u using (unit_key)",
        (key,),
    )
    names = {r["name"] for r in got if r.get("name")}
    return names.pop() if len(names) == 1 else ""


@lru_cache(maxsize=1024)
def cells_with_values(tbl_id: str, item: int, dim: int) -> frozenset[int]:
    """그 항목의 가장 최근 시점에 실제로 값이 있는 축 칸 (c1~c5).

    소계 칸이 비어 있고 아래 칸에만 값이 있는 표(예: 국적별 '귀화')를 칸 고르기에 알려 주려고 쓴다.
    값을 고치지 않는다.

    최근 시점은 주기(연간 · 월 · 분기 …)마다 따로 본다. 표 전체의 최근 시점 하나로 보면, 행정구역
    통합 등으로 월 자료가 먼저 끝난 지역의 칸이 연간 값이 있는데도 '값 없는 칸'이 된다.

    주기별 최근 시점은 먼저 따로(materialized) 구한다. 'in (부분 질의)' 꼴은 파티션 통계가 낡으면
    중첩 반복으로 짜여 10만 줄 표에서 몇 분씩 걸린다.
    """
    key = tbl_key(tbl_id)
    if key is None or not 1 <= dim <= 5:
        return frozenset()
    got = rows(
        "with last as materialized (select prd_se, max(period) as p from raw.stat_value"
        " where tbl_key = ? and item_key = ? group by prd_se)"
        f" select distinct v.c{dim} as k from raw.stat_value v"
        " join last on v.prd_se = last.prd_se and v.period = last.p"
        " where v.tbl_key = ? and v.item_key = ?",
        (key, item, key, item),
    )
    return frozenset(r["k"] for r in got if r["k"] is not None)


def clear_caches() -> None:
    """askflow 의 표 정보 캐시를 모두 비운다.

    예전 계산의 표 캐시와 같은 때 비운다(lookup.on_table_change). 이 프로세스에서 바로 받은 표,
    작업기 · 매일 갱신이 적재한 표 모두 다음 질문부터 새 값으로 읽는다. 값이 없던 표를
    '칸 없음 · 시점 없음'으로 기억한 캐시도 여기서 비워진다.
    """
    for fn in (
        tbl_key,
        axes,
        periods,
        region_names,
        units,
        cells_with_values,
        table_detail.detail,
        table_detail.compact,
        tables.describe,
        tables.brief,
        tables.meta,
    ):
        fn.cache_clear()


lookup.on_table_change(clear_caches)
