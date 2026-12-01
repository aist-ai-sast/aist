// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest";

import type { CalendarEvent } from "../types";
import {
  buildCalendarActionLinks,
  formatCalendarDateTime,
  formatCalendarSummary,
  formatDurationFromSeconds,
  getSeverityDistribution,
} from "./calendarEventUi";

describe("formatCalendarSummary", () => {
  it("formats severity aggregate summary", () => {
    expect(
      formatCalendarSummary({
        severity: { Critical: 2, High: 3, Medium: 1, Low: 0, Info: 0 },
      }),
    ).toBe("Critical: 2 | High: 3 | Medium: 1 | Low: 0 | Info: 0");
  });

  it("formats processed reasons summary", () => {
    expect(
      formatCalendarSummary({
        reasons: { mitigated: 2, resolved: 1, severity_changed: 0 },
      }),
    ).toBe("mitigated: 2 | resolved: 1");
  });
});

describe("formatDurationFromSeconds", () => {
  it("formats human readable duration", () => {
    expect(formatDurationFromSeconds(0)).toBe("0 sec");
    expect(formatDurationFromSeconds(59)).toBe("59 sec");
    expect(formatDurationFromSeconds(1800)).toBe("30 min");
    expect(formatDurationFromSeconds(7200)).toBe("2 h");
    expect(formatDurationFromSeconds(8100)).toBe("2 h 15 min");
  });
});

describe("formatCalendarDateTime", () => {
  it("formats timestamp in provided user timezone", () => {
    expect(formatCalendarDateTime("2026-03-10T12:00:00Z", false, "Europe/Belgrade")).toContain("13:00");
  });
});

describe("buildCalendarActionLinks", () => {
  beforeEach(() => {
    window.__AIST_ROUTES__ = {
      ui_findings_path: "/app/findings",
      ui_finding_detail_path: "/app/findings/:id",
      ui_pipelines_path: "/app/pipelines",
      ui_products_path: "/app/products",
    } as NonNullable<Window["__AIST_ROUTES__"]>;
  });

  it("builds date and project aware links for finding processed", () => {
    const event: CalendarEvent = {
      id: "finding_processed:2026-02-24",
      eventType: "finding_processed",
      title: "Findings processed: 5",
      start: "2026-02-24T00:00:00Z",
      end: null,
      isAllDay: true,
      isAggregated: true,
      count: 5,
      isFuture: false,
      colorVariant: "past_aggregate",
      summary: { project_id: 17 },
      link: null,
    };

    const links = buildCalendarActionLinks(event);

    expect(links).toEqual([
      {
        label: "Open processed findings for this date",
        to: "/app/findings?project_id=17&processed_gte=2026-02-24T00%3A00%3A00Z&processed_lte=2026-02-24T23%3A59%3A59.999Z",
      },
    ]);
  });

  it("links a single finding to the finding page route", () => {
    const event: CalendarEvent = {
      id: "finding_created:232896",
      eventType: "finding_created",
      title: "Finding created",
      start: "2026-02-24T08:30:00Z",
      end: null,
      isAllDay: false,
      isAggregated: false,
      count: 1,
      isFuture: false,
      colorVariant: "finding",
      summary: { finding_id: 232896 },
      link: null,
    };

    const links = buildCalendarActionLinks(event);
    expect(links).toContainEqual({ label: "Open finding", to: "/app/findings/232896" });
  });

  it("links a finding-created day to the project's findings created that day", () => {
    const event: CalendarEvent = {
      id: "finding_created:2026-02-24",
      eventType: "finding_created",
      title: "Findings created: 3",
      start: "2026-02-24T00:00:00Z",
      end: null,
      isAllDay: true,
      isAggregated: true,
      count: 3,
      isFuture: false,
      colorVariant: "past_aggregate",
      summary: { project_id: 17 },
      link: null,
    };

    expect(buildCalendarActionLinks(event)).toEqual([
      {
        label: "Open findings for this date",
        to: "/app/findings?project_id=17&created_gte=2026-02-24&created_lte=2026-02-24",
      },
    ]);
  });
});

describe("getSeverityDistribution", () => {
  it("returns rows with non-zero severities and total", () => {
    const result = getSeverityDistribution({
      severity: { Critical: 1, High: 3, Medium: 0, Low: 2, Info: 0 },
    });
    expect(result.total).toBe(6);
    expect(result.rows).toEqual([
      { level: "Critical", count: 1 },
      { level: "High", count: 3 },
      { level: "Low", count: 2 },
    ]);
  });
});
