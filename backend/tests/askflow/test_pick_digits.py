"""고르기 연산(상위 N · 거르기 등)은 값을 새로 계산하지 않으니 공표 자릿수를 이어받는다 (12/06)."""

from app.askflow.exec import ops_rank
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes.compute import show

TFR = {"세종": 1.028, "전남": 1.028, "경북": 0.897, "강원": 0.889, "충남": 0.883, "서울": 0.581}


def _frame() -> Frame:
    return Frame({Key(r, 2024): v for r, v in TFR.items()}, kind="average", digits=3)


def test_top_n_keeps_published_digits() -> None:
    top = ops_rank.top_n([_frame()], {"n": 3, "ties": True})
    assert top.digits == 3
    texts = {c["region"]: c["text"] for c in show(top, None, True)}
    assert texts == {"세종": "1.028", "전남": "1.028", "경북": "0.897"}


def test_filter_keeps_published_digits() -> None:
    got = ops_rank.filter_([_frame()], {"conditions": [{"gt": 0.89}]})
    assert got.digits == 3 and set(k.region for k in got.cells) == {"세종", "전남", "경북"}


def test_rank_is_a_new_value_without_digits() -> None:
    assert ops_rank.rank([_frame()], {}).unit == "위"
