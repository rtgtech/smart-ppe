from typing import Any

from contextlib import asynccontextmanager
import json
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.routes import assistant_queries, entry, operations, voice, workers
from app.core.config import get_settings
from app.core.logging import configure_logging, log_session_event, session_id_var
from app.db.session import engine
from sqlalchemy import event
from app.db.init_db import init_db
from app.services.vision import (
    health_snapshot,
    router as vision_router,
    start_vision_services,
    stop_vision_services,
)


# Configure logging before application startup.
configure_logging()

settings = get_settings()

@asynccontextmanager
async def lifespan(app: FastAPI):
    print("App started")
    init_db()

    if settings.deployment_role != "central":
        await start_vision_services()

    await entry.start_entry_services()
    
    yield

    await entry.stop_entry_services()
    stop_vision_services()
    

    print("App stopped")

app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.middleware("http")
async def log_http_session(request: Request, call_next):
    session_id = request.headers.get("x-session-id") or str(uuid.uuid4())
    token = session_id_var.set(session_id)
    body = await request.body()
    log_session_event("HTTP REQUEST %s %s headers=%s body=%s", request.method, request.url.path,
                      dict(request.headers), body.decode("utf-8", errors="replace"))
    response = await call_next(request)
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk)
    response_body = b"".join(chunks)
    log_session_event("HTTP RESPONSE %s %s status=%s headers=%s body=%s", request.method,
                      request.url.path, response.status_code, dict(response.headers),
                      response_body.decode("utf-8", errors="replace"))
    from starlette.responses import Response
    rebuilt = Response(content=response_body, status_code=response.status_code,
                       headers=dict(response.headers), media_type=response.media_type)
    rebuilt.headers["x-session-id"] = session_id
    session_id_var.reset(token)
    return rebuilt


@event.listens_for(engine, "before_cursor_execute")
def log_database_activity(conn, cursor, statement, parameters, context, executemany):
    log_session_event("DATABASE SQL %s params=%s executemany=%s", statement, parameters, executemany)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Deprecated so code removed
# @app.on_event("startup")
# async def on_startup() -> None:
    


# @app.on_event("shutdown")
# async def on_shutdown() -> None:
#     await entry.stop_entry_services()
#     stop_vision_services()




@app.get("/health")
def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "role": settings.deployment_role,
        "vision": (
            health_snapshot()
            if settings.deployment_role != "central"
            else {"status": "disabled"}
        ),
    }


app.include_router(
    workers.router,
    prefix=settings.api_v1_prefix,
)

app.include_router(
    operations.router,
    prefix=settings.api_v1_prefix,
)

app.include_router(
    entry.router,
    prefix=settings.api_v1_prefix,
)

app.include_router(
    assistant_queries.router,
    prefix=settings.api_v1_prefix,
)

app.include_router(
    voice.router,
    prefix=settings.api_v1_prefix,
)

app.include_router(vision_router)
