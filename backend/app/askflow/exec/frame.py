"""값 담는 틀 (결정 A1): 지역 × 시점 × 분류 칸의 값 표 하나.

칸 하나 = Key(region, period, label) → 값. 값이 None 이면 '못 냄'
(비공개 X · 0으로 나누기 · 짝 없음), 이유는 Frame.missing 에 남긴다.
축이 없는 값(전국 하나 · 시점 하나)도 그 자리에 실제 이름(예: '전국', 2025)을 둔다.
짝짓기 규칙(A2)은 align.py 가 맡는다.

roles: 칸 이름 → total | subtotal | other | detail
(결정 C1: 칸 고르기 LLM이 표시하고, 순위 · 묶음 연산이 보고 뺀다)
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

DIMS = ("region", "period", "label")


@dataclass(frozen=True, order=True)
class Key:
    region: str = ""
    period: int = 0
    label: str = ""

    def get(self, dim: str) -> Any:
        return getattr(self, dim)

    def without(self, *dims: str) -> tuple:
        return tuple(getattr(self, d) for d in DIMS if d not in dims)


@dataclass
class Frame:
    cells: dict[Key, float | None]
    kind: str = "count"  # count · amount · ratio · index · average · number · labels · label · bool
    unit: str = ""
    digits: int | None = None  # 조회값의 공표 자릿수 (계산하면 None → 종류별 규칙)
    roles: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)  # 못 낸 칸과 이유 (C6)
    source: list[str] = field(default_factory=list)  # 출처 표 · 칸 설명
    text: dict[Key, str] = field(default_factory=dict)  # label · labels · bool 결과의 글
    # 검정 · 예측 결과의 구조화 정보 (ops_infer, 12/06 실험) — 답 쓰기 안내 · 차트 · 보고서용
    meta: dict[str, Any] = field(default_factory=dict)
    # 12/09: 여러 시점을 원했는데 이 시점 하나만 읽힌 값 — 짝짓기에서 다른 시점에 나눠 쓰지 않는다
    short_period: int | None = None

    def keys(self) -> list[Key]:
        return sorted(self.cells)

    def values(self) -> list[float]:
        return [v for _, v in sorted(self.cells.items()) if v is not None]

    def varying(self) -> list[str]:
        """칸마다 달라지는 축 (예: 시도별 한 시점 → ['region'])"""
        return [d for d in DIMS if len({k.get(d) for k in self.cells}) > 1]

    def groups(self, over: str) -> dict[tuple, dict[Key, float | None]]:
        """over 축을 따라 묶음: over 를 뺀 나머지 축이 같은 칸끼리"""
        out: dict[tuple, dict[Key, float | None]] = {}
        for k, v in sorted(self.cells.items()):
            out.setdefault(k.without(over), {})[k] = v
        return out

    def is_detail(self, k: Key) -> bool:
        """합계 · 소계 · 기타가 아닌 칸인가 (C1: 표시가 없으면 세부로 본다)"""
        for name in (k.region, k.label):
            if name and self.roles.get(name, "detail") != "detail":
                return False
        return True

    def derive(self, cells: dict[Key, float | None], **kw: Any) -> Frame:
        """같은 출처 · 표시를 이어받은 새 Frame (계산 결과는 공표 자릿수를 버림)"""
        base = {
            "digits": None,
            "missing": list(self.missing),
            "text": {},
            "meta": {},
            "short_period": None,
        }
        return replace(self, cells=cells, **{**base, **kw})


def single(value: float | None, **kw: Any) -> Frame:
    return Frame({Key(): value}, **kw)
