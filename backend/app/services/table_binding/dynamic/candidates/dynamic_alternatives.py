"""요청 조건을 충족하지 못한 표에서 근거가 있는 대안을 찾는다."""

from __future__ import annotations

import re

from starlette.concurrency import run_in_threadpool

from app.services import qa
from app.services.observability import flow
from app.services.qa.patterns import SUPPRESSED_GUIDE, SUPPRESSED_WHY
from app.services.review import substitute
from app.services.statistics import indicators, lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer
from app.services.table_binding.dynamic.columns import (
    dynamic_bands,
    dynamic_labels,
    dynamic_selection,
    dynamic_sexes,
)

MAX_SUBSTITUTE = 3  # 대안 답변을 찾아볼 후보 표 수 (순위 순)


def _population_swap(question: str, res: dict | None) -> substitute.Swap | None:
    """표가 일정 나이 이상만 집계해 막힌 비율. 질문이 모집단을 말하지 않았으면('… 중' · '전체' ·
    나이가 없음) 표가 집계하는 사람 안의 비율로 답하고 첫 문장에 밝힌다 ('출퇴근할 때 자가용 쓰는
    사람 비율' → 15세 이상 통근 인구 중). 모집단을 말했으면 그 모집단이 아니라 답변 불가로 둔다"""
    result = (res or {}).get("result") or {}
    limit = result.get("population_limit")
    if not limit or not dynamic_schema.PCT_ASK.search(question or ""):
        return None
    if (
        len(dynamic_schema.WITHIN.split(question, maxsplit=1)) == 2
        or WHOLE_POPULATION.search(question)
        or qa.resolved_ages(question)
    ):
        return None
    name = result.get("source") or "이 통계"
    lead = f"'{name}' 표는 {limit}만 집계해 {limit} 기준으로 답합니다."
    return substitute.Swap(
        "모집단", "전체", limit, {"population_ok": True}, lead, because="population_limit"
    )


def _band_mismatch_swap(q: dict, res: dict | None):
    """물은 조건 그대로 계산한 답이 구간 불일치면 가장 가까운 구간. 연령은 사전 경로와 같은 규칙,
    단위 있는 구간(체중 · 기간)은 계산이 고른 가장 가까운 칸 묶음 (band_cover)"""
    result = (res or {}).get("result") or {}
    if (res or {}).get("status") != "band_mismatch":
        return None
    if cover := result.get("band_cover"):
        return dynamic_bands._band_swap(cover["asked"], cover["label"])
    if not result.get("available_band_ranges"):
        return None
    swap = substitute.band_swap(q, result)
    if swap is None or swap.before == swap.after:
        return None
    return swap


def _province_only(tbl_id: str) -> bool:
    """표의 지역이 시도 단위까지만 있는가"""
    try:
        return dynamic_indicator.schema(tbl_id)[2] == "시도"
    except Exception:
        dynamic_schema.logger.exception("표의 지역 단위 확인 실패: %s", tbl_id)
        return False


def _age_bands(tbl_id: str) -> list[tuple[int, int | None]]:
    dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    for d in dims:
        if d.no not in (0, region_dim) and d.is_age():
            return sorted(
                {b for n in d.codes.values() if (b := lookup.parse_age(n))}, key=lambda b: b[0]
            )
    return []


def _latest_old_table(entry: dict, now_asked: bool, recent: int | None) -> substitute.Swap:
    """최근 자료가 없는 통계를 가장 최근 조사 해로 답한 대안 (연도 하나를 바꿈).
    recent: '최근 N년'을 물었으면 그 N (마지막 해까지의 N개 해로 답했다)"""
    end = entry["end_year"]
    name = entry.get("tbl_nm") or "이 통계"
    asked = "지금" if now_asked else "최신"
    used = f"{end}년까지의 {recent}년" if recent else f"가장 최근인 {end}년 값"
    lead = f"'{name}' 통계는 {end}년 자료까지만 있어 {used}으로 답합니다."
    return substitute.Swap("연도", asked, f"{end}년", {"year": end}, lead, because="old_table")


