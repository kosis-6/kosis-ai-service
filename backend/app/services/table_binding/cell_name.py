"""표 경로 지표 이름 다시 짓기 (11/30 시험, CELL_NAME_LLM).
규칙 이름(dynamic_indicator._plain_name)이 칸 이름을 이어 붙였고 뜻이 어긋나기 쉬운 모양
(분류 둘 이상 · '-' 남음 · 지역 분류가 전출지 등)일 때만 HCX-DASH-002 가 이름을 짓는다.
같은 표 · 칸이면 같은 이름이 나오게 캐시하고, 실패하거나 모양이 맞지 않으면 규칙 이름을 쓴다."""

import logging
import re

from app.core.config import get_settings
from app.prompts import cell_name as prompt
from app.services.llm import llm_calls
from app.services.llm.hcx_client import HcxClient
from app.services.memory_cache import MISSING, MemoryCache

logger = logging.getLogger(__name__)

MODEL = "HCX-DASH-002"
MAX_TOKENS = 40
MAX_LEN = 25
NAMES = MemoryCache("cell_names", maxsize=1024, ttl=86400)
# 행정구역 축이면 지역 이름만으로 뜻이 통한다 (전출지 · 전입지처럼 역할이 있는 축만 반영)
ADMIN_AXIS = re.compile(r"행정구역|시도|시군구|읍면동|지역")


def needs(joined: bool, axis: str) -> bool:
    return get_settings().cell_name_llm and (joined or bool(axis and not ADMIN_AXIS.search(axis)))


def _ok(name: str, rule: str, region: str | None) -> bool:
    """이름 한 줄 · 25자 이내 · 숫자는 칸에 있던 것만 · 지역 칸의 지역 이름 없음"""
    if not name or len(name) > MAX_LEN or "\n" in name:
        return False
    if region and region.split()[-1][:2] in name:
        return False
    return not re.search(r"\d{4}", name)


@llm_calls.staged("cell_name")
async def _chat(text: str) -> str:
    result = await HcxClient().chat(
        MODEL,
        [
            {"role": "system", "content": prompt.SYSTEM},
            {"role": "user", "content": text},
        ],
        topP=0.8,
        topK=0,
        maxTokens=MAX_TOKENS,
        temperature=0.0,
        repetitionPenalty=1.1,
    )
    return result.content


async def name(table: str, cells: str, axis: str, unit: str, rule: str, region: str | None) -> str:
    key = (table, cells, axis, unit)
    if (cached := NAMES.get(key)) is not MISSING:
        return cached or rule
    try:
        got = (await _chat(prompt.user(table, cells, axis, unit, rule))).strip()
    except Exception:
        logger.exception("지표 이름 짓기 실패 → 규칙 이름: %s", rule)
        return rule
    got = got.splitlines()[0].strip().strip("'\"→ .") if got else ""
    if axis:
        got = " ".join(
            w for w in got.split() if w != axis
        ).strip()  # '행정구역별 …'에서 분류 이름 빼기
    if not _ok(got, rule, region):
        logger.info("지표 이름 모양이 맞지 않음 → 규칙 이름: %r", got)
        NAMES.set(key, "")
        return rule
    NAMES.set(key, got)
    return got
