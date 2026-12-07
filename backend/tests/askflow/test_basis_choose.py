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
