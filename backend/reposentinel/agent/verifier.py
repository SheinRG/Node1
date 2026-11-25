"""Judges each result and decides what happens next."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from reposentinel.agent.budget import Budget
from reposentinel.agent.state import Observation, RunState, Step
from reposentinel.llm import prompts
from reposentinel.llm.structured import StructuredLLM, describe_validation_error
from reposentinel.tools.base import ToolError, ToolInput
from reposentinel.tools.registry import ToolRegistry

_OBSERVATION_CHARS = 1800


class VerdictKind(StrEnum):
    """What the agent should do after a step."""

    CONTINUE = "continue"
    RETRY = "retry_with_changes"
    REPLAN = "replan"
    SKIP = "skip"


class Verdict(BaseModel):
    """The verifier's decision."""

    reasoning: str = Field(description="What you saw and why you chose the verdict")
    verdict: VerdictKind
    new_args: dict[str, Any] | None = Field(
        default=None, description="Complete arguments for retry_with_changes"
    )


class Verifier:
    """Asks the model whether a result is good enough, and how to recover if it is not."""

    def __init__(self, llm: StructuredLLM, registry: ToolRegistry, budget: Budget) -> None:
        self._llm = llm
        self._registry = registry
        self._budget = budget

    async def verify(self, state: RunState, step: Step, observation: Observation) -> Verdict:
        """Return the verdict for one attempt.

        The full input schema is included only after a failure, which is when the model may need to
        write new arguments. New arguments are validated before the verdict is accepted, so a
        retry is never spent on a call that is bound to be rejected.
        """
        earlier = [o.headline for o in state.store.all() if o.id != observation.id]
        input_model = self._input_model(step.tool)
        tool_input = input_model.model_json_schema()
        if observation.ok:
            tool_input = {"fields": list(tool_input.get("properties", {}))}

        def check(verdict: Verdict) -> str | None:
            if verdict.verdict is not VerdictKind.RETRY or verdict.new_args is None:
                return None
            try:
                input_model.model_validate(verdict.new_args)
            except ValidationError as exc:
                return f"new_args are invalid: {describe_validation_error(exc)}"
            return None

        return await self._llm.call_json(
            prompts.verifier_messages(
                state.goal,
                step.model_dump(include={"title", "tool", "args", "expected_outcome"}),
                observation.for_prompt(_OBSERVATION_CHARS),
                "\n".join(earlier),
                state.describe_pending(),
                retries_left=self._budget.retries_left(step.attempts),
                replans_left=self._budget.replans_left,
                tool_input=tool_input,
                note=_note_if_unchanged(state, observation),
                schema=Verdict.model_json_schema(),
            ),
            Verdict,
            purpose="verifier",
            max_tokens=900,
            patience_s=6,
            check=check,
        )

    def _input_model(self, tool: str) -> type[ToolInput]:
        try:
            return self._registry.get(tool).input_model
        except ToolError:
            return ToolInput


def _note_if_unchanged(state: RunState, observation: Observation) -> str:
    """Point out a result that has been seen before. The model decides what to make of it."""
    for other in state.store.all():
        if other.id != observation.id and other.ok and other.summary == observation.summary:
            return f"This result is identical to {other.id}, so another retry is unlikely to help."
    return ""
