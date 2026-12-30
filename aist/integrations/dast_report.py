"""Trust-boundary validation for imported DAST reports."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from functools import cache
from io import BytesIO
from typing import Any

from django.db import models as django_models
from dojo.models import Finding, Test
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from pydantic import ValidationError as PydanticValidationError

from aist.models import RetestOutcome
from aist.parser_overrides import DAST_SCAN_TYPE
from aist.reproduction import FindingReproduction
from aist.retest_contracts import AddressAnswer, RetestAnswer
from aist.utils.storable import NUL, is_storable

DAST_RESULT_MAX_BYTES = 16 * 1024 * 1024
# A provider string longer than the column that stores it fails inside the database, in the
# middle of writing the findings, long after this boundary has accepted the report. The whole
# report is lost that way, so an unstorable value is refused here with the field named.
FINDING_LABEL_MAX_CHARS = 60
REPORTED_FIELD_VIOLATIONS = 10

# The metadata shape is declared once, as data, and drives both parsing and the persisted
# form. Field names match the wire names so a single comprehension fills the value object.
_RUN_DESCRIPTORS = ("product_family", "tier", "run_type", "target_host")
_RUN_TIMESTAMPS = ("scan_started", "scan_finished")
_COVERAGE_COUNTS = ("discovered", "reachable", "analysed", "planned")
_COVERAGE_NAME_LISTS = ("analysed_names", "beyond_plan_names")
# One bucket shape serves ``total`` and both breakdowns: ``name`` appears only on some
# phases, ``agents`` only on agent types, and every counter is independently optional.
# Wire counter name -> value-object attribute, since ``input`` cannot be an attribute name.
_TOKEN_BUCKET_COUNTERS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "thinking": "thinking_tokens",
    "cache_creation": "cache_creation_tokens",
    "cache_read": "cache_read_tokens",
    "calls": "calls",
}
_TOKEN_COUNTER_ATTRIBUTES = tuple(_TOKEN_BUCKET_COUNTERS.values())
_TOKEN_ECONOMY_COUNTS = (
    "tokens_per_check", "tokens", "checks", "commands", "waits", "artifact_reads", "contract_reads",
)
# ``by_job`` is the per-job spend: which job it was, how many attempts it took, and its
# sessions' tokens charged by how DAST's job ledger answers each attempt — accepted, still
# running, or discarded — each as an unkeyed token bucket.
_TOKEN_JOB_LABELS = ("purpose", "contract", "phase", "status")
_TOKEN_JOB_COUNTS = ("attempts", "accepted_attempt", "discarded_attempts")
# Public: the read API adds a total inside each of these buckets.
TOKEN_JOB_BUCKETS = ("accepted", "discarded", "running")


class DeliveryQuality(StrEnum):

    """How much of what it owed a run delivered."""

    COMPLETE = "complete"
    DEGRADED = "degraded"
    PARTIAL = "partial"


# A run that delivered less than it owed finishes its pipeline with warnings.
DEGRADED_DELIVERY = frozenset({DeliveryQuality.DEGRADED, DeliveryQuality.PARTIAL})


class AuditState(StrEnum):

    """Whether a run's own audit of its results finished."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class OperatorClassification(StrEnum):

    """What kind of problem an operator action in a run report answered."""

    ENGINE_DEFECT = "engine_defect"
    CONTRACT_DEFECT = "contract_defect"
    AUTHORITY_REQUIRED = "authority_required"
    EVIDENCE_CORRUPT = "evidence_corrupt"
    INFRASTRUCTURE = "infrastructure"
    DELIVERY = "delivery"
    TEARDOWN = "teardown"
    OPERATOR_STOP = "operator_stop"


class OperatorImpact(StrEnum):

    """What an operator action in a run report affected."""

    COVERAGE = "coverage"
    FINDINGS = "findings"
    AUDIT = "audit"
    DELIVERY = "delivery"
    CLEANUP = "cleanup"
    SOURCE = "source"
    NONE = "none"


_EXCLUDED_FINDING_CODES = {
    "CHECK_PROVENANCE_INVALID", "CURATED_REPORT_AMBIGUOUS", "CURATED_REPORT_INVALID",
    "CURATED_REPORT_MISSING", "INVALID_FIELD_VALUE", "MISSING_REQUIRED_FIELD", "UNDECLARED_FIELD",
}


