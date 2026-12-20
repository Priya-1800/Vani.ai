import asyncio
import json
import hmac
import logging
import time
import sys

if sys.version_info < (3, 11):
    raise RuntimeError("Vani.ai requires Python 3.11 or newer; use the pinned Python 3.12 runtime.")
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

# Load .env before importing modules that read environment variables at import time.
load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, UUID4, field_validator

# Locally we run "uvicorn app.main:app" (package import); Vercel loads app/main.py
# with the app/ directory itself on sys.path (flat import). Support both.
try:
    from app import ai, storage, rate_limit, transcription
    from app.transcript_parser import TranscriptParseError
    from app.connection import manager
    from app.processor import AudioPipeline
except ImportError:
    import ai
    import storage
    import rate_limit
    import transcription
    from transcript_parser import TranscriptParseError
    from connection import manager
    from processor import AudioPipeline

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("vani.summary")
logger.setLevel(logging.INFO)
logging.getLogger("vani.transcription").setLevel(logging.INFO)

app = FastAPI(title="Vani.ai API")

# Resolve files from the repo root, not the process's working directory, so the
# app serves the same files under uvicorn locally and inside a Vercel Function.
BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

ALLOWED_REACTIONS = {"❤️", "👏", "🤔", "🚀"}
REACTION_MIN_INTERVAL_S = 0.25  # per viewer, so one person can't flood the host


