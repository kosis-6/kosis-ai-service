"""표의 칸 목록과 적재된 시점 (칸 고르기 노드와 조회가 같이 쓴다). DB 읽기만, 동기 함수.

- axes(tbl_id): 축 번호 → 축 이름 · 지역 축인지 · 칸들(code_key · 이름 · 상위 경로)
  일반구는 그 시 아래 경로로 (table_detail._nest_general_gu 와 같은 규칙)
- periods(tbl_id): 주기(A · M · Q · F …) → 적재된 시점 목록 (첫 항목 기준, 색인으로 건너뛰며)
- units(tbl_id): 항목 이름 → 단위
"""

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from app.askflow import table_detail
from app.core.stats_db import rows

REGION_AXIS = re.compile(r"행정구역|시도|시군구|읍면동|지역|전출지|전입지")


@dataclass(frozen=True)
class Code:
    key: int  # catalog.stat_code.code_key (raw.stat_value 의 c1~c5 · item_key)
    name: str
    path: str  # "부산광역시 > 중구" (없으면 이름)
    level: int


@dataclass(frozen=True)
class Axis:
    dim: int  # 0 = 항목, 1~5 = 분류 축 (raw.stat_value 의 c1~c5)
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
    table_detail._nest_general_gu(tbl_id, codes)  # 일반구 → 시 아래 경로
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
def periods(tbl_id: str) -> dict[str, tuple[int, ...]]:
    key = tbl_key(tbl_id)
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
def units(tbl_id: str) -> dict[str, str]:
    got = rows("select items from catalog.table_meta where tbl_id = ?", (tbl_id,))
    if not got:
        return {}
    items = got[0]["items"]
    items = items if isinstance(items, list) else json.loads(items or "[]")
    return {i["name"]: i.get("unit") or "" for i in items}
