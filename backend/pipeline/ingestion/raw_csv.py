"""원본 CSV를 검사하고 항목·분류 코드와 값을 읽는다."""

import csv
import json
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg import sql

BIG_ROWS = 1_000_000


MAX_DIMS = 5


VALUE_COLUMNS = (
    "tbl_key", "period", "item_key", "c1", "c2", "c3", "c4", "c5",
    "unit_key", "prd_se", "value", "flag",
)  # fmt: skip


CELL_KEY = ("item_key", "period", "prd_se", "c1", "c2", "c3", "c4", "c5")


@dataclass
class Scan:
    row_count: int = 0
    value_sum: Decimal = Decimal(0)
    first_period: int | None = None
    last_period: int | None = None
    last_changed: date | None = None
    codes: dict[tuple[int, str], tuple[str, int | None, str | None]] = field(default_factory=dict)
    units: set[str] = field(default_factory=set)
    unsplit: set[tuple[str, str]] = field(default_factory=set)
    fixed_units: int = 0


UNIT_FIXES = Path(__file__).resolve().parents[2] / "config" / "unit_fixes.toml"


BRACKET_UNIT = re.compile(
    r"\(\s*(명|건|가구|세대|세|%|천명당|천 명당|천명|천가구|개|호|원|배)\s*\)\s*$"
)


@dataclass
class UnitFixes:
    merged: frozenset[str] = frozenset()
    tables: dict[str, dict[str, str]] = field(default_factory=dict)


def load_unit_fixes(path: Path = UNIT_FIXES) -> UnitFixes:
    if not path.exists():
        return UnitFixes()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return UnitFixes(frozenset(data.get("merged") or []), dict(data.get("tables") or {}))


def row_unit(r: dict[str, str], dims: int, tbl_id: str, fixes: UnitFixes) -> tuple[str, bool]:
    unit = r["unit"]
    if unit not in fixes.merged:
        return unit, True
    table = fixes.tables.get(tbl_id) or {}
    keys = [r["item_id"], *(f"c{d}:{r[f'c{d}_id']}" for d in range(1, dims + 1))]
    for key in keys:
        if key in table:
            return table[key], True
    names = [r["item_nm"], *(r[f"c{d}_nm"] for d in range(1, dims + 1))]
    for name in names:
        if m := BRACKET_UNIT.search(name or ""):
            return m.group(1), True
    if "*" in table:
        return table["*"], True
    return unit, False


def dim_count(header: list[str]) -> int:
    n = sum(1 for c in header if c[0] == "c" and c.endswith("_id"))
    if n > MAX_DIMS:
        raise SystemExit(f"분류가 {n}개입니다. raw.stat_value는 {MAX_DIMS}개까지 담습니다.")
    return n


def duplicate_message(name: str, found: list[tuple]) -> str:
    lines = [
        ", ".join(f"{c}={v}" for c, v in zip(CELL_KEY, r[:-1], strict=True) if v is not None)
        + f" ({r[-1]}번)"
        for r in found
    ]
    return f"{name}: 같은 칸이 중복되어 교체하지 않습니다. 예시: " + " / ".join(lines)


def is_big(row_count: int) -> bool:
    return row_count >= BIG_ROWS


def scan_csv(path: Path, fixes: UnitFixes | None = None) -> Scan:
    scan = Scan()
    fixes = load_unit_fixes() if fixes is None else fixes
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        dims = dim_count(reader.fieldnames or [])
        for r in reader:
            if r["unit"] in fixes.merged:
                unit, ok = row_unit(r, dims, path.stem, fixes)
                if ok:
                    scan.fixed_units += 1
                else:
                    where = " / ".join([r["item_nm"], *(r[f"c{d}_nm"] for d in range(1, dims + 1))])
                    scan.unsplit.add((r["unit"], where))
                r["unit"] = unit
            scan.row_count += 1
            if r["value"]:
                scan.value_sum += Decimal(r["value"])
            period = int(r["period"])
            if scan.first_period is None or period < scan.first_period:
                scan.first_period = period
            if scan.last_period is None or period > scan.last_period:
                scan.last_period = period
            if r["last_changed"]:
                changed = date.fromisoformat(r["last_changed"])
                if scan.last_changed is None or changed > scan.last_changed:
                    scan.last_changed = changed
            if r["unit"]:
                scan.units.add(r["unit"])
            scan.codes[(0, r["item_id"])] = (r["item_nm"], None, None)
            for d in range(1, dims + 1):
                level = r[f"c{d}_level"]
                scan.codes[(d, r[f"c{d}_id"])] = (
                    r[f"c{d}_nm"],
                    int(level) if level else None,
                    r[f"c{d}_path"] or None,
                )
    return scan


