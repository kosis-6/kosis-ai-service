"""기존 통계값을 보존하고 변경된 기간을 적재한다."""

from dataclasses import dataclass
from decimal import Decimal

import psycopg
from psycopg import sql

from pipeline.ingestion import raw_csv

SAME_CELL = sql.SQL(" AND ").join(
    [sql.SQL("n.{c} = o.{c}").format(c=sql.Identifier(c)) for c in ("item_key", "period", "prd_se")]
    + [
        sql.SQL("coalesce(n.{c}, -1) = coalesce(o.{c}, -1)").format(c=sql.Identifier(c))
        for c in ("c1", "c2", "c3", "c4", "c5")
    ]
)


@dataclass
class Kept:
    carried: int = 0
    carried_sum: Decimal = Decimal(0)
    first_period: int | None = None
    last_period: int | None = None
    archived: int = 0
    dropped: int = 0


def _old(tbl_key: int) -> sql.Composable:
    return sql.SQL("(SELECT * FROM raw.stat_value WHERE tbl_key = {}) o").format(
        sql.Literal(tbl_key)
    )


_NAMES = sql.SQL(", ").join(map(sql.Identifier, raw_csv.VALUE_COLUMNS))


_OLD_COLS = sql.SQL(", ").join(
    sql.SQL("o.{}").format(sql.Identifier(c)) for c in raw_csv.VALUE_COLUMNS
)


def archive_changed(
    pg: psycopg.Connection, new: sql.Composable, tbl_key: int, old: sql.Composable | None = None
) -> int:
    return pg.execute(
        sql.SQL(
            "INSERT INTO raw.stat_value_history ({names}) SELECT {cols} FROM {old} JOIN {new} n"
            " ON {same} WHERE o.value IS DISTINCT FROM n.value OR o.flag IS DISTINCT FROM n.flag"
            " OR o.unit_key IS DISTINCT FROM n.unit_key"
        ).format(names=_NAMES, cols=_OLD_COLS, old=old or _old(tbl_key), new=new, same=SAME_CELL)
    ).rowcount


def _new_periods(new: sql.Composable) -> sql.Composable:
    return sql.SQL("(o.prd_se, o.period) IN (SELECT DISTINCT prd_se, period FROM {})").format(new)


def carry_missing(pg: psycopg.Connection, new: sql.Composable, tbl_key: int) -> Kept:
    pg.execute("DROP TABLE IF EXISTS pg_temp.carried")
    pg.execute(
        sql.SQL("CREATE TEMP TABLE carried AS SELECT {cols} FROM {old} WHERE NOT {periods}").format(
            cols=_OLD_COLS, old=_old(tbl_key), periods=_new_periods(new)
        )
    )
    count, total, first, last = pg.execute(
        "SELECT count(*), coalesce(sum(value), 0), min(period), max(period) FROM pg_temp.carried"
    ).fetchone()
    if count:
        pg.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM pg_temp.carried").format(
            new, _NAMES, _NAMES
        ))  # fmt: skip
    pg.execute("DROP TABLE pg_temp.carried")
    return Kept(count, total, first, last)


def archive_dropped(pg: psycopg.Connection, new: sql.Composable, tbl_key: int) -> int:
    return pg.execute(
        sql.SQL(
            "INSERT INTO raw.stat_value_history ({names}) SELECT {cols} FROM {old}"
            " WHERE {periods} AND NOT EXISTS (SELECT 1 FROM {new} n WHERE {same})"
        ).format(
            names=_NAMES,
            cols=_OLD_COLS,
            old=_old(tbl_key),
            periods=_new_periods(new),
            new=new,
            same=SAME_CELL,
        )
    ).rowcount


def replace_big(pg: psycopg.Connection, tbl_key: int, rows, scan: raw_csv.Scan, name: str) -> Kept:
    part = f"stat_value_t{tbl_key}"
    new = sql.Identifier("raw", f"{part}__new")
    pg.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(new))
    pg.execute(
        sql.SQL(
            "CREATE TABLE {} (LIKE raw.stat_value INCLUDING DEFAULTS, CHECK (tbl_key = {}))"
        ).format(new, sql.Literal(tbl_key))
    )
    raw_csv.copy_rows(pg, new, rows)
    raw_csv.check_duplicates(pg, new, name)
    raw_csv.check_loaded(pg, new, scan, name)
    kept = carry_missing(pg, new, tbl_key)
    pg.execute(sql.SQL("CREATE INDEX ON {} (tbl_key, item_key, period, c1)").format(new))
    pg.execute(sql.SQL("ANALYZE {}").format(new))
    old = sql.Identifier("raw", part)
    with pg.transaction():
        kept.archived = archive_changed(pg, new, tbl_key)
        kept.dropped = archive_dropped(pg, new, tbl_key)
        pg.execute("DELETE FROM raw.stat_value_small WHERE tbl_key = %s", [tbl_key])
        if pg.execute("SELECT to_regclass(%s)", [f"raw.{part}"]).fetchone()[0]:
            pg.execute(sql.SQL("DROP TABLE {}").format(old))
        pg.execute(sql.SQL("ALTER TABLE {} RENAME TO {}").format(new, sql.Identifier(part)))
        pg.execute(
            sql.SQL("ALTER TABLE raw.stat_value ATTACH PARTITION {} FOR VALUES IN ({})").format(
                old, sql.Literal(tbl_key)
            )
        )
    return kept


