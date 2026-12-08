"""한 단계 전체를 펼칠 때 같은 줄의 '전국' 같은 합계 칸은 합계로 표시한다 (12/08 세진).

시도/합계출산율처럼 '전국'이 시도와 같은 깊이에 있는 표에서 '@시도'를 펼치면 전국이 딸려 오고,
LLM 이 roles 표시를 빠뜨리면 시도별 정규성 · 상관 검정과 순위에 전국이 섞였다(10번 중 6 · 10번).
- 전국이 빠져야 하는 경우: 시도 전체를 펼쳐 검정 · 순위 · 비교
- 전국이 남아야 하는 경우: 전국을 이름으로 고름(전국 vs 서울, 전국 하나), 전국이 시도의 부모인 표
"""

import pytest

from app.askflow.exec import catalog
from app.askflow.exec import ops_infer as I
from app.askflow.exec import ops_rank as R
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes import cells as cells_node

stats = pytest.importorskip("scipy.stats")

# 2025년 시도별 합계출산율 (DT_1B81A21 실제 값) — 전국 0.799 는 시도와 같은 줄
TFR = {
    "전국": 0.799, "서울특별시": 0.632, "부산광역시": 0.739, "대구광역시": 0.806,
    "인천광역시": 0.818, "광주광역시": 0.759, "대전광역시": 0.830, "울산광역시": 0.919,
    "세종특별자치시": 1.061,
    "경기도": 0.840, "강원특별자치도": 0.911, "충청북도": 0.960, "충청남도": 0.921,
    "전북특별자치도": 0.847, "전라남도": 1.094, "경상북도": 0.927, "경상남도": 0.880,
    "제주특별자치도": 0.870,
}  # fmt: skip
SIDO = [n for n in TFR if n != "전국"]

FLAT = (  # 전국이 시도와 같은 깊이 (경로 깊이 1)
    Axis(0, "항목", False, (Code(1, "합계출산율", "합계출산율", 1),)),
    Axis(1, "시도별", True, tuple(Code(100 + i, n, n, 1) for i, n in enumerate(TFR))),
)
NESTED = (  # 주민등록 표 모양: 전국 · 시도는 같은 줄, 시군구는 '서울특별시 > 종로구'
    Axis(0, "항목", False, (Code(1, "인구", "인구", 1),)),
    Axis(
        1,
        "행정구역별",
        True,
        (
            Code(200, "전국", "전국", 1),
            Code(201, "서울특별시", "서울특별시", 1),
            Code(202, "종로구", "서울특별시 > 종로구", 2),
            Code(203, "중구", "서울특별시 > 중구", 2),
        ),
    ),
)
SEX = Axis(
    2,
    "성별",
    False,
    (Code(20, "계", "계", 1), Code(21, "남자", "남자", 1), Code(22, "여자", "여자", 1)),
)
VALUE = {"id": "v", "measure": "합계출산율", "unit_kind": "ratio", "period": {"kind": "latest"}}


@pytest.fixture
def flat(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: FLAT)
    monkeypatch.setattr(catalog, "cells_with_values", lambda t, i, d: frozenset())
    monkeypatch.setattr(catalog, "periods", lambda t, *a, **k: {"A": (2024, 2025)})


@pytest.fixture
def nested(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: NESTED + (SEX,))
    monkeypatch.setattr(catalog, "cells_with_values", lambda t, i, d: frozenset())
    monkeypatch.setattr(catalog, "periods", lambda t, *a, **k: {"A": (2024, 2025)})


def key_of(name: str) -> int:
    return next(c.key for c in FLAT[1].codes if c.name == name)


# ── 빠져야 하는 경우 ────────────────────────────────────────────────────────────


def test_expanding_sido_marks_national_as_total(flat):
    spec, errs = cells_node.to_spec(
        "T", {"item": "합계출산율", "axes": {"시도별": ["@시도"]}}, VALUE
    )
    assert not errs
    assert key_of("전국") in spec.axes[1]  # 칸은 남는다 (답 표에 참고로)
    assert spec.roles == {key_of("전국"): "total"}  # LLM 이 roles 를 안 적어도