_SECTION_PROPERTIES = {
    "repository": {"type": "string", "pattern": r"\S", "not": {"pattern": NUL}},
    "version": {"type": ["string", "null"]},
    "findings": {"type": "array"},
}
_STORABLE_TEXT = {"type": "string", "not": {"pattern": NUL}}
_REPORT_CONTENT_VALIDATOR = Draft202012Validator({
    "type": "object",
    "properties": {
        # A re-test's answers. An unreadable one refuses the report: the answers are all it carries.
        "retests": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding_id": {**_STORABLE_TEXT, "pattern": r"\S"},
                    "status": {**_STORABLE_TEXT, "pattern": r"\S"},
                    "addresses": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"address": _STORABLE_TEXT, "status": _STORABLE_TEXT},
                            "required": ["address", "status"],
                        },
                    },
                    "reasoning": _STORABLE_TEXT,
                },
                "required": ["finding_id", "status", "addresses", "reasoning"],
            },
        },
        "findings": _SECTION_PROPERTIES["findings"],
        "results": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": _SECTION_PROPERTIES,
                "required": ["repository", "findings"],
            },
        },
    },
    "oneOf": [{"required": ["findings"]}, {"required": ["results"]}],
})


class DastReportValidationError(ValueError):

    """The provider result cannot cross the report trust boundary."""


def _error(message: str) -> DastReportValidationError:
    return DastReportValidationError(message)


@dataclass(frozen=True, slots=True)
class DastCoverage:

    """What the run saw, in the unit the provider counts in. Every field is optional."""

    unit: str | None = None
    discovered: int | None = None
    reachable: int | None = None
    analysed: int | None = None
    planned: int | None = None
    analysed_names: tuple[str, ...] | None = None
    beyond_plan_names: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class DastTokenBucket:

    """One token-accounting bucket: the run total, a phase, or an agent type."""

    key: str = ""
    name: str | None = None
    agents: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    cache_creation_tokens: int | None = None
    cache_read_tokens: int | None = None
    calls: int | None = None

    def as_wire(self) -> dict[str, Any]:
        """Persisted shape — only the counters the provider actually reported."""
        wire: dict[str, Any] = {"key": self.key} if self.key else {}
        for field_name in ("name", "agents", *_TOKEN_COUNTER_ATTRIBUTES):
            value = getattr(self, field_name)
            if value is not None:
                wire[field_name] = value
        return wire


@dataclass(frozen=True, slots=True)
class DastTokenJob:

    """One DAST job's spend, split by how DAST answered each attempt: accepted, discarded or still running."""

    key: str
    purpose: str | None = None
    contract: str | None = None
    phase: str | None = None
    status: str | None = None
    checks: tuple[str, ...] | None = None
    attempts: int | None = None
    accepted_attempt: int | None = None
    discarded_attempts: int | None = None
    accepted: DastTokenBucket | None = None
    discarded: DastTokenBucket | None = None
    running: DastTokenBucket | None = None

    def as_wire(self) -> dict[str, Any]:
        """Persisted shape — the job id as ``key`` plus only what the provider reported."""
        wire: dict[str, Any] = {"key": self.key}
        for field_name in (*_TOKEN_JOB_LABELS, *_TOKEN_JOB_COUNTS):
            if (value := getattr(self, field_name)) is not None:
                wire[field_name] = value
        if self.checks is not None:
            wire["checks"] = list(self.checks)
        for field_name in TOKEN_JOB_BUCKETS:
            if (bucket := getattr(self, field_name)) is not None:
                wire[field_name] = bucket.as_wire()
        return wire


@dataclass(frozen=True, slots=True)
class DastRunEconomy:

    """Provider-owned measurements of one check's cost and harness overhead."""

    tokens_per_check: int | None = None
    tokens: int | None = None
    checks: int | None = None
    commands: int | None = None
    waits: int | None = None
    artifact_reads: int | None = None
    contract_reads: int | None = None

    def as_wire(self) -> dict[str, int]:
        return {
            field_name: value
            for field_name in _TOKEN_ECONOMY_COUNTS
            if (value := getattr(self, field_name)) is not None
        }