def value_rows(
    path: Path,
    tbl_key: int,
    keys: dict[tuple[int, str], int],
    units: dict[str, int],
    fixes: UnitFixes | None = None,
):
    fixes = load_unit_fixes() if fixes is None else fixes
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        dims = dim_count(reader.fieldnames or [])
        for r in reader:
            if r["unit"] in fixes.merged:
                r["unit"] = row_unit(r, dims, path.stem, fixes)[0]
            classes = [keys[(d, r[f"c{d}_id"])] for d in range(1, dims + 1)]
            classes += [None] * (MAX_DIMS - dims)
            yield (
                tbl_key,
                int(r["period"]),
                keys[(0, r["item_id"])],
                *classes,
                units.get(r["unit"]),
                r["prd_se"],
                r["value"] or None,
                r["value_flag"] or None,
            )


def save_codes(pg: psycopg.Connection, path: Path, scan: Scan) -> tuple[int, dict, dict]:
    meta = json.loads(path.with_suffix(".meta.json").read_text(encoding="utf-8"))
    row = pg.execute(
        """
        INSERT INTO catalog.stat_table (org_id, tbl_id, tbl_nm) VALUES (%s, %s, %s)
        ON CONFLICT (tbl_id) DO UPDATE SET org_id = EXCLUDED.org_id, tbl_nm = EXCLUDED.tbl_nm
        RETURNING tbl_key
        """,
        [meta["org_id"], meta["tbl_id"], meta["tbl_nm"]],
    ).fetchone()
    tbl_key = row[0]
    for no, (_, name) in enumerate(sorted(meta["classes"].items()), start=1):
        pg.execute(
            """
            INSERT INTO catalog.stat_dimension (tbl_key, dim_no, name) VALUES (%s, %s, %s)
            ON CONFLICT (tbl_key, dim_no) DO UPDATE SET name = EXCLUDED.name
            """,
            [tbl_key, no, name],
        )
    keys = {}
    for (dim, code), (name, level, code_path) in scan.codes.items():
        keys[(dim, code)] = pg.execute(
            """
            INSERT INTO catalog.stat_code (tbl_key, dim_no, code, name, level, path)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (tbl_key, dim_no, code) DO UPDATE SET
                name = EXCLUDED.name, level = EXCLUDED.level, path = EXCLUDED.path
            RETURNING code_key
            """,
            [tbl_key, dim, code, name, level, code_path],
        ).fetchone()[0]
    units = {}
    for unit in scan.units:
        pg.execute(
            "INSERT INTO catalog.stat_unit (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", [unit]
        )
        units[unit] = pg.execute(
            "SELECT unit_key FROM catalog.stat_unit WHERE name = %s", [unit]
        ).fetchone()[0]
    return tbl_key, keys, units


def copy_rows(pg: psycopg.Connection, target: sql.Composable, rows) -> None:
    columns = sql.SQL(", ").join(map(sql.Identifier, VALUE_COLUMNS))
    with (
        pg.cursor() as cur,
        cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(target, columns)) as copy,
    ):
        for row in rows:
            copy.write_row(row)


def check_duplicates(pg: psycopg.Connection, target: sql.Composable, name: str) -> None:
    query = sql.SQL(
        "SELECT {key}, count(*) FROM {target} GROUP BY {key} HAVING count(*) > 1 LIMIT 5"
    )
    key = sql.SQL(", ").join(map(sql.Identifier, CELL_KEY))
    found = pg.execute(query.format(key=key, target=target)).fetchall()
    if found:
        raise SystemExit(duplicate_message(name, found))


def check_loaded(pg: psycopg.Connection, target: sql.Composable, scan: Scan, name: str) -> None:
    count, total = pg.execute(
        sql.SQL("SELECT count(*), coalesce(sum(value), 0) FROM {}").format(target)
    ).fetchone()
    if count != scan.row_count:
        raise SystemExit(f"{name}: 행 수가 다릅니다 (CSV {scan.row_count}, 적재 {count})")
    if total != scan.value_sum:
        raise SystemExit(f"{name}: 값 합계가 다릅니다 (CSV {scan.value_sum}, 적재 {total})")
