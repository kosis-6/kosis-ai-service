"""인사이트 보고서 (통합판 exp/integrated-1206): 사용자가 원하는 모양으로 엮는 인사이트

  1. 칸 모으기 · 인사이트 후보 계산 (코드, services/insights) — 숫자와 문장은 여기서만
  2. 구성 (Sonnet, 못 쓰면 Qwen): 사용자의 요청(request)대로 제목 · 블록(문단 · 목록 · 인사이트)을
     짠다. 인사이트마다 '무슨 뜻인지'(headline)를 숫자 없이 쓰고,
     숫자 근거는 코드가 후보 문장으로 붙인다
  3. 검사 (코드): 숫자 · 금지 표현 · 없는 id. 걸리면 이유를 붙여 한 번 다시, 그래도면 코드 정리

v2 (12/07): 틀을 정해 두지 않는다 — 고쳐 달라는 말(초점 · 순서 · 길이 · 빼기 · 제목)은 앞 보고서
(previous)와 함께 다시 짠다. 의견 · 원인 · 전망은 어떤 요청에도 쓰지 않는다.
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
PICK_MAX = 8
FALLBACK_PICKS = 6
DEFAULT_TITLE = "대화에서 조회한 통계 정리"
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
    "인사이트의 숫자 근거는 조회 결과로 코드가 계산했습니다. 서로 다른 통계표의 값은 작성 기관 ·"
    " 기준이 다를 수 있습니다.",
]
BLOCK_TYPES = ("heading", "text", "list", "insight")


def _refs(x: object) -> list[str]:
    return [r for r in x if isinstance(r, str)] if isinstance(x, list) else []


def _block(b: object) -> dict | None:
    """블록 하나 모양 맞추기 (잘못된 블록은 버린다)"""
    if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
        return None
    kind = b["type"]
    if kind == "insight":
        if not isinstance(b.get("id"), str):
            return None
        return {"type": "insight", "id": b["id"], "headline": str(b.get("headline") or "")}
    if kind == "list":
        items = []
        for it in b.get("items") if isinstance(b.get("items"), list) else []:
            if isinstance(it, str):
                it = {"text": it}
            if isinstance(it, dict) and isinstance(it.get("text"), str) and it["text"].strip():
                items.append({"text": it["text"], "refs": _refs(it.get("refs"))})
        return {"type": "list", "items": items} if items else None
    text_ = b.get("text")
    if not isinstance(text_, str) or not text_.strip():
        return None
    out = {"type": kind, "text": text_}
    if kind == "text":
        out["refs"] = _refs(b.get("refs"))
    return out


def shape(got: object) -> dict:
    """LLM 출력 모양 맞추기 (Sonnet 은 스키마가 강제되지 않는다). 빠진 칸은 빈 값으로"""
    got = got if isinstance(got, dict) else {}
    blocks = (
        [b for b in map(_block, got.get("blocks") or []) if b]
        if isinstance(got.get("blocks"), list)
        else []
    )
    missing = got.get("missing") if isinstance(got.get("missing"), list) else []
    return {
        "title": str(got.get("title") or ""),
        "blocks": blocks,
        "missing": [str(m) for m in missing if isinstance(m, (str, int, float))],
        "notice": str(got.get("notice") or ""),
    }


def _picked(out: dict) -> list[str]:
    return [b["id"] for b in out["blocks"] if b["type"] == "insight"]


def _texts(out: dict, request: str) -> list[str]:
    # 제목이 사용자가 한 말 그대로면 검사하지 않는다 ('필요' · '영향'이 들어 있을 수 있다)
    title = out["title"].strip()
    lines = [] if title and title in request else [title]
    for b in out["blocks"]:
        if b["type"] in ("heading", "text"):
            lines.append(b["text"])
        elif b["type"] == "insight":
            lines.append(b["headline"])
        else:
            lines += [it["text"] for it in b["items"]]
    return lines + out["missing"] + [out["notice"]]


def check(out: dict, cands: dict[str, dict], allowed: str, request: str = "") -> list[str]:
    """LLM 출력(shape 를 거친 것)의 문제 (없으면 빈 목록)

    allowed: 숫자를 써도 되는 글 (요청 · 질문)
    """
    problems = []
    picked = _picked(out)
    if not picked:
        problems.append("insight 블록이 없습니다. 후보에서 하나 이상 고르세요.")
    if len(picked) > PICK_MAX:
        problems.append(f"insight 블록이 {len(picked)}개입니다. {PICK_MAX}개까지만 싣습니다.")
    if dup := sorted({i for i in picked if picked.count(i) > 1}):
        problems.append(f"같은 후보 {dup} 를 두 번 실었습니다.")
    if bad := [i for i in picked if i not in cands]:
        problems.append(f"candidates 에 없는 id {bad} 를 골랐습니다.")
    if not out["title"].strip():
        problems.append("title 이 비었습니다.")
    if empty := [b["id"] for b in out["blocks"] if b["type"] == "insight" and not b["headline"]]:
        problems.append(f"insight {empty} 의 headline 이 비었습니다. 무슨 뜻인지 한 문장으로.")
    for b in out["blocks"]:
        lines = b["items"] if b["type"] == "list" else [b] if b["type"] == "text" else []
        for x in lines:
            if stray := [r for r in x["refs"] if r not in picked]:
                problems.append(f"refs {stray} 는 보고서에 실은 insight 가 아닙니다.")
    ok_numbers = set(NUMBER.findall(allowed))  # 요청 · 질문에 있는 숫자 그대로만 (부분 일치 아님)
    for text_ in _texts(out, request):
        if nums := [n for n in NUMBER.findall(text_) if n not in ok_numbers]:
            problems.append(
                f"숫자 {nums} 를 썼습니다 ('{text_[:40]}'). 숫자는 후보 문장에만 있습니다."
            )
        if words := [w for w in BANNED if w in text_]:
            problems.append(f"쓰지 않는 표현 {words} ('{text_[:40]}').")
    return problems


def _fallback(cands: list[dict], previous: dict | None) -> dict:
    """LLM 을 못 쓰거나 두 번 다 검사에 걸림: 앞 보고서가 있으면 그대로, 없으면 점수 순 후보"""
    if previous and previous.get("blocks"):
        return {
            "title": previous.get("title") or DEFAULT_TITLE,
            "blocks": previous["blocks"],
            "missing": previous.get("missing") or [],
            "notice": "",
        }
    return {
        "title": DEFAULT_TITLE,
        "blocks": [
            {"type": "insight", "id": c["id"], "headline": ""} for c in cands[:FALLBACK_PICKS]
        ],
        "missing": [],
        "notice": "",
    }


async def _ask(system: str, user: str) -> tuple[dict, str]:
    if llm._claude_ready():  # noqa: SLF001
        try:
            text_ = await llm._call_claude(system, user, prompt.SCHEMA, "low", MAX_TOKENS)  # noqa: SLF001
            return llm.parse_json(text_), MODEL
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · JSON 아님 모두 Qwen 으로
            logger.warning("인사이트 보고서 Sonnet 실패 → Qwen: %s", e)
    res = await llm.chat_json(system, user, prompt.SCHEMA, max_tokens=MAX_TOKENS)
    return res.data, f"{res.model} (Sonnet 못 씀)"


def _data_tables(lookups: list[dict]) -> list[dict]:
    """부록 근거 자료: 결과(지표) 이름 · 칸. 질문 문구는 싣지 않는다"""
    out = []
    for lk in lookups:
        for r in lk.get("results") or []:
            out.append(
                {
                    "lookup": lk.get("id"),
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


def previous_view(content: dict | None) -> dict | None:
    """앞 보고서를 LLM 에 보여 줄 모양 (고쳐 달라는 요청에서 무엇을 고칠지 알도록).
    v2 보고서(blocks)만. 인사이트에는 순번(n)을 붙여 '2번 인사이트'를 찾게 한다"""
    if not content or content.get("kind") != "insight" or not content.get("blocks"):
        return None
    blocks = []
    for b in content["blocks"]:
        if b.get("type") == "insight":
            blocks.append(
                {
                    "type": "insight",
                    "n": b.get("n"),
                    "id": b.get("id"),
                    "headline": b.get("headline"),
                }
            )
        elif b.get("type") == "list":
            blocks.append({"type": "list", "items": b.get("items") or []})
        else:
            blocks.append({k: b.get(k) for k in ("type", "text", "refs") if k in b})
    return {
        "title": content.get("title"),
        "blocks": blocks,
        "missing": content.get("missing") or [],
    }


def _resolve(out: dict, by_id: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """LLM 블록 → 화면 블록. insight 에 순번 · 숫자 근거(statement) · 칸 refs 를 코드가 붙인다"""
    blocks, found, seen = [], [], set()
    for b in out["blocks"]:
        if b["type"] != "insight":
            blocks.append(b)
            continue
        c = by_id.get(b["id"])
        if c is None or b["id"] in seen or len(found) >= PICK_MAX:
            continue
        seen.add(b["id"])
        item = {
            "type": "insight",
            "n": len(found) + 1,
            "id": b["id"],
            "kind": c["kind"],
            "headline": b["headline"],
            "statement": c["statement"],
            "refs": c["refs"],
        }
        blocks.append(item)
        found.append(item)
    # 실리지 않은 인사이트를 가리키는 refs 는 버린다 (앞 보고서를 그대로 쓴 경우 등)
    for b in blocks:
        for x in b["items"] if b["type"] == "list" else [b] if b["type"] == "text" else []:
            x["refs"] = [r for r in x["refs"] if r in seen]
    return blocks, found


def body_length(content: dict) -> int:
    """보고서 글 길이 (줄여 달라는 요청이 실제로 줄었는지 볼 때)"""
    n = len(content.get("title") or "")
    for b in content.get("blocks") or []:
        n += len(b.get("text") or "") + len(b.get("headline") or "") + len(b.get("statement") or "")
        n += sum(len(x.get("text") or "") for x in b.get("items") or [])
    return n


async def write(
    lookups: list[dict[str, Any]],
    questions: list[str],
    request: str | None = None,
    previous: dict | None = None,
) -> dict[str, Any]:
    """보고서 content. lookups: 통합판 query_statistics 관찰(엔진 result 모양 + id · 칸 ref)

    request: 사용자가 원하는 보고서 (주제 · 초점 · 고칠 점). previous: 앞 보고서 content (고칠 때)
    """
    facts = insights.facts_of(lookups)
    all_cands = insights.candidates(facts)
    if not all_cands:
        raise ValueError("담긴 답에서 수치를 찾지 못해 보고서를 만들지 못했습니다")
    shown = all_cands[:MAX_CANDIDATES]
    by_id = {c["id"]: c for c in shown}
    request = " ".join((request or "").split())
    before = previous_view(previous)
    allowed = " ".join([request, *questions])
    user = json.dumps(
        {
            "request": request or None,
            "previous": before,
            "questions": questions,
            "candidates": [
                {"id": c["id"], "kind": c["kind"], "statement": c["statement"]} for c in shown
            ],
        },
        ensure_ascii=False,
    )
    asked = user
    out, how, warnings = None, "fallback", []
    for attempt in range(2):
        try:
            got, how = await _ask(prompt.SYSTEM, asked)
        except Exception as e:  # noqa: BLE001
            logger.warning("인사이트 보고서 LLM 실패: %s", e)
            warnings.append("자동 구성을 만들지 못해 계산된 비교 결과를 그대로 실었습니다.")
            break
        got = shape(got)
        problems = check(got, by_id, allowed, request)
        if not problems:
            out = got
            break
        logger.info("인사이트 보고서 검사 %d회차: %s", attempt + 1, problems)
        asked = (
            user
            + "\n\n## 앞의 출력\n"
            + json.dumps(got, ensure_ascii=False)
            + "\n\n"
            + prompt.RETRY.format(problems="\n".join(f"- {p}" for p in problems))
        )
    else:
        warnings.append("자동 구성이 검사를 통과하지 못해 계산된 비교 결과를 그대로 실었습니다.")
    if out is None:
        out, how = _fallback(shown, before), "fallback"
    blocks, found = _resolve(out, by_id)
    if not found:  # 앞 보고서의 후보 id 가 이번 후보와 맞지 않음 등
        blocks, found = _resolve(_fallback(shown, None), by_id)
    first_text = next((b["text"] for b in blocks if b["type"] == "text"), None)
    sources = list(dict.fromkeys(s for lk in lookups for s in lk.get("sources") or []))
    return {
        "kind": "insight",
        "version": 2,
        "title": out["title"] or DEFAULT_TITLE,
        "request": request or None,
        "blocks": blocks,
        "insights": found,
        # 보고서 에이전트 · 답 글이 읽는 요약 (첫 문단, 없으면 인사이트 뜻)
        "summary": [{"text": first_text}]
        if first_text
        else [{"text": i["headline"] or i["statement"]} for i in found[:3]],
        "missing": out["missing"],
        "notice": out["notice"] or None,
        "data": _data_tables(lookups),
        "sources": sources,
        "limits": LIMITS,
        "candidates_total": len(all_cands),
        "generated_by": how,
        "warnings": warnings,
    }
