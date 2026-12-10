import contextlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("API_DOCS", "true")

from app.core import stats_db
from app.services import qa
from app.services.ask import ask_session, rephrase
from app.services.llm import search_llm
from app.services.observability import admin_audit
from app.services.retrieval import llm_pick
from app.services.statistics import indicators, population_latest

REAL_CONDITION_ONLY = llm_pick._condition_only
REAL_LEFTOVER = rephrase._leftover
REAL_RESOLVE = indicators.resolve_region
PROVINCE_NAMES = [
    "서울",
    "부산",
    "대구",
    "인천",
    "광주",
    "대전",
    "울산",
    "세종",
    "경기",
    "강원",
    "충북",
    "충남",
    "전북",
    "전남",
    "경북",
    "경남",
    "제주",
]


@pytest.fixture(autouse=True)
def admin_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []

    async def write(session, admin, method, path, query):
        seen.append({"admin_id": admin.id, "method": method, "path": path, "query": query})

    monkeypatch.setattr(admin_audit, "write", write)
    return seen


@pytest.fixture(autouse=True)
def answer_llm_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """답 문장 다시 쓰기는 끄고 시작한다. 켜야 하는 테스트는 그 안에서 다시 켠다."""
    monkeypatch.setattr(search_llm.get_settings(), "answer_llm", "off", raising=False)


@pytest.fixture(autouse=True)
def search_llm_is_hcx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_llm.get_settings(), "search_llm", "hcx", raising=False)


def resolve_without_data(name: str, *args, **kwargs) -> dict:
    try:
        return REAL_RESOLVE(name, *args, **kwargs)
    except stats_db.StatsTableMissing:
        return {"status": "unknown_region", "region": name}


@pytest.fixture(scope="session")
def has_stats_data() -> bool:
    try:
        return bool(stats_db.rows("select 1 from regions limit 1"))
    except stats_db.StatsTableMissing:
        return False


@pytest.fixture(autouse=True)
def region_names_without_data(has_stats_data: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """통계 데이터가 없는 DB(CI)에서는 질문의 지역을 시도 이름으로만 찾는다.

    지역 자료를 읽어야 하는 테스트는 needs_data 몫.
    """
    if not has_stats_data:
        monkeypatch.setattr(indicators, "_region_names", lambda: PROVINCE_NAMES)
        monkeypatch.setattr(indicators, "resolve_region", resolve_without_data)


@pytest.fixture(autouse=True)
def no_gemma_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """개발용 .env의 Gemma 서버를 테스트에서 부르지 않는다.

    서버가 켜졌는지에 따라 결과가 달라지지 않게 한다. Gemma 경로를 보는 테스트는 주소를 직접 넣는다.
    """
    monkeypatch.setattr(search_llm.get_settings(), "gemma_base_url", "", raising=False)


@pytest.fixture(autouse=True)
def no_review_reason_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """표 검토의 거절 사유를 LLM으로 다시 분류하지 않는다.

    분류를 보는 테스트는 real_condition_only를 쓴다.
    """

    async def no_reason(question, parsed):
        return None

    monkeypatch.setattr(llm_pick, "_condition_only", no_reason)


@pytest.fixture
def real_condition_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(llm_pick, "_condition_only", REAL_CONDITION_ONLY)


@pytest.fixture(autouse=True)
def no_cell_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.table_binding import cell_pick

    async def judge(question, understanding, tbl_nm, groups):
        return {"fits": "아니오", "picks": {}, "reason": "테스트"}, "test"

    monkeypatch.setattr(cell_pick, "judge", judge)


@pytest.fixture(autouse=True)
def no_composite_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """복합 판별(Gemma)은 테스트에서 늘 '단순' (네트워크 없이).

    복합 경로는 test_composite 몫.
    """
    from app.services.calculation import composite

    async def gate(question):
        return {"composite": False, "why": "테스트"}

    monkeypatch.setattr(composite, "_gate", gate)


@pytest.fixture(autouse=True)
def no_talk_split_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """대화 정리 말 나누기를 LLM 없이 정규식 규칙으로 처리한다."""
    from app.services.ask import ask_session

    async def split(question, trace):
        return None

    monkeypatch.setattr(ask_session, "split_talk", split)


@pytest.fixture(autouse=True)
def no_rephrase_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """질문 풀어 쓰기(LLM)는 테스트에서 부르지 않는다: 모든 말을 분명한 질문으로 보고 그대로 쓴다.

    그 동작은 real_rephrase 를 쓰는 테스트 몫.
    """
    monkeypatch.setattr(rephrase, "_leftover", lambda question: ([], True))


@pytest.fixture
def real_rephrase(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rephrase, "_leftover", REAL_LEFTOVER)


@pytest.fixture(autouse=True)
def no_dict_meaning_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """사전 지름길의 뜻 대조(Gemma)는 테스트에서 늘 '같음' (네트워크 없이)."""
    from app.services.table_binding import dict_binding

    async def same(question, understanding, spec):
        return {"same": True, "why": "테스트"}

    monkeypatch.setattr(dict_binding, "same_meaning", same)


@pytest.fixture(autouse=True)
def no_recell_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.table_binding import recell

    async def judge(text):
        return {"picks": []}, "test"

    monkeypatch.setattr(recell, "judge", judge)


@pytest.fixture(autouse=True)
def request_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(qa.request_log, "REQUEST_LOG", tmp_path / "requests.jsonl")
    monkeypatch.setattr(qa.request_log, "MISSING_LOG", tmp_path / "missing.jsonl")
    return tmp_path


@pytest.fixture(autouse=True)
def ask_sessions(monkeypatch: pytest.MonkeyPatch) -> dict:
    store: dict = {"sessions": {}, "turns": []}

    async def load(session_id, at):
        return store["sessions"].get(session_id), False

    async def save(session_id, state, conn=None):
        store["sessions"][session_id] = state

    async def log_turn(session_id, user_id, turn_no, question, *rest):
        store["turns"].append((session_id, turn_no, question))

    monkeypatch.setattr(ask_session, "load", load)
    monkeypatch.setattr(ask_session, "save", save)
    monkeypatch.setattr(ask_session, "log_turn", log_turn)
    monkeypatch.setattr(ask_session, "turn_writer", memory_turn_writer(store["sessions"]))
    return store


class NoDb:
    """turn_writer 가 넘기는 연결 대신: 대화 목록 저장(conversations.touch)은 하지 않는다."""

    async def execute(self, *args, **kwargs):
        return None


def memory_turn_writer(sessions: dict):
    """한 턴 저장을 메모리로 (ask_session.turn_writer).

    이어 가는 대화인데 상태가 없으면 지운 대화다.
    """

    @contextlib.asynccontextmanager
    async def writer(session_id, user_id, continuing):
        yield None if continuing and session_id not in sessions else NoDb()

    return writer


@pytest.fixture(autouse=True)
def no_latest_month(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        population_latest, "components_many", lambda codes, sex="계", period=None: {}
    )


@pytest.fixture(autouse=True)
def no_question_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "question_cache", False)


@pytest.fixture(autouse=True)
def no_kosis_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """askflow 칸 고르기의 KOSIS 바로 받기는 끄고 시작한다.

    받기를 보는 테스트는 그 안에서 다시 켠다.
    """
    from app.askflow.exec import ondemand

    monkeypatch.setattr(ondemand, "ENABLED", False)


@pytest.fixture(autouse=True)
def forget_gave_up_tables() -> None:
    """앞 테스트에서 못 받은 표를 기억한 채로 시작하지 않는다."""
    from app.services.statistics import table_cache

    table_cache._gave_up.clear()
