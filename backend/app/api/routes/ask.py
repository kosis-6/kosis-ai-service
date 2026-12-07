import logging
import math
import time
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path

from app.api.deps import OptionalUser
from app.askflow import legacy as askflow_legacy
from app.askflow.llm import LLMBadOutput, LLMRequestError, LLMUnavailable
from app.core.config import get_settings
from app.core.stats_db import StatsNotLoadedError
from app.schemas.ask import AskProgress, AskRequest, AskResponse, ProgressId
from app.services.ask import ask_session
from app.services.llm.hcx_client import HcxError
from app.services.observability import progress, request_log

router = APIRouter(tags=["질문 답변"])
logger = logging.getLogger(__name__)
STATS_UNAVAILABLE = "통계 자료를 잠시 불러오지 못했습니다. 잠시 후 다시 질문해 주세요."


@router.post("/ask", summary="질문에 답하기")
async def ask(body: AskRequest, user: OptionalUser) -> AskResponse:
    start = time.perf_counter()
    res, error = None, None
    question = body.question
    try:
        progress_request = progress.begin(body.progress_id)
    except progress.ProgressInUse as e:
        raise HTTPException(status_code=409, detail="이미 진행 중인 요청 ID입니다.") from e
    try:
        if get_settings().ask_flow == "integrated":
            # 통합 실험판 (대화 계층 + askflow 엔진). 화면 모양 · 대화 저장은 integrated_screen
            from app.agent import integrated_screen

            res = await integrated_screen.handle(
                body.session_id, question, user.id if user else None
            )
        elif get_settings().ask_flow == "askflow":
            # 새 흐름 (재설계 그래프). 선택지 버튼 값은 말로 함께 오므로 selections 는 쓰지 않는다
            res = await askflow_legacy.handle(body.session_id, question, user.id if user else None)
        else:
            res = await ask_session.handle(
                body.session_id,
                question,
                user.id if user else None,
                body.selections,
                chart_view=body.chart_view,
            )
        question = res.get("question") or question
    except StatsNotLoadedError as e:
        error = f"StatsNotLoadedError: {e}"
        raise HTTPException(status_code=503, detail=STATS_UNAVAILABLE) from e
    except (LLMUnavailable, LLMRequestError, LLMBadOutput) as e:
        # 새 흐름의 AI 서버 문제 (연결 실패 · 모델 이름 거절 · 읽을 수 없는 출력) → 500 대신 안내
        error = f"{type(e).__name__}: {e}"
        raise HTTPException(
            status_code=502,
            detail="답을 만드는 AI 서버에 연결하지 못했습니다. 잠시 후 다시 질문해 주세요.",
        ) from e
    except HcxError as e:
        error = f"HcxError: {e}"
        if e.is_rate_limit:
            after = math.ceil(e.retry_after) if e.retry_after else None
            raise HTTPException(
                status_code=429,
                detail="요청이 많아 잠시 후 다시 질문해 주세요."
                + (f" (약 {after}초 뒤)" if after else ""),
                headers={"Retry-After": str(after)} if after else None,
            ) from e
        detail = (
            "질문을 해석하는 AI 서버에 잠시 연결하지 못했습니다. 잠시 후 다시 질문해 주세요."
            if e.is_transient
            else "질문을 해석하는 AI 서버가 응답하지 못했습니다. 잠시 후 다시 질문해 주세요."
        )
        raise HTTPException(status_code=502, detail=detail) from e
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        progress.end(progress_request)
        elapsed_ms = round((time.perf_counter() - start) * 1000)
        try:
            request_log.log_request(
                question, res, error, elapsed_ms, user_id=user.id if user else None
            )
            if res is not None:
                request_log.log_missing(question, res)
        except OSError:
            logger.exception("요청 기록 실패")
    return AskResponse(**res)


@router.get("/ask/reflect/{reflect_id}", summary="답 뒤 자기 점검 결과 (새 흐름, 시험)")
async def ask_reflect(reflect_id: Annotated[str, Path(max_length=32)]) -> dict:
    """checking · rechecking(note) · same · kept · revised(note, answer) · error. 없으면 404"""
    got = askflow_legacy.reflect_result(reflect_id)
    if got is None:  # 통합판 점검 (agent/integrated_reflect, INTEGRATED_REFLECT)
        from app.agent import integrated_reflect

        got = integrated_reflect.result(reflect_id)
    if got is None:
        raise HTTPException(status_code=404, detail="점검 기록이 없습니다.")
    return got


@router.get("/ask/progress/{progress_id}", summary="답을 기다리는 동안 처리 단계 보기")
async def ask_progress(progress_id: Annotated[ProgressId, Path()]) -> AskProgress:
    return AskProgress(steps=progress.get(progress_id))
