"""검색 뒤 HCX-007 최종 검토: 상위 후보(TOP_K개) 중 질문에 맞는
표 하나를 고르고,
어느 후보도 질문 주제를 다루지 않으면 범위 밖으로 돌린다.

- HCX-007, 생각 끄기(thinking none), Structured Outputs(responseFormat json + 후보 tbl_id enum)라
  JSON이 깨지지 않고
  약 1.5초·900토큰.
- 고른 표의 패밀리가 1위와 다르면 그 패밀리로 멤버·판 선택을 다시 한다(resolve). 되묻기(clarify)가
  필요한 결과는
  건드리지 않는다. 호출이 실패하면 검색 결과를 그대로 둔다.
- 모드(LLM_PICK_MODE): filter(기본) = 거르기만 / pick = 고른 표로 패밀리 교체 /
  resolve = 확정 결과는 거르기만,
  멤버 되묻기(clarify) 상태에서는 고른 표로 멤버·판까지 확정 (되묻기 횟수가 준다). 패밀리 모호는 1위
  유지.
- 설정 LLM_PICK=false 로 끈다.
"""

import json
import logging
import re
import time
from typing import Any

from app.core.config import get_settings
from app.prompts.llm_pick import SYSTEM, SYSTEM_GEMMA, TOGETHER_SYSTEM
from app.services.llm import llm_calls, search_llm
from app.services.retrieval import search

logger = logging.getLogger(__name__)

MODEL = "HCX-007"
TOP_K = 8
OFF_DOMAIN = re.compile(
    r"교통사고|암\s*환자|코로나|질병|환자|관리비|난방비|등록금|월급|임금|소득|집값|매매가|전세가|분양가|"
    r"범죄|자살|목숨을 끊|"
    r"흡연|담배|음주|의사가|의사 수|병원|병상|빈집|학업중단|진학률|"
    r"(?<!등)(?<!중)(?<!대)(?<!원)(?<!재)학생\s*수|(?<!등)(?<!중)(?<!대)(?<!원)(?<!재)학생이 몇|"
    r"학급|한 반에"
)


CAND_VALUES = 12
CAND_ITEMS = 8
CAND_SAID = 8
ANSWERED_BY = "_llm"


def said_score(name: str, question_n: str) -> int:
    """이름의 낱말이 질문에 나온 글자 수. 낱말 전체이거나 세 글자 이상 겹칠 때만 센다
    ('전철지하철'과 '지하철로'는 3)"""
    total = 0
    for word in re.findall(r"[0-9A-Za-z가-힣]+", name or ""):
        shared = next(
            (
                n
                for n in range(len(word), 1, -1)
                if any(word[i : i + n] in question_n for i in range(len(word) - n + 1))
            ),
            0,
        )
        if shared == len(word) or shared >= 3:
            total += shared
    return total


def shown_names(names: list[str], limit: int, question: str = "") -> str:
    """앞의 limit개와, 그 뒤에서 질문에 나온 말이 든 이름. 나머지는 수만 적는다"""
    shown = names[:limit]
    if question_n := search.norm(question):
        rest = [(said_score(n, question_n), n) for n in names[limit:]]
        best = sorted((r for r in rest if r[0]), key=lambda r: -r[0])[:CAND_SAID]
        keep = {n for _, n in best}
        shown += [n for n in names[limit:] if n in keep]
    text = ", ".join(shown)
    return f"{text} 외 {len(names) - len(shown)}개" if len(names) > len(shown) else text


def class_values_text(c: dict[str, Any], question: str = "") -> str:
    return shown_names(c.get("values") or c.get("sample_values") or [], CAND_VALUES, question)


def cand_text(t: dict[str, Any], i: int, question: str = "") -> str:
    cls = "; ".join(
        f"{c['name']}({class_values_text(c, question)})" for c in (t["classifications"] or [])[:4]
    )
    items = shown_names([x["name"] for x in t["items"] or []], CAND_ITEMS, question)
    return (
        f"[{i}] tbl_id={t['tbl_id']} | {t['table_name']} | 조사: {t['survey_name']} | "
        f"수록: {t['period']} | "
        f"지역 단위: {', '.join(t['region_levels'] or []) or '전국'} | 분류: {cls} | 항목: {items}"
    )


