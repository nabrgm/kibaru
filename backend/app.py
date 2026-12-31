"""FastAPI server for ORTM Search (supports both `/` and `/ortm` path prefixes)."""
from __future__ import annotations

import collections
import gzip
import hmac
import io
import json
import logging
import os
import shutil
import tarfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from backend.search_engine import ORTMSearchEngine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ortm_search.app")

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_HTML = ROOT_DIR / "frontend" / "index.html"
GAZETTEER_PATH = Path(__file__).resolve().parent / "gazetteer.json"
DEFAULT_MANIFEST = ROOT_DIR / "data" / "manifest.json"

SQLITE_PATH = Path(os.environ.get("ORTM_SQLITE_PATH", str(ROOT_DIR / "data" / "ortm_archive.sqlite")))
GZIP_PATH = Path(os.environ.get("ORTM_GZIP_PATH", str(ROOT_DIR / "data" / "ortm_archive.sqlite.gz")))
MANIFEST_PATH = Path(os.environ.get("ORTM_MANIFEST_PATH", str(DEFAULT_MANIFEST)))

ORTM_GCS_URI = os.environ.get("ORTM_GCS_URI", "").strip()
ORTM_MANIFEST_GCS_URI = os.environ.get("ORTM_MANIFEST_GCS_URI", "").strip()
INTERNAL_KEY = os.environ.get("SAAMA_INTERNAL_KEY", "").strip()

engine = ORTMSearchEngine(SQLITE_PATH, GAZETTEER_PATH)
_reload_lock = threading.Lock()
_reload_state: dict[str, Any] = {"running": False, "last_status": "idle", "last_error": "", "last_reload_at": ""}


def _parse_gcs_uri(uri: str) -> tuple[str, str]:
    rest = uri.strip()[5:]
    bucket, blob = rest.split("/", 1)
    return bucket, blob


def _download_from_gcs(*, force: bool = False) -> dict[str, Any]:
    """Download ortm_archive.sqlite.gz + manifest.json from GCS and decompress atomically."""
    if not ORTM_GCS_URI:
        return {"status": "local_only", "ready": engine.is_ready()}
    if not force and SQLITE_PATH.exists() and SQLITE_PATH.stat().st_size > 0:
        return {"status": "already_present", "ready": True}

    t0 = time.perf_counter()
    from google.cloud import storage

    client = storage.Client()
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    GZIP_PATH.parent.mkdir(parents=True, exist_ok=True)

    # Download manifest first if configured
    if ORTM_MANIFEST_GCS_URI:
        mb, mblob = _parse_gcs_uri(ORTM_MANIFEST_GCS_URI)
        try:
            raw_m = client.bucket(mb).blob(mblob).download_as_bytes()
            tmp_m = Path("/tmp/ortm_manifest.json.tmp")
            tmp_m.write_bytes(raw_m)
            os.replace(tmp_m, MANIFEST_PATH)
        except Exception as exc:
            logger.warning("Failed to fetch GCS manifest: %s", exc)

    gb, gblob = _parse_gcs_uri(ORTM_GCS_URI)
    tmp_gz = GZIP_PATH.with_suffix(".gz.tmp")
    logger.info("Downloading %s -> %s", ORTM_GCS_URI, tmp_gz)
    client.bucket(gb).blob(gblob).download_to_filename(str(tmp_gz))
    os.replace(tmp_gz, GZIP_PATH)

    tmp_sq = SQLITE_PATH.with_suffix(".sqlite.tmp")
    logger.info("Decompressing %s -> %s", GZIP_PATH, tmp_sq)
    with gzip.open(GZIP_PATH, "rb") as f_in, tmp_sq.open("wb") as f_out:
        shutil.copyfileobj(f_in, f_out, length=1024 * 1024)
    os.replace(tmp_sq, SQLITE_PATH)

    stats = engine.swap_database(SQLITE_PATH)
    elapsed = round(time.perf_counter() - t0, 2)
    logger.info("ORTM archive ready (%s stories) in %.2fs", stats.get("story_count"), elapsed)
    return {"status": "reloaded", "elapsed_s": elapsed, "story_count": stats.get("story_count")}