async def _substituted(
    entries: list[dict],
    q: dict,
    run,
    trace: dict,
    computed: dict | None = None,
    question: str = "",
) -> dict | None:
    """후보 표가 조건 하나(연령 구간 · 단위 있는 구간 · 지역 단위 · 나이 제한 모집단)만 못
    맞추면 그 조건을 가장 가까운 것으로 바꿔 계산한다 (대안 답변,
    docs/clarify_refusal_spec_2026-11-27.md). computed: 표마다 물은 조건 그대로 계산한 답 —
    검사는 통과했는데 계산이 구간 불일치(band_mismatch)로 끝난 표도 본다"""
    from app.core.config import get_settings

    if not get_settings().alternative_answer or q.get("substituted"):
        return None
    log: list[dict] = []
    # 계산해 보니 구간만 안 맞은 표가 먼저다: 다른 조건은 다 맞았으니 가장 가까운 대안이다
    # (순위 밖 후보라도 '30~33세'가 표의 '30-34세'로 바로 이어진다). 나머지는 원래 순위
    ordered = sorted(
        entries,
        key=lambda e: ((computed or {}).get(e["tbl_id"]) or {}).get("status") != "band_mismatch",
    )
    for entry in ordered[:MAX_SUBSTITUTE]:
        checks = entry.get("checks") or {}
        name = entry.get("tbl_nm") or ""
        swap = substitute.table_region_swap(q, checks, indicators.resolve_region, name)
        if (
            swap is None
            and not checks
            and await run_in_threadpool(dynamic_indicator._province_only, entry["tbl_id"])
        ):
            # 통계표 찾기가 조건을 확인하지 않은 후보(검토가 '주제 없음'이라 했지만 이유가 지역
            # 단위였다): 표가 시도까지만 있으면 시군구 질문은 지역 단위만 ✘로 본다
            no_level = {"region_level": False}
            swap = substitute.table_region_swap(q, no_level, indicators.resolve_region, name)
        age_items = substitute.age_band_items(checks)
        if swap is None and age_items:
            bands = await run_in_threadpool(dynamic_indicator._age_bands, entry["tbl_id"])
            swap = substitute.table_band_swap(q, checks, bands, name)
        computed_res = (computed or {}).get(entry["tbl_id"])
        if swap is None:
            swap = dynamic_indicator._population_swap(question, computed_res)
        if swap is None and (swap := dynamic_indicator._band_mismatch_swap(q, computed_res)):
            # 검사는 연령 ✔였는데 계산해 보니 표 구간과 안 맞음 ('23~27세' · 5세 구간 표).
            # 사전 경로처럼 표 경로도 가까운 구간으로 대안을 낸다
            age_items = [
                k.removeprefix("item:")
                for k in checks
                if k.startswith("item:") and substitute.is_age_item(k.removeprefix("item:"))
            ]
        if swap is None:
            continue
        fixed = {**entry, "checks": {**checks}}
        if swap.name == "연령":
            fixed["checks"].update((f"item:{item}", True) for item in age_items)
            fixed["swap_items"] = dict.fromkeys(age_items, swap.after)
        elif swap.name == "구간":
            # 단위 있는 구간: 계산이 고른 가장 가까운 칸 묶음으로, 그 조건을 말한 검색 항목은 새
            # 구간 이름으로 바꿔 칸 잇기에 넘긴다
            cover = computed_res["result"]["band_cover"]
            fixed["band_cover"] = {cover["dim_no"]: (cover["codes"], cover["label"])}
            asked = dynamic_bands._unit_norm(cover["asked"].removesuffix(" 이내"))
            items = [k.removeprefix("item:") for k in checks if k.startswith("item:")]
            changed = [i for i in items if asked in dynamic_bands._unit_norm(i)]
            fixed["checks"].update((f"item:{item}", True) for item in changed)
            fixed["swap_items"] = dict.fromkeys(changed, cover["label"])
        elif swap.name == "지역":
            fixed["checks"]["region_level"] = True
        before = len(trace.get("dynamic") or [])
        res = await run(fixed, {**q, **swap.change, "substituted": True})
        ok = bool(res) and res.get("status") == "ok"
        log.append({"tbl_id": entry["tbl_id"], "what": f"{swap.before} → {swap.after}", "ok": ok})
        hidden = next(
            (s for s in (trace.get("dynamic") or [])[before:] if s.get("flag") == "X"), None
        )
        if not ok and hidden and len(log) == 1:
            # (12/01) 조건을 바꿔 본 첫 표의 그 칸이 비공개(X)다: 순위가 낮은 표(다른 조사 ·
            # 옛 판)로 넘어가 대안 값을 내지 않고 비공개 안내로 끝낸다. 0b7932c 가 후보 계산 중의
            # 사전 대안을 끈 뒤, 1위 표의 가까운 구간이 X 인데 옛 총조사 표의 값으로 답하던 것
            trace["substitute"] = log
            trace.setdefault("handoff", {})["suppressed"] = entry["tbl_id"]
            flow.add(
                "대안 답변", "비공개", f"{entry['tbl_id']} {swap.before} → {swap.after} 칸이 X"
            )
            res = await run_in_threadpool(
                _suppressed_from, {**q, **swap.change}, entry["tbl_id"], hidden
            )
            return _swapped_before_suppressed(res, swap)
        if ok:
            trace["substitute"] = log
            trace.setdefault("handoff", {})["used"] = {
                "tbl_id": entry["tbl_id"],
                "kind": entry["kind"],
            }
            flow.add(
                "대안 답변", "ok", f"{entry['tbl_id']} {swap.name} {swap.before} → {swap.after}"
            )
            return substitute.mark_response(res, swap)
    if log:
        trace["substitute"] = log
        flow.add("대안 답변", "실패", "; ".join(f"{x['tbl_id']} {x['what']}" for x in log)[:200])
    return None


