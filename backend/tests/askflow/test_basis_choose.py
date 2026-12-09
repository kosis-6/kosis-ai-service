"""기준 고르기 (agent/basis.choose): Jev 는 가짜로 바꿔 고른 결과에 따른 흐름만 본다."""

import asyncio

import pytest

from app.agent import basis
from app.askflow.jev import Choice


def _run(monkeypatch, group, option, conf=0.9):
    async def choose(state, qs):
        if "basis_group" in qs:
            return {"basis_group": Choice(group, 0.9, {})}, "fake"
        return {"basis_option": Choice(option, conf, {})}, "fake"

    monkeypatch.setattr(basis.jev, "choose", choose)
    return asyncio.run(basis.choose("state"))


def test_rate_option_is_fixed(monkeypatch):
    p = _run(monkeypatch, "marriage_rate", "crude")
    assert p.option["label"] == "조혼인율" and p.clarify is False
    assert "조혼인율" in p.fixed_text()


@pytest.mark.parametrize("option,conf", [(basis.UNCLEAR, 0.9), ("crude", 0.3)])
def test_unclear_or_low_confidence_asks(monkeypatch, option, conf):
    p = _run(monkeypatch, "marriage_rate", option, conf)
    assert p.clarify is True and p.ask()["options"]


def test_rate_groups_say_counts_are_not_them():
    """율 묶음 설명에 '건수 · 수 자체는 아님'이 있다 (Jev 가 건수를 율로 보내지 않게)"""
    for gid in ("marriage_rate", "divorce_rate", "birth_rate", "death_rate"):
        assert "Not the number" in basis._group(gid)["desc"]  # noqa: SLF001


def _run_base(monkeypatch, group, option, base, base_conf=0.9):
    async def choose(state, qs):
        if "basis_group" in qs:
            return {"basis_group": Choice(group, 0.9, {})}, "fake"
        if "basis_base" in qs:
            return {"basis_base": Choice(base, base_conf, {})}, "fake"
        return {"basis_option": Choice(option, 0.9, {})}, "fake"

    monkeypatch.setattr(basis.jev, "choose", choose)
    return asyncio.run(basis.choose("state"))


def test_population_ratio_gets_resident_base_by_default(monkeypatch):
    """인구로 나누는 비율은 사용자 말에 단서가 없으면 인구 기본(주민등록인구)으로 센다 (12/09)."""
    p = _run_base(monkeypatch, "elderly_ratio", "aging_index", "resident")
    assert p.base["label"] == "주민등록인구" and p.clarify is False
    text = p.fixed_text()
    assert "노령화지수" in text and "주민등록인구 기준" in text
    assert "공표된 값이 있으면 그 값을, 없으면 주민등록인구로" in text


def test_population_ratio_follows_users_census_words(monkeypatch):
    p = _run_base(monkeypatch, "elderly_ratio", "aged_share", "census")
    assert p.base["label"] == "인구총조사 인구"
    assert "인구총조사 인구 기준으로 공표된 값이 있으면 그 값을" in p.fixed_text()


@pytest.mark.parametrize("base,conf", [(basis.UNCLEAR, 0.9), ("census", 0.2)])
def test_unclear_base_falls_back_to_default_without_asking(monkeypatch, base, conf):
    p = _run_base(monkeypatch, "elderly_ratio", "aged_share", base, conf)
    assert p.base["id"] == "resident" and p.clarify is False


def test_birth_sex_ratio_has_no_population_base(monkeypatch):
    """출생성비는 인구로 나누지 않는다 → 인구 기준을 붙이지 않음."""
    p = _run_base(monkeypatch, "sex_ratio", "birth", "resident")
    assert p.base is None and "인구 기준" not in p.fixed_text()


def test_rate_groups_have_no_population_base(monkeypatch):
    p = _run_base(monkeypatch, "marriage_rate", "crude", "resident")
    assert p.base is None


def test_note_says_population_base_and_mismatch(monkeypatch):
    p = _run_base(monkeypatch, "elderly_ratio", "aged_share", "resident")

    async def same(_):
        return ["DT_A"], ["주민등록인구현황"]

    monkeypatch.setattr(basis, "surveys_used", same)
    text, rec = asyncio.run(basis.note(p, {}))
    assert "인구는 주민등록인구로 셌습니다" in text and rec["mismatch"] is False
    assert rec["base"] == "resident"

    async def other(_):
        return ["DT_B"], ["인구총조사"]

    monkeypatch.setattr(basis, "surveys_used", other)
    text, rec = asyncio.run(basis.note(p, {}))
    assert "주민등록인구로 세려 했지만 값은" in text and rec["mismatch"] is True


def test_note_says_mixed_population_bases(monkeypatch):
    """12/09 ㄱ: 분모는 주민등록, 분자는 인구총조사 표 — 정한 기준이 보여도 섞였다고 밝힌다."""
    p = _run_base(monkeypatch, "elderly_ratio", "aged_share", "resident")

    async def mixed(_):
        return ["DT_1B04006", "DT_1IN1503"], ["주민등록인구현황", "인구총조사"]

    monkeypatch.setattr(basis, "surveys_used", mixed)
    text, rec = asyncio.run(basis.note(p, {}))
    assert "일부 값은" in text and "섞인 값" in text and rec["mismatch"] is True
    assert "인구는 주민등록인구로 셌습니다" not in text
