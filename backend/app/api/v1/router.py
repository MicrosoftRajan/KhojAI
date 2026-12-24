from fastapi import APIRouter

from app.api.v1 import auth, chat, documents, health, indexing, processing, workspaces

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(workspaces.router)
api_router.include_router(documents.router)
api_router.include_router(processing.router)
api_router.include_router(indexing.router)
api_router.include_router(chat.router)