@dataclass(frozen=True, slots=True)
class DastTokenUsage:

    """Agent token accounting for one run."""

    total: DastTokenBucket | None = None
    by_phase: tuple[DastTokenBucket, ...] | None = None
    by_agent_type: tuple[DastTokenBucket, ...] | None = None
    # Not part of ``accounting_consistent``: jobs are a different cut of the spend.
    by_job: tuple[DastTokenJob, ...] | None = None
    economy: DastRunEconomy | None = None
    # True/False when a breakdown could be compared against ``total``, None when the report
    # carried nothing comparable. A False is recorded and surfaced, never rejected: both
    # sides are individually well-formed and only their relationship is off.
    accounting_consistent: bool | None = None


@dataclass(frozen=True, slots=True)
class DastOperatorAction:
    issue_id: str
    classification: OperatorClassification
    impact: OperatorImpact
    action_summary: str

    def as_wire(self) -> dict[str, str]:
        return {
            "issue_id": self.issue_id,
            "classification": self.classification,
            "impact": self.impact,
            "action_summary": self.action_summary,
        }


@dataclass(frozen=True, slots=True)
class DastExcludedFinding:
    finding_ref: str | None
    validation_codes: tuple[str, ...]
    check_id: str | None = None

    def as_wire(self) -> dict[str, Any]:
        return {
            **({"finding_ref": self.finding_ref} if self.finding_ref is not None else {}),
            **({"check_id": self.check_id} if self.check_id is not None else {}),
            "validation_codes": list(self.validation_codes),
        }


@dataclass(frozen=True, slots=True)
class ValidatedDastRunMetadata:

    """``dast_run_metadata`` after parsing. Only run and target identity are guaranteed."""

    run_id: str
    target_id: str
    stand_id: str | None
    product_family: str | None = None
    tier: str | None = None
    run_type: str | None = None
    target_host: str | None = None
    scan_started: datetime | None = None
    scan_finished: datetime | None = None
    coverage: DastCoverage | None = None
    token_usage: DastTokenUsage | None = None
    delivery_quality: DeliveryQuality | None = None
    audit_state: AuditState | None = None
    findings_complete: bool | None = None
    operator_actions_persisted: bool | None = None
    operator_actions: tuple[DastOperatorAction, ...] | None = None
    operator_actions_total: int | None = None
    operator_actions_truncated: bool | None = None
    excluded_findings: tuple[DastExcludedFinding, ...] | None = None
    excluded_findings_total: int | None = None
    excluded_findings_truncated: bool | None = None


@dataclass(frozen=True, slots=True)
class DastReportSection:
    repository: str | None
    version: str | None
    findings_count: int


@dataclass(frozen=True, slots=True)
class ValidatedDastReport:

    """
    One report that has crossed the trust boundary.

    Both autonomous execution and operator upload pass the same report artifact through this
    value object. Transport claims deliberately do not participate in report validation.
    """

    run_id: str
    target_id: str
    source_commits: tuple[tuple[str, Any], ...]
    findings_count: int
    canonical_json: bytes
    sections: tuple[DastReportSection, ...]
    run_metadata: ValidatedDastRunMetadata | None = None
    retests: tuple[RetestAnswer, ...] = ()

    def source_commit_for(self, repository_key: str) -> Any | None:
        return next((commit for key, commit in self.source_commits if key == repository_key), None)

    def open_report(self) -> BytesIO:
        return BytesIO(self.canonical_json)

    def open_sections(self):
        """Yield parser envelopes in report order, decoding the canonical artifact only once."""
        payload = json.loads(self.canonical_json)
        if "results" not in payload:
            yield self.open_report()
            return
        for section in payload["results"]:
            envelope = {key: payload[key] for key in ("name", "type") if key in payload}
            envelope.update({key: section[key] for key in ("version", "findings") if key in section})
            yield BytesIO(json.dumps(envelope).encode("utf-8"))

    def open_section(self, repository: str | None) -> BytesIO:
        """Adapt a section to the existing single-test parser envelope."""
        for section, envelope in zip(self.sections, self.open_sections(), strict=True):
            if section.repository == repository:
                return envelope
        msg = f"Unknown DAST report section: {repository}."
        raise KeyError(msg)


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            msg = f"Duplicate JSON field: {key}."
            raise _error(msg)
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    msg = f"Invalid JSON constant: {value}."
    raise _error(msg)


