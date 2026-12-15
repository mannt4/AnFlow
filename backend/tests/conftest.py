"""Shared pytest fixtures for AnFlow Milestone 1 tests."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.api.ingest import get_ingestion_service
from app.core.config import Settings
from app.core.database import DatabaseManager, get_db_manager
from app.db.models import ParserTemplate, User
from app.ingestion.service import IngestionService
from app.llm.gateway import LLMGateway, get_llm_gateway
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    """Return test settings locked to offline $0 mock LLM mode and local Postgres."""
    return Settings(
        app_env="test",
        llm_mode="mock",
        copilot_engine="v1",
        webhook_hmac_secret="test-hmac-secret-anflow-milestone1",
        template_shadow_required_passes=2,
        langfuse_public_key=None,
        langfuse_secret_key=None,
    )


@pytest_asyncio.fixture
async def db_manager(test_settings: Settings) -> AsyncIterator[DatabaseManager]:
    """Fresh DatabaseManager per test to avoid cross-test asyncpg loop contention."""
    manager = DatabaseManager(test_settings)
    yield manager
    await manager.dispose()


@pytest.fixture
def mock_provider() -> MockLLMProvider:
    return MockLLMProvider()


@pytest.fixture
def llm_gateway(test_settings: Settings, mock_provider: MockLLMProvider) -> LLMGateway:
    return LLMGateway(settings=test_settings, provider=mock_provider)


@pytest_asyncio.fixture
async def two_test_users(db_manager: DatabaseManager) -> AsyncIterator[tuple[User, User]]:
    """Create two isolated users (User A in Japan, User B in Vietnam) and clean up afterwards."""
    suffix = uuid.uuid4().hex[:10]
    user_a = User(
        id=uuid.uuid4(),
        email=f"alice.{suffix}@example.test",
        display_name="Alice Tokyo",
        base_currency="JPY",
        timezone="Asia/Tokyo",
        ingest_alias_token=f"u_alice_{suffix}",
    )
    user_b = User(
        id=uuid.uuid4(),
        email=f"bob.{suffix}@example.test",
        display_name="Bob Saigon",
        base_currency="VND",
        timezone="Asia/Ho_Chi_Minh",
        ingest_alias_token=f"u_bob_{suffix}",
    )
    async with db_manager.admin_session() as session:
        session.add_all([user_a, user_b])

    yield user_a, user_b

    async with db_manager.admin_session() as session:
        await session.execute(delete(User).where(User.id.in_([user_a.id, user_b.id])))


@pytest_asyncio.fixture
async def cleanup_domains(db_manager: DatabaseManager) -> AsyncIterator[list[str]]:
    """Track sender_domains created during a test and purge their parser_templates on teardown."""
    domains: list[str] = []
    yield domains
    if domains:
        async with db_manager.admin_session() as session:
            await session.execute(
                delete(ParserTemplate).where(ParserTemplate.sender_domain.in_(domains))
            )


@pytest_asyncio.fixture
async def api_client(
    test_settings: Settings,
    db_manager: DatabaseManager,
    llm_gateway: LLMGateway,
) -> AsyncIterator[AsyncClient]:
    """Async HTTP client wired to FastAPI app using isolated DB manager & mock LLM gateway."""
    from app.core.config import get_settings

    app = create_app()
    service = IngestionService(db=db_manager, gateway=llm_gateway, settings=test_settings)

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db_manager] = lambda: db_manager
    app.dependency_overrides[get_llm_gateway] = lambda: llm_gateway
    app.dependency_overrides[get_ingestion_service] = lambda: service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
