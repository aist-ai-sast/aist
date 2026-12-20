// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";

import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { renderDeduplicationRows, renderFindingsPreview } from "../../../aist/static/aist/js/pipeline-progress.js";

let table;

beforeEach(() => {
  table = document.createElement("table");
  const body = document.createElement("tbody");
  body.id = "tests-progress-body";
  table.append(body);
  document.body.append(table);
});

afterEach(() => document.body.replaceChildren());

describe("administrative deduplication progress", () => {
  it("renders stored markup-bearing titles and counters literally", () => {
    const title = '<img src="invalid" onerror="window.unexpectedMarkup = true"> & <b>scan</b>';
    renderDeduplicationRows([{
      test_id: 7, test_name: title, percent: 50, completed: false,
      processed: "<b>1</b>", total_findings: 2,
    }], table);

    expect(table.rows).toHaveLength(1);
    expect(table.rows[0].cells[0].textContent).toBe(title);
    expect(table.rows[0].cells[2].textContent).toBe("<b>1</b> / 2");
    expect(table.querySelector("img, b, script, [onerror]")).toBeNull();
    expect(table.querySelector('[role="progressbar"]')).toHaveStyle({ width: "50%" });
  });

  it("replaces prior rows on polling and shows completion and the empty state", () => {
    renderDeduplicationRows([
      { test_id: 7, test_name: "Source scan", percent: 25, processed: 1, total_findings: 4 },
      { test_id: 8, test_name: "DAST scan", percent: 0 },
    ], table);
    expect(table.rows).toHaveLength(2);
    expect(table.rows[0].cells[2]).toHaveTextContent("1 / 4");

    renderDeduplicationRows([{ test_id: 7, percent: 100, processed: 4, total_findings: 4, completed: true }], table);
    expect(table.rows).toHaveLength(1);
    expect(table.rows[0].cells[0]).toHaveTextContent("Test #7");
    expect(table.querySelector('[role="progressbar"]')).toHaveClass("bg-success");
    expect(table.querySelector('[role="progressbar"]')).toHaveAttribute("aria-valuenow", "100");
    expect(table.rows[0].cells[2]).toHaveTextContent("4 / 4");

    renderDeduplicationRows([], table);
    expect(table.rows).toHaveLength(1);
    expect(table.rows[0].cells[0]).toHaveAttribute("colspan", "3");
    expect(table).toHaveTextContent("No tests attached.");
    expect(table.querySelector('[role="progressbar"]')).toBeNull();
  });

  it.each([[-10, 0], [120, 100], ["invalid", 0]])("keeps progress %s within the display range", (reported, expected) => {
    renderDeduplicationRows([{ test_id: 7, percent: reported }], table);
    const bar = table.querySelector('[role="progressbar"]');
    expect(bar).toHaveStyle({ width: `${expected}%` });
    expect(bar).toHaveTextContent(`${expected}%`);
  });
});

describe("administrative findings preview", () => {
  it("updates the displayed count with the rows when the preview limit changes", () => {
    table.id = "aist-preview-table";
    const status = document.createElement("p");
    status.id = "aist-preview-status";
    document.body.append(status);
    const findings = [
      { id: 1, title: "First finding", severity: "High", file_path: "first.py", line: 10 },
      { id: 2, title: "Second finding", severity: "Low", file_path: "second.py", line: 20 },
    ];
    renderFindingsPreview(findings, 1);
    expect(table.rows).toHaveLength(1);
    expect(table).toHaveTextContent("First finding");
    expect(status).toHaveTextContent("Showing 1 of 2 matching findings.");
    expect(table.querySelector('input[type="checkbox"]')).toBeChecked();

    renderFindingsPreview(findings, 2);
    expect(table.rows).toHaveLength(2);
    expect(status).toHaveTextContent("Showing 2 of 2 matching findings.");
    renderFindingsPreview([], 2);
    expect(table.rows).toHaveLength(0);
    expect(status).toHaveTextContent("Showing 0 of 0 matching findings.");
  });
});
