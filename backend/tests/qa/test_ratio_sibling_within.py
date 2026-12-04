"""'A 중 B 비율'을 A의 비율 지표로 답하지 않는지 확인한다."""

from app.services import qa


def _fixes(question, indicator):
    out = []
    qa._ratio_sibling(question, {"indicator": indicator}, lambda k, v, why: out.append((k, v)))
    return out


def test_ratio_sibling_switches_plain_ratio_question() -> None:
    assert _fixes("서울 1인 가구 비율이 몇 프로야", "1인 가구 수") == [
        ("indicator", "1인 가구 비율")
    ]


def test_ratio_sibling_sends_within_questions_to_the_table_path() -> None:
    unsupported = [("unsupported", True)]
    assert _fixes("2020년 서울 1인 가구 중 여성 비율은?", "1인 가구 수") == unsupported
    assert _fixes("2020년 서울 1인 가구 가운데 70세 이상 비율은?", "1인 가구 수") == unsupported
    assert qa._within_after("1인 가구 중 여성 비율", "1인 가구 수")
    assert not qa._within_after("1인 가구 비율", "1인 가구 수")
