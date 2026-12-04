"""통계표 수집 요청을 기간과 항목 단위로 나눈다."""

import re
from math import prod
from typing import Any

from scripts import collect_all

MAX_CODES = 100


PERIOD_CODES = {
    "년": "Y",
    "반년": "H",
    "분기": "Q",
    "월": "M",
    "일": "D",
    "부정기": "IR",
    "IR": "IR",
}


MULTI_YEAR = re.compile(r"^\d+\s*년$")


PER_YEAR = {"Y": 1, "H": 2, "Q": 4, "M": 12, "D": 366, "F": 1, "IR": 1}


SUB_YEAR = {"H": ("01", "02"), "Q": ("01", "04"), "M": ("01", "12")}


FRACTION = re.compile(r"^\s*(\d{4})\D+(\d{1,2})\s*/\s*\d+\s*$")


BASE_COLUMNS = ["tbl_id", "org_id", "period", "prd_se", "item_id", "item_nm"]


VALUE_COLUMNS = ["value", "value_flag", "unit", "last_changed"]


def period_code(label: str) -> str | None:
    label = str(label).strip()
    if label in PERIOD_CODES:
        return PERIOD_CODES[label]
    if label in PER_YEAR:
        return label
    if MULTI_YEAR.match(label):
        return "F"
    return None


def columns(n_classes: int) -> list[str]:
    cols = list(BASE_COLUMNS)
    for i in range(1, n_classes + 1):
        cols += [f"c{i}_id", f"c{i}_nm", f"c{i}_level", f"c{i}_path"]
    return cols + VALUE_COLUMNS


def year_ranges(start: str, end: str, prd_se: str, size: int) -> list[tuple[str, str]]:
    y0, y1 = int(start[:4]), int(end[:4])
    first, last = SUB_YEAR.get(prd_se, ("", ""))
    ranges = []
    for a in range(y0, y1 + 1, size):
        b = min(a + size - 1, y1)
        ranges.append((start if a == y0 else f"{a}{first}", end if b == y1 else f"{b}{last}"))
    return ranges


def chunk(values: list[str], size: int) -> list[str]:
    return ["+".join(values[i : i + size]) for i in range(0, len(values), size)]


def split_size(cells: float, n: int) -> tuple[int, float]:
    per_value = cells / n
    size = (
        max(1, int(collect_all.MAX_CELLS // per_value)) if per_value <= collect_all.MAX_CELLS else 1
    )
    size = min(size, n)
    return size, per_value * size


def every_years(label: str) -> int:
    m = MULTI_YEAR.match(str(label).strip())
    return int(re.match(r"\d+", m.group()).group()) if m else 1


def estimate_cells(record: dict[str, Any]) -> int:
    sizes = [c.get("value_count") or 1 for c in record.get("classifications") or []]
    base = len(record.get("items") or []) * prod(sizes)
    total = 0
    for p in record.get("catalog_periods") or []:
        code = period_code(p.get("frequency_label", "")) or "Y"
        try:
            years = int(str(p["end"])[:4]) - int(str(p["start"])[:4]) + 1
        except (KeyError, ValueError):
            years = 1
        total += base * years * PER_YEAR.get(code, 1)
    return total
