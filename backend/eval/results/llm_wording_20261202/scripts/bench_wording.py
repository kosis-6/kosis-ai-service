"""같은 템플릿 문장을 여러 LLM 으로 다시 쓰게 해 같은 검증으로 견준다 (오프라인 벤치).

입력: 파이프라인 시험(try_wording / retry_wording)이 남긴 JSON 의 질문 · 템플릿 문장
모델: gemma | sonnet | dash
이름 검사는 결과(result) 없이 하므로 지역 이름만 템플릿에서 어림해 본다 (지표 이름은 사람이 본다).
"""

import asyncio
import json
import os
import re
import sys
import time

from app.prompts.answer_wording import SYSTEM

from app.services.llm import llm_json, search_llm
from app.services.llm.hcx_client import HcxClient
from app.services.qa import llm_wording as lw

model, ids_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
items = json.load(open(ids_path, encoding="utf-8"))  # [{id, q, template}]

REGION = re.compile(r"[가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도|시|군|구)(?![가-힣])")
NOT_REGION = {"시도", "시군구", "인구", "가구", "지구", "연구", "추계가구", "전국"}


def regions(text: str) -> set[str]:
    return {m for m in REGION.findall(text) if m not in NOT_REGION and not m.endswith("인구")}


def region_lost(template: str, filled: str) -> list[str]:
    # 시군구 이름(마지막 낱말)만 남아 있어도 통과: '경상북도 포항시' → '포항시'
    return sorted(r for r in regions(template) if r not in filled)


SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


async def ask_gemma(user: str) -> tuple[str | None, str]:
    r = await search_llm.GemmaClient(timeout=20, retry_waits=()).chat(
        lw.MODEL,
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
        thinking={"effort": "none"},
        maxCompletionTokens=400,
        temperature=0,
        responseFormat={"type": "json", "schema": lw.SCHEMA},
    )
    out = llm_json.loads(r.content)[0]
    return (out or {}).get("text"), r.content


async def ask_dash(user: str) -> tuple[str | None, str]:
    for attempt in range(4):
        try:
            r = await HcxClient().chat(
                "HCX-DASH-002",
                [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                topP=0.8, topK=0, maxTokens=400, temperature=0.0, repetitionPenalty=1.0,
            )  # fmt: skip
            break
        except Exception as e:
            if "42901" in repr(e) and attempt < 3:
                await asyncio.sleep(60)
                continue
            raise
    out = llm_json.loads(r.content)[0]
    if out and out.get("text"):
        return out["text"], r.content
    # DASH 는 JSON 을 자주 어긴다: 공정하게 보려고 날글도 문장으로 받는다 (머리말만 뗌)
    raw = re.sub(r"^\s*(답 문장|고쳐 쓴 답 문장)\s*:\s*", "", r.content.strip())
    return raw, r.content


_sonnet = None


async def ask_sonnet(user: str) -> tuple[str | None, str]:
    global _sonnet
    import anthropic

    _sonnet = _sonnet or anthropic.AsyncAnthropic()
    r = await _sonnet.beta.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        system=SYSTEM,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if r.stop_reason == "refusal":
        return None, "refusal"
    text = next((b.text for b in r.content if b.type == "text"), "")
    out = llm_json.loads(text)[0]
    return (out or {}).get("text"), text


ASK = {"gemma": ask_gemma, "dash": ask_dash, "sonnet": ask_sonnet}[model]


async def main() -> None:
    done = json.load(open(out_path, encoding="utf-8")) if os.path.exists(out_path) else []
    seen = {x["id"] for x in done}
    for it in items:
        if it["id"] in seen:
            continue
        template = it["template"]
        masked, slots = lw.mask(template)
        rec = {"id": it["id"], "q": it["q"], "template": template, "model": model}
        if not slots:
            rec["why"] = "숫자 없음"
        else:
            t = time.perf_counter()
            try:
                draft, raw = await ASK(lw.user_text(it["q"], masked, slots))
            except Exception as e:
                draft, raw = None, f"ERR {type(e).__name__}: {str(e)[:200]}"
            rec["ms"] = round((time.perf_counter() - t) * 1000)
            rec["raw"] = raw[:1500] if isinstance(raw, str) else raw
            if draft is None:
                rec["why"] = "응답 없음/JSON 아님" if not raw.startswith("ERR") else raw
            else:
                d = lw.dedupe_units(lw.remask(draft, slots), slots)
                why = lw.check(d, template, slots, {})
                filled = lw.fill(d, slots).strip()
                if not why and (lost := region_lost(template, filled)):
                    why = f"빠진 지역 {lost}"
                rec.update(why=why, text=filled, used=why is None)
        done.append(rec)
        print(it["id"], "OK" if rec.get("used") else rec.get("why"), flush=True)
        json.dump(done, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if model == "dash":
            await asyncio.sleep(3)


asyncio.run(main())
