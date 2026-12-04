import argparse
import asyncio
import csv
import json
from datetime import datetime
from math import prod
from pathlib import Path
from typing import Any

import httpx

from app.services.statistics.kosis_client import KosisClient

MAX_CELLS = 40_000
REQUEST_INTERVAL = 1.0
RAW_DIR = Path("data/raw")
OUT_DIR = Path("data/processed")

PERIOD_TYPES = {"년": ("Y", 1), "반년": ("H", 2), "분기": ("Q", 4), "월": ("M", 12)}


class KosisError(RuntimeError):
    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.code = code


async def call(
    client: KosisClient, path: str, params: dict[str, Any], pause: float = REQUEST_INTERVAL
) -> list[dict[str, Any]]:
    for wait in (5, 15, 30, None):
        try:
            data = await client.get(path, params)
            break
        except httpx.HTTPError:
            if wait is None:
                raise
            await asyncio.sleep(wait)
    if pause:
        await asyncio.sleep(pause)
    if isinstance(data, dict):
        code = str(data["err"]) if data.get("err") is not None else None
        if code == "30":
            return []
        raise KosisError(f"{code}: {data.get('errMsg')} ({params})", code=code)
    return data


async def fetch_meta(
    client: KosisClient, org_id: str, tbl_id: str, pause: float = REQUEST_INTERVAL
) -> dict[str, Any]:
    base = {"method": "getMeta", "orgId": org_id, "tblId": tbl_id}
    tbl, itm, prd = await asyncio.gather(
        *(
            call(client, "/statisticsData.do", {**base, "type": kind}, pause)
            for kind in ("TBL", "ITM", "PRD")
        )
    )

    items = [x for x in itm if x["OBJ_ID"] == "ITEM"]
    classes: dict[str, dict[str, Any]] = {}
    for x in itm:
        if x["OBJ_ID"] == "ITEM":
            continue
        c = classes.setdefault(
            x["OBJ_ID"], {"sn": int(x["OBJ_ID_SN"]), "name": x["OBJ_NM"], "values": []}
        )
        c["values"].append(x)
    return {
        "tbl_nm": tbl[0]["TBL_NM"],
        "items": items,
        "classes": sorted(classes.values(), key=lambda c: c["sn"]),
        "periods": prd,
    }


def pick_period(periods: list[dict[str, Any]], prd_se: str) -> tuple[str, str, int]:
    for p in periods:
        code, per_year = PERIOD_TYPES.get(p["PRD_SE"], (None, 0))
        if code == prd_se:
            start, end = p["STRT_PRD_DE"], p["END_PRD_DE"]
            years = int(end[:4]) - int(start[:4]) + 1
            return start, end, years * per_year
    available = [p["PRD_SE"] for p in periods]
    raise KosisError(f"수록주기 {prd_se}가 없습니다. 제공 주기: {available}")


def chunks(values: list[str], size: int) -> list[str]:
    return ["+".join(values[i : i + size]) for i in range(0, len(values), size)]