AGE_LIMIT = re.compile(r"(\d+)\s*세\s*이상")


WHOLE_POPULATION = re.compile(
    r"전\s*연령|모든\s*연령|연령\s*(?:제한|구분)\s*없이"
    r"|\b전체\b(?!\s*(?:기간|연도|시점|지역|시도|시군구))"
)


def _checks_population(question: str, kind: str | None) -> bool:
    return kind == "composition" or bool(
        dynamic_schema.PCT_ASK.search(question) or WHOLE_POPULATION.search(question)
    )


def age_limit(tbl_nm: str, question: str, kind: str | None = None) -> str | None:
    if not _checks_population(question, kind):
        return None
    m = AGE_LIMIT.search(tbl_nm or "")
    if m is None:
        return None
    scope = dynamic_schema.WITHIN.split(question, maxsplit=1)
    population = (
        scope[0] if len(scope) == 2 else "" if dynamic_schema.PCT_ASK.search(question) else question
    )
    if bands := qa.resolved_ages(population):
        return None if all(lo >= int(m[1]) for lo, _ in bands) else m[0]
    # 연령을 말하지 않았으면: 모집단이 표가 집계하는 대상 그 자체인지
    return None if _table_population(population, tbl_nm) else m[0]


def counts_below_age(tbl_id: str, limit: str) -> bool:
    """표 이름은 '고령자(65세이상) 가구'여도 칸에 '65세미만' · '65세이상 없음'이 있으면 그 나이
    아래까지 센 표다 (일반가구_계 · 가구원 65세이상 없음): 이름만 보고 모집단이 다르다고
    막지 않는다"""
    if not (m := AGE_LIMIT.search(limit)):
        return False
    try:
        dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    except Exception:
        dynamic_schema.logger.exception("연령 제한 표의 칸 확인 실패: %s", tbl_id)
        return False
    below = (f"{m[1]}세미만", f"{m[1]}세이상없음")
    return any(
        any(b in dynamic_schema._norm(name) for b in below)
        for d in dims
        if d.no != region_dim
        for name in d.codes.values()
    )


POPULATION_GENERIC = {"인구", "사람", "사람들", "가구", "주민", "전체", "세대", "국민", "우리나라"}


def _table_population(population: str, tbl_nm: str) -> bool:
    """'통근·통학 인구 중'처럼 모집단을 말한 낱말이 모두 표 이름에 있으면 그 표가 집계하는
    모집단 자체다 (통근 · 통학 인구는 12세 이상으로 정의). 일반 말('1인 가구', '전체 인구')이나
    지역만 남으면 아니다: 표의 연령 제한이 질문의 모집단을 줄인다.
    표 이름에는 낱말 그대로 있어야 한다: '외국인 중'은 '외국인주민' 표, '여성 인구 중'은
    '여성인구(15세이상)' 표의 모집단이 아니다"""
    try:
        places = {dynamic_schema._norm(p) for p in indicators.find_regions(population)}
    except Exception:
        places = set()
    words = []
    for token in re.findall(r"[가-힣]+", population):
        w = dynamic_schema._norm(dynamic_labels.JOSA_TAIL.sub("", token))
        if len(w) >= 2 and w not in POPULATION_GENERIC and w not in places:
            words.append(w)
    return bool(words) and all(dynamic_sexes._as_word(w, tbl_nm) for w in words)


