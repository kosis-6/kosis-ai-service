"""질문 이해와 함께 미리 시작하는 Gemma 호출 (app/services/llm/prefetch.py, 11/29)"""

import asyncio
import json

from app.services.ask import ask_session
from app.services.llm import prefetch
from app.services.qa import asked
from app.services.retrieval import slots as sl

SLOT_JSON = json.dumps(
    {"topic": "출생아 수", "search_query": "출생아 수", "conditions": {"region": "부산"}},
    ensure_ascii=False,
)


def _count_chat(monkeypatch, reply=SLOT_JSON, delay=0.0):
    calls = []

    async def chat(question, temperature=sl.TEMPERATURES[0]):
        calls.append(question)
        await asyncio.sleep(delay)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(sl, "_chat", chat)
    return calls


def test_prefetched_slots_are_asked_once_and_given_to_every_caller(monkeypatch):
    calls = _count_chat(monkeypatch, delay=0.01)

    async def run():
        async with prefetch.request():
            sl.begin("부산 출생아 수")
            trace = {}
            first = await sl.extract("부산 출생아 수", {})  # 사전 문지기
            first["conditions"]["region"] = "바뀜"  # 받는 곳이 고쳐도 다음 받는 곳에 번지지 않는다
            second = await sl.extract("부산  출생아 수", trace)  # 통계표 탐색 (띄어쓰기만 다름)
            return second, trace

    second, trace = asyncio.run(run())
    assert len(calls) == 1
    assert second["conditions"]["region"] == "부산광역시"
    assert trace["hcx_raw"][0] == "(질문 이해와 함께 미리 뽑음)"


def test_other_question_is_asked_directly(monkeypatch):
    calls = _count_chat(monkeypatch)

    async def run():
        async with prefetch.request():
            sl.begin("부산 출생아 수")
            await sl.extract("2020년 서울 출생아 수, 부산 출생아 수")
            await sl.extract("부산 출생아 수")

    asyncio.run(run())
    assert sorted(calls) == ["2020년 서울 출생아 수, 부산 출생아 수", "부산 출생아 수"]


def test_failed_prefetch_falls_back_to_a_direct_call(monkeypatch):
    calls = _count_chat(monkeypatch, reply="JSON 아님")

    async def run():
        async with prefetch.request():
            sl.begin("부산 출생아 수")
            return await sl.extract("부산 출생아 수")

    out = asyncio.run(run())
    # 미리 한 호출(온도 2번)이 JSON 을 못 내 받는 곳이 직접 다시 부른다 (온도 2번)
    assert len(calls) == 4
    assert out.get("parse_error") is True


def test_raised_prefetch_falls_back_to_a_direct_call(monkeypatch):
    async def run():
        async with prefetch.request():
            _count_chat(monkeypatch, reply=RuntimeError("연결 끊김"))
            sl.begin("부산 출생아 수")
            await asyncio.sleep(0)
            calls = _count_chat(monkeypatch)
            return await sl.extract("부산 출생아 수"), calls

    out, calls = asyncio.run(run())
    assert calls == ["부산 출생아 수"]
    assert out["conditions"]["region"] == "부산광역시"


def test_nothing_starts_outside_a_request(monkeypatch):
    calls = _count_chat(monkeypatch)

    async def run():
        prefetch._tasks.set(None)
        sl.begin("부산 출생아 수")
        await asyncio.sleep(0.01)

    asyncio.run(run())
    assert calls == []


def test_request_cancels_unused_work_on_exit():
    async def run():
        started, stopped = asyncio.Event(), asyncio.Event()

        async def slow():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async with prefetch.request():
            prefetch.begin(prefetch.SLOTS, "부산 출생아 수", slow)
            await started.wait()
        assert stopped.is_set()
        assert await prefetch.take(prefetch.SLOTS, "부산 출생아 수") is None

    asyncio.run(run())


def test_session_does_not_prefetch_without_gemma(monkeypatch):
    started = []
    monkeypatch.setattr(prefetch, "usable", lambda: False)
    monkeypatch.setattr(sl, "begin", started.append)
    monkeypatch.setattr(asked, "begin", started.append)
    ask_session._prefetch("부산 출생아 수")
    assert started == []

    monkeypatch.setattr(prefetch, "usable", lambda: True)
    ask_session._prefetch("부산 출생아 수")
    assert started == ["부산 출생아 수", "부산 출생아 수"]
