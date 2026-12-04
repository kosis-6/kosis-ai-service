from typing import Any

from pydantic import BaseModel, Field

from app.schemas.ask import Question, SessionId


class SearchRequest(BaseModel):
    question: Question = Field(
        examples=["2010년 한국국적 취득자 중 혼인 귀화자 여자 통계표"],
    )
    session_id: SessionId | None = Field(
        default=None,
        description="없으면 새로 만들어 응답에 돌려준다. 되묻기에 답할 때 같은 값을 보낸다",
    )
    selections: dict[str, str] | None = Field(
        default=None,
        description="화면 버튼으로 고른 값 (family_id / target / sex / edition=선택지의 연도 또는"
        " tbl_id). "
        "있으면 답 문자열 매칭 대신 쓴다",
        examples=[{"target": "혼인 귀화자", "sex": "여"}],
    )
    top_k: int = Field(default=3, ge=1, le=5, description="추천 표 개수 (1순위 + 다른 패밀리)")
    debug: bool = Field(default=False, description="검색 후보·슬롯 수정 내역·단계별 시간 포함")


class SearchResponse(BaseModel):
    session_id: str
    status: str = Field(
        description="ok / partial_match / clarify / ambiguous / out_of_scope / not_statistics"
        " / parse_error"
    )
    answer: str = Field(description="화면에 그대로 보여줄 안내 문장")
    parsed: dict[str, Any] = Field(description="질의 분석 결과 (슬롯)")
    clarify: dict[str, Any] | None = Field(
        description="clarify면 멤버·판 선택지 (level=member, axes, combos=표가 있는 조합), "
        "ambiguous면 패밀리 선택지 (level=family, families)"
    )
    recommendations: list[dict[str, Any]] = Field(description="추천 통계표 (1순위가 확정 표)")
    together: list[dict[str, Any]] = Field(
        default_factory=list,
        description="1순위 표와 함께 봐야 하는 표. 한 통계가 여러 표로 나뉜 경우에만 있다 "
        "(예: 외국인 아내 표 + 외국인 남편 표)",
    )
    notice: str | None = Field(description="불충족 조건 등 고지")
    reason: str | None = Field(
        default=None,
        description="거절(out_of_scope 등)한 경우 판정 근거 (범위 밖 단어·LLM 검토·점수)",
    )
    debug: dict[str, Any] | None = None
