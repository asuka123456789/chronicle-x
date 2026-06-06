"""SQLAlchemy database configuration."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    """Declarative base for Chronicle X persistence models."""


def create_sqlite_engine(path: str | Path = ":memory:") -> Engine:
    """Create a SQLite engine suitable for local-first storage."""

    if str(path) == ":memory:":
        url = "sqlite+pysqlite:///:memory:"
        return create_engine(
            url,
            connect_args={"check_same_thread": False},
            future=True,
            poolclass=StaticPool,
        )
    else:
        database_path = Path(path).expanduser().resolve()
        database_path.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite+pysqlite:///{database_path.as_posix()}"
        return create_engine(url, connect_args={"check_same_thread": False}, future=True)


def session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a typed SQLAlchemy session factory."""

    return sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def create_schema(engine: Engine) -> None:
    """Create all database tables for the current metadata."""

    from chroniclex.persistence import models as _models  # noqa: F401

    Base.metadata.create_all(engine)
