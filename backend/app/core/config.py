from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "kosis-ai-service"
    debug: bool = False

    kosis_api_key: str = ""
    kosis_base_url: str = "https://kosis.kr/openapi"

    hcx_api_key: str = ""
    hcx_base_url: str = "https://clovastudio.stream.ntruss.com"
    hcx_max_concurrency: int = 3
    hcx_retry_budget_seconds: float = 15.0
    question_cache: bool = True
    plan_cache: bool = False
    understand_merged: Literal["off", "gemma"] = "off"
    # 답이 나간 뒤 Gemma 1회가 그 답이 질문에 맞는지 판정하고, 틀렸다고 보면 한 번 다시 계산한다
    # (app/services/answer_judge.py, ask_session._judged). 사전 지표로 답했으면 통계표 찾기로,
    # 통계표에서 계산했으면 그 표를 빼고 다음 후보로. 다시 한 답이 판정을 통과할 때만 바꾼다.
    # 함께 켜지는 것: 조건이 모두 맞고 2위와 점수 차가 큰 1위 표는 검토(llm_pick)를 건너뛴다.
    # 기본은 켬 (ANSWER_JUDGE=false 로 끈다). GEMMA_BASE_URL 이 없으면 켜도 판정하지
    # 않는다 (CI · Gemma 없는 서버는 그대로 꺼진 것과 같다)
    answer_judge: bool = True
    # 값 없는 실패도 행동 고리로 (docs/agent_redesign_2026-11-26.md 2-8 · 3-3): 표 경로가 값을 못
    # 내고 통계표 안내(또는 표 경로에서 온 partial_match)로 끝난 새 질문을 Gemma 판정 없이 실패
    # 이유 + 검사(table_check)로 행동(repick · retable · replan)을 골라 다시 계산한다.
    # ANSWER_JUDGE 와 따로 켠다 (판정을 끈 채로도 돈다: 고친 값을 판정 없이 받는다).
    # 기본은 켬 (AGENT_ON_FAILURE=false 로 끈다). 값이 비공개 · 결측뿐인 실패는 들이지 않는다
    # (실패 종류 skip_kind 로 행동을 나눈다)
    agent_on_failure: bool = True
    # 표 경로 지표 이름: 칸 이름을 이어 붙인 이름이 뜻이 어긋나기 쉬우면 HCX-DASH-002 가 다시
    # 짓는다 (app/services/cell_name.py, 11/30 시험). 끄면 규칙 이름만
    cell_name_llm: bool = False
    # 질문 분해가 찾은 '빠진 대상'을 통계표로 채울 때 한 질문에 계산하는 최대 개수 (대상마다
    # 표 찾기 · LLM 호출이 든다). 3이면 지표 3개까지 물은 질문은 사전 답이 모두 놓쳐도 다 채운다.
    # 넘친 대상은 계산하지 않고 답 끝에 알린다 (ASKED_FILL_MAX)
    asked_fill_max: int = 3
    # 질문 분해가 물은 대상과 답한 지표를 맞출 때, 글자 · 사전 이름 · 규칙(asked.same_target)으로
    # 못 맞춘 짝을 Gemma 에게 뜻으로 한 번 더 묻는다 (asked.match_by_meaning). 물은 대상은 사용자의
    # 말이고 답의 지표는 시스템 이름이라, 끄면 규칙이 못 잡는 말을 빠진 대상으로 세어 다른 표 값을
    # 덧붙인다. Gemma 를 못 쓰면 묻지 않는다 (ASKED_SAME_LLM=false 로 끔)
    asked_same_llm: bool = True
    # 답 판정 입력에 "고른 항목이 그 표의 합계 칸일 때 같은 축의 다른 칸 이름"을 더한다. 판정은 고른
    # 칸 이름만 봐서, 조건을 버린 전체 값('가구-계')을 표 제목만 보고 통과시켰다
    # (JUDGE_SIBLING_CELLS)
    judge_sibling_cells: bool = True
    # 답 판정 입력에 "표에서 바로 계산한 답이 쓴 통계표의 집계 대상(통계표 주석)"을 더한다. 판정은
    # 표 이름만 봐서, 질문의 기준('90일 초과')과 표의 기준('1년 초과')이 다른 답을 통과시켰다
    # (JUDGE_TABLE_SCOPE)
    judge_table_scope: bool = True
    # 이어 묻는 말 판단을 LLM이 먼저: 직전 질문 · 조건 · 답을 주고
    # followup / new / unclear 와 혼자 서는 완전한 질문 한 문장을 받아 새 질문 경로에 넣는다.
    # 켜지면 ratio_followup 부터 뒤의 코드 규칙(비율 후속 · 지역만 바꾸기 · 구별로 · 구성비로 ·
    # 사람 수 묻기)과 변경 추출은 쓰지 않는다. 그보다 앞의 규칙(되묻기 답 · 인사 · 완전한 질문
    # complete_question · 요약 · 출처 · 왜)은 그대로 먼저 돈다. 복원 호출이 실패하면 기존 경로로.
    # 기본은 끔 (FOLLOW_RESTATE=true 로 켠다). 꺼지면 지금 구조(규칙 + FOLLOW_SYSTEM 변경 추출)
    follow_restate: bool = False
    # FOLLOW_RESTATE=true 와 함께 켤 때만: 확실한 코드 규칙
    # (비율 후속 · 지역만 바꾸기 · 구별로)이 잡는 말은 LLM 복원 없이 그 규칙으로 처리하고,
    # 나머지만 LLM 복원으로 보낸다. 직전 답이 정상(ok)일 때만 규칙을 쓴다 (거절된 조건을
    # 이어받지 않게). 기본은 끔 (FOLLOW_SURE_RULES=true 로 켠다)
    follow_sure_rules: bool = False
    # 이어 묻기 복원(FOLLOW_RESTATE)에 쓸 LLM. gemma 는 GEMMA_BASE_URL 필요.
    # gemma 가 실패해도 HCX 로 넘기지 않는다 (비교 실험이 섞이지 않게): 복원은 기존 경로로
    # 가고 흐름에 "실패"가 남는다. 기본은 hcx
    follow_llm: Literal["hcx", "gemma"] = "hcx"
    # 이어 묻기 라우터 (12/04 실험, FOLLOW_ROUTER=true 로 켠다). 앞 대화가 있으면 규칙보다 먼저
    # LLM(follow_llm)이 대화 기록 전체(질문 + 답 첫 줄)를 보고 new · followup · chart · summary ·
    # unclear 로 가르고, 통계를 묻는 말이면 혼자 서는 완전한 질문으로 다시 써 새 질문 경로로
    # 보낸다. 되묻기 답 · 인사 · 범위 밖 검사는 그대로 먼저 돈다. 호출이 실패하면 기존 경로로
    follow_router: bool = False
    # 조건 → 칸 잇기 1단계 (app/services/binding.py, docs/cell_binding_design_2026-11-23.md).
    # true: 바로 계산이 표 하나를 계산할 때 같은 표로 잇기를 돌려 처리 기록에만 남긴다
    # (답은 그대로).
    # 평가할 때 BINDING_SHADOW=true로 켜고 scripts/binding_compare.py로 견준다
    binding_shadow: bool = False
    binding_use: bool = True
    binding_dict_shadow: bool = False
    binding_dict_gate: bool = True
    binding_recell: bool = True

    search_llm: Literal["auto", "hcx", "gemma"] = "auto"
    gemma_base_url: str = ""
    gemma_api_key: str = ""
    gemma_model: str = "gemma-4-31b"
    gemma_timeout: float = 30.0
    # 보고서 에이전트 · 보고서 문장을 쓰는 LLM과 생성 전체 시간 제한
    # (넘으면 504, 보고서는 그대로 draft).
    # auto: Gemma 를 먼저 쓰고, 닿지 않거나 오류면 HCX-007 (GEMMA_BASE_URL 이 없으면 HCX-007)
    report_llm: Literal["auto", "hcx", "gemma"] = "auto"
    report_timeout: float = 30.0

    api_docs: bool = False

    database_url: str = "postgresql+psycopg://kosis@localhost:5432/kosis"

    jwt_secret_key: str = ""
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    session_max_days: int = 30
    cookie_secure: bool | None = None

    admin_allow_ips: str = ""

    mail_backend: Literal["smtp", "console"] = "console"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    mail_from_name: str = "LIKE SNAKE"

    embedding_backend: Literal["clova", "local", "off"] = "clova"
    llm_pick: bool = True
    llm_pick_mode: Literal["filter", "pick", "pick_decided", "resolve"] | None = None
    llm_pick_together: bool = False
    search_plan: bool = True
    handoff_alternatives: bool = False
    # 대안 답변: 답변 불가 대신 조건 하나(연도 · 연령 구간 · 지역 단위)를 가장 가까운 것으로 바꿔
    # 값을 주고 첫 문장에 바꾼 것을 밝힌다 (docs/clarify_refusal_spec_2026-11-27.md)
    alternative_answer: bool = True
    handoff_cell_llm: bool = True

    @field_validator("admin_allow_ips")
    @classmethod
    def _check_admin_ips(cls, value: str) -> str:
        for item in value.split(","):
            if item.strip():
                try:
                    ip_network(item.strip(), strict=False)
                except ValueError as e:
                    raise ValueError(
                        f"ADMIN_ALLOW_IPS의 '{item.strip()}'은 IP나 대역이 아닙니다"
                    ) from e
        return value

    @property
    def admin_networks(self) -> list[IPv4Network | IPv6Network]:
        return [
            ip_network(i.strip(), strict=False)
            for i in self.admin_allow_ips.split(",")
            if i.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
