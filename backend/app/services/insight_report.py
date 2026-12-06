"""인사이트 보고서 (통합판 exp/integrated-1206): 주제 → 인사이트(근거) → 정리

  1. 칸 모으기 · 인사이트 후보 계산 (코드, services/insights) — 숫자와 문장은 여기서만
  2. 주제 · 고르기 · 정리 (Sonnet, 못 쓰면 Qwen) — 숫자 없이 후보 id 만 고르고 잇는다
  3. 검사 (코드): 숫자 · 금지 표현 · 없는 id. 걸리면 이유를 붙여 한 번 다시, 그래도면 코드 정리

의견 · 원인 · 전망은 쓰지 않는다. 주제가 판단 · 주장(claim)일 때만 뒷받침 · 반대 인사이트를 나눈다.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from app.askflow import llm
from app.prompts import insight_report as prompt
from app.services import insights

logger = logging.getLogger(__name__)

MODEL = os.environ.get("ASKFLOW_CLAUDE_MODEL") or llm.CLAUDE_MODEL
MAX_TOKENS = 3000
MAX_CANDIDATES = 40  # LLM 에 보여 줄 후보 수 (점수 순)
PICK_MIN, PICK_MAX = 3, 6
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
BANNED = (
    "때문",
    "원인",
    "영향",
    "예상",
    "전망",
    "될 것",
    "필요",
    "대비해",
    "마련",
    "해야",
    "크게",
    "급격",
    "상당",
    "심각",
)
LIMITS = [
    "이 보고서는 대화에서 조회한 통계 값끼리의 비교만 정리하며, 값이 달라진 원인은 판단하지"
    " 않습니다.",
    "인사이트 문장의 숫자는 조회 결과로 코드가 계산했습니다. 서로 다른 통계표의 값은 작성 기관 ·"
    " 기준이 다를 수 있습니다.",
]


def _lines(x: object) -> list[dict]:
    """정리 문장 목록 모양 맞추기: [{text, refs}] (문자열 하나 · 잘못된 칸은 버린다)"""
    out = []
    for item in x if isinstance(x, list) else []:
        if isinstance(item, str):
            item = {"text": item, "refs": []}
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            refs = item.get("refs")
            refs = [r for r in refs if isinstance(r, str)] if isinstance(refs, list) else []
            out.append({"text": item["text"], "refs": refs})
    return out


def shape(got: object) -> dict:
    """LLM 출력 모양 맞추기 (Sonnet 은 스키마가 강제되지 않는다). 빠진 칸은 빈 값으로"""
    got = got if isinstance(got, dict) else {}
    picked = []
    for p in got.get("picked") if isinstance(got.get("picked"), list) else []:
        if isinstance(p, str):
            p = {"id": p, "why": ""}
        if isinstance(p, dict) and isinstance(p.get("id"), str):
            picked.append({"id": p["id"], "why": str(p.get("why") or "")})
    w = got.get("wrapup") if isinstance(got.get("wrapup"), dict) else {}
    missing = w.get("missing") if isinstance(w.get("missing"), list) else []
    return {
        "topic": str(got.get("topic") or ""),
        "topic_kind": "claim" if got.get("topic_kind") == "claim" else "question",
        "intro": str(got.get("intro") or ""),
        "picked": picked,
        "wrapup": {
            "summary": _lines(w.get("summary")),
            "supports": _lines(w.get("supports")),
            "against": _lines(w.get("against")),
            "missing": [str(m) for m in missing if isinstance(m, (str, int, float))],
        },
    }


def _texts(out: dict, topic_given: bool) -> list[str]:
    w = out["wrapup"]
    # 사용자가 준 주제는 검사하지 않는다 (그 말 그대로 싣는다: '필요' · '영향'이 들어 있을 수 있다)
    lines = ([] if topic_given else [out["topic"]]) + [out["intro"]]
    lines += [p["why"] for p in out["picked"]]
    for key in ("summary", "supports", "against"):
        lines += [x["text"] for x in w[key]]
    return lines + w["missing"]


def check(out: dict, cands: dict[str, dict], allowed: str, topic_given: bool = False) -> list[str]:
    """LLM 출력(shape 를 거친 것)의 문제 (없으면 빈 목록)

    allowed: 숫자를 써도 되는 글 (주제 · 질문)
    """
    problems = []
    picked = [p["id"] for p in out["picked"]]
    if not picked:
        problems.append("picked 가 비었습니다. 후보에서 3~6개를 고르세요.")
    if len(picked) > PICK_MAX:
        problems.append(f"picked 를 {len(picked)}개 골랐습니다. {PICK_MAX}개까지만 고르세요.")
    if dup := sorted({i for i in picked if picked.count(i) > 1}):
        problems.append(f"picked 에 같은 id {dup} 가 두 번 있습니다.")
    if bad := [i for i in picked if i not in cands]:
        problems.append(f"candidates 에 없는 id {bad} 를 골랐습니다.")
    if not topic_given and not out["topic"].strip():
        problems.append("topic 이 비었습니다.")
    w = out["wrapup"]
    for key in ("summary", "supports", "against"):
        for x in w[key]:
            if stray := [r for r in x["refs"] if r not in picked]:
                problems.append(f"{key} 의 refs {stray} 는 picked 에 없습니다.")
    if out["topic_kind"] != "claim" and (w["supports"] or w["against"]):
        problems.append("topic_kind 가 question 이면 supports · against 는 빈 목록입니다.")
    ok_numbers = set(NUMBER.findall(allowed))  # 주제 · 질문에 있는 숫자 그대로만 (부분 일치 아님)
    for text in _texts(out, topic_given):
        if nums := [n for n in NUMBER.findall(text) if n not in ok_numbers]:
            problems.append(
                f"숫자 {nums} 를 썼습니다 ('{text[:40]}'). 숫자는 후보 문장에만 있습니다."
            )
        if words := [b for b in BANNED if b in text]:
            problems.append(f"쓰지 않는 표현 {words} ('{text[:40]}').")
    return problems


def _fallback(topic: str | None, cands: list[dict]) -> dict:
    """LLM 을 못 쓰거나 두 번 다 검사에 걸림: 점수 순 후보로 코드가 정리한다"""
    picked = cands[:PICK_MAX]
    return {
        "topic": topic or "대화에서 조회한 통계 정리",
        "topic_kind": "question",
        "intro": "대화에서 조회한 통계에서 코드가 계산한 비교 결과를 정리했습니다.",
        "picked": [{"id": c["id"], "why": ""} for c in picked],
        "wrapup": {"summary": [], "supports": [], "against": [], "missing": []},
    }


async def _ask(system: str, user: str) -> tuple[dict, str]:
    if llm._claude_ready():  # noqa: SLF001
        try:
            text = await llm._call_claude(system, user, prompt.SCHEMA, "low", MAX_TOKENS)  # noqa: SLF001
            return llm.parse_json(text), MODEL
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · JSON 아님 모두 Qwen 으로
            logger.warning("인사이트 보고서 Sonnet 실패 → Qwen: %s", e)
    res = await llm.chat_json(system, user, prompt.SCHEMA, max_tokens=MAX_TOKENS)
    return res.data, f"{res.model} (Sonnet 못 씀)"


def _data_tables(lookups: list[dict]) -> list[dict]:
    """보고서 끝의 근거 자료: 조회마다 질문 · 결과 이름 · 칸"""
    out = []
    for lk in lookups:
        for r in lk.get("results") or []:
            out.append(
                {
                    "lookup": lk.get("id"),
                    "question": lk.get("restated") or lk.get("input"),
                    "label": r.get("label"),
                    "unit": r.get("unit"),
                    "cells": [
                        {"ref": c.get("ref"), "where": c.get("where"), "text": c.get("text")}
                        for c in r.get("cells") or []
                    ],
                    "more": r.get("more") or 0,
                }
            )
    return out


async def write(
    lookups: list[dict[str, Any]],
    questions: list[str],
    topic: str | None = None,
) -> dict[str, Any]:
    """보고서 content. lookups: 통합판 query_statistics 관찰(엔진 result 모양 + id · 칸 ref)

    topic: 사용자가 말한 주제 (없으면 LLM 이 제안)
    """
    facts = insights.facts_of(lookups)
    all_cands = insights.candidates(facts)
    if not all_cands:
        raise ValueError("담긴 답에서 수치를 찾지 못해 보고서를 만들지 못했습니다")
    shown = all_cands[:MAX_CANDIDATES]
    by_id = {c["id"]: c for c in shown}
    allowed = " ".join([topic or "", *questions])
    user = json.dumps(
        {
            "topic_given": topic,
            "questions": questions,
            "candidates": [
                {"id": c["id"], "kind": c["kind"], "statement": c["statement"]} for c in shown
            ],
        },
        ensure_ascii=False,
    )
    messages_user = user
    out, how, warnings = None, "fallback", []
    for attempt in range(2):
        try:
            got, how = await _ask(prompt.SYSTEM, messages_user)
        except Exception as e:  # noqa: BLE001
            logger.warning("인사이트 보고서 LLM 실패: %s", e)
            warnings.append("자동 정리를 만들지 못해 계산된 비교 결과를 점수 순으로 실었습니다.")
            break
        got = shape(got)
        problems = check(got, by_id, allowed, topic_given=bool(topic))
        if not problems:
            out = got
            break
        logger.info("인사이트 보고서 검사 %d회차: %s", attempt + 1, problems)
        messages_user = (
            user
            + "\n\n## 앞의 출력\n"
            + json.dumps(got, ensure_ascii=False)
            + "\n\n"
            + prompt.RETRY.format(problems="\n".join(f"- {p}" for p in problems))
        )
    else:
        warnings.append(
            "자동 정리가 검사를 통과하지 못해 계산된 비교 결과를 점수 순으로 실었습니다."
        )
    if out is None:
        out, how = _fallback(topic, shown), "fallback"
    if topic:  # 사용자가 말한 주제는 그대로
        out["topic"] = topic
    picked = list({p["id"]: p for p in out["picked"] if p["id"] in by_id}.values())[:PICK_MAX]
    w = out["wrapup"]
    claim = out["topic_kind"] == "claim"
    sources = list(dict.fromkeys(s for lk in lookups for s in lk.get("sources") or []))
    return {
        "kind": "insight",
        "topic": out["topic"],
        "topic_from": "user" if topic else "suggested",
        "topic_kind": "claim" if claim else "question",
        "intro": out.get("intro") or "",
        "insights": [
            {
                "id": p["id"],
                "kind": by_id[p["id"]]["kind"],
                "statement": by_id[p["id"]]["statement"],
                "why": p.get("why") or "",
                "refs": by_id[p["id"]]["refs"],
            }
            for p in picked
        ],
        "wrapup": {
            "summary": w.get("summary") or [],
            "supports": (w.get("supports") or []) if claim else [],
            "against": (w.get("against") or []) if claim else [],
            "missing": w.get("missing") or [],
        },
        "questions": questions,
        "data": _data_tables(lookups),
        "sources": sources,
        "limits": LIMITS,
        "candidates_total": len(all_cands),
        "generated_by": how,
        "warnings": warnings,
    }