def _run_background_reload() -> None:
    try:
        res = _download_from_gcs(force=True)
        _reload_state.update({
            "running": False,
            "last_status": res.get("status", "ok"),
            "last_error": "",
            "last_reload_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
    except Exception as exc:
        logger.exception("Background reload failed")
        _reload_state.update({"running": False, "last_status": "error", "last_error": str(exc)})


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if ORTM_GCS_URI and not engine.is_ready():
        try:
            _download_from_gcs(force=False)
        except Exception:
            logger.exception("Startup GCS download failed")
    elif engine.is_ready():
        stats = engine.get_stats()
        logger.info("ORTM Archive loaded locally: %d stories", stats.get("story_count", 0))
    yield


app = FastAPI(title="Kibaru — ORTM Archive API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def _read_manifest() -> dict[str, Any]:
    for p in (MANIFEST_PATH, DEFAULT_MANIFEST):
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                pass
    stats = engine.get_stats()
    return {
        "schema_version": 1,
        "story_count": stats.get("story_count", 0),
        "broadcast_count": stats.get("broadcast_count", 0),
        "min_date": stats.get("min_date", ""),
        "max_date": stats.get("max_date", ""),
    }


class AskBody(BaseModel):
    q: str
    limit: int = 8


router = APIRouter()


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="7" fill="#141413"/>'
        '<rect x="6" y="10" width="20" height="14" rx="2.5" fill="none" stroke="#FAF9F6" stroke-width="2"/>'
        '<polyline points="20 5 16 10 12 5" fill="none" stroke="#FAF9F6" stroke-width="2" stroke-linecap="round"/>'
        '<polygon points="14 14 20 17 14 20" fill="#F59E0B"/>'
        '</svg>'
    )
    return HTMLResponse(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/", response_class=HTMLResponse)
def serve_home():
    if not FRONTEND_HTML.exists():
        raise HTTPException(status_code=404, detail="Frontend not found")
    return HTMLResponse(
        FRONTEND_HTML.read_text(encoding="utf-8"),
        headers={"Cache-Control": "public, max-age=120"},
    )


@router.get("/healthz")
def healthz():
    ready = engine.is_ready()
    stats = engine.get_stats() if ready else {}
    return {
        "ok": True,
        "ready": ready,
        "stories": stats.get("story_count", 0),
        "hosted_mode": engine.hosted_mode,
    }


@router.get("/api/stats")
def api_stats():
    stats = engine.get_stats()
    manifest = _read_manifest()
    stats["updated_at_utc"] = manifest.get("updated_at_utc", "")
    stats["gzip_size_bytes"] = manifest.get("gzip_size_bytes", 0)
    stats["sqlite_size_bytes"] = manifest.get("sqlite_size_bytes", 0)
    return JSONResponse(stats, headers={"Cache-Control": "public, max-age=120"})


@router.get("/api/manifest")
def api_manifest():
    return JSONResponse(_read_manifest(), headers={"Cache-Control": "public, max-age=120"})


@router.get("/api/search")
def api_search(
    q: str = Query(default="", max_length=300),
    series: str = Query(default="", max_length=60),
    date_from: str = Query(default="", alias="from", max_length=12),
    date_to: str = Query(default="", alias="to", max_length=12),
    sort: str = Query(default="auto", max_length=20),
    limit: int = Query(default=20, ge=1, le=60),
    offset: int = Query(default=0, ge=0, le=5000),
):
    if not engine.is_ready():
        raise HTTPException(status_code=503, detail="Archive database is loading")
    res = engine.search(
        q,
        series=series,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return JSONResponse(res, headers={"Cache-Control": "public, max-age=60"})


@router.get("/api/story/{story_id}")
def api_story(story_id: str, q: str = Query(default="", max_length=300)):
    if not engine.is_ready():
        raise HTTPException(status_code=503, detail="Archive database is loading")
    story = engine.get_story(story_id, q=q)
    if story is None:
        raise HTTPException(status_code=404, detail="Reportage introuvable")
    return JSONResponse(story, headers={"Cache-Control": "public, max-age=300"})


_ask_rl_lock = threading.Lock()
_ask_ip_hits: dict[str, collections.deque[float]] = {}
_ask_daily_state: dict[str, Any] = {"day": "", "count": 0}


def _check_ask_rate_limit(request: Request) -> None:
    if os.environ.get("PUBLIC_ASK_RATE_LIMIT", "0").strip() not in {"1", "true", "yes"}:
        return
    per_ip_min = max(1, int(os.environ.get("ASK_PER_IP_PER_MIN", "6")))
    daily_global = max(1, int(os.environ.get("ASK_DAILY_GLOBAL_LIMIT", "100")))
    now = time.time()
    today = time.strftime("%Y-%m-%d", time.gmtime(now))
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    client_ip = xff or (request.client.host if request.client else "unknown")

    with _ask_rl_lock:
        if _ask_daily_state["day"] != today:
            _ask_daily_state["day"] = today
            _ask_daily_state["count"] = 0
        if _ask_daily_state["count"] >= daily_global:
            raise HTTPException(
                status_code=429,
                detail="Limite quotidienne de Synthèse IA atteinte. La recherche plein texte reste illimitée.",
            )
        dq = _ask_ip_hits.setdefault(client_ip, collections.deque())
        cutoff = now - 60.0
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= per_ip_min:
            raise HTTPException(
                status_code=429,
                detail="Trop de requêtes de Synthèse IA. Réessayez dans une minute.",
            )
        dq.append(now)
        _ask_daily_state["count"] += 1


@router.post("/api/ask")
def api_ask(body: AskBody, request: Request):
    if engine.hosted_mode:
        raise HTTPException(
            status_code=403,
            detail="ai_disabled_in_hosted_mode",
        )
    if not engine.ai_enabled:
        raise HTTPException(
            status_code=400,
            detail="Configure GEMINI_API_KEY in your local environment to enable AI synthesis.",
        )
    _check_ask_rate_limit(request)
    q = (body.q or "").strip()
    if len(q) < 3:
        raise HTTPException(status_code=400, detail="Query too short")
    return engine.synthesize_answer(q, limit=max(3, min(12, int(body.limit))))


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatBody(BaseModel):
    messages: list[ChatMessage]
    series: str = ""
    limit: int = 8


@router.post("/api/chat/stream")
def api_chat_stream(body: ChatBody, request: Request):
    if not engine.is_ready():
        raise HTTPException(status_code=503, detail="Archive database is loading")
    if engine.hosted_mode:
        raise HTTPException(status_code=403, detail="ai_disabled_in_hosted_mode")
    if not body.messages:
        raise HTTPException(status_code=400, detail="Missing messages")
    last_user = next((m.content.strip() for m in reversed(body.messages) if m.role == "user" and m.content.strip()), "")
    if len(last_user) < 2:
        raise HTTPException(status_code=400, detail="Question trop courte")
    if engine.ai_enabled:
        _check_ask_rate_limit(request)

    msg_dicts = [{"role": m.role, "content": m.content} for m in body.messages]
    lim = max(3, min(12, int(body.limit)))

    def event_gen():
        for evt in engine.stream_chat(msg_dicts, series=(body.series or "").strip(), limit=lim):
            yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/chat")
def api_chat(body: ChatBody, request: Request):
    if not engine.is_ready():
        raise HTTPException(status_code=503, detail="Archive database is loading")
    if engine.hosted_mode:
        raise HTTPException(status_code=403, detail="ai_disabled_in_hosted_mode")
    if not body.messages:
        raise HTTPException(status_code=400, detail="Missing messages")
    if engine.ai_enabled:
        _check_ask_rate_limit(request)

    msg_dicts = [{"role": m.role, "content": m.content} for m in body.messages]
    lim = max(3, min(12, int(body.limit)))
    citations: list[dict[str, Any]] = []
    chunks: list[str] = []
    model_used = ""
    elapsed_ms = 0.0
    total_found = 0
    explorer_query = ""
    for evt in engine.stream_chat(msg_dicts, series=(body.series or "").strip(), limit=lim):
        if evt.get("type") == "sources":
            citations = evt.get("citations") or []
            total_found = int(evt.get("total") or len(citations))
            explorer_query = str(evt.get("explorer_query") or evt.get("query") or "")
        elif evt.get("type") == "delta":
            chunks.append(evt.get("text") or "")
        elif evt.get("type") == "done":
            model_used = str(evt.get("model") or evt.get("mode") or "")
            elapsed_ms = float(evt.get("elapsed_ms") or 0.0)
    return {
        "answer": "".join(chunks).strip(),
        "citations": citations,
        "total": total_found,
        "explorer_query": explorer_query,
        "model": model_used,
        "elapsed_ms": elapsed_ms,
    }


@router.get("/download/ortm_archive.sqlite.gz")
def download_archive():
    if not GZIP_PATH.exists():
        raise HTTPException(status_code=404, detail="Compressed archive not available on this host")
    return FileResponse(
        path=str(GZIP_PATH),
        media_type="application/gzip",
        filename="ortm_archive.sqlite.gz",
    )


_PUBLIC_SOURCE_FILES = (
    ".env.example",
    ".gitignore",
    "DESIGN.md",
    "Dockerfile",
    "LICENSE",
    "PRODUCT.md",
    "README.md",
    "docker-compose.yml",
    "requirements.txt",
    "backend/__init__.py",
    "backend/app.py",
    "backend/gazetteer.json",
    "backend/search_engine.py",
    "data/manifest.json",
    "frontend/index.html",
    "scripts/update_db.py",
)


def _build_source_tarball(root_prefix: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel in _PUBLIC_SOURCE_FILES:
            fp = ROOT_DIR / rel
            if not fp.is_file():
                continue
            tf.add(fp, arcname=f"{root_prefix}/{rel}")
    return buf.getvalue()


@router.get("/download/kibaru-source.tar.gz")
def download_kibaru_tarball():
    return Response(
        content=_build_source_tarball("kibaru"),
        media_type="application/gzip",
        headers={
            "Content-Disposition": 'attachment; filename="kibaru-source.tar.gz"',
            "Cache-Control": "public, max-age=300",
        },
    )


@router.get("/download/ortm-search-source.tar.gz")
def download_source_tarball():
    return Response(
        content=_build_source_tarball("ortm-search"),
        media_type="application/gzip",
        headers={
            "Content-Disposition": 'attachment; filename="ortm-search-source.tar.gz"',
            "Cache-Control": "public, max-age=300",
        },
    )


@router.post("/internal/reload")
def internal_reload(x_internal_key: str = Header(default="")):
    if not INTERNAL_KEY:
        raise HTTPException(status_code=404, detail="Reload disabled")
    if not hmac.compare_digest(x_internal_key or "", INTERNAL_KEY):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not ORTM_GCS_URI:
        return {"status": "no_gcs_uri"}
    with _reload_lock:
        if _reload_state["running"]:
            return JSONResponse({"status": "already_reloading", **_reload_state}, status_code=202)
        _reload_state["running"] = True
        _reload_state["last_status"] = "reloading"
        threading.Thread(target=_run_background_reload, daemon=True).start()
    return JSONResponse({"status": "accepted", **_reload_state}, status_code=202)


@router.get("/internal/reload-status")
def internal_reload_status(x_internal_key: str = Header(default="")):
    if not INTERNAL_KEY or not hmac.compare_digest(x_internal_key or "", INTERNAL_KEY):
        raise HTTPException(status_code=403, detail="Forbidden")
    return dict(_reload_state)


# Serve cleanly at both root (`/`) and `/ortm` prefix (Vercel proxy friendly)
app.include_router(router)
app.include_router(router, prefix="/ortm")
