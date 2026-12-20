"""Client coverage and administrative diagnostics over persisted DAST run metadata."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers

from aist.integrations.dast_report import TOKEN_JOB_BUCKETS
from aist.models import AISTPipeline, DastRunMetadata

# ``thinking`` is deliberately excluded: it is already counted inside ``output``, so adding it
# would double-count. See docs/integrations/dast.md.
_TOKEN_TOTAL_COLUMNS = ("input_tokens", "output_tokens", "cache_creation_tokens", "cache_read_tokens")
_TOKEN_COUNTER_COLUMNS = (*_TOKEN_TOTAL_COLUMNS, "thinking_tokens")


def _row(pipeline: AISTPipeline) -> DastRunMetadata | None:
    """The one guard for the reverse relation, absent on every pipeline without an accepted report."""
    try:
        return pipeline.dast_run_metadata
    except DastRunMetadata.DoesNotExist:
        return None


def _sum_reported(reported: list[int | None]) -> int | None:
    """
    Sum only when every component was reported.

    A partial sum would read as an authoritative total while being wrong, so an incomplete
    set reports no total at all.
    """
    if any(value is None for value in reported):
        return None
    return sum(reported)


def _beyond_plan(row: DastRunMetadata) -> int | None:
    """How much the run exceeded its own plan by — from the names when present, else the counts."""
    if row.beyond_plan_names is not None:
        return len(row.beyond_plan_names)
    if row.analysed is not None and row.planned is not None:
        return max(row.analysed - row.planned, 0)
    return None


def _duration_seconds(row: DastRunMetadata) -> int | None:
    if row.scan_started is None or row.scan_finished is None:
        return None
    seconds = int((row.scan_finished - row.scan_started).total_seconds())
    return seconds if seconds >= 0 else None


def _bucket_view(bucket: dict[str, Any]) -> dict[str, Any]:
    """A bucket gains the total its segment is sized by, so the UI only divides."""
    return {**bucket, "total_tokens": _sum_reported([bucket.get(column) for column in _TOKEN_TOTAL_COLUMNS])}


def _buckets_view(buckets: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if buckets is None:
        return None
    return [_bucket_view(bucket) for bucket in buckets]


def _jobs_view(jobs: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Each job's accepted, discarded and running buckets gain their totals the same way."""
    if jobs is None:
        return None
    return [
        {
            **job,
            **{
                attempt: _bucket_view(job[attempt])
                for attempt in TOKEN_JOB_BUCKETS
                if attempt in job
            },
        }
        for job in jobs
    ]


def _agents_total(buckets: list[dict[str, Any]] | None) -> int | None:
    if not buckets:
        return None
    return _sum_reported([bucket.get("agents") for bucket in buckets])


def _economy_view(economy: dict[str, Any] | None) -> dict[str, Any] | None:
    """Expose the provider counters without using the ambiguous scalar API key ``tokens``."""
    if economy is None:
        return None
    return {
        ("total_tokens" if key == "tokens" else key): value
        for key, value in economy.items()
    }


class _RunSummarySerializer(serializers.ModelSerializer):
    beyond_plan = serializers.SerializerMethodField()

    class Meta:
        model = DastRunMetadata
        fields = (
            "run_id", "run_type", "coverage_unit", "discovered", "reachable", "analysed", "planned",
            "beyond_plan", "delivery_quality", "audit_state", "findings_complete", "source_verified",
        )
        read_only_fields = fields

    def get_beyond_plan(self, row):
        return _beyond_plan(row)


class _RunCoverageSerializer(_RunSummarySerializer):
    duration_seconds = serializers.SerializerMethodField()
    scan_started = serializers.DateTimeField(format=None, read_only=True)
    scan_finished = serializers.DateTimeField(format=None, read_only=True)

    class Meta(_RunSummarySerializer.Meta):
        fields = (*_RunSummarySerializer.Meta.fields,
                  "target_id", "stand_id", "product_family", "tier", "target_host", "scan_started",
                  "scan_finished", "duration_seconds", "analysed_names", "beyond_plan_names")
        read_only_fields = fields

    def get_duration_seconds(self, row):
        return _duration_seconds(row)


class _TokenCountersSerializer(serializers.ModelSerializer):
    class Meta:
        model = DastRunMetadata
        fields = _TOKEN_COUNTER_COLUMNS
        read_only_fields = fields


class _RunDetailSerializer(_RunCoverageSerializer):
    total_tokens = serializers.SerializerMethodField()
    tokens = _TokenCountersSerializer(source="*", read_only=True)
    token_by_phase = serializers.SerializerMethodField()
    token_by_agent_type = serializers.SerializerMethodField()
    token_by_job = serializers.SerializerMethodField()
    economy = serializers.SerializerMethodField()
    agents = serializers.SerializerMethodField()

    class Meta(_RunCoverageSerializer.Meta):
        fields = (*_RunCoverageSerializer.Meta.fields,
                  "total_tokens", "model_calls", "tokens", "token_by_phase", "token_by_agent_type",
                  "token_by_job", "economy", "agents", "token_accounting_consistent", "operator_actions_persisted",
                  "operator_actions", "operator_actions_total", "operator_actions_truncated", "excluded_findings",
                  "excluded_findings_total", "excluded_findings_truncated")
        read_only_fields = fields

    def get_total_tokens(self, row):
        return _sum_reported([getattr(row, column) for column in _TOKEN_TOTAL_COLUMNS])

    def get_token_by_phase(self, row):
        return _buckets_view(row.token_by_phase)

    def get_token_by_agent_type(self, row):
        return _buckets_view(row.token_by_agent_type)

    def get_token_by_job(self, row):
        return _jobs_view(row.token_by_job)

    def get_economy(self, row):
        return _economy_view(row.token_economy)

    def get_agents(self, row):
        return _agents_total(row.token_by_agent_type)


def dast_run_summary(pipeline: AISTPipeline) -> dict[str, Any] | None:
    """Compact run identity, coverage and quality for pipeline lists."""
    row = _row(pipeline)
    return None if row is None else _RunSummarySerializer(row).data


def reported_dast_run_preview(metadata) -> dict[str, Any] | None:
    """
    The same counters, for a validated report that has not been imported yet.

    Runs the derivations against an unsaved row so the import preview cannot drift from what
    the pipeline list shows once the report is in.
    """
    if metadata is None:
        return None
    return _RunSummarySerializer(DastRunMetadata.objects.build_from_report(metadata)).data


def dast_run_coverage(pipeline: AISTPipeline) -> dict[str, Any] | None:
    """Client-visible run context and coverage, without accounting or operator diagnostics."""
    row = _row(pipeline)
    return None if row is None else _RunCoverageSerializer(row).data


def dast_run_detail(pipeline: AISTPipeline) -> dict[str, Any] | None:
    """Administrative run details, including token accounting and operator diagnostics."""
    row = _row(pipeline)
    return None if row is None else _RunDetailSerializer(row).data
