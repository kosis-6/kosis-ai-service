import argparse
import os
import sys
import time
from importlib import import_module
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline.ingestion import raw_csv, raw_merge  # noqa: E402
from pipeline.stats_build import conninfo  # noqa: E402

CSV_DIR = ROOT / os.environ.get("KOSIS_RAW_DIR", "data/processed")


def load_table(pg: psycopg.Connection, path: Path, merge: bool = False) -> None:
    start = time.perf_counter()
    fixes = raw_csv.load_unit_fixes()
    scan = raw_csv.scan_csv(path, fixes)
    if scan.fixed_units:
        print(f"{path.stem}: 합쳐진 단위를 나눔 {scan.fixed_units:,}행 (config/unit_fixes.toml)")
    for unit, where in sorted(scan.unsplit)[:10]:
        print(f"{path.stem}: 경고 — 합쳐진 단위 '{unit}'를 나누지 못함 ({where})", flush=True)
    tbl_key, keys, units = raw_csv.save_codes(pg, path, scan)
    rows = raw_csv.value_rows(path, tbl_key, keys, units, fixes)
    loaded = pg.execute(
        "SELECT row_count, value_sum, first_period, last_period FROM raw.stat_load"
        " WHERE tbl_key = %s",
        [tbl_key],
    ).fetchone()
    if merge and loaded:
        done = raw_merge.merge_into(pg, tbl_key, rows, scan, path.stem)
        old_rows, old_sum, old_first, old_last = loaded
        periods = [
            p for p in (old_first, old_last, scan.first_period, scan.last_period) if p is not None
        ]
        pg.execute(
            """
            UPDATE raw.stat_load SET row_count = %s, value_sum = %s, first_period = %s,
                   last_period = %s, last_changed = greatest(last_changed, %s),
                   source_file = %s, loaded_at = now()
            WHERE tbl_key = %s
            """,
            [
                old_rows + scan.row_count - done.replaced,
                (old_sum or 0) + scan.value_sum - done.replaced_sum,
                min(periods) if periods else None,
                max(periods) if periods else None,
                scan.last_changed,
                path.name,
                tbl_key,
            ],
        )
        raw_merge.sync_period_meta(pg, tbl_key)
        print(
            f"{path.stem}: 덧붙임 {scan.row_count:,}행 (이미 있던 칸 {done.replaced:,}개,"
            f" 이력으로 보낸 예전 값 {done.archived:,}개), {time.perf_counter() - start:.1f}초",
            flush=True,
        )
        return
    was_big = pg.execute(
        "SELECT is_big FROM raw.stat_load WHERE tbl_key = %s", [tbl_key]
    ).fetchone()
    big = raw_csv.is_big(scan.row_count) or bool(was_big and was_big[0])
    kept = (raw_merge.replace_big if big else raw_merge.replace_small)(
        pg, tbl_key, rows, scan, path.stem
    )
    periods = [p for p in (scan.first_period, scan.last_period) if p is not None]
    periods += [p for p in (kept.first_period, kept.last_period) if p is not None]
    pg.execute(
        """
        INSERT INTO raw.stat_load (tbl_key, row_count, value_sum, first_period, last_period,
                                   last_changed, is_big, source_file)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tbl_key) DO UPDATE SET
            row_count = EXCLUDED.row_count, value_sum = EXCLUDED.value_sum,
            first_period = EXCLUDED.first_period, last_period = EXCLUDED.last_period,
            last_changed = EXCLUDED.last_changed, is_big = EXCLUDED.is_big,
            source_file = EXCLUDED.source_file, loaded_at = now()
        """,
        [
            tbl_key,
            scan.row_count + kept.carried,
            scan.value_sum + kept.carried_sum,
            min(periods) if periods else None,
            max(periods) if periods else None,
            scan.last_changed,
            big,
            path.name,
        ],
    )
    raw_merge.sync_period_meta(pg, tbl_key)
    kind = "전용 파티션" if big else "기본 파티션"
    kept_text = (
        f", 남긴 기존 칸 {kept.carried:,}개, 이력으로 보낸 예전 값 {kept.archived:,}개"
        f", 같은 시점에서 빠져 이력으로만 남긴 칸 {kept.dropped:,}개"
        if kept.carried or kept.archived or kept.dropped
        else ""
    )
    print(
        f"{path.stem}: {scan.row_count:,}행, 코드 {len(keys):,}개, {kind}{kept_text},"
        f" {time.perf_counter() - start:.1f}초",
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="수집한 표를 raw.stat_value에 적재")
    parser.add_argument("tables", nargs="*", help="표 ID (없으면 data/processed 전체)")
    args = parser.parse_args()
    paths = (
        [CSV_DIR / f"{t}.csv" for t in args.tables]
        if args.tables
        else sorted(CSV_DIR.glob("*.csv"))
    )
    with psycopg.connect(conninfo(), autocommit=True) as pg:
        if pg.execute("SELECT to_regclass('raw.stat_value')").fetchone()[0] is None:
            raise SystemExit("raw.stat_value가 없습니다. 먼저 alembic upgrade head를 실행하세요.")
        for path in paths:
            load_table(pg, path)


_MOVED = {
    "BIG_ROWS": "pipeline.ingestion.raw_csv",
    "CELL_KEY": "pipeline.ingestion.raw_csv",
    "UnitFixes": "pipeline.ingestion.raw_csv",
    "VALUE_COLUMNS": "pipeline.ingestion.raw_csv",
    "dim_count": "pipeline.ingestion.raw_csv",
    "duplicate_message": "pipeline.ingestion.raw_csv",
    "is_big": "pipeline.ingestion.raw_csv",
    "load_unit_fixes": "pipeline.ingestion.raw_csv",
    "row_unit": "pipeline.ingestion.raw_csv",
    "scan_csv": "pipeline.ingestion.raw_csv",
    "sync_period_meta": "pipeline.ingestion.raw_merge",
    "value_rows": "pipeline.ingestion.raw_csv",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    main()
