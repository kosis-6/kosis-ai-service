"""숫자 구간과 기간 단위에 쓰는 표현을 정의한다."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

NUM = r"(\d+(?:\.\d+)?)"


UNIT = r"(㎏|kg|g|㎝|cm|년|개월|주)"


# ---------------------------------------------------------------- 가장 가까운 구간 (대안 답변)
# 'N년 M개월' · 'N년 반'은 한 수(N + M/12 년)로 합쳐 읽는다
COMPOUND = re.compile(r"(\d+)\s*년\s*(?:(\d+)\s*개월|반)")


# '1년 6개월 안에' · '3년 이내': 그 길이 미만
WITHIN = re.compile(rf"{NUM}\s*{UNIT}\s*(?:안에|안(?!팎)|이내|내에|내로)")


# '7년 6개월 만에': 한 점. 칸 단위보다 잘게 말한 길이만 조건으로 읽는다 ('9년 만에 증가'의
# '9년'은 때를 말한다)
POINT = re.compile(rf"{NUM}\s*{UNIT}\s*만에?")


SCALE = {("개월", "년"): 1 / 12, ("년", "개월"): 12.0, ("g", "kg"): 1 / 1000, ("kg", "g"): 1000.0}
