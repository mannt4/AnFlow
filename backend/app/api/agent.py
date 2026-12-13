"""Pillar 4 Financial Analyst Chat API (`/api/v1/agent`) with structured trace & SSE streaming."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agent.graph import AgentChatResponse, FinancialAgent
from app.core.auth import get_current_user_id
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager, get_db_manager
from app.llm.gateway import LLMGateway, get_llm_gateway

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class AgentChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    as_of_date: date | None = None
    locale: Literal["vi", "en", "ja"] | None = None


def get_financial_agent(
    settings: Settings = Depends(get_settings),  # noqa: B008
    db: DatabaseManager = Depends(get_db_manager),  # noqa: B008
    gateway: LLMGateway = Depends(get_llm_gateway),  # noqa: B008
) -> FinancialAgent:
    return FinancialAgent(db=db, gateway=gateway, settings=settings)


@router.post("/chat", response_model=AgentChatResponse)
async def agent_chat(
    payload: AgentChatRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    agent: FinancialAgent = Depends(get_financial_agent),  # noqa: B008
) -> AgentChatResponse:
    """Run the LangGraph Deterministic Financial Agent and return grounded numbers + trace."""
    try:
        return await agent.run(
            user_id=user_id,
            question=payload.question,
            as_of_date=payload.as_of_date,
            locale=payload.locale,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/chat/stream")
async def agent_chat_stream(
    payload: AgentChatRequest,
    user_id: uuid.UUID = Depends(get_current_user_id),  # noqa: B008
    agent: FinancialAgent = Depends(get_financial_agent),  # noqa: B008
) -> StreamingResponse:
    """Stream LangGraph node transitions + final grounded payload as Server-Sent Events (SSE)."""

    async def _event_stream() -> AsyncIterator[str]:
        async for evt in agent.stream_events(
            user_id=user_id,
            question=payload.question,
            as_of_date=payload.as_of_date,
            locale=payload.locale,
        ):
            event_type = evt.get("event", "message")
            yield f"event: {event_type}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(_event_stream(), media_type="text/event-stream")
