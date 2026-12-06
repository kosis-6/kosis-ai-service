from fastapi import APIRouter

from app.api.routes import admin, ask, ask_v2, auth, conversations, health, reports, search

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(ask.router)
api_router.include_router(ask_v2.router)  # 새 흐름 시험용 (askflow, 12/05)
api_router.include_router(conversations.router)
api_router.include_router(reports.router)
api_router.include_router(search.router)