def _decode_json_object(raw: bytes, *, maximum_bytes: int) -> dict[str, Any]:
    if not raw or len(raw) > maximum_bytes:
        msg = "DAST report exceeds its size limit."
        raise _error(msg)
    try:
        text = raw.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = "DAST report must be UTF-8 JSON."
        raise _error(msg) from exc
    if not isinstance(payload, dict):
        msg = "DAST report must be a JSON object."
        raise _error(msg)
    return payload


@cache
def _text_limits(model: type[django_models.Model]) -> dict[str, int]:
    """Column widths read from the model itself, so a vendor change needs no edit here."""
    return {
        field.name: field.max_length
        for field in model._meta.get_fields()
        if isinstance(field, django_models.CharField) and field.max_length
    }


def _finding_label(finding: dict[str, Any]) -> str:
    """Provider text quoted into an operator-facing message, so it may not forge lines in it."""
    label = _optional_text(finding.get("unique_id_from_tool")) or _optional_text(finding.get("title"))
    if not label:
        return "unidentified"
    printable = "".join(character if character.isprintable() else " " for character in label)
    return printable[:FINDING_LABEL_MAX_CHARS]


def _unstorable(where: str, value: str, limit: int | None) -> str | None:
    """Say why the platform cannot store this value, or None when it can."""
    if limit is not None and len(value) > limit:
        return f"{where} is {len(value)} characters, and at most {limit} are stored"
    if not is_storable(value):
        return f"{where} contains a NUL character, which no column stores"
    return None


def _validate_storable_values(report: dict[str, Any], findings: list[Any], *, prefix: str = "") -> None:
    """Refuse the report while it can still be refused cleanly, naming every unstorable value."""
    violations: list[str] = []
    report_version = report.get("version")
    if isinstance(report_version, str):
        envelope_violation = _unstorable(
            f"{prefix}the report's 'version'",
            report_version,
            _text_limits(Test).get("version"),
        )
        if envelope_violation:
            violations.append(envelope_violation)
    finding_limits = _text_limits(Finding)
    for position, finding in enumerate(findings, start=1):
        if not isinstance(finding, dict):
            msg = "DAST report findings must be objects."
            raise _error(msg)
        try:
            FindingReproduction.of(finding)
        except PydanticValidationError as exc:
            fault = exc.errors(include_input=False, include_url=False)[0]
            location = ".".join(str(part) for part in fault["loc"])
            msg = f"{prefix}finding {position} ({_finding_label(finding)}): {location}: {fault['msg']}."
            raise _error(msg) from exc
        violations.extend(
            violation
            for field_name, value in finding.items()
            if isinstance(value, str)
            and (violation := _unstorable(
                f"{prefix}finding {position} ({_finding_label(finding)}): '{field_name}'",
                value,
                finding_limits.get(field_name),
            ))
        )
    if not violations:
        return
    reported = violations[:REPORTED_FIELD_VIOLATIONS]
    undisclosed = len(violations) - len(reported)
    detail = "; ".join(reported)
    if undisclosed:
        detail = f"{detail}; and {undisclosed} more"
    msg = (
        f"This DAST report carries values the platform cannot store: {detail}. Shorten each field "
        "in the report — explanatory text belongs in 'description' — and upload it again."
    )
    raise _error(msg)


