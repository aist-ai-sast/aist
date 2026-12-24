"""Validate provider presentation once, retaining typed values and opaque target policy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import field
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from jsonschema import Draft7Validator, SchemaError
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, field_validator
from pydantic.dataclasses import dataclass
from rest_framework import serializers

from aist.integrations.dast_queue_contract import validate_onboarding_href

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class OnboardingMethod(StrEnum):
    POST = "POST"
    PATCH = "PATCH"
    DELETE = "DELETE"


class OnboardingInputKey(StrEnum):
    VALUES = "values"
    NONE = ""


class OnboardingTransport(StrEnum):
    JSON = "json"
    FILE = "file"
    MULTIPART = "multipart"


class TargetOnboardingContractError(ValueError):

    """A provider document cannot safely be presented or used for a command."""


_TEXT_UI_OPTIONS = frozenset({"ui:help", "ui:placeholder", "ui:title", "ui:description", "ui:widget"})
_BOOL_UI_OPTIONS = frozenset({"ui:disabled", "ui:readonly"})
_WIDGETS = frozenset({"text", "textarea", "checkbox", "select", "hidden"})


def _ui_requirements(value):
    required = set()
    for key, child in value.items():
        if key in _TEXT_UI_OPTIONS and isinstance(child, str):
            if key == "ui:widget" and child not in _WIDGETS:
                required.add(f"widget:{child}")
        elif (key in _BOOL_UI_OPTIONS and isinstance(child, bool)) or (key == "ui:order" and isinstance(child, list) and all(isinstance(item, str) for item in child)):
            continue
        elif not key.startswith("ui:") and key not in {"__proto__", "constructor", "prototype"} and isinstance(child, dict):
            required.update(_ui_requirements(child))
        else:
            msg = "UI schema contains an unsupported presentation directive."
            raise ValueError(msg)
    return required


def _local_schema(value):
    if isinstance(value, Mapping):
        if "$ref" in value and not str(value["$ref"]).startswith("#/"):
            msg = "Schema references must stay within the document."
            raise ValueError(msg)
        if any(key in value for key in ("$id", "$dynamicRef", "$recursiveRef")):
            msg = "Schema changes its reference scope."
            raise ValueError(msg)
        for child in value.values():
            _local_schema(child)
    elif isinstance(value, list):
        for child in value:
            _local_schema(child)


@dataclass(frozen=True, kw_only=True)
class OnboardingColumn:
    key: NonEmptyText
    label: NonEmptyText


@dataclass(frozen=True, kw_only=True)
class OnboardingBlock:
    id: NonEmptyText
    kind: NonEmptyText
    title: str
    data_key: NonEmptyText
    required: bool = False
    columns: list[OnboardingColumn] = field(default_factory=list)
    # The tab this block belongs to; empty keeps it in view on every tab.
    tab: str = ""
    # How many entries the block holds, for its tab's heading.
    count: int | None = None

    @field_validator("columns", mode="before")
    @classmethod
    def keep_column_order(cls, value):
        """An earlier DAST sends an object, whose keys carry no reading order."""
        return [{"key": key, "label": label} for key, label in value.items()] if isinstance(value, Mapping) else value


@dataclass(frozen=True, kw_only=True)
class OnboardingFileInput:
    field: NonEmptyText
    label: NonEmptyText
    file_name_field: NonEmptyText


@dataclass(frozen=True, kw_only=True)
class OnboardingAction:
    id: NonEmptyText
    label: NonEmptyText
    method: OnboardingMethod
    href: NonEmptyText
    form_schema: dict[str, Any]
    input_key: OnboardingInputKey = OnboardingInputKey.VALUES
    transport: OnboardingTransport = OnboardingTransport.JSON
    ui_schema: dict[str, Any] = field(default_factory=dict)
    confirmation: str = ""
    context: dict[str, Any] = field(default_factory=dict)
    after_block: str = ""
    collapsed: bool = False
    # Keeps the action in view beside every tab.
    prominent: bool = False
    file_name_field: str = ""
    file_input: OnboardingFileInput | None = None

    @field_validator("form_schema")
    @classmethod
    def validate_form_schema(cls, value):
        try:
            Draft7Validator.check_schema(value)
        except SchemaError as error:
            msg = "Form schema is invalid."
            raise ValueError(msg) from error
        _local_schema(value)
        return value

    def __post_init__(self):
        if self.file_input and (
            self.transport != OnboardingTransport.MULTIPART
            or self.file_input.field in {"__proto__", "constructor", "prototype"}
            or self.form_schema.get("properties", {}).get(self.file_input.field, {}).get("type") != "array"
        ):
            msg = "File input must name an array in a multipart form."
            raise ValueError(msg)
        if self.file_name_field and (
            self.file_name_field in {"__proto__", "constructor", "prototype"}
            or self.file_name_field not in self.form_schema.get("properties", {})
        ):
            msg = "File-name mapping must name a declared form field."
            raise ValueError(msg)


@dataclass(frozen=True, kw_only=True)
class OnboardingDocument:

    """Validated presentation; target schemas and values remain provider-owned."""

    contract_version: Annotated[int, Field(ge=1)]
    descriptor_digest: NonEmptyText
    title: NonEmptyText
    # The task's state in words; an earlier DAST sends none.
    status: str = ""
    description: str = ""
    poll_after_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = 10
    required_renderers: list[NonEmptyText] = field(default_factory=list)
    blocks: list[OnboardingBlock] = field(default_factory=list)
    actions: list[OnboardingAction] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        for items in (self.blocks, self.actions):
            identities = [item.id for item in items]
            if len(identities) != len(set(identities)):
                msg = "Duplicate presentation identities."
                raise ValueError(msg)
        absent = [block.id for block in self.blocks if block.required and block.data_key not in self.data]
        if absent:
            msg = f"Required blocks have no data: {', '.join(absent)}."
            raise ValueError(msg)
        required = set(self.required_renderers)
        for action in self.actions:
            required.update(_ui_requirements(action.ui_schema))
        object.__setattr__(self, "required_renderers", sorted(required))

    def validate_task(self, task_id):
        for action in self.actions:
            validate_onboarding_href(action.href, task_id=task_id)


@dataclass(frozen=True, kw_only=True)
class PublishedBindingParameters:
    capability_revision: Annotated[NonEmptyText, Field(max_length=96)]
    schema_digest: Annotated[NonEmptyText, Field(max_length=96)]
    source_repo_key: Annotated[str, Field(max_length=128)] = ""
    parameter_snapshot: dict[str, Any]


@dataclass(frozen=True, kw_only=True)
class PublishedBinding:
    target: Annotated[NonEmptyText, Field(max_length=255)]
    revision: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    request_id: str
    proposal_digest: Annotated[NonEmptyText, Field(max_length=96)]
    binding: PublishedBindingParameters

    @field_validator("request_id", mode="before")
    @classmethod
    def validate_request_id(cls, value):
        return str(UUID(str(value)))

    @property
    def key(self) -> str:
        return f"{self.request_id}:{self.target}:{self.revision}"


@dataclass(frozen=True, kw_only=True)
class OnboardingTaskView:
    task_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$", max_length=255)]
    revision: Annotated[int, Field(ge=1)]
    state: Annotated[NonEmptyText, Field(max_length=64)]
    document: OnboardingDocument
    published_bindings: list[PublishedBinding] = field(default_factory=list)

    def __post_init__(self):
        self.document.validate_task(self.task_id)
        targets = [item.target for item in self.published_bindings]
        if len(targets) != len(set(targets)):
            msg = "DAST returned duplicate binding publications."
            raise ValueError(msg)


_DOCUMENT = TypeAdapter(OnboardingDocument)
_TASK_VIEW = TypeAdapter(OnboardingTaskView)
_PUBLICATIONS = TypeAdapter(list[PublishedBinding])


def normalise_document(payload, *, task_id="") -> OnboardingDocument:
    try:
        document = _DOCUMENT.validate_python(payload)
        document.validate_task(task_id)
    except (ValidationError, serializers.ValidationError) as error:
        msg = "DAST returned an unsupported onboarding document."
        raise TargetOnboardingContractError(msg) from error
    return document


def normalise_task_view(payload, *, task_id="") -> OnboardingTaskView:
    try:
        view = _TASK_VIEW.validate_python(payload)
    except (ValidationError, serializers.ValidationError) as error:
        msg = "DAST returned an invalid onboarding task."
        raise TargetOnboardingContractError(msg) from error
    if task_id and view.task_id != task_id:
        msg = "DAST returned a different conversation."
        raise TargetOnboardingContractError(msg)
    return view


def normalise_published_bindings(payload) -> list[PublishedBinding]:
    """Restore persisted receipts through the provider boundary's authoritative schema."""
    try:
        return _PUBLICATIONS.validate_python(payload)
    except ValidationError as error:
        msg = "DAST returned invalid binding publications."
        raise TargetOnboardingContractError(msg) from error