def population_limit_answer(
    parsed: dict, tbl_id: str, org_id: str | None, tbl_nm: str, limit: str
) -> dict:
    reason = (
        f"'{tbl_nm}' 표는 {limit}만 집계합니다. "
        "질문의 모집단을 모두 포함하는 자료를 확인할 수 없어 값을 계산할 수 없습니다."
    )
    result = {
        "status": "band_mismatch",
        "reason": reason,
        "population_limit": limit,
        "source": tbl_nm,
        "basis": f"{limit} 집계",
        "tbl_id": tbl_id,
        "url": indicators.KOSIS_URL.format(org_id=org_id, tbl_id=tbl_id) if org_id else None,
        "method": "dynamic",
    }
    return {
        "status": result["status"],
        "answer": reason,
        "result": result,
        "parsed": parsed,
        "sources": qa.sources(result),
        "trace": {},
    }


def band_answer(parsed: dict, tbl_id: str, miss: dynamic_bands.BandMiss) -> dict:
    tbl = lookup._table(tbl_id)
    labels = miss.labels[:10]
    result = {
        "status": "band_mismatch",
        "indicator": tbl["tbl_nm"],
        "reason": f"'{tbl['tbl_nm']}' 표의 {miss.dim_name} 구간 중에 질문한 '{miss.item}' 조건과 "
        "맞는 구간이 없어 그 값을 낼 수 없습니다.",
        "available_bands": labels,
        "alternative": f"대신 볼 수 있는 구간: {', '.join(labels)}",
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({tbl_id})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": tbl_id,
        "url": indicators.kosis_url(tbl_id),
        "method": "dynamic",
    }
    if miss.cover:
        result["band_cover"] = {"dim_no": miss.dim_no, **miss.cover}
    if miss.ranges:
        result["available_band_ranges"] = miss.ranges
        # 비율인지(가장 가까운 구간을 하나만 고를지)는 표 이름이 아니라 물은 지표로 본다
        result["indicator"] = parsed.get("indicator") or tbl["tbl_nm"]
    return {
        "status": "band_mismatch",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": parsed,
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def suppressed_answer(
    parsed: dict, tbl_id: str, cells: str, guide: str = "", reason: str = ""
) -> dict:
    """질문한 칸이 비공개(X)라 값을 낼 수 없다는 답. guide 는 대신 볼 수 있는 값의 안내
    (wider_text · 합에서 공표된 칸), reason 은 칸 여럿의 합을 못 낸 까닭"""
    tbl = lookup._table(tbl_id)
    where = f" ({cells})" if cells else ""
    head = reason or (
        f"'{tbl['tbl_nm']}' 표에서 질문한 조건의 칸{where}은 값이 'X'로 표시되어 "
        f"알 수 없습니다. {SUPPRESSED_WHY}"
    )
    result = {
        "status": "missing_data",
        "indicator": tbl["tbl_nm"],
        "reason": head,
        "guide": guide or SUPPRESSED_GUIDE,
        "suppressed": True,
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({tbl_id})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": tbl_id,
        "url": indicators.kosis_url(tbl_id),
        "method": "dynamic",
    }
    return {
        "status": "missing_data",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": parsed,
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


MAX_WIDER = 2


def _wider_code(d: dynamic_schema.Dim, code: str) -> tuple[str, int] | None:
    """칸 하나를 한 단계 넓힌 칸과 그 가까운 순서: 그 칸이 든 묶음의 계 (0, '1세대가구_부부+
    미혼형제자매' → '1세대가구_계'), 없으면 그 분류의 계 (1), 그것도 없으면 연령 범위가 그 칸을
    덮는 소계 (2, '85세이상' → '60세 이상 - 계')"""
    name = d.codes[code]
    parts = re.split(r"[_\-]", name.strip())
    if len(parts) >= 2 and not dynamic_selection.is_subtotal(name):
        group = dynamic_schema._norm(" ".join(parts[:-1]))
        totals = [
            c
            for c, n in d.codes.items()
            if c != code
            and dynamic_selection.is_subtotal(n)
            and dynamic_schema._norm(dynamic_selection._label_name(n)) == group
        ]
        if len(totals) == 1:
            return totals[0], 0
    if (total := d.total()) is not None:
        return (total, 1) if total != code else None
    span = lookup.parse_age(name)
    if span is None:
        return None
    covers = []
    for c, n in d.codes.items():
        wide = (
            lookup.parse_age(dynamic_selection._label_name(n))
            if dynamic_selection.is_subtotal(n) and c != code
            else None
        )
        if wide and wide[0] <= span[0] and (wide[1] is None or (span[1] or 999) <= wide[1]):
            covers.append(c)
    return (covers[0], 2) if len(covers) == 1 else None


def wider_text(parsed: dict, spec: dict) -> str:
    """비공개(X) 칸 대신 같은 표에서 볼 수 있는 값: 질문이 고른 칸 하나만 한 단계 넓히고
    (_wider_code) 다른 조건은 그대로 둔 값. 넓힐 칸이 없거나 넓혀도 값이 없으면 빈 말"""
    src = spec["sources"][0]
    dims, region_dim, _ = dynamic_indicator.schema(src["table"])
    region = (parsed.get("regions") or ["전국"])[0]
    year = parsed.get("year") or lookup._years(src)[1]
    sex = parsed.get("sex") or "계"
    # 연령 칸 축(age_dim)으로 고른 연령은 lookup 이 ages 로 받는다 (qa 의 계산과 같게)
    ages = parsed.get("ages") if src.get("age_dim") else None
    if spec.get("ages_in_filters") or spec.get("ignore_ages") or len(ages or []) > 1:
        ages = None
    options = []
    for d in dims:
        code = src.get("item_id") if d.no == 0 else (src.get("filters") or {}).get(d.col)
        if d.no == region_dim or not isinstance(code, str) or code not in d.codes:
            continue
        if (wider := _wider_code(d, code)) is not None:
            options.append((wider[1], d, wider[0]))
    age_dim = next((d for d in dims if d.col == f"{src.get('age_dim')}_id"), None)
    if ages and age_dim is not None and src.get("age_total") in age_dim.codes:
        options.append((1, age_dim, None))  # 연령 조건을 뺀 값 (그 축의 합계 칸)
    found = []
    for _, d, wide in sorted(options, key=lambda x: x[0]):
        if wide is None:
            r = lookup.value(spec, region, year, sex)
            wide = src["age_total"]
        else:
            r = lookup.value(dynamic_answer._set_code(spec, d.col, wide), region, year, sex, ages)
        if r.get("status") == "ok" and r.get("value") is not None:
            unit = r.get("unit") or spec.get("unit") or ""
            found.append(f"{d.codes[wide]}({d.name}) {qa._val(r['value'], unit)}")
        if len(found) >= MAX_WIDER:
            break
    if not found:
        return ""
    return "다른 조건은 그대로 두고 구분 하나만 넓힌 값: " + ", ".join(found) + "."


def _suppressed_from(parsed: dict, tbl_id: str, step: dict) -> dict:
    """비공개(X)로 끝난 계산 단계(_try_once 의 step)의 비공개 안내"""
    cells = step.get("hidden_cells") or step.get("cells") or ""
    extra = {"guide": step["wider"]} if step.get("wider") else {}
    if step.get("x_reason"):
        extra["reason"] = step["x_reason"]
    return dynamic_indicator.suppressed_answer(parsed, tbl_id, cells, **extra)


def _swapped_before_suppressed(res: dict, swap: substitute.Swap) -> dict:
    """조건을 가장 가까운 칸으로 바꿔 봤는데 그 칸도 비공개(X)다: 바꿔 본 사실을 첫 줄에 밝힌다
    ('17~19세' → '15~19세' 칸이 X). 밝히지 않으면 안내의 칸이 질문과 다른 까닭을 알 수 없다"""
    lead = f"표에 {swap.before} 칸이 없어 가장 가까운 {swap.after} 칸을 보았습니다."
    res["answer"] = f"{lead} {res.get('answer') or ''}".strip()
    if isinstance(res.get("result"), dict):
        res["result"]["tried_instead"] = {"name": swap.name, "from": swap.before, "to": swap.after}
    return res
