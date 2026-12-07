"""통합판 턴 상태 (integrated._status)"""

from app.agent import integrated


def test_combine_only_turn_is_ok():
    """조회 없이 앞 턴 값으로 계산만 한 턴 → ok (12/07: 자연증가 이어 묻기가 failed 로 보임)"""
    obs = [{"id": "C3", "tool": "combine", "text": "-7,019명", "how": "a-b"}]
    assert integrated._status("numeric", [], obs) == "ok"  # noqa: SLF001


def test_failed_combine_or_nothing_is_failed():
    bad = [{"id": "C3", "tool": "combine", "error": "시점 다름"}]
    assert integrated._status("numeric", [], bad) == "failed"  # noqa: SLF001
    assert integrated._status("numeric", [], []) == "failed"  # noqa: SLF001


def test_lookup_status_rules_unchanged():
    ok = [{"status": "failed"}, {"status": "answered"}]
    assert integrated._status("numeric", ok) == "ok"  # noqa: SLF001
    assert integrated._status("numeric", [{"status": "needs"}]) == "needs"  # noqa: SLF001
    assert integrated._status("chat", []) == "chat"  # noqa: SLF001
