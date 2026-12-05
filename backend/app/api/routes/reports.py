import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response

from app.api.deps import CurrentUser
from app.core.config import get_settings
from app.schemas.reports import ReportCreate, ReportRead
from app.services.reporting import reports
from app.services.reporting.reports import ReportError


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/reports", tags=["통합 보고서"], dependencies=[Depends(no_store)])
ReportId = Annotated[int, Path(ge=1)]
STATUS = {
    reports.NOT_FOUND: 404,
    reports.NOT_REPORTABLE: 409,
    reports.FULL: 409,
    reports.BAD_ORDER: 422,
    reports.EMPTY: 409,
    reports.CHANGED: 409,
    reports.OTHER_TALK: 409,
}


def _http(e: ReportError) -> HTTPException:
    return HTTPException(status_code=STATUS.get(e.code, 400), detail=e.message)


@router.post("", summary="보고서 만들기 (대화창 [보고서]: 고른 답으로)", status_code=201)
async def create_report(body: ReportCreate, user: CurrentUser) -> ReportRead:
    """고른 답(turn_ids)으로 보고서를 만든다.

    한 대화의 답만 담을 수 있다. generate가 true면 문장 생성까지 한 번에 한다 (생성이 실패해도 만든
    보고서는 남는다).
    """
    try:
        found = await reports.create(
            user.id, body.title, body.purpose, body.turn_ids, body.session_id, body.chart_views
        )
    except ReportError as e:
        raise _http(e) from e
    if body.generate:
        return await _generated(user.id, found["id"])
    return ReportRead(**found)


@router.get("/{report_id}", summary="보고서 하나")
async def get_report(report_id: ReportId, user: CurrentUser) -> ReportRead:
    found = await reports.detail(user.id, report_id)
    if found is None:
        raise HTTPException(status_code=404, detail="보고서가 없습니다.")
    return ReportRead(**found)


async def _generated(user_id: int, report_id: int) -> ReportRead:
    try:
        found = await asyncio.wait_for(
            reports.generate(user_id, report_id), timeout=get_settings().report_timeout
        )
    except TimeoutError as e:
        raise HTTPException(
            status_code=504, detail="보고서를 만드는 데 시간이 너무 걸렸습니다. 다시 시도해 주세요."
        ) from e
    except ReportError as e:
        raise _http(e) from e
    return ReportRead(**found)
