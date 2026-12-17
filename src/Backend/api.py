"""FastAPI backend for authenticated Sidekick sessions."""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException
from langfuse import observe
from pydantic import BaseModel, EmailStr
from sqlalchemy import delete, select

from Backend.database import (
    SessionLocal,
    SidekickSessionRecord,
    User,
    engine,
    init_database,
)
from Backend.sidekick import Sidekick
from Backend.tracing import attributes, callback_handler, shutdown as shutdown_tracing


JWT_SECRET = os.getenv("SIDEKICK_JWT_SECRET", "change-this-in-production")
JWT_ALGORITHM = "HS256"


class SidekickSession:
    def __init__(self, sidekick: Sidekick):
        self.sidekick = sidekick
        self.history: list[dict[str, str]] = []
        self.lock = asyncio.Lock()


class AuthRequest(BaseModel):
    email: EmailStr
    password: str


class SignupRequest(AuthRequest):
    name: str


class TurnRequest(BaseModel):
    message: str
    success_criteria: str = ""


class CreateSessionRequest(BaseModel):
    title: str = "New conversation"


active_sessions: dict[str, SidekickSession] = {}


async def get_current_user(authorization: str = Header(...)) -> User:
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required")

    token = authorization.removeprefix("Bearer ").strip()
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload["sub"]
    except (jwt.PyJWTError, KeyError):
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(status_code=401, detail="User not found")
    return user


def create_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_database()
    yield
    for session in list(active_sessions.values()):
        await session.sidekick.cleanup()
    active_sessions.clear()
    await engine.dispose()
    shutdown_tracing()