# ==========================================
# 🧠 AI: summary and audience Q&A
# ==========================================
class TranscriptData(BaseModel):
    # Limits protect the Gemini quota from empty or huge requests.
    full_text: str = Field(min_length=1, max_length=60_000)

    @field_validator("full_text")
    @classmethod
    def require_transcript(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Transcript must contain non-whitespace text.")
        return value


class QuestionData(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    transcript: str = Field(default="", max_length=60_000)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path == "/generate_summary":
        logger.warning("summary_rejected status=422 error_count=%d", len(exc.errors()))
    if request.url.path.startswith(("/sessions", "/transcribe")):
        logging.getLogger("vani.storage").warning("session_storage_rejected status=422 error_count=%d", len(exc.errors()))
    # Retain FastAPI's existing {"detail": [...]} validation response.
    return await request_validation_exception_handler(request, exc)


async def ai_request_guard(request: Request):
    await rate_limit.enforce(request)


@app.post("/generate_summary", dependencies=[Depends(ai_request_guard)])
async def generate_summary(data: TranscriptData):
    started = time.perf_counter()
    try:
        summary, source = await ai.summarize(data.full_text)
    except asyncio.CancelledError:
        logger.info("summary_cancelled latency_ms=%d", int((time.perf_counter() - started) * 1000))
        raise
    except Exception as exc:
        # Preserve the frontend's existing {"detail": "..."} error convention.
        # Provider messages can contain credentials or transcript text; never log them.
        logger.error(
            "summary_failed status=503 error_type=%s latency_ms=%d",
            type(exc).__name__, int((time.perf_counter() - started) * 1000),
        )
        raise HTTPException(
            status_code=503,
            detail="The summary could not be generated. Please try again shortly.",
        ) from None
    logger.info(
        "summary_completed source=%s transcript_chars=%d latency_ms=%d",
        source, len(data.full_text), int((time.perf_counter() - started) * 1000),
    )
    return {"summary": summary, "source": source}


@app.post("/ask", dependencies=[Depends(ai_request_guard)])
async def ask(data: QuestionData):
    if not data.transcript.strip():
        return {"answer": "The talk hasn't produced any captions yet. Ask again once the speaker has started.", "source": "none"}
    answer, source = await ai.answer(data.transcript, data.question)
    return {"answer": answer, "source": source}


# ==========================================
# ✉️ Contact form (landing page)
# ==========================================
class ContactData(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    message: str = Field(min_length=1, max_length=4000)


@app.post("/contact")
async def contact(data: ContactData):
    entry = json.dumps({**data.model_dump(), "received_at": datetime.now(timezone.utc).isoformat()})
    try:
        stored = await manager.save_contact_message(entry)
    except Exception as exc:
        logging.getLogger("vani.contact").warning(
            "contact_storage_failed error_type=%s", type(exc).__name__
        )
        raise HTTPException(status_code=503, detail="Message could not be sent right now. Please try again later.") from None
    logging.getLogger("vani.contact").info("contact_received stored=%s", stored)
    return {"ok": True}


# Optional cloud snapshots: all new operations require a server-configured code.
storage_bearer = HTTPBearer(auto_error=False)


def storage_authorized(credentials: HTTPAuthorizationCredentials | None = Depends(storage_bearer)):
    if not storage.flag_enabled():
        raise HTTPException(status_code=503, detail="Cloud session storage is disabled.")
    try:
        expected = storage.access_code()
        storage.S3Settings.from_env()
    except storage.StorageConfigurationError:
        raise HTTPException(status_code=503, detail="Cloud session storage is not configured.") from None
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="A valid cloud access code is required.",
                            headers={"WWW-Authenticate": "Bearer"})


@app.get("/storage/config")
async def storage_config():
    return JSONResponse({"enabled": storage.configured()}, headers={"Cache-Control": "no-store"})


async def storage_operation(action):
    started = time.perf_counter()
    try:
        result = await action()
    except asyncio.CancelledError:
        raise
    except storage.SessionNotFoundError:
        raise HTTPException(status_code=404, detail="This saved session was not found.") from None
    except TimeoutError:
        logging.getLogger("vani.storage").warning("session_storage_timeout outcome=unknown")
        raise HTTPException(status_code=504, detail="Cloud storage timed out. A save may have completed; your local copy is unchanged.") from None
    except Exception as exc:
        logging.getLogger("vani.storage").warning(
            "session_storage_failed reason=%s latency_ms=%d",
            storage.failure_reason(exc), int((time.perf_counter() - started) * 1000),
        )
        raise HTTPException(status_code=503, detail="Cloud storage is unavailable. Your local copy is unchanged.") from None
    logging.getLogger("vani.storage").info(
        "session_storage_completed latency_ms=%d", int((time.perf_counter() - started) * 1000)
    )
    return JSONResponse(result, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.post("/sessions", dependencies=[Depends(storage_authorized)], status_code=201)
async def save_session(data: storage.SessionPayload):
    response = await storage_operation(lambda: storage.service().save(data))
    response.status_code = 201
    return response


@app.get("/sessions/{session_id}/downloads", dependencies=[Depends(storage_authorized)])
async def session_downloads(session_id: UUID4):
    return await storage_operation(lambda: storage.service().downloads(str(session_id)))



# Audio file bytes go directly to S3; these handlers accept metadata/tickets only.
def transcription_authorized(credentials: HTTPAuthorizationCredentials | None = Depends(storage_bearer)):
    if not transcription.enabled():
        raise HTTPException(503, "Audio uploads are disabled. AWS account eligibility must be verified before enabling.")
    try:
        expected = storage.access_code()
        transcription.BatchSettings.from_env()
    except storage.StorageConfigurationError:
        raise HTTPException(503, "Audio transcription is not configured.") from None
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(401, "A valid cloud access code is required.",
                            headers={"WWW-Authenticate": "Bearer"})


@app.get("/transcribe/config")
async def transcription_config():
    if not transcription.configured():
        return JSONResponse({"enabled": False}, headers={"Cache-Control": "no-store"})
    settings = transcription.BatchSettings.from_env()
    return JSONResponse({
        "enabled": True, "max_bytes": settings.max_bytes,
        "formats": list(transcription.MIME_TYPES), "languages": transcription.LANGUAGES,
        "poll_interval_s": 5, "job_timeout_s": settings.job_timeout_s,
        "region": settings.s3.region,
    }, headers={"Cache-Control": "no-store"})


async def transcription_operation(action, status_code=200):
    started = time.perf_counter()
    try:
        result = await action()
    except asyncio.CancelledError:
        raise
    except transcription.BatchInputError as exc:
        logging.getLogger("vani.transcription").warning("batch_request_rejected status=400")
        raise HTTPException(400, str(exc)) from None
    except TranscriptParseError:
        raise HTTPException(502, "The result has no usable speaker labels or timestamps. Check the job output before retrying transcription.") from None
    except transcription.JobNotFoundError:
        raise HTTPException(404, "This transcription job was not found.") from None
    except transcription.ResultExpiredError as exc:
        raise HTTPException(410, str(exc)) from None
    except TimeoutError:
        logging.getLogger("vani.transcription").warning("batch_request_timeout outcome=unknown")
        raise HTTPException(504, "The request timed out. A job may have started; retry with the same upload ticket or check its job ID.") from None
    except Exception as exc:
        logging.getLogger("vani.transcription").warning(
            "batch_request_failed error_type=%s latency_ms=%d",
            type(exc).__name__, int((time.perf_counter() - started) * 1000),
        )
        raise HTTPException(503, "Audio transcription is unavailable. Check the upload, AWS configuration and permissions; retry status before starting another job.") from None
    logging.getLogger("vani.transcription").info(
        "batch_request_completed provider=amazon_transcribe status=%s latency_ms=%d",
        result.get("status", "UPLOAD_READY"), int((time.perf_counter() - started) * 1000),
    )
    return JSONResponse(result, status_code=status_code,
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.post("/transcribe/upload", dependencies=[Depends(transcription_authorized), Depends(ai_request_guard)])
async def transcription_upload(data: transcription.UploadSpec):
    return await transcription_operation(lambda: transcription.service().upload(data))


@app.post("/transcribe/start", dependencies=[Depends(transcription_authorized), Depends(ai_request_guard)])
async def transcription_start(data: transcription.StartSpec):
    return await transcription_operation(lambda: transcription.service().start(data.upload_ticket), 202)


@app.get("/transcribe/{job_id}", dependencies=[Depends(transcription_authorized), Depends(ai_request_guard)])
async def transcription_status(job_id: UUID4):
    return await transcription_operation(lambda: transcription.service().status(str(job_id)))


# Mount frontend files (for your CSS, JS, and Images)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# ==========================================
# 🌐 HTML PAGE ROUTES
# ==========================================
@app.get("/")
@app.get("/index.html")
async def serve_index():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/presenter.html")
async def serve_presenter():
    return FileResponse(STATIC_DIR / "presenter.html")

@app.get("/audience.html")
async def serve_audience():
    return FileResponse(STATIC_DIR / "audience.html")

@app.get("/upload.html")
async def serve_upload():
    return FileResponse(STATIC_DIR / "upload.html")


@app.get("/legal.html")
async def serve_legal():
    return FileResponse(STATIC_DIR / "legal.html")

@app.get("/edge_test.html")
async def serve_edge():
    return FileResponse(BASE_DIR / "edge_test.html")


def _clean_glossary(raw):
    """Speechmatics additional_vocab: short strings only, capped in size."""
    if not isinstance(raw, list):
        return []
    words = [str(w).strip()[:60] for w in raw if str(w).strip()]
    return list(dict.fromkeys(words))[:100]


# ==========================================
# 🎤 WEBSOCKETS
# ==========================================
@app.websocket("/ws/audio")
async def audio_endpoint(websocket: WebSocket):
    await websocket.accept()
    print("🎤 Presenter Connected")

    room = "default"
    pipeline = None
    host_task = None

    try:
        # Catch the initial handshake from the frontend
        config_msg = await websocket.receive_text()
        config = json.loads(config_msg)
        room = str(config.get("room") or "default")[:40]

        # Initialize the AI Engine
        pipeline = AudioPipeline(
            source_lang=config.get("source", "en"),
            target_lang=config.get("target", "hi"),
            glossary=_clean_glossary(config.get("glossary", [])),
            room=room,  # Get room ID from config
            manager=manager  # Pass manager to pipeline
        )
        print(f"⚙️ Active Session: {pipeline.source_lang} -> {pipeline.target_lang}")
        print(f"📚 Glossary loaded: {pipeline.glossary}")
        print(f"🎪 Streaming to room: {pipeline.room}")

        # Audience reactions travel back to this presenter while the session runs.
        host_task = asyncio.create_task(manager.host_feed(room, websocket))

        # Start processing the stream
        await pipeline.process_stream(websocket)

    except WebSocketDisconnect:
        print("⚠️ Presenter Disconnected")
    except Exception as e:
        print(f"❌ Pipeline error: {e}")
    finally:
        if host_task:
            host_task.cancel()
        # Tell the room the session is over, but only when the host pressed Stop.
        # Vercel closes every WebSocket at maxDuration; the presenter page then
        # reconnects, and the audience shouldn't see "Stream ended" in between.
        if pipeline and pipeline.ended_by_host:
            await manager.broadcast(room, json.dumps({"type": "system", "message": "Stream Ended"}))


@app.websocket("/ws/audience/{room}")
async def audience_endpoint(websocket: WebSocket, room: str):
    await manager.connect(room, websocket)
    last_reaction = 0.0
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue  # plain keep-alive text
            if not isinstance(msg, dict) or msg.get("type") != "reaction":
                continue
            emoji = msg.get("emoji")
            now = time.monotonic()
            if emoji in ALLOWED_REACTIONS and now - last_reaction >= REACTION_MIN_INTERVAL_S:
                last_reaction = now
                delivered = await manager.publish_to_host(room, json.dumps({"type": "reaction", "emoji": emoji}))
                if not delivered:
                    # Let the viewer know instead of silently dropping it.
                    await websocket.send_text(json.dumps({"type": "reaction_status", "delivered": False}))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"⚠️ Audience socket error: {e}")
    finally:
        manager.disconnect(room, websocket)
