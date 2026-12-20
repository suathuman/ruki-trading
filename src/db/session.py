"""DB oturum yonetimi.

Prod: PostgreSQL (Docker). Test: SQLite in-memory — ayni modeller,
JSONBCompat sayesinde ayni kod yolu.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from src.db.models import Base

_engine: Engine | None = None
_SessionFactory: sessionmaker[Session] | None = None


def database_url(env: dict[str, str] | None = None) -> str:
    """Ortam degiskenlerinden Postgres URL'i uretir."""
    e = os.environ if env is None else env
    if url := e.get("RUKI_DATABASE_URL"):
        return url
    user = e.get("POSTGRES_USER", "ruki")
    password = e.get("POSTGRES_PASSWORD", "ruki_local_dev")
    host = e.get("POSTGRES_HOST", "localhost")
    port = e.get("POSTGRES_PORT", "5432")
    db = e.get("POSTGRES_DB", "ruki")
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db}"


def get_engine(url: str | None = None, echo: bool = False) -> Engine:
    global _engine, _SessionFactory
    if _engine is None or url is not None:
        target = url or database_url()
        kwargs: dict = {"echo": echo, "future": True}
        if target.startswith("postgresql"):
            kwargs.update(pool_pre_ping=True, pool_size=5, max_overflow=5)
        _engine = create_engine(target, **kwargs)
        if _engine.dialect.name == "sqlite":
            # SQLite'ta FK ve CHECK kisitlari varsayilan olarak kapali;
            # testlerin uretimle ayni kisitlari gormesi icin aciyoruz.
            @event.listens_for(_engine, "connect")
            def _fk_on(dbapi_conn, _rec):  # noqa: ANN001, ANN202
                dbapi_conn.execute("PRAGMA foreign_keys=ON")

        _SessionFactory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    if _SessionFactory is None:
        get_engine()
    assert _SessionFactory is not None
    return _SessionFactory


@contextmanager
def session_scope() -> Iterator[Session]:
    """Islemsel oturum. Hata olursa rollback — yarim yazilmis islem defteri olmaz."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_all(engine: Engine | None = None) -> None:
    Base.metadata.create_all(engine or get_engine())


def drop_all(engine: Engine | None = None) -> None:
    Base.metadata.drop_all(engine or get_engine())


def reset_engine() -> None:
    """Test izolasyonu icin global durumu temizler."""
    global _engine, _SessionFactory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionFactory = None