app = FastAPI(title="Sidekick API", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/auth/signup")
async def signup(request: SignupRequest) -> dict[str, str]:
    email = str(request.email).lower()
    async with SessionLocal() as db:
        existing = await db.scalar(select(User).where(User.email == email))
        if existing:
            raise HTTPException(status_code=409, detail="Email is already registered")

        password_hash = bcrypt.hashpw(
            request.password.encode("utf-8"),
            bcrypt.gensalt(),
        ).decode("utf-8")
        user = User(
            email=email,
            name=request.name.strip() or email,
            password_hash=password_hash,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)

    return {"access_token": create_token(user.id), "token_type": "bearer"}


@app.post("/auth/login")
async def login(request: AuthRequest) -> dict[str, str]:
    email = str(request.email).lower()
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
    if user is None or not bcrypt.checkpw(
        request.password.encode("utf-8"),
        user.password_hash.encode("utf-8"),
    ):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {"access_token": create_token(user.id), "token_type": "bearer"}


@app.get("/auth/me")
async def auth_me(user: User = Depends(get_current_user)) -> dict[str, str]:
    return {"id": user.id, "email": user.email, "name": user.name}


@app.get("/sessions")
async def list_sessions(user: User = Depends(get_current_user)) -> list[dict[str, Any]]:
    async with SessionLocal() as db:
        result = await db.scalars(
            select(SidekickSessionRecord)
            .where(SidekickSessionRecord.user_id == user.id)
            .order_by(SidekickSessionRecord.updated_at.desc())
        )
        records = result.all()
    return [
        {
            "id": record.id,
            "title": record.title,
            "paused": (
                active_sessions[record.id].sidekick.paused
                if record.id in active_sessions
                else False
            ),
            "created_at": record.created_at.isoformat(),
            "updated_at": record.updated_at.isoformat(),
        }
        for record in records
    ]


@app.post("/sessions")
async def create_session(
    request: CreateSessionRequest,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    session_id = str(uuid.uuid4())
    sidekick = Sidekick(sidekick_id=session_id)
    await sidekick.setup()

    record = SidekickSessionRecord(
        id=session_id,
        user_id=user.id,
        title=request.title.strip() or "New conversation",
    )
    async with SessionLocal() as db:
        db.add(record)
        await db.commit()

    active_sessions[session_id] = SidekickSession(sidekick)
    return {"session_id": session_id, "title": record.title, "history": [], "todos": [], "paused": False}


@app.post("/sessions/{session_id}/open")
async def open_session(
    session_id: str,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    async with SessionLocal() as db:
        record = await db.scalar(
            select(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
    if record is None:
        raise HTTPException(status_code=404, detail="Session not found")

    session = active_sessions.get(session_id)
    if session is None:
        sidekick = Sidekick(sidekick_id=session_id)
        await sidekick.setup()
        session = SidekickSession(sidekick)
        session.history, todos, paused = await sidekick.restore_state()
        session.sidekick.todos = todos
        session.sidekick.paused = paused
        active_sessions[session_id] = session

    return {
        "session_id": session_id,
        "title": record.title,
        "history": session.history,
        "todos": session.sidekick.todos,
        "paused": session.sidekick.paused,
    }


async def persist_session(session_id: str, session: SidekickSession) -> None:
    async with SessionLocal() as db:
        record = await db.get(SidekickSessionRecord, session_id)
        if record:
            if session.history:
                first_user = next(
                    (item["content"] for item in session.history if item["role"] == "user"),
                    None,
                )
                if first_user:
                    record.title = first_user[:240]
            await db.commit()


@app.post("/sessions/{session_id}/turn")
@observe(name="sidekick.turn", as_type="agent", capture_input=False, capture_output=False)
async def run_turn(
    session_id: str,
    request: TurnRequest,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    async with SessionLocal() as db:
        owned = await db.scalar(
            select(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
    if owned is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = active_sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=409, detail="Open the session before continuing")

    with attributes(str(user.id), session_id, "turn"):
        handler = callback_handler()
        callbacks = [handler] if handler else None
        async with session.lock:
            session.history = await session.sidekick.run_turn(
                request.message,
                request.success_criteria,
                session.history,
                callbacks,
            )
            await persist_session(session_id, session)
            return {
                "history": session.history,
                "paused": session.sidekick.paused,
                "todos": session.sidekick.todos,
            }


@app.post("/sessions/{session_id}/resume")
@observe(name="sidekick.resume", as_type="agent", capture_input=False, capture_output=False)
async def resume_turn(
    session_id: str,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    async with SessionLocal() as db:
        owned = await db.scalar(
            select(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
    if owned is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = active_sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=409, detail="Open the session before continuing")

    with attributes(str(user.id), session_id, "resume"):
        handler = callback_handler()
        callbacks = [handler] if handler else None
        async with session.lock:
            session.history = await session.sidekick.resume(session.history, callbacks)
            await persist_session(session_id, session)
            return {
                "history": session.history,
                "paused": session.sidekick.paused,
                "todos": session.sidekick.todos,
            }


@app.post("/sessions/{session_id}/reset")
async def reset_session(
    session_id: str,
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    async with SessionLocal() as db:
        record = await db.scalar(
            select(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
    if record is None:
        raise HTTPException(status_code=404, detail="Session not found")

    session = active_sessions.get(session_id)
    if session:
        async with session.lock:
            await session.sidekick.delete_thread()
            await session.sidekick.cleanup()

    sidekick = Sidekick(sidekick_id=session_id)
    await sidekick.setup()
    replacement = SidekickSession(sidekick)
    active_sessions[session_id] = replacement
    async with SessionLocal() as db:
        record = await db.get(SidekickSessionRecord, session_id)
        record.title = "New conversation"
        await db.commit()

    return {"history": [], "todos": [], "paused": False}


@app.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    user: User = Depends(get_current_user),
) -> dict[str, bool]:
    async with SessionLocal() as db:
        record = await db.scalar(
            select(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
        if record is None:
            raise HTTPException(status_code=404, detail="Session not found")
        await db.execute(
            delete(SidekickSessionRecord).where(
                SidekickSessionRecord.id == session_id,
                SidekickSessionRecord.user_id == user.id,
            )
        )
        await db.commit()

    session = active_sessions.pop(session_id, None)
    if session:
        await session.sidekick.delete_thread()
        await session.sidekick.cleanup()
    return {"deleted": True}


def main() -> None:
    import uvicorn

    uvicorn.run(
        "langchain_project.api:app",
        host="127.0.0.1",
        port=int(os.getenv("SIDEKICK_API_PORT", "8000")),
        reload=os.getenv("SIDEKICK_API_RELOAD", "").lower() in {"1", "true", "yes"},
    )
