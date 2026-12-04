"""KOSIS 인구 목록에서 새 표 찾기: KOSIS 주제별통계 > 인구 → table_meta, table_families,
table_embeddings

매일 0시 갱신 확인(pipeline/refresh_check.py)이 먼저 부른다. 검색과 실시간 조회는
catalog.table_meta에 있는 표만 다루므로, KOSIS에 새로 올라온 표는 여기서 목록에 넣어야
답할 수 있다.

  1. KOSIS 목록(statisticsList)을 인구부터 끝까지 훑는다
  2. 목록에 없는 표와, 적재하지 않았는데 KOSIS가 다시 보낸 표를 고른다
  3. 표마다 분류·항목·수록 기간·주석을 받아 table_meta 한 줄을 만든다
  4. 검색 문서를 임베딩한다 (CLOVA v2는 bge-m3와 같은 모델)
  5. 임베딩·표 정보·표 묶음을 한 번에 저장하고, 새 표는 적재 대기열에 넣는다

KOSIS 목록에서 사라진 표는 지우지 않는다. 목록 일부를 받지 못했을 때도 있던 표가 남게
하기 위해서다.

실행
  docker compose exec worker python -m pipeline.catalog_sync            # 지금 한 번
  docker compose exec worker python -m pipeline.catalog_sync --dry-run  # 찾기만
"""

import argparse
import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np
import psycopg

from pipeline import build_embeddings, build_families, load_catalog, refresh_check
from pipeline.search_docs import build as search_doc
from pipeline.stats_build import conninfo

logger = logging.getLogger(__name__)

VIEW = "MT_ZTITLE"
ROOT_LIST = "A"
ROOT_PATH = ("주제별통계", "인구")
TOPIC = "인구"
PRESET = "full"
STORED_MODEL = "bge-m3"
# CLOVA 임베딩은 분당 60번이다. 사용자 질문의 임베딩이 막히지 않게 절반만 쓴다
EMBED_PER_MINUTE = 30


@dataclass
class Listed:
    tbl_id: str
    org_id: str
    name: str
    stat_id: str
    sent_on: date | None
    paths: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Known:
    added_on: date
    loaded: bool
    source: tuple[str, str, str | None]


def _sent_on(text: Any) -> date | None:
    try:
        return date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


