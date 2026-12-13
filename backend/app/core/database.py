"""Async PostgreSQL engine registry and Row-Level Security (RLS) session helpers.

Role separation:
- `admin`: Migration/bootstrap superuser role (never used for tenant API queries).
- `app` (`anflow_app`): Non-superuser NOBYPASSRLS role with read/write grants;
  every session MUST run `set_rls_user_id` (`SET LOCAL app.current_user_id`).
- `readonly` (`readonly_agent`): Non-superuser NOBYPASSRLS role with SELECT-only grants,
  enforcing `SET TRANSACTION READ ONLY` + `SET LOCAL app.current_user_id` + `statement_timeout`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings


class DatabaseManager:
    """Manages async SQLAlchemy engines for admin, app (RLS), and readonly_agent (RLS) roles."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._admin_engine: AsyncEngine | None = None
        self._app_engine: AsyncEngine | None = None
        self._readonly_engine: AsyncEngine | None = None

    @property
    def admin_engine(self) -> AsyncEngine:
        if self._admin_engine is None:
            self._admin_engine = create_async_engine(
                self._settings.database_admin_url,
                pool_pre_ping=True,
                pool_size=5,
                max_overflow=5,
            )
        return self._admin_engine

    @property
    def app_engine(self) -> AsyncEngine:
        if self._app_engine is None:
            self._app_engine = create_async_engine(
                self._settings.database_app_url,
                pool_pre_ping=True,
                pool_size=10,
                max_overflow=10,
            )
        return self._app_engine

    @property
    def readonly_engine(self) -> AsyncEngine:
        if self._readonly_engine is None:
            self._readonly_engine = create_async_engine(
                self._settings.database_readonly_url,
                pool_pre_ping=True,
                pool_size=5,
                max_overflow=5,
            )
        return self._readonly_engine

    async def dispose(self) -> None:
        """Close all pooled database connections cleanly."""
        for engine in (self._admin_engine, self._app_engine, self._readonly_engine):
            if engine is not None:
                await engine.dispose()
        self._admin_engine = None
        self._app_engine = None
        self._readonly_engine = None

    @asynccontextmanager
    async def admin_session(self) -> AsyncIterator[AsyncSession]:
        """Yield a superuser session strictly for migrations, user bootstrap, or shared tables."""
        factory = async_sessionmaker(self.admin_engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            yield session

    @asynccontextmanager
    async def tenant_session(self, user_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
        """Yield an RLS-enforced `anflow_app` session scoped strictly to `user_id`.

        Uses transaction-local `set_config('app.current_user_id', :uid, true)`, which
        is equivalent to `SET LOCAL app.current_user_id = :uid` and resets automatically
        at transaction commit/rollback.
        """
        validated_uid = _validate_uuid(user_id)
        factory = async_sessionmaker(self.app_engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            await set_rls_user_id(session, validated_uid)
            yield session

    @asynccontextmanager
    async def readonly_tenant_session(
        self,
        user_id: uuid.UUID,
        statement_timeout_ms: int = 3000,
    ) -> AsyncIterator[AsyncSession]:
        """Yield a read-only, RLS-enforced `readonly_agent` session scoped to `user_id`."""
        validated_uid = _validate_uuid(user_id)
        if statement_timeout_ms <= 0 or statement_timeout_ms > 30_000:
            raise ValueError("statement_timeout_ms must be between 1 and 30000")

        factory = async_sessionmaker(self.readonly_engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            await session.execute(text("SET TRANSACTION READ ONLY"))
            await set_rls_user_id(session, validated_uid)
            await session.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": f"{statement_timeout_ms}ms"},
            )
            yield session

    async def resolve_user_id_by_ingest_alias(self, alias_token: str) -> uuid.UUID | None:
        """Resolve a user UUID from an email ingest alias using SECURITY DEFINER SQL function.

        Runs under `anflow_app` without needing superuser credentials or bypassing RLS on `users`.
        """
        factory = async_sessionmaker(self.app_engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            result = await session.execute(
                text("SELECT resolve_user_id_by_alias(:alias_token)"),
                {"alias_token": alias_token},
            )
            value = result.scalar_one_or_none()
            if value is None:
                return None
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))

    async def resolve_user_id_by_email(self, email: str) -> uuid.UUID | None:
        """Resolve a user UUID from an email address via narrow SECURITY DEFINER SQL function."""
        factory = async_sessionmaker(self.app_engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            result = await session.execute(
                text("SELECT resolve_user_id_by_email(:email)"),
                {"email": email.strip().lower()},
            )
            value = result.scalar_one_or_none()
            if value is None:
                return None
            return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _validate_uuid(value: uuid.UUID) -> uuid.UUID:
    if not isinstance(value, uuid.UUID):
        return uuid.UUID(str(value))
    return value


async def set_rls_user_id(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Bind `app.current_user_id` transaction-locally (`SET LOCAL` semantics) on `session`."""
    validated_uid = _validate_uuid(user_id)
    await session.execute(
        text("SELECT set_config('app.current_user_id', :uid, true)"),
        {"uid": str(validated_uid)},
    )


_default_db_manager: DatabaseManager | None = None


def get_db_manager() -> DatabaseManager:
    """Return process-wide DatabaseManager singleton."""
    global _default_db_manager
    if _default_db_manager is None:
        _default_db_manager = DatabaseManager()
    return _default_db_manager


async def close_db_manager() -> None:
    """Dispose and reset process-wide DatabaseManager."""
    global _default_db_manager
    if _default_db_manager is not None:
        await _default_db_manager.dispose()
        _default_db_manager = None
