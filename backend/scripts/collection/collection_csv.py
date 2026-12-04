"""통계표에서 수집한 CSV 조각을 저장하고 합친다."""

import csv
import re
from pathlib import Path
from typing import Any

from scripts.collect_kosis import to_rows
from scripts.collection import collection_requests


def append_csv(path: Path, row: dict[str, Any]) -> None:
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(row))
        if new:
            writer.writeheader()
        writer.writerow(row)


def write_part(path: Path, rows: list[dict[str, Any]], cols: list[str]) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def count_rows(path: Path) -> int:
    with path.open(encoding="utf-8-sig") as f:
        return sum(1 for _ in f) - 1


def request_period(period: Any, prd_se: str) -> str:
    if prd_se in ("Q", "H") and (m := collection_requests.FRACTION.match(str(period))):
        return f"{m[1]}{int(m[2]):02d}"
    return digits(period)


def digits(period: Any) -> str:
    return re.sub(r"\D", "", str(period))


def to_rows_by_sn(records: list[dict[str, Any]], meta: dict[str, Any]) -> list[dict[str, Any]]:
    sns = [int(c.get("sn") or i) for i, c in enumerate(meta["classes"], start=1)]
    if sns == list(range(1, len(sns) + 1)):
        return to_rows(records, meta)
    moved = []
    for r in records:
        r2 = {k: v for k, v in r.items() if not re.fullmatch(r"C\d+(_NM)?", k)}
        for i, sn in enumerate(sns, start=1):
            r2[f"C{i}"], r2[f"C{i}_NM"] = r.get(f"C{sn}"), r.get(f"C{sn}_NM")
        moved.append(r2)
    return to_rows(moved, meta)


def done_path(out: Path, tbl_id: str) -> Path:
    return out / f"{tbl_id}.meta.json"


def merge_parts(tdir: Path, target: Path) -> int:
    parts = sorted(tdir.glob("*.csv"))
    tmp = target.with_suffix(".tmp")
    rows = 0
    with tmp.open("w", newline="", encoding="utf-8-sig") as dst:
        for k, part in enumerate(parts):
            with part.open(encoding="utf-8-sig") as src:
                header = src.readline()
                if k == 0:
                    dst.write(header)
                for line in src:
                    dst.write(line)
                    rows += 1
    tmp.replace(target)
    return rows
