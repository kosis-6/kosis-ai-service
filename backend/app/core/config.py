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
    # /ask 가 쓰는 흐름: legacy(기존 경로) · askflow(재설계 그래프, askflow/legacy.py). 기본 legacy
    # integrated: 통합 실험판 (대화 계층 + askflow 엔진, agent/integrated.py)
    ask_flow: Literal["legacy", "askflow", "integrated"] = "legacy"
    plan_cache: bool = False
    understand_merged: Literal["off", "gemma"] = "off"
    cell_name_llm: bool = False
    asked_fill_max: int = 3
    asked_same_llm: bool = True
    follow_restate: bool = True
    follow_sure_rules: bool = False
    follow_llm: Literal["hcx", "gemma"] = "gemma"
    binding_shadow: bool = False
    binding_use: bool = True
    binding_dict_shadow: bool = False
    binding_dict_gate: bool = True
    binding_recell: bool = True
    plan_binding: Literal["off", "shadow", "on"] = "off"

    search_llm: Literal["auto", "hcx", "gemma"] = "auto"
    gemma_base_url: str = ""
    gemma_api_key: str = ""
    gemma_model: str = "qwen4-35b-a3b"
    gemma_timeout: float = 30.0
    report_llm: Literal["auto", "hcx", "gemma"] = "auto"
    # 답 문장을 LLM이 질문에 맞게 다시 쓴다 (services/presentation/llm_wording.py).
    # 숫자는 코드가 만든 값을 자리표시자로만 넘기고, 검증에 걸리면 템플릿 문장을 그대로 둔다.
    # gemma: Gemma 서버(GEMMA_MODEL), claude: Anthropic API(ANSWER_LLM_CLAUDE_MODEL), off: 끔.
    # 고른 쪽의 주소 · 키(GEMMA_BASE_URL · ANTHROPIC_API_KEY)가 없으면 쓰지 않는다
    answer_llm: Literal["off", "gemma", "claude"] = "gemma"
    answer_llm_claude_model: str = "claude-sonnet-5-5"
    answer_llm_timeout: float = 8.0
    anthropic_api_key: str = ""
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

    # 질문 임베딩: clova(CLOVA bge-m3) · local(앱 안 CPU) · remote(GPU 서버 bge-m3) · off
    embedding_backend: Literal["clova", "local", "remote", "off"] = "clova"
    # remote 일 때 주소(…/v1)와 키. 키가 비면 GEMMA_API_KEY(같은 GPU 서버 키)를 쓴다
    embedding_remote_url: str = ""
    embedding_remote_key: str = ""
    llm_pick: bool = True
    llm_pick_mode: Literal["filter", "pick", "pick_decided", "resolve"] | None = None
    llm_pick_together: bool = False
    search_plan: bool = True
    handoff_alternatives: bool = False
    alternative_answer: bool = True
    handoff_cell_llm: bool = True

    @field_validator("answer_llm", mode="before")
    @classmethod
    def _answer_llm_from_flag(cls, value: object) -> object:
        """실험 때 쓰던 ANSWER_LLM=true/false도 받는다 (true는 gemma, false는 off)."""
        if isinstance(value, bool):
            return "gemma" if value else "off"
        if isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "on"):
            return "gemma"
        if isinstance(value, str) and value.strip().lower() in ("false", "0", "no", ""):
            return "off"
        return value.strip().lower() if isinstance(value, str) else value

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