def test_expanding_leaves_marks_national_as_total(flat):
    spec, _ = cells_node.to_spec(
        "T", {"item": "합계출산율", "axes": {"시도별": ["@가장아래"]}}, VALUE
    )
    assert spec.roles == {key_of("전국"): "total"}


def test_llm_roles_still_apply_with_auto_total(flat):
    ans = {
        "item": "합계출산율",
        "axes": {"시도별": ["@시도"]},
        "roles": {"세종특별자치시": "other"},
    }
    spec, _ = cells_node.to_spec("T", ans, VALUE)
    assert spec.roles == {key_of("전국"): "total", key_of("세종특별자치시"): "other"}


def sido_frame(with_role: bool) -> Frame:
    return Frame(
        {Key(r, 2025, ""): v for r, v in TFR.items()},
        kind="ratio",
        roles={"전국": "total"} if with_role else {},
    )


def test_normality_uses_17_sido_without_national():
    got = I.OPS["normality"]([sido_frame(True)], {})
    assert got.meta["p"] == pytest.approx(stats.shapiro([TFR[n] for n in SIDO]).pvalue)  # 0.870
    assert got.meta["p"] == pytest.approx(0.8698, abs=1e-4)
    before = I.OPS["normality"]([sido_frame(False)], {})  # 고치기 전: 전국까지 18개 → 0.844
    assert before.meta["p"] == pytest.approx(0.8441, abs=1e-4)


def test_correlation_pairs_only_sido():
    cells = {Key(r, 2025, ""): v * 2 + (0.1 if r == "전국" else 0) for r, v in TFR.items()}
    other = Frame(cells, kind="ratio")
    got = I.OPS["correlation_test"]([sido_frame(True), other], {})
    assert "짝 17개" in next(iter(got.text.values()))


def test_ranking_skips_national():
    got = R.top_n([sido_frame(True)], {"n": 18, "order": "asc"})
    assert "전국" not in {k.region for k in got.cells}
    assert len(got.cells) == 17


# ── 남아야 하는 경우 ────────────────────────────────────────────────────────────


def test_named_national_vs_city_is_not_marked(flat):
    ans = {"item": "합계출산율", "axes": {"시도별": ["전국", "서울특별시"]}}
    spec, _ = cells_node.to_spec("T", ans, VALUE)
    assert spec.roles == {}  # 사용자가 고른 비교 대상


def test_national_alone_is_not_marked(flat):
    spec, _ = cells_node.to_spec("T", {"item": "합계출산율", "axes": {"시도별": ["전국"]}}, VALUE)
    assert spec.roles == {}


def test_sigungu_inside_a_sido_has_no_national(nested):
    ans = {"item": "인구", "axes": {"행정구역별": ["@시군구:서울특별시"], "성별": ["계"]}}
    spec, errs = cells_node.to_spec("T", ans, {**VALUE, "measure": "인구"})
    assert not errs and spec.axes[1] == [202, 203] and spec.roles == {}


def test_sido_level_in_registration_table_marks_national(nested):
    ans = {"item": "인구", "axes": {"행정구역별": ["@시도"], "성별": ["계"]}}
    spec, _ = cells_node.to_spec("T", ans, {**VALUE, "measure": "인구"})
    assert spec.axes[1] == [200, 201] and spec.roles == {200: "total"}


def test_named_total_on_other_axis_is_not_marked(nested):
    ans = {"item": "인구", "axes": {"행정구역별": ["전국"], "성별": ["계", "남자", "여자"]}}
    spec, _ = cells_node.to_spec("T", ans, {**VALUE, "measure": "인구"})
    assert spec.roles == {}  # 이름으로 고른 '계'는 그대로 (지금까지와 같음)


def test_national_vs_city_comparison_keeps_both():
    f = Frame({Key("전국", 2025, ""): 0.799, Key("서울특별시", 2025, ""): 0.632}, kind="ratio")
    got = R.top_n([f], {"n": 2})
    assert {k.region for k in got.cells} == {"전국", "서울특별시"}