def _source_commits(
    value: object,
    *,
    allowed_repository_keys: frozenset[str],
) -> tuple[tuple[str, Any], ...]:
    if not isinstance(value, dict):
        msg = "DAST source_commits must be an object."
        raise _error(msg)
    normalized: list[tuple[str, Any]] = []
    for repository_key, commit in value.items():
        if repository_key not in allowed_repository_keys:
            expected = ", ".join(f"'{key}'" for key in sorted(allowed_repository_keys))
            msg = (
                f"This report reports a source revision for '{repository_key}', a repository the "
                f"selected DAST target does not advertise. It advertises: {expected}."
            )
            raise _error(msg)
        normalized.append((repository_key, commit))
    return tuple(sorted(normalized))


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _optional_count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _optional_bool(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def optional_member[T: StrEnum](value: object, members: type[T]) -> T | None:
    """``value`` as a member of ``members``, or ``None`` when it is not one of their values."""
    return members(value) if isinstance(value, str) and value in members else None


def _optional_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _optional_names(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    names: list[str] = []
    for value_item in value:
        name = _optional_text(value_item)
        if name is None:
            return None
        names.append(name)
    return tuple(names)


def _operator_action(value: object) -> DastOperatorAction | None:
    if not isinstance(value, dict):
        return None
    issue_id = _optional_text(value.get("issue_id"))
    classification = optional_member(value.get("classification"), OperatorClassification)
    impact = optional_member(value.get("impact"), OperatorImpact)
    action_summary = _optional_text(value.get("action_summary"))
    if any(field is None for field in (issue_id, classification, impact, action_summary)):
        return None
    return DastOperatorAction(
        issue_id=issue_id,
        classification=classification,
        impact=impact,
        action_summary=action_summary,
    )


def _operator_actions(value: object) -> tuple[DastOperatorAction, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    actions: list[DastOperatorAction] = []
    for value_item in value:
        action = _operator_action(value_item)
        if action is None:
            return None
        actions.append(action)
    return tuple(actions)


def _excluded_finding(value: object) -> DastExcludedFinding | None:
    if not isinstance(value, dict):
        return None
    finding_ref = _optional_text(value.get("finding_ref"))
    check_id = _optional_text(value.get("check_id"))
    raw_codes = value.get("validation_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        return None
    codes: list[str] = []
    for raw_code in raw_codes:
        code = _optional_text(raw_code)
        if code is None or code not in _EXCLUDED_FINDING_CODES:
            return None
        codes.append(code)
    if finding_ref is None:
        if check_id is not None or "CHECK_PROVENANCE_INVALID" not in codes:
            return None
    elif check_id != finding_ref:
        return None
    return DastExcludedFinding(
        finding_ref=finding_ref,
        check_id=check_id,
        validation_codes=tuple(codes),
    )


def _excluded_findings(value: object) -> tuple[DastExcludedFinding, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    findings: list[DastExcludedFinding] = []
    for value_item in value:
        finding = _excluded_finding(value_item)
        if finding is None:
            return None
        findings.append(finding)
    return tuple(findings)


def _coverage(value: object) -> DastCoverage | None:
    if not isinstance(value, dict) or not value:
        return None
    return DastCoverage(
        unit=_optional_text(value.get("unit")),
        **{
            field: _optional_count(value.get(field))
            for field in _COVERAGE_COUNTS
        },
        **{
            field: _optional_names(value.get(field))
            for field in _COVERAGE_NAME_LISTS
        },
    )


def _token_bucket(value: object, *, key: str = "") -> DastTokenBucket | None:
    if not isinstance(value, dict) or not value:
        return None
    return DastTokenBucket(
        key=key,
        name=_optional_text(value.get("name")),
        agents=_optional_count(value.get("agents")),
        **{
            attribute: _optional_count(value.get(wire_key))
            for wire_key, attribute in _TOKEN_BUCKET_COUNTERS.items()
        },
    )


def _keyed_breakdown(value: object, parse) -> tuple | None:
    """
    Parse a breakdown keyed by id, all or nothing.

    ``parse(entry, key=...)`` returns None for an entry it cannot read, and one unreadable key or
    entry withholds the whole breakdown rather than presenting a partial account as complete.
    """
    if not isinstance(value, dict) or not value:
        return None
    entries: list = []
    for key, value_item in value.items():
        parsed_key = _optional_text(key)
        entry = None if parsed_key is None else parse(value_item, key=parsed_key)
        if entry is None:
            return None
        entries.append(entry)
    return tuple(entries)


# Marks a job field that was present but could not be read, as opposed to one that was absent.
_UNREADABLE = object()


def _blank_text(value: object) -> bool:
    return isinstance(value, str) and not value.strip()


def _blank_object(value: object) -> bool:
    return isinstance(value, dict) and not value


def _job_field(value: object, parse, blank=None) -> object:
    """
    Absent stays None, and so does an empty value of the field's own type (``blank``).

    Anything else ``parse`` cannot read — including an empty value of another type — is unreadable.
    """
    if value is None or (blank is not None and blank(value)):
        return None
    parsed = parse(value)
    return _UNREADABLE if parsed is None else parsed


def _job_checks(value: object) -> tuple[str, ...] | None:
    """An empty list is a real answer — a job that ran no checks — not an absent one."""
    return () if isinstance(value, list) and not value else _optional_names(value)


def _job_bucket(value: object) -> DastTokenBucket | None:
    """
    The shared bucket parser, held to counters only.

    A ``name`` or ``agents`` value belongs to phase and agent-type buckets and refuses the bucket; so does
    a counter the shared parser had to drop, and a bucket that carries no counter it can read.
    """
    bucket = _token_bucket(value)
    if bucket is None or value.get("name") is not None or value.get("agents") is not None:
        return None
    for wire_key, attribute in _TOKEN_BUCKET_COUNTERS.items():
        if value.get(wire_key) is not None and getattr(bucket, attribute) is None:
            return None
    if all(getattr(bucket, attribute) is None for attribute in _TOKEN_COUNTER_ATTRIBUTES):
        return None
    return bucket


def _token_job(value: object, *, key: str) -> DastTokenJob | None:
    if not isinstance(value, dict):
        return None
    fields = {
        **{
            field_name: _job_field(value.get(field_name), _optional_text, _blank_text)
            for field_name in _TOKEN_JOB_LABELS
        },
        "checks": _job_field(value.get("checks"), _job_checks),
        **{field_name: _job_field(value.get(field_name), _optional_count) for field_name in _TOKEN_JOB_COUNTS},
        **{
            field_name: _job_field(value.get(field_name), _job_bucket, _blank_object)
            for field_name in TOKEN_JOB_BUCKETS
        },
    }
    if any(parsed is _UNREADABLE for parsed in fields.values()):
        return None
    return DastTokenJob(key=key, **fields)


def _accounting_consistent(
    total: DastTokenBucket | None,
    breakdowns: tuple[tuple[DastTokenBucket, ...] | None, ...],
) -> bool | None:
    """Compare every counter a breakdown can actually be checked against."""
    if total is None:
        return None
    comparable = False
    for buckets in breakdowns:
        if not buckets:
            continue
        for attribute in _TOKEN_COUNTER_ATTRIBUTES:
            expected = getattr(total, attribute)
            reported = [getattr(bucket, attribute) for bucket in buckets]
            if expected is None or any(value is None for value in reported):
                continue
            comparable = True
            if sum(reported) != expected:
                return False
    return True if comparable else None


def parse_token_usage(value: object) -> DastTokenUsage | None:
    """A report's ``dast_run_metadata.token_usage``, or None when it carries none."""
    if not isinstance(value, dict) or not value:
        return None
    total = _token_bucket(value.get("total"))
    by_phase = _keyed_breakdown(value.get("by_phase"), _token_bucket)
    by_agent_type = _keyed_breakdown(value.get("by_agent_type"), _token_bucket)
    raw_economy = value.get("economy")
    economy = (
        DastRunEconomy(**{
            field_name: _optional_count(raw_economy.get(field_name))
            for field_name in _TOKEN_ECONOMY_COUNTS
        })
        if isinstance(raw_economy, dict) and raw_economy
        else None
    )
    return DastTokenUsage(
        total=total,
        by_phase=by_phase,
        by_agent_type=by_agent_type,
        # Parsed on its own, so a malformed job can only ever null ``by_job``.
        by_job=_keyed_breakdown(value.get("by_job"), _token_job),
        economy=economy,
        accounting_consistent=_accounting_consistent(total, (by_phase, by_agent_type)),
    )


def parse_run_metadata(
    metadata: dict[str, Any],
    *,
    run_id: str,
    target_id: str,
    stand_id: str | None,
) -> ValidatedDastRunMetadata:
    """A report's ``dast_run_metadata`` block read field by field: an unreadable field is ``None``, never an error."""
    return ValidatedDastRunMetadata(
        run_id=run_id,
        target_id=target_id,
        stand_id=stand_id,
        **{
            field: _optional_text(metadata.get(field))
            for field in _RUN_DESCRIPTORS
        },
        **{
            field: _optional_timestamp(metadata.get(field))
            for field in _RUN_TIMESTAMPS
        },
        coverage=_coverage(metadata.get("coverage")),
        token_usage=parse_token_usage(metadata.get("token_usage")),
        delivery_quality=optional_member(metadata.get("delivery_quality"), DeliveryQuality),
        audit_state=optional_member(metadata.get("audit_state"), AuditState),
        findings_complete=_optional_bool(metadata.get("findings_complete")),
        operator_actions_persisted=_optional_bool(metadata.get("operator_actions_persisted")),
        operator_actions=_operator_actions(metadata.get("operator_actions")),
        operator_actions_total=_optional_count(metadata.get("operator_actions_total")),
        operator_actions_truncated=_optional_bool(metadata.get("operator_actions_truncated")),
        excluded_findings=_excluded_findings(metadata.get("excluded_findings")),
        excluded_findings_total=_optional_count(metadata.get("excluded_findings_total")),
        excluded_findings_truncated=_optional_bool(metadata.get("excluded_findings_truncated")),
    )


def _report_sections(report: dict[str, Any]) -> tuple[DastReportSection, ...]:
    try:
        _REPORT_CONTENT_VALIDATOR.validate(report)
    except ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "content"
        # Keep the message bounded: jsonschema's default message can include the entire input.
        msg = f"DAST report {location} does not match the report schema ({exc.validator})."
        raise _error(msg) from exc
    envelopes = report.get("results", [report])
    sections = []
    repositories = set()
    for envelope in envelopes:
        repository = envelope.get("repository") if "results" in report else None
        if repository in repositories:
            msg = "DAST report repeats a section repository."
            raise _error(msg)
        repositories.add(repository)
        prefix = f"section {repository!r}: " if len(envelopes) > 1 else ""
        findings = envelope["findings"]
        _validate_storable_values(envelope, findings, prefix=prefix)
        sections.append(DastReportSection(repository, envelope.get("version"), len(findings)))
    return tuple(sections)


def _retest_answers(report: dict[str, Any]) -> tuple[RetestAnswer, ...]:
    """The answers of a re-test run whose shape :func:`_report_sections` has checked."""
    return tuple(
        RetestAnswer(
            finding_id=row["finding_id"], status=RetestOutcome.of(row["status"]), reasoning=row["reasoning"],
            addresses=tuple(AddressAnswer(place["address"], RetestOutcome.of(place["status"])) for place in row["addresses"]),
        )
        for row in report.get("retests", [])
    )


def validate_dast_report_bytes(
    raw: bytes,
    *,
    target_id: str,
    allowed_repository_keys: frozenset[str],
    expected_run_id: str | None = None,
    maximum_report_bytes: int = DAST_RESULT_MAX_BYTES,
) -> ValidatedDastReport:
    """Validate only the report properties required for safe, correct tenant-bound import."""
    report = _decode_json_object(raw, maximum_bytes=maximum_report_bytes)
    if report.get("type") != DAST_SCAN_TYPE:
        msg = "DAST report scan type is invalid."
        raise _error(msg)
    sections = _report_sections(report)
    metadata = report.get("dast_run_metadata")
    if not isinstance(metadata, dict):
        msg = "DAST report metadata must be an object."
        raise _error(msg)
    run_id = metadata.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        msg = "DAST report run_id must be a non-empty string."
        raise _error(msg)
    if expected_run_id is not None and run_id != expected_run_id:
        msg = "DAST report run_id does not match the provider run being finalized."
        raise _error(msg)
    report_target_id = metadata.get("target")
    if report_target_id != target_id:
        msg = (
            f"This report is from DAST target '{report_target_id}', but the selected binding is for "
            f"target '{target_id}'. Pick the binding for '{report_target_id}', or synchronize the "
            "DAST catalog if that target is not bound yet."
        )
        raise _error(msg)
    source_commits = _source_commits(
        metadata.get("source_commits"),
        allowed_repository_keys=allowed_repository_keys,
    )
    stand_id = _optional_text(metadata.get("stand"))
    run_metadata = parse_run_metadata(
        metadata,
        run_id=run_id,
        target_id=target_id,
        stand_id=stand_id,
    )
    canonical_json = json.dumps(
        report,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return ValidatedDastReport(
        run_id=run_id,
        target_id=target_id,
        source_commits=source_commits,
        findings_count=sum(section.findings_count for section in sections),
        sections=sections,
        canonical_json=canonical_json,
        run_metadata=run_metadata,
        retests=_retest_answers(report),
    )
