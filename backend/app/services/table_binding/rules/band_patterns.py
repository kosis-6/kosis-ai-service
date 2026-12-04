"""숫자 구간과 기간 단위에 쓰는 표현을 정의한다."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

NUM = r"(\d+(?:\.\d+)?)"


UNIT = r"(㎏|kg|g|㎝|cm|년|개월|주)"


COMPOUND = re.compile(r"(\d+)\s*년\s*(?:(\d+)\s*개월|반)")


WITHIN = re.compile(rf"{NUM}\s*{UNIT}\s*(?:안에|안(?!팎)|이내|내에|내로)")


POINT = re.compile(rf"{NUM}\s*{UNIT}\s*만에?")


SCALE = {("개월", "년"): 1 / 12, ("년", "개월"): 12.0, ("g", "kg"): 1 / 1000, ("kg", "g"): 1000.0}
