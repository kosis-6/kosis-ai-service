"""거주지와 연령 기준에 맞춰 가구 비율 또는 성별 표를 조회한다."""

from __future__ import annotations

import re

from starlette.concurrency import run_in_threadpool

from app.services import qa
from app.services.ask import ask_session
from app.services.ask.answers import turn_answer
from app.services.ask.followups import turn_inheritance
from app.services.observability import flow
from app.services.presentation import charts
from app.services.retrieval import search, table_guide
from app.services.statistics import indicators, lookup
from app.services.table_binding import dynamic_indicator


async def _other_sex_table(conditions: dict, trace: dict) -> dict | None:
    """성별마다 표가 따로인 통계('…(남)' · '…(여)')에서 성별만 바꿔 물음: 짝이 되는 표의 같은 칸으로
    답한다. 표를 다시 찾으면 이름이 비슷한 다른 통계가 잡힌다. 짝이 없으면 None"""
    spec = conditions.get("dynamic_spec") or {}
    if len(spec.get("sources") or []) != 1 or qa._dynamic_fits(conditions):
        return None
    source = spec["sources"][0]
    tables = await search.load_tables()
    here = next((t for t in tables if t["tbl_id"] == source["table"]), None)
    want = conditions.get("sex") or "계"
    if here is None or here.get("sex") in (None, want):
        return None
    same = ("family_id", "target", "edition")
    there = next(
        (t for t in tables if t["sex"] == want and all(t[k] == here[k] for k in same)), None
    )
    cells = {
        m[1]: v
        for k, v in (source.get("filters") or {}).items()
        if (m := turn_answer.CELL_FILTER.match(k))
    }
    if there is None or not all(isinstance(v, str) for v in cells.values()):
        return None
    entry = {"tbl_nm": there["table_name"], "sex": want, "target": there["target"]}
    scope = {"sex": want if want != "계" else None}
    slots = {
        "table_name": entry["tbl_nm"],
        "table_words": [entry["tbl_nm"], entry["target"]],
        "table_chosen": True,
        **dynamic_indicator.table_scope(entry, scope),
    }
    trace.setdefault("dynamic", [])
    # 읽을 칸은 정해져 있다: 지표 이름('… 중 기타')의 글자로 다른 칸을 고르지 않게 이름을 비운다
    q = {**conditions, "dynamic_spec": None, "indicator": "", "term": ""}
    try:
        res, _ = await dynamic_indicator._try(
            there["tbl_id"],
            there["org_id"],
            turn_inheritance.inherited_question(q),
            q,
            trace,
            {int(no): code for no, code in cells.items()},
            slots,
        )
    except Exception:
        ask_session.logger.exception("성별이 다른 짝 표 계산 실패: %s", there["tbl_id"])
        return None
    if not res or res.get("status") != "ok":
        return None
    flow.add("후속 질문", "성별이 다른 짝 표", there["tbl_id"])
    res["chart"] = charts.build(res.get("result"))
    return res


HOUSEHOLD_AGE_TABLE = "DT_1PL1502"


HOUSEHOLD_AGE_RATIO = re.compile(
    r"^\s*(?P<year>(?:19|20)\d{2})\s*년\s+(?P<region>.+?)\s+"
    r"(?:전체\s*)?1\s*인\s*가구(?:\s*수)?\s*(?:중(?:에서|에)?|가운데)\s*"
    r"(?P<age>.+?)\s*(?:의\s*)?(?:비율|비중)(?:은|이|는)?"
    r"(?:\s*(?:얼마|몇\s*퍼센트)(?:야|예요)?)?\s*[?.!]*\s*$"
)


async def _household_age_ratio(question: str) -> dict | None:
    match = HOUSEHOLD_AGE_RATIO.fullmatch(question)
    if not match:
        return None
    age = qa.agegroup.native_to_digits(match["age"].strip())
    spans = qa.age_spans(age)
    if len(spans) != 1 or spans[0][:2] != (0, len(age)):
        return None
    band = spans[0][2]
    region, year = match["region"].strip(), int(match["year"])
    try:
        table = await run_in_threadpool(lookup._table, HOUSEHOLD_AGE_TABLE)
        start, end = table.get("start_year"), table.get("end_year")
        if start is None or end is None or not start <= year <= end:
            return None
        resolved = await run_in_threadpool(indicators.resolve_region, region, year, sigungu=True)
    except Exception:
        ask_session.logger.exception("인구총조사 1인 가구 비율의 표·지역 확인 실패")
        return None
    if resolved["status"] != "ok":
        return None

    term = f"1인 가구 중 {indicators.age_label(band)} 비율"
    parsed = {
        "type": "value", "indicator": term, "term": term, "regions": [region],
        "year": year, "ages": [band], "sex": "계",
    }  # fmt: skip
    canonical = turn_inheritance.inherited_question(parsed)
    trace: dict = {"dynamic": []}
    try:
        res, _ = await dynamic_indicator._try(
            HOUSEHOLD_AGE_TABLE,
            "101",
            canonical,
            parsed,
            trace,
            {},
            {"table_name": table["tbl_nm"]},
        )
    except Exception:
        ask_session.logger.exception("인구총조사 1인 가구 비율 계산 실패")
        res = None
    if res is not None:
        res["chart"] = charts.build(res.get("result"))
        return res

    found = {
        "status": "ok",
        "answer": (
            "해당 비율의 분자와 분모는 인구총조사의 "
            "성 및 연령별 1인 가구 표에서 확인할 수 있습니다."
        ),
    }
    res = table_guide.tables_answer(found, {"parsed": parsed})
    res["trace"] = trace
    res["sources"] = [
        {
            "name": f"인구총조사, {table['tbl_nm']} ({HOUSEHOLD_AGE_TABLE})",
            "tbl_id": HOUSEHOLD_AGE_TABLE,
            "basis": "인구총조사",
            "url": indicators.KOSIS_URL.format(org_id="101", tbl_id=HOUSEHOLD_AGE_TABLE),
        }
    ]
    await ask_session._attach_cards(res, canonical)
    return res
