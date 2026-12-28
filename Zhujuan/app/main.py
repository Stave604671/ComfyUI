"""烛卷后端入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import backup, config, db, film, quick
from .routers import books, model, settings, system, video
from .routers import quick as quick_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    quick.reconcile_stale()
    film.reconcile_stale()
    backup.maybe_import_on_startup()
    yield


app = FastAPI(title="烛卷 Zhujuan", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def backup_after_write(request: Request, call_next):
    response = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and response.status_code < 400 and request.url.path.startswith("/api/"):
        backup.mark_saved()
    return response


app.include_router(system.router, prefix="/api")
app.include_router(books.router, prefix="/api")
app.include_router(settings.router, prefix="/api")
app.include_router(model.router, prefix="/api")
app.include_router(video.router, prefix="/api")
app.include_router(quick_router.router, prefix="/api")


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# 如果前端已有构建产物 web/dist，则直接托管（开发时也可由 Vite/nginx 提供）
_dist = config.ROOT / "web" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="web")
