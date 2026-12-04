"""통계표에서 계산한 지표의 이름을 LLM으로 다시 짓는다.

규칙으로 이은 이름이 뜻과 어긋나기 쉬울 때(분류가 둘 이상이거나 지역 분류가 전출지인 표)만 짓는다.
같은 표와 칸이면 같은 이름이 나오게 캐시하고, 실패하면 규칙 이름을 쓴다. CELL_NAME_LLM으로 끈다.
"""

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
ADMIN_AXIS = re.compile(r"행정구역|시도|시군구|읍면동|지역")


def needs(joined: bool, axis: str) -> bool:
    return get_settings().cell_name_llm and (joined or bool(axis and not ADMIN_AXIS.search(axis)))


def _ok(name: str, rule: str, region: str | None) -> bool:
    """LLM이 지은 이름을 써도 되는지 본다.

    한 줄이고 25자 이내여야 한다. 칸에 없던 숫자나 지역 칸의 지역 이름이 있으면 쓰지 않는다.
    """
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
        got = " ".join(w for w in got.split() if w != axis).strip()
    if not _ok(got, rule, region):
        logger.info("지표 이름 모양이 맞지 않음 → 규칙 이름: %r", got)
        NAMES.set(key, "")
        return rule
    NAMES.set(key, got)
    return got
