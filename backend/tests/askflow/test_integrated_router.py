from app.agent import router


def test_state_text_shows_question_used_values_and_tables():
    history = [
        {"user": "우리 동네 아이들 줄었어?", "answer": "어느 지역인가요?", "asked": True},
        {
            "user": "춘천",
            "answer": "춘천시 아이들은 줄었습니다.",
            "asked": False,
            "evidence": [
                {
                    "input": "강원특별자치도 춘천시 아이들 인구 추이",
                    "restated": "강원특별자치도 춘천시 어린이(0~12세) 인구 추이",
                    "status": "answered",
                    "values": ["춘천시 2021 28,657명"],
                    "tables": ["T1"],
                }
            ],
        },
    ]
    text = router.state_text(history, "0~12세는?")
    assert "[the chatbot asked the user]" in text
    assert "question used: 강원특별자치도 춘천시 어린이(0~12세) 인구 추이" in text
    assert "values shown" in text and "tables: T1" in text
    assert text.endswith("new message: 0~12세는?")


def test_mixed_refuse_with_answerable_part_goes_numeric():
    """원인 · 범위 밖 물음에 통계 값 물음이 섞이면 수치 갈래로, declined 표시 (12/06 결정 A)"""
    mixed = router._mixed(router.Route("refuse", "new", "jev", {"answerable": "yes"}))  # noqa: SLF001
    assert mixed.route == "numeric" and mixed.trace["declined"] is True
    pure = router._mixed(router.Route("refuse", "new", "jev", {"answerable": "no"}))  # noqa: SLF001
    assert pure.route == "refuse" and "declined" not in pure.trace
    num = router._mixed(router.Route("numeric", "new", "jev", {"answerable": "yes"}))  # noqa: SLF001
    assert num.route == "numeric" and "declined" not in num.trace
