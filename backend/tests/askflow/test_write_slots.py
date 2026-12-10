"""자리 표시로 숫자 쓰기 (12/10 세진 실험): 코드가 근거 값으로 채운다"""

from app.agent import integrated

REFS = {
    "S2#1": {"text": "16.8%", "value": 16.8, "unit": "%"},
    "S2#2": {"text": "9,267,084명", "value": 9267084.0, "unit": "명"},
    "C3": {"text": "1.64%p", "value": 1.64, "unit": "%p"},
}


def test_fill_text_and_scaled():
    out, unknown = integrated.fill_slots(
        "서울은 [S2#1], 인구는 [S2#2:만]이고 차이는 [C3]입니다.", REFS
    )
    assert out == "서울은 16.8%, 인구는 927만 명이고 차이는 1.64%p입니다." and unknown == []


def test_unknown_ref_reported():
    out, unknown = integrated.fill_slots("대구는 [S9#4]입니다.", REFS)
    assert unknown == ["S9#4"] and "[S9#4]" in out


def test_numbers_outside_slots_are_checked():
    text = "2021년 [S2#1]에서 17개 시도 중 3위, 약 12.3배"
    bad = integrated.unsupported_numbers(integrated.SLOT.sub("", text), "근거 글")
    assert bad == ["12.3"]  # 연도 · 개수 · 순위는 자유, 직접 계산한 배수만 걸림
