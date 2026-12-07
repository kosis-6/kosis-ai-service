"""노드별 프롬프트 (.md 파일). 프롬프트에 사전 목록처럼 바뀌는 데이터를 넣지 않는다."""

from functools import cache
from pathlib import Path

DIR = Path(__file__).parent


@cache
def load(name: str) -> str:
    return (DIR / f"{name}.md").read_text(encoding="utf-8").strip()
