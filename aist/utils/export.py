from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO, StringIO
from operator import attrgetter
from typing import TYPE_CHECKING

from django.http import HttpResponse, HttpResponseBadRequest
from dojo.utils_spreadsheet import TextCellWriter, store_cells_as_text
from openpyxl import Workbook

if TYPE_CHECKING:
    from aist.models import AISTPipeline


_COLUMN_HEADERS = {
    "title": "Title", "project_version": "Project version", "cwe": "CWE", "file": "File", "line": "Line",
    "description": "Description", "code_snippet": "Code snippet", "false_positive": "False positive",
}
_DEFAULT_COLUMNS = tuple(column for column in _COLUMN_HEADERS if column != "false_positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class _ExportRow:
    title: str
    project_version: str
    cwe: int | str
    file: str
    line: int | str
    description: str
    code_snippet: str
    false_positive: bool
    impact_score: float


def _build_ai_export_rows(
    pipeline: AISTPipeline,
    ai_payload: dict,
    ignore_false_positives,
) -> list[_ExportRow]:
    """
    Normalize AI payload into a flat list of findings suitable for tabular export.

    The function:
    - merges all list-like collections from payload["results"] (e.g. true_positives, uncertainly)
    - maps nested originalFinding.* fields into flat columns
    - optionally filters out items with falsePositive == True
    - keeps impactScore in each row for sorting, but does not expose it as a visible column
    """
    results = ai_payload.get("results") or {}
    findings_raw: list[dict] = []

    if isinstance(results, dict):
        for value in results.values():
            if isinstance(value, list):
                findings_raw.extend([item for item in value if isinstance(item, dict)])
    elif isinstance(results, list):
        findings_raw = [item for item in results if isinstance(item, dict)]

    rows: list[_ExportRow] = []
    for item in findings_raw:
        original = item.get("originalFinding") or {}

        project_version = pipeline.project_version
        project_version_label = project_version.source_ref() if project_version else ""

        row = _ExportRow(
            title=item.get("title") or "",
            project_version=project_version_label,
            cwe=original.get("cwe") or "",
            file=original.get("file") or "",
            line=original.get("line") or "",
            description=item.get("reasoning") or "",
            code_snippet=original.get("snippet") or "",
            false_positive=bool(item.get("falsePositive")),
            impact_score=item.get("impactScore") or 0,
        )

        if ignore_false_positives and row.false_positive:
            continue

        rows.append(row)

    rows.sort(key=attrgetter("impact_score"), reverse=True)
    return rows


def build_ai_export_csv_text(
    pipeline: AISTPipeline,
    *,
    payload: dict | None = None,
    ignore_false_positives: bool = False,
    columns: list[str] | None = None,
) -> str:
    if payload is None:
        ai_response = (
            pipeline.ai_responses
            .order_by("-created")
            .first()
        )
        if not ai_response or not ai_response.payload:
            return ""
        payload = ai_response.payload or {}

    selected_columns = columns or list(_COLUMN_HEADERS)

    rows = _build_ai_export_rows(pipeline, payload, ignore_false_positives=ignore_false_positives)
    if not rows:
        return ""

    return _csv_text(rows, selected_columns)


def export_ai_results_response(*, pipeline: AISTPipeline, params: dict) -> HttpResponse:
    ai_response = pipeline.ai_responses.order_by("-created").first()
    if not ai_response or not ai_response.payload:
        return HttpResponseBadRequest("No AI responses available for export.")
    ignore_fp = bool(params.get("ignore_false_positives", True))
    rows = _build_ai_export_rows(pipeline, ai_response.payload, ignore_false_positives=ignore_fp)
    if not rows:
        return HttpResponseBadRequest("No findings matched the selected filters.")
    if not params.get("export_all") and params.get("max_findings") is not None:
        rows = rows[:params["max_findings"]]
    columns = _export_columns(params.get("columns"), include_false_positives=not ignore_fp)
    fmt = (params.get("format") or "csv").lower()
    if fmt in {"xlsx", "excel", "xls"}:
        return _xlsx_response(rows, columns, pipeline.id)
    if fmt != "csv":
        return HttpResponseBadRequest(f"Unsupported export format: {fmt}")
    response = HttpResponse(_csv_text(rows, columns), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="aist_ai_results_{pipeline.id}.csv"'
    return response


def _export_columns(requested, *, include_false_positives):
    columns = list(requested or _DEFAULT_COLUMNS)
    if include_false_positives and "false_positive" not in columns:
        columns.append("false_positive")
    return list(dict.fromkeys(column for column in columns if column in _COLUMN_HEADERS)) or list(_DEFAULT_COLUMNS[:5])


def _csv_text(rows: list[_ExportRow], columns: list[str]) -> str:
    buffer = StringIO()
    writer = TextCellWriter(buffer)
    writer.writerow([_COLUMN_HEADERS[column] for column in columns])
    writer.writerows([[getattr(row, column) for column in columns] for row in rows])
    return buffer.getvalue()


def _xlsx_response(rows: list[_ExportRow], columns: list[str], pipeline_id: str) -> HttpResponse:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "AI results"
    sheet.append([_COLUMN_HEADERS[column] for column in columns])
    for row in rows:
        sheet.append([getattr(row, column) for column in columns])
    store_cells_as_text(workbook)
    buffer = BytesIO()
    workbook.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="aist_ai_results_{pipeline_id}.xlsx"'
    return response