def plan_requests(meta: dict[str, Any], n_periods: int) -> list[dict[str, str]]:
    sizes = [len(c["values"]) for c in meta["classes"]]
    all_classes = {f"objL{i + 1}": "ALL" for i in range(len(sizes))}
    item_ids = [x["ITM_ID"] for x in meta["items"]]
    cells_per_item = prod(sizes) * n_periods
    if cells_per_item <= MAX_CELLS:
        return [
            {"itmId": ids, **all_classes} for ids in chunks(item_ids, MAX_CELLS // cells_per_item)
        ]

    k = sizes.index(max(sizes))
    cells_per_value = cells_per_item // sizes[k]
    if cells_per_value > MAX_CELLS:
        raise KosisError("분류 하나로 나눠도 셀 수 제한을 넘습니다. 기간을 나눠야 합니다.")
    split_values = [v["ITM_ID"] for v in meta["classes"][k]["values"]]
    return [
        {**all_classes, "itmId": item_id, f"objL{k + 1}": codes}
        for item_id in item_ids
        for codes in chunks(split_values, MAX_CELLS // cells_per_value)
    ]


def build_hierarchy(values: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
    by_id = {v["ITM_ID"]: v for v in values}
    result = {}
    for v in values:
        names, cur = [], v
        while cur:
            names.append(cur["ITM_NM"])
            cur = by_id.get(cur.get("UP_ITM_ID"))
        result[v["ITM_ID"]] = (len(names), " > ".join(reversed(names)))
    return result


def to_rows(records: list[dict[str, Any]], meta: dict[str, Any]) -> list[dict[str, Any]]:
    hierarchies = [build_hierarchy(c["values"]) for c in meta["classes"]]
    rows = []
    for r in records:
        dt = r.get("DT", "")
        is_number = dt.replace(".", "", 1).lstrip("-").isdigit()
        row = {
            "tbl_id": r["TBL_ID"],
            "org_id": r["ORG_ID"],
            "period": r["PRD_DE"],
            "prd_se": r["PRD_SE"],
            "item_id": r["ITM_ID"],
            "item_nm": r["ITM_NM"],
        }
        for i, h in enumerate(hierarchies, start=1):
            code = r[f"C{i}"]
            level, path = h.get(code, (None, r[f"C{i}_NM"]))
            row |= {
                f"c{i}_id": code,
                f"c{i}_nm": r[f"C{i}_NM"],
                f"c{i}_level": level,
                f"c{i}_path": path,
            }
        row |= {
            "value": dt if is_number else "",
            "value_flag": "" if is_number else dt,
            "unit": r.get("UNIT_NM", ""),
            "last_changed": r.get("LST_CHN_DE", ""),
        }
        rows.append(row)
    return rows


async def collect(
    client: KosisClient,
    org_id: str,
    tbl_id: str,
    prd_se: str,
    dry_run: bool = False,
    save_raw: bool = False,
) -> None:
    meta = await fetch_meta(client, org_id, tbl_id)
    start, end, n_periods = pick_period(meta["periods"], prd_se)
    requests = plan_requests(meta, n_periods)
    sizes = " × ".join(f"{c['name']} {len(c['values'])}" for c in meta["classes"])
    print(
        f"{tbl_id} {meta['tbl_nm']} | {start}~{end} | "
        f"항목 {len(meta['items'])} × {sizes} | 요청 {len(requests)}회"
    )
    if dry_run:
        return

    raw_dir = RAW_DIR / tbl_id
    if save_raw:
        raw_dir.mkdir(parents=True, exist_ok=True)
    records = []
    for i, params in enumerate(requests, start=1):
        query = {
            "method": "getList",
            "orgId": org_id,
            "tblId": tbl_id,
            "prdSe": prd_se,
            "startPrdDe": start,
            "endPrdDe": end,
            **params,
        }
        data = await call(client, "/Param/statisticsParameterData.do", query)
        if save_raw:
            (raw_dir / f"{i:04d}.json").write_text(json.dumps(data, ensure_ascii=False))
        records.extend(data)
        print(f"  [{i}/{len(requests)}] {params['itmId']} {len(data)}건")

    rows = to_rows(records, meta)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{tbl_id}.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    meta_out = {
        "org_id": org_id,
        "tbl_id": tbl_id,
        "tbl_nm": meta["tbl_nm"],
        "prd_se": prd_se,
        "start": start,
        "end": end,
        "items": {x["ITM_ID"]: x["ITM_NM"] for x in meta["items"]},
        "classes": {f"c{i}": c["name"] for i, c in enumerate(meta["classes"], start=1)},
        "rows": len(rows),
        "collected_at": datetime.now().isoformat(timespec="seconds"),
    }
    meta_path = OUT_DIR / f"{tbl_id}.meta.json"
    meta_path.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2))
    print(f"저장: {out} ({len(rows)}행), {meta_path}")


async def collect_all(
    targets: list[tuple[str, str]], prd_se: str, dry_run: bool, save_raw: bool
) -> None:
    client = KosisClient()
    failed = []
    for org_id, tbl_id in targets:
        try:
            await collect(client, org_id, tbl_id, prd_se, dry_run, save_raw)
        except (KosisError, httpx.HTTPError) as e:
            print(f"{tbl_id} 실패: {e}")
            failed.append(tbl_id)
    print(f"완료 {len(targets) - len(failed)}개 / 실패 {len(failed)}개 {failed}")


def main() -> None:
    parser = argparse.ArgumentParser(description="KOSIS 통계표 수집")
    parser.add_argument("org_id", nargs="?", help="기관 ID (예: 101)")
    parser.add_argument("tbl_id", nargs="?", help="통계표 ID (예: DT_1MR2060)")
    parser.add_argument("--list", type=Path, help="org_id, tbl_id 열이 있는 CSV 파일")
    parser.add_argument("--prd-se", default="Y", help="수록주기 Y/H/Q/M (기본 Y)")
    parser.add_argument("--dry-run", action="store_true", help="요청 계획만 출력")
    parser.add_argument("--save-raw", action="store_true", help="API 원본 응답도 저장 (용량 큼)")
    args = parser.parse_args()

    if args.list:
        with args.list.open(encoding="utf-8") as f:
            targets = [(r["org_id"], r["tbl_id"]) for r in csv.DictReader(f)]
    elif args.org_id and args.tbl_id:
        targets = [(args.org_id, args.tbl_id)]
    else:
        parser.error("org_id와 tbl_id를 주거나 --list를 지정하세요.")
    asyncio.run(collect_all(targets, args.prd_se, args.dry_run, args.save_raw))


if __name__ == "__main__":
    main()