def replace_small(
    pg: psycopg.Connection, tbl_key: int, rows, scan: raw_csv.Scan, name: str
) -> Kept:
    with pg.transaction():
        pg.execute(
            "CREATE TEMP TABLE new_rows (LIKE raw.stat_value INCLUDING DEFAULTS) ON COMMIT DROP"
        )
        target = sql.Identifier("new_rows")
        raw_csv.copy_rows(pg, target, rows)
        raw_csv.check_duplicates(pg, target, name)
        raw_csv.check_loaded(pg, target, scan, name)
        kept = carry_missing(pg, target, tbl_key)
        kept.archived = archive_changed(pg, target, tbl_key)
        kept.dropped = archive_dropped(pg, target, tbl_key)
        pg.execute("DELETE FROM raw.stat_value WHERE tbl_key = %s", [tbl_key])
        part = sql.Identifier("raw", f"stat_value_t{tbl_key}")
        if pg.execute("SELECT to_regclass(%s)", [f"raw.stat_value_t{tbl_key}"]).fetchone()[0]:
            pg.execute(sql.SQL("DROP TABLE {}").format(part))
        pg.execute("INSERT INTO raw.stat_value SELECT * FROM new_rows")
    return kept


MERGE_WORK_MEM = "256MB"


@dataclass
class Merged:
    replaced: int
    replaced_sum: Decimal
    archived: int


def merge_into(pg: psycopg.Connection, tbl_key: int, rows, scan: raw_csv.Scan, name: str) -> Merged:
    with pg.transaction():
        pg.execute(
            "CREATE TEMP TABLE new_rows (LIKE raw.stat_value INCLUDING DEFAULTS) ON COMMIT DROP"
        )
        target = sql.Identifier("new_rows")
        raw_csv.copy_rows(pg, target, rows)
        raw_csv.check_duplicates(pg, target, name)
        raw_csv.check_loaded(pg, target, scan, name)
        pg.execute(f"SET LOCAL work_mem = '{MERGE_WORK_MEM}'")
        pg.execute("ANALYZE new_rows")
        pg.execute(
            sql.SQL(
                "CREATE TEMP TABLE old_rows ON COMMIT DROP AS SELECT * FROM raw.stat_value"
                " WHERE tbl_key = {} AND (prd_se, period) IN"
                " (SELECT DISTINCT prd_se, period FROM new_rows)"
            ).format(sql.Literal(tbl_key))
        )
        archived, replaced, replaced_sum = 0, 0, Decimal(0)
        if pg.execute("SELECT 1 FROM old_rows LIMIT 1").fetchone():
            pg.execute("ANALYZE old_rows")
            archived = archive_changed(pg, target, tbl_key, sql.SQL("old_rows o"))
            replaced, replaced_sum = pg.execute(
                sql.SQL(
                    "WITH d AS (DELETE FROM raw.stat_value o USING new_rows n"
                    " WHERE o.tbl_key = {} AND (o.prd_se, o.period) IN"
                    " (SELECT DISTINCT prd_se, period FROM old_rows) AND {} RETURNING o.value)"
                    " SELECT count(*), coalesce(sum(value), 0) FROM d"
                ).format(sql.Literal(tbl_key), SAME_CELL)
            ).fetchone()
        pg.execute("INSERT INTO raw.stat_value SELECT * FROM new_rows")
    return Merged(replaced, replaced_sum, archived)


def sync_period_meta(pg: psycopg.Connection, tbl_key: int) -> None:
    meta, families = pg.execute(
        "SELECT to_regclass('catalog.table_meta'), to_regclass('catalog.table_families')"
    ).fetchone()
    if meta is None:
        return
    family_update = sql.SQL("")
    if families is not None:
        family_update = sql.SQL("""
            , fam AS (
                UPDATE catalog.table_families f
                SET edition = m.new_start || '~' || m.new_end
                FROM m
                WHERE f.tbl_id = m.tbl_id AND f.edition = m.old_start || '~' || m.old_end
            )
        """)
    pg.execute(
        sql.SQL("""
        WITH l AS (
            SELECT t.tbl_id,
                   CASE WHEN s.first_period > 9999 THEN s.first_period / 100
                        ELSE s.first_period END AS data_start,
                   CASE WHEN s.last_period > 9999 THEN s.last_period / 100
                        ELSE s.last_period END AS data_end
            FROM raw.stat_load s JOIN catalog.stat_table t USING (tbl_key)
            WHERE s.tbl_key = %s
        ), m AS (
            SELECT m.tbl_id, m.start_year AS old_start, m.end_year AS old_end,
                   least(m.start_year, l.data_start) AS new_start,
                   greatest(m.end_year, l.data_end) AS new_end
            FROM catalog.table_meta m JOIN l USING (tbl_id)
            WHERE l.data_start < m.start_year OR l.data_end > m.end_year
        ){family_update}
        UPDATE catalog.table_meta t
        SET start_year = m.new_start, end_year = m.new_end
        FROM m
        WHERE t.tbl_id = m.tbl_id
        """).format(family_update=family_update),
        [tbl_key],
    )
