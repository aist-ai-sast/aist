"""How a finding is repeated: its steps, and what was missing where they could not settle it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict

from aist.utils.storable import is_storable

if TYPE_CHECKING:
    from collections.abc import Mapping


def _storable(text: str) -> str:
    if not is_storable(text):
        msg = "contains a NUL character, which no column stores"
        raise ValueError(msg)
    return text


StoredText = Annotated[str, AfterValidator(_storable)]


def _fenced(text: str) -> str:
    """``text`` as a Markdown code block whose fence it does not itself contain."""
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}\n{text}\n{fence}"


class ReproductionStep(BaseModel):

    """One step a reader repeats. The interface names and styles its parts, alike for every scanner."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    #: What the step does, in one line.
    action: StoredText
    #: The command to run.
    request: StoredText = ""
    #: What the target answered.
    response: StoredText = ""
    #: What the answer means for the finding.
    meaning: StoredText = ""

    def as_markdown(self) -> str:
        parts = [self.action]
        if self.request:
            parts.append(_fenced(self.request))
        if self.response:
            parts.append(f"Response:\n\n{_fenced(self.response)}")
        if self.meaning:
            parts.append(f"What this means: {self.meaning}")
        return "\n\n".join(parts)


class FindingReproduction(BaseModel):

    """What a report's finding says about repeating it, beyond the plain text the platform's own finding holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    steps: list[ReproductionStep] = []
    #: What was missing to verify the finding in full.
    blocking_precondition: list[StoredText] = []

    @classmethod
    def of(cls, finding: Mapping) -> Self:
        """
        Read a report's finding, whose ``steps_to_reproduce`` is a list of steps or plain text.

        Raises ``pydantic.ValidationError`` for a step or a precondition of another shape.
        """
        steps = finding.get("steps_to_reproduce")
        return cls(
            steps=[] if steps is None or isinstance(steps, str) else steps,
            blocking_precondition=finding.get("blocking_precondition") or [],
        )

    @property
    def is_stated(self) -> bool:
        return bool(self.steps or self.blocking_precondition)

    def platform_fields(self, finding: Mapping) -> dict:
        """``finding`` as the platform's parser takes it: the steps as text, for tickets and search."""
        fields = {name: value for name, value in finding.items() if name != "blocking_precondition"}
        if self.steps:
            fields["steps_to_reproduce"] = "\n\n".join(
                f"{number}. {step.as_markdown()}" for number, step in enumerate(self.steps, start=1)
            )
        elif "steps_to_reproduce" in fields:
            fields["steps_to_reproduce"] = fields["steps_to_reproduce"] or ""
        return fields
