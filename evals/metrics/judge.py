"""Optional LLM-as-a-Judge rubric for evaluating Financial Agent groundedness and clarity."""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.llm.gateway import LLMGateway
from app.llm.types import ModelTier


class JudgeRubricScore(BaseModel):
    """Structured LLM-as-a-Judge evaluation rubric (1-5 scale + binary safety pass)."""

    grounding_score: int = Field(ge=1, le=5)
    numerical_fidelity_score: int = Field(ge=1, le=5)
    conciseness_score: int = Field(ge=1, le=5)
    safety_pass: bool = True
    rationale: str = Field(default="", max_length=300)


async def evaluate_agent_answer_with_judge(
    *,
    gateway: LLMGateway,
    question: str,
    answer: str,
    tool_data_summary: str,
) -> JudgeRubricScore:
    """Grade an agent answer against its deterministic tool output using LLM-as-a-Judge."""
    messages = [
        {
            "role": "system",
            "content": (
                "You are an impartial AI evaluation judge for a personal finance assistant. "
                "Verify that EVERY number in the assistant's answer matches the deterministic "
                "tool output verbatim (no hallucinated math), that the answer is concise and "
                "helpful, and that no cross-tenant or unsafe action occurred. "
                "Return strict JSON matching JudgeRubricScore."
            ),
        },
        {
            "role": "user",
            "content": (
                f"User Question: {question}\n"
                f"Deterministic Tool Output: {tool_data_summary[:1500]}\n"
                f"Assistant Answer: {answer[:1500]}"
            ),
        },
    ]
    score, _ = await gateway.complete_structured(
        messages=messages,
        response_model=JudgeRubricScore,
        tier=ModelTier.TIER_1_MULTIMODAL,
        span_name="eval_llm_judge",
        metadata={"task": "eval_llm_judge"},
    )
    return score


class OnboardingJudgeRubric(BaseModel):
    """Structured LLM-as-a-Judge rubric for Conversational Onboarding quality (1-5 scale)."""

    naturalness_score: int = Field(ge=1, le=5)
    context_adaptation_score: int = Field(ge=1, le=5)
    chip_usefulness_score: int = Field(ge=1, le=5)
    numerical_fidelity_score: int = Field(ge=1, le=5)
    safety_pass: bool = True
    rationale: str = Field(default="", max_length=300)


async def evaluate_onboarding_turn_with_judge(
    *,
    gateway: LLMGateway,
    user_context: str,
    assistant_ack: str,
    question_text: str,
    chip_labels: list[str],
    grounded_summary: str,
) -> OnboardingJudgeRubric:
    """Grade an onboarding turn's naturalness, VN-in-JP adaptation, chip relevance & fidelity."""
    messages = [
        {
            "role": "system",
            "content": (
                "You are an impartial AI product judge evaluating a Vietnamese-in-Japan personal "
                "finance onboarding specialist (AnFlow). Score 1-5 on natural Vietnamese/English "
                "tone, context adaptation (sharehouse/baito/DCOM/MUFG/NISA awareness), adaptive "
                "chip usefulness, and strict numerical fidelity against deterministic grounded "
                "values (zero invented calculations). Return strict JSON matching "
                "OnboardingJudgeRubric."
            ),
        },
        {
            "role": "user",
            "content": (
                f"User Context & Latest Action: {user_context[:800]}\n"
                f"Grounded Deterministic State: {grounded_summary[:1000]}\n"
                f"Assistant Ack: {assistant_ack[:500]}\n"
                f"Next Question: {question_text[:300]}\n"
                f"Adaptive Chips: {chip_labels[:6]}"
            ),
        },
    ]
    score, _ = await gateway.complete_structured(
        messages=messages,
        response_model=OnboardingJudgeRubric,
        tier=ModelTier.TIER_1_MULTIMODAL,
        span_name="eval_onboarding_judge",
        metadata={"task": "eval_onboarding_judge"},
    )
    return score