async def _get(client, limiter, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
    from scripts.collect_kosis import call

    await limiter.wait()
    return await call(client, path, params, pause=0)


async def _meta(client, limiter, kind: str, org_id: str, tbl_id: str) -> list[dict[str, Any]]:
    params = {"method": "getMeta", "type": kind, "orgId": org_id, "tblId": tbl_id}
    return await _get(client, limiter, "/statisticsData.do", params)


async def list_tables(client, limiter) -> tuple[dict[str, Listed], int]:
    """KOSIS 인구 목록의 모든 표와, 받지 못한 목록의 수"""
    from app.services.statistics.kosis_client import mask_key

    found: dict[str, Listed] = {}
    failed = 0
    seen: set[str] = set()
    waiting: list[tuple[str, list[str], list[str]]] = [(ROOT_LIST, list(ROOT_PATH), [ROOT_LIST])]
    while waiting:
        list_id, names, ids = waiting.pop(0)
        if list_id in seen:
            continue
        seen.add(list_id)
        params = {"method": "getList", "vwCd": VIEW, "parentListId": list_id}
        try:
            rows = await _get(client, limiter, "/statisticsList.do", params)
        except Exception as e:  # noqa: BLE001 - 목록 하나가 실패해도 나머지는 훑는다
            failed += 1
            logger.warning(
                "목록 %s을 받지 못함: %s", list_id, mask_key(f"{type(e).__name__}: {e}")[:200]
            )
            continue
        for r in rows:
            if tbl_id := str(r.get("TBL_ID") or "").strip():
                name = load_catalog.clean_text(r.get("TBL_NM")) or tbl_id
                listed = found.setdefault(
                    tbl_id,
                    Listed(
                        tbl_id,
                        str(r["ORG_ID"]).strip(),
                        name,
                        str(r.get("STAT_ID") or ""),
                        _sent_on(r.get("SEND_DE")),
                    ),
                )
                path = " > ".join([*names, name])
                listed.paths.append(
                    {"level": len(names) + 1, "path": path, "list_id_path": ids, "list_id": list_id}
                )
            elif r.get("LIST_ID"):
                name = load_catalog.clean_text(r.get("LIST_NM")) or ""
                waiting.append((str(r["LIST_ID"]), [*names, name], [*ids, str(r["LIST_ID"])]))
    return found, failed


def known_tables(pg: psycopg.Connection) -> dict[str, Known]:
    rows = pg.execute(
        """
        select m.tbl_id, m.loaded_at, l.tbl_key is not null,
               m.organization, m.survey_name, m.source_text
        from catalog.table_meta m
        join catalog.table_families f on f.tbl_id = m.tbl_id
        left join catalog.stat_table t on t.tbl_id = m.tbl_id
        left join raw.stat_load l on l.tbl_key = t.tbl_key
        """
    ).fetchall()
    return {
        tbl_id: Known(when.astimezone(refresh_check.KST).date(), loaded, tuple(source))
        for tbl_id, when, loaded, *source in rows
    }


def pick(listed: dict[str, Listed], known: dict[str, Known]) -> tuple[list[str], list[str]]:
    """목록에 없는 표, 정보를 다시 읽을 표. 적재한 표의 새 시점은 갱신 확인이 따로 본다"""
    new = [t for t in listed if t not in known]
    changed = [
        t
        for t, info in listed.items()
        if (k := known.get(t)) and not k.loaded and info.sent_on and info.sent_on >= k.added_on
    ]
    return sorted(new), sorted(changed)


def known_sources(
    listed: dict[str, Listed], known: dict[str, Known]
) -> dict[tuple[str, str], tuple[str, str, str | None]]:
    """통계(STAT_ID)마다 목록에 있는 표의 기관·조사 이름. 같은 조사의 표가 같은 이름을 쓰게 한다"""
    out: dict[tuple[str, str], tuple[str, str, str | None]] = {}
    for tbl_id in sorted(known):
        if (info := listed.get(tbl_id)) and info.stat_id:
            out.setdefault((info.org_id, info.stat_id), known[tbl_id].source)
    return out


async def _source(client, limiter, info: Listed) -> tuple[str, str, str]:
    org = await _meta(client, limiter, "ORG", info.org_id, info.tbl_id)
    survey = await _meta(client, limiter, "SOURCE", info.org_id, info.tbl_id)
    organization = str(org[0]["ORG_NM"]).strip()
    name = re.sub(r"[「」]", "", str(survey[0]["JOSA_NM"])).strip()
    return organization, name, f"{organization},「{name}」"


def catalog_periods(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    def stamp(label: str, text: Any) -> str:
        code = refresh_check.period_code(label)
        period = refresh_check.db_period(code, text) if code else None
        return str(period) if period else re.sub(r"\D", "", str(text))

    return [
        {
            "frequency_label": label,
            "start": stamp(label, r["STRT_PRD_DE"]),
            "end": stamp(label, r["END_PRD_DE"]),
        }
        for r in rows
        if (label := str(r.get("PRD_SE") or "").strip())
    ]


def make_record(
    info: Listed,
    source: tuple[str, str, str | None],
    items: list[dict[str, Any]],
    periods: list[dict[str, Any]],
    comments: list[dict[str, Any]],
) -> dict[str, Any]:
    from scripts import enrich_catalog_meta as enrich

    enrich.validate(items, info.org_id, info.tbl_id)
    spans = catalog_periods(periods)
    if not spans:
        raise ValueError("수록 기간이 없음")
    summary = enrich.summarize(items)
    if not summary["classifications"]:
        raise ValueError("분류가 없음")
    organization, survey_name, source_text = source
    return load_catalog.clean_record(
        {
            "org_id": info.org_id,
            "tbl_id": info.tbl_id,
            "table_name": info.name,
            "organization": organization,
            "survey_name": survey_name,
            "topic": TOPIC,
            "source_text": source_text,
            "period": " , ".join(
                f"{p['frequency_label']} ({p['start']} ~ {p['end']})" for p in spans
            ),
            "catalog_periods": spans,
            "paths": info.paths,
            **summary,
            **enrich.clean_comments(comments),
        }
    )


async def read_records(
    client, limiter, targets: list[Listed], sources: dict[tuple[str, str], tuple]
) -> tuple[list[dict[str, Any]], list[str]]:
    from app.services.statistics.kosis_client import mask_key

    records, failed = [], []
    for i, info in enumerate(targets, start=1):
        try:
            key = (info.org_id, info.stat_id)
            if key not in sources:
                sources[key] = await _source(client, limiter, info)
            items = await _meta(client, limiter, "ITM", info.org_id, info.tbl_id)
            periods = await _meta(client, limiter, "PRD", info.org_id, info.tbl_id)
            comments = await _meta(client, limiter, "CMMT", info.org_id, info.tbl_id)
            records.append(make_record(info, sources[key], items, periods, comments))
        except Exception as e:  # noqa: BLE001 - 실패한 표는 다음 날 다시 읽는다
            failed.append(info.tbl_id)
            logger.warning(
                "%s: 표 정보를 읽지 못함: %s",
                info.tbl_id,
                mask_key(f"{type(e).__name__}: {e}")[:200],
            )
        if i % 50 == 0:
            logger.info("표 정보 읽기 %d/%d", i, len(targets))
    return records, failed


def match_shape(records: list[dict[str, Any]], with_values: bool) -> None:
    """분류 값 전체를 두지 않은 목록이면 새 표에서도 뺀다. 검색 점수를 같은 조건으로 매기려는 것"""
    if with_values:
        return
    for r in records:
        for c in r["classifications"]:
            c.pop("values", None)


def has_values(pg: psycopg.Connection) -> bool:
    return pg.execute(
        "select exists (select 1 from catalog.table_meta"
        " where jsonb_path_exists(classifications, '$[*].values[*]'))"
    ).fetchone()[0]


async def embed(limiter, records: list[dict[str, Any]]) -> tuple[list[str], np.ndarray, list[str]]:
    """검색 문서와 벡터. 만들지 못한 표는 records에서 빼고 그 표 ID를 준다"""
    from app.services.llm import embedding
    from app.services.retrieval.vector_search import CLOVA_MODEL

    docs, vectors, failed = [], [], []
    for r in list(records):
        doc = search_doc(r, PRESET)
        await limiter.wait()
        try:
            vector = np.array((await embedding.embed([doc], CLOVA_MODEL))[0], dtype=np.float32)
        except Exception as e:  # noqa: BLE001 - 벡터가 없는 표는 넣지 않고 다음 날 다시 만든다
            failed.append(r["tbl_id"])
            records.remove(r)
            logger.warning("%s: 임베딩 실패: %s", r["tbl_id"], type(e).__name__)
            continue
        docs.append(doc)
        vectors.append(vector / np.linalg.norm(vector))
    return docs, np.array(vectors, dtype=np.float32), failed


def save(
    pg: psycopg.Connection,
    records: list[dict[str, Any]],
    docs: list[str],
    vectors: np.ndarray,
    new: Iterable[str],
) -> dict[str, int]:
    added = set(new)
    build_embeddings.upsert(pg, [r["tbl_id"] for r in records], docs, vectors, STORED_MODEL, PRESET)
    saved = load_catalog.save(pg, records)
    families = build_families.update(pg, build_families.build(build_families.fetch_tables(pg)))
    queue = [(r["tbl_id"], r["org_id"]) for r in records if r["tbl_id"] in added]
    refresh_check.enqueue_updates(pg, queue)
    return {**saved, "families": families, "queued": len(queue)}


def _save_together(*args) -> dict[str, int]:
    """한 트랜잭션으로 저장한다. 서버가 벡터나 묶음이 빠진 표를 읽지 않게 하기 위해서다"""
    with psycopg.connect(conninfo()) as pg:
        return save(pg, *args)


async def sync(dry_run: bool = False) -> dict[str, Any]:
    from app.services.statistics.kosis_client import KosisClient
    from scripts.collect_all import RateLimiter

    client = KosisClient(timeout=60.0)
    limiter = RateLimiter(refresh_check.PER_MINUTE)
    started = datetime.now(refresh_check.KST)
    listed, failed_lists = await list_tables(client, limiter)
    known = await asyncio.to_thread(refresh_check._with_pg, known_tables)
    if not known:
        logger.warning("catalog.table_meta가 비어 있어 새 표를 찾지 않습니다")
        return {"listed": len(listed), "new": [], "changed": [], "failed": []}
    new, changed = pick(listed, known)
    logger.info(
        "KOSIS 인구 표 %d개 (받지 못한 목록 %d개): 새 표 %d개, 정보가 바뀐 표 %d개",
        len(listed),
        failed_lists,
        len(new),
        len(changed),
    )
    result = {"listed": len(listed), "new": new, "changed": changed, "failed": []}
    if dry_run or not (new or changed):
        return result

    targets = [listed[t] for t in (*new, *changed)]
    records, result["failed"] = await read_records(
        client, limiter, targets, known_sources(listed, known)
    )
    match_shape(records, await asyncio.to_thread(refresh_check._with_pg, has_values))
    docs, vectors, no_vector = await embed(RateLimiter(EMBED_PER_MINUTE), records)
    result["failed"] += no_vector
    if not records:
        return result
    saved = await asyncio.to_thread(_save_together, records, docs, vectors, new)
    logger.info(
        "통계표 목록 %d개 (추가 %d, 갱신 %d, 실패 %d), 적재 대기열 %d개, %.0f분",
        saved["total"],
        saved["inserted"],
        saved["updated"],
        len(result["failed"]),
        saved["queued"],
        (datetime.now(refresh_check.KST) - started).total_seconds() / 60,
    )
    return {**result, **saved}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="KOSIS 인구 목록에서 새 표를 찾아 목록에 넣기")
    parser.add_argument("--dry-run", action="store_true", help="찾기만 하고 저장하지 않음")
    args = parser.parse_args()
    result = asyncio.run(sync(args.dry_run))
    print(
        f"KOSIS 인구 표 {result['listed']}개, 새 표 {len(result['new'])}개,"
        f" 정보가 바뀐 표 {len(result['changed'])}개, 실패 {len(result['failed'])}개"
    )


if __name__ == "__main__":
    main()