def parse(raw: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", re.sub(r"```(?:json)?", "", raw), re.S)
    if not m:
        return None
    try:
        o = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return o if isinstance(o, dict) else None


def norm_pick(parsed: dict[str, Any] | None, cands: list[str]) -> str | None:
    if not parsed:
        return "__unknown__"
    s = str(parsed.get("pick") or "").strip()
    if s.lower() in ("", "null", "none"):
        return None
    for c in cands:
        if c in s:
            return c
    return "__unknown__"


def pick_mode(answered: str | None = None) -> str:
    llm = answered or search_llm.provider()
    return get_settings().llm_pick_mode or ("pick_decided" if llm == "gemma" else "filter")


@llm_calls.staged("llm_pick")
async def _ask(question: str, cands: list[dict[str, Any]]) -> dict[str, Any] | None:
    user = f"질문: {question}\n\n후보:\n" + "\n".join(
        cand_text(t, i + 1, question) for i, t in enumerate(cands)
    )
    ids = [t["tbl_id"] for t in cands]

    schema = {
        "type": "object",
        "properties": {
            "pick": {"type": "string", "enum": [*ids, "none"]},
            "match": {"type": "string", "enum": ["exact", "partial", "none"]},
            "item": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["pick", "match", "item", "reason"],
    }
    result, llm = await search_llm.ask_json(
        MODEL, lambda llm: SYSTEM_GEMMA if llm == "gemma" else SYSTEM, user, schema, 300
    )
    parsed = parse(result.content)
    if parsed is not None:
        parsed[ANSWERED_BY] = llm
    return parsed


WORD_CHECKS = ("item", "class", "target")


def trust_exact(out: dict[str, Any]) -> dict[str, Any]:
    if out.get("status") != "partial_match" or out.get("notes"):
        return out
    pick = out.get("llm_pick") or {}
    table = out.get("table") or {}
    if (pick.get("raw") or {}).get("match") != "exact" or pick.get("pick") != table.get("tbl_id"):
        return out
    failed = out.get("failed") or []
    if not failed or any(k.split(":")[0] not in WORD_CHECKS for k in failed):
        return out
    checks = {k: v for k, v in (table.get("checks") or {}).items() if k not in failed}
    return {
        **out,
        "status": "ok",
        "reason": None,
        "failed": [],
        "llm_confirmed": failed,
        "table": {**table, "checks": checks},
    }


# 검토를 건너뛰는 1위 · 2위 점수 차 (ANSWER_JUDGE=true 일 때만): 검색 상태 ok + 1위 조건 모두 ✔
# + 차 0.15 이상이면 검토를 건너뛴다. 건너뛴 표는 검토가 '모두 충족'으로 본 것처럼 다룬다
SURE_GAP = 0.15
SURE_SKIP = "조건이 모두 맞고 2위와 점수 차가 커 검토를 건너뜀"


def sure_first(result: dict[str, Any], cands: list[dict[str, Any]]) -> bool:
    """검토 없이 1위 표를 그대로 써도 되는가: 검색이 표를 정했고(ok), 그 표가 후보 1위 패밀리이며,
    확인한 조건이 모두 ✔이고, 2위(다른 패밀리)와 점수 차가 SURE_GAP 이상"""
    if result.get("status") != "ok" or not cands:
        return False
    if (result.get("table") or {}).get("family_id") != cands[0]["family_id"]:
        return False
    scored = {c["tbl_id"]: c for c in result.get("candidates") or []}
    first = scored.get(cands[0]["tbl_id"]) or {}
    checks = first.get("checks") or {}
    if first.get("score") is None or not checks or not all(checks.values()):
        return False
    if len(cands) == 1:
        return True
    second = (scored.get(cands[1]["tbl_id"]) or {}).get("score")
    return second is not None and first["score"] - second >= SURE_GAP


def review_candidates(
    result: dict[str, Any], by: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    cands: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in result.get("candidates") or []:
        t = by.get(c["tbl_id"])
        if t is None or t["family_id"] in seen:
            continue
        seen.add(t["family_id"])
        cands.append(t)
        if len(cands) >= TOP_K:
            break
    return cands


TOGETHER_MAX = 2
SIBLING_NAME_SIM = 0.75


def siblings(picked: dict[str, Any], cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.services.retrieval import search as se

    return [
        c
        for c in cands
        if c["family_id"] != picked["family_id"]
        and c["survey_name"] == picked["survey_name"]
        and se.name_similarity(picked["name_n"], c["name_n"]) >= SIBLING_NAME_SIM
        and picked["name_n"] not in c["name_n"]
        and c["name_n"] not in picked["name_n"]
    ]


@llm_calls.staged("together")
async def _ask_together(
    question: str, picked: dict[str, Any], others: list[dict[str, Any]]
) -> list[str]:
    user = (
        f"질문: {question}\n\n고른 표:\n"
        + cand_text(picked, 0, question).replace("[0]", "[고른 표]", 1)
        + "\n\n다른 후보:\n"
        + "\n".join(cand_text(t, i + 1, question) for i, t in enumerate(others))
    )
    ids = [t["tbl_id"] for t in others]
    schema = {
        "type": "object",
        "required": ["also"],
        "properties": {
            "also": {
                "type": "array",
                "maxItems": TOGETHER_MAX,
                "items": {
                    "type": "object",
                    "required": ["tbl_id", "kind", "note"],
                    "properties": {
                        "tbl_id": {"type": "string", "enum": ids},
                        "kind": {"type": "string", "enum": ["together"]},
                        "note": {"type": "string"},
                    },
                },
            }
        },
    }
    messages = [{"role": "system", "content": TOGETHER_SYSTEM}, {"role": "user", "content": user}]
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        MODEL,
        messages,
        thinking={"effort": "none"},
        maxCompletionTokens=250,
        temperature=0,
        responseFormat={"type": "json", "schema": schema},
    )
    also = (parse(result.content) or {}).get("also") or []
    picked_ids = [a.get("tbl_id") for a in also if isinstance(a, dict)]
    return [i for i in dict.fromkeys(picked_ids) if i in ids][:TOGETHER_MAX]


async def with_together(
    question: str, out: dict[str, Any], tables: list[dict[str, Any]]
) -> dict[str, Any]:
    pick = out.get("llm_pick") or {}
    tbl_id = (out.get("table") or {}).get("tbl_id")
    if (
        not get_settings().llm_pick_together
        or out.get("status") not in ("ok", "partial_match")
        or pick.get("llm") != "gemma"
        or not tbl_id
    ):
        return out
    by = {t["tbl_id"]: t for t in tables}
    if tbl_id not in by:
        return out
    near = siblings(by[tbl_id], review_candidates(out, by))
    if not near:
        return out
    start = time.perf_counter()
    try:
        together = await _ask_together(question, by[tbl_id], near)
    except Exception as e:
        logger.warning("함께 볼 표 찾기 실패 → 고른 표만 안내: %s: %s", type(e).__name__, e)
        pick["together"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        return out
    pick["together"] = {"asked": [t["tbl_id"] for t in near], "picked": together}
    pick["together"]["ms"] = round((time.perf_counter() - start) * 1000)
    return {**out, "together": together} if together else out


# 검토가 '주제 없음'이라 해도 이 사유면 주제는 맞고 조건 일부만 다르다
CONDITION_CODES = frozenset({"partial_match", "no_region_level", "band_mismatch"})


async def _condition_only(question: str, parsed: dict[str, Any] | None) -> str | None:
    """검토가 후보 표를 '주제 없음'(none)으로 본 이유가 조건 일부만 다른 것이면 그 사유 코드
    ('장애인 가구 수 표가 있으나 시군구 단위 집계가 없음' → no_region_level). 아니면 None"""
    reason = str((parsed or {}).get("reason") or "").strip()
    if not reason:
        return None
    from app.services.review import refusal

    picked = await refusal.classify(question, reason)
    code = (picked or {}).get("code")
    return code if code in CONDITION_CODES else None


def drops_target(
    slots: dict[str, Any], current: dict[str, Any] | None, picked: dict[str, Any]
) -> bool:
    """검색이 고른 표에는 질문에서 말한 대상이 있는데 검토가 고른 표에는 없는가
    ('기타 외국인' → 외국인 전체를 센 표). 목록의 분류 값은 일부뿐이라 표의 칸도 본다"""
    from app.services.table_binding import dynamic_indicator as di

    target = search.norm(slots.get("target") or "")
    if not current or not target or target not in search.norm(slots.get("question") or ""):
        return False
    if not search.check(current, slots).get("target") or search.check(picked, slots).get("target"):
        return False
    cells = (n for d in di.schema(picked["tbl_id"])[0] for n in d.codes.values())
    return not any(target in search.norm(n) for n in cells)


async def review(
    question: str, result: dict[str, Any], tables: list[dict[str, Any]], trace: dict[str, Any]
) -> dict[str, Any]:
    out = trust_exact(await _review(question, result, tables, trace))
    return await with_together(question, out, tables)


async def _review(
    question: str, result: dict[str, Any], tables: list[dict[str, Any]], trace: dict[str, Any]
) -> dict[str, Any]:
    if not get_settings().llm_pick:
        return result
    if result.get("status") not in ("ok", "partial_match", "ambiguous", "clarify"):
        return result
    by = {t["tbl_id"]: t for t in tables}
    cands = review_candidates(result, by)
    cand_ids = [t["tbl_id"] for t in cands]
    if not cands:
        return result
    if (m := OFF_DOMAIN.search(question)) and not any(
        search.norm(m.group(0)) in (t["name_n"] + t["meta_n"] + t["path_n"]) for t in cands
    ):
        trace["llm_pick"] = {"off_domain": m.group(0)}
        return {
            **result,
            "status": "out_of_scope",
            "reason": f"'{m.group(0)}'은 인구 통계 범위 밖입니다",
            "llm_pick": trace["llm_pick"],
        }
    if get_settings().answer_judge and sure_first(result, cands):
        trace["llm_pick"] = {"raw": {"match": "exact"}, "pick": cand_ids[0], "skipped": SURE_SKIP}
        return {**result, "llm_pick": trace["llm_pick"]}
    start = time.perf_counter()
    try:
        parsed = await _ask(question, cands)
    except Exception as e:
        logger.warning("LLM 검토 실패 → 검색 결과 그대로: %s: %s", type(e).__name__, e)
        trace["llm_pick"] = {"error": f"{type(e).__name__}: {e}"}
        return result
    answered = parsed.pop(ANSWERED_BY, None) if parsed else None
    pick = norm_pick(parsed, cand_ids)
    trace["llm_pick"] = {
        "raw": parsed,
        "pick": pick,
        "ms": round((time.perf_counter() - start) * 1000),
    }
    if answered:
        trace["llm_pick"]["llm"] = answered
    match = (parsed or {}).get("match")
    answerable = match != "none" if match else bool((parsed or {}).get("answerable", True))
    if pick is None or (pick != "__unknown__" and not answerable):
        if kept := await _condition_only(question, parsed):
            # '주제 없음'이라 했지만 이유는 조건 일부(지역 단위 · 구간 · 조건)만 다른 것이다: 범위
            # 밖으로 끝내지 않고 검색 결과를 계산으로 넘긴다 (지역 대안 · 구간 대안이 이어받는다)
            trace["llm_pick"]["kept"] = kept
            return {**result, "llm_pick": trace["llm_pick"]}
        return {
            **result,
            "status": "out_of_scope",
            "reason": "검토 결과 후보 통계표가 질문의 주제를 다루지 않습니다"
            + (f" ({parsed.get('reason')})" if parsed and parsed.get("reason") else ""),
            "llm_pick": trace["llm_pick"],
        }
    if pick == "__unknown__":
        return {**result, "llm_pick": trace["llm_pick"]}
    from app.services.retrieval import search as se

    mode = pick_mode(answered)
    undecided = result["status"] == "clarify"
    if mode == "pick_decided":
        mode = "filter" if undecided else "pick"
    if result["status"] == "ambiguous" and result.get("reason") == se.REGION_ASK:
        mode = "filter"
    if mode == "filter" or (mode == "resolve" and not undecided):
        return {**result, "llm_pick": trace["llm_pick"]}
    picked = by[pick]
    current = (result.get("family") or {}).get("family_id") or (result.get("table") or {}).get(
        "family_id"
    )
    if picked["family_id"] == current and not undecided:
        return {**result, "llm_pick": trace["llm_pick"]}
    slots = dict(result["slots"])
    if drops_target(slots, by.get((result.get("table") or {}).get("tbl_id")), picked):
        return {**result, "llm_pick": {**trace["llm_pick"], "ignored": "물은 대상이 없는 표"}}
    if not undecided and search.unasked_area(picked, slots):
        return {**result, "llm_pick": {**trace["llm_pick"], "ignored": "묻지 않은 지역의 표"}}
    if undecided:
        from app.services.retrieval import synonyms

        said = se.norm(synonyms.keyword_text(f"{question} {slots.get('target') or ''}"))
        target = picked.get("target") or "전체"
        if target != "전체" and se.norm(target) not in said:
            return {**result, "llm_pick": {**trace["llm_pick"], "ignored": "질문에 없는 대상"}}
        slots["tbl_id"] = pick
    redone = se.resolve(tables, slots, picked["family_id"], allow_clarify=not undecided)
    redone["candidates"] = result.get("candidates", [])
    redone["other_families"] = result.get("other_families", [])
    redone["llm_pick"] = trace["llm_pick"]
    return redone
