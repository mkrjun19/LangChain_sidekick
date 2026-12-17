import os
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlparse

import asyncpg
from dotenv import load_dotenv
from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

load_dotenv(override=True)

POSTGRES_URI = os.getenv("POSTGRES_URI")
if not POSTGRES_URI:
    raise RuntimeError("POSTGRES_URI is required")

if POSTGRES_URI.startswith("postgres://"):
    POSTGRES_URI = POSTGRES_URI.replace("postgres://", "postgresql://", 1)
if POSTGRES_URI.startswith("postgresql://"):
    ASYNC_POSTGRES_URI = POSTGRES_URI.replace("postgresql://", "postgresql+asyncpg://", 1)
elif POSTGRES_URI.startswith("postgresql+psycopg"):
    ASYNC_POSTGRES_URI = POSTGRES_URI.replace("postgresql+psycopg", "postgresql+asyncpg", 1)
else:
    ASYNC_POSTGRES_URI = POSTGRES_URI


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "sidekick_users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    password_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )


class SidekickSessionRecord(Base):
    __tablename__ = "sidekick_sessions"
    __table_args__ = (UniqueConstraint("id", "user_id", name="uq_sidekick_session_owner"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("sidekick_users.id", ondelete="CASCADE"),
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


engine = create_async_engine(ASYNC_POSTGRES_URI, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_database() -> None:
    parsed = urlparse(POSTGRES_URI)
    database_name = unquote(parsed.path.lstrip("/"))
    if database_name:
        sslmode = parse_qs(parsed.query).get("sslmode", [None])[0]
        ssl = sslmode in {"require", "verify-ca", "verify-full"} or sslmode is not None and sslmode != "disable"
        try:
            connection = await asyncpg.connect(
                host=parsed.hostname,
                port=parsed.port or 5432,
                user=unquote(parsed.username or ""),
                password=unquote(parsed.password or ""),
                database="postgres",
                ssl=ssl,
            )
            exists = await connection.fetchval(
                "SELECT 1 FROM pg_database WHERE datname = $1",
                database_name,
            )
            if not exists:
                quoted_name = '"' + database_name.replace('"', '""') + '"'
                await connection.execute(f"CREATE DATABASE {quoted_name}")
            await connection.close()
        except asyncpg.InvalidCatalogNameError:
            pass

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
