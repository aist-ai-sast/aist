import React, { useEffect, useRef } from "react";
import { init, use } from "echarts/core";
import { BarChart } from "echarts/charts";
import {
  AriaComponent,
  GridComponent,
  TooltipComponent,
} from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { adminColor } from "../shared/AdminTheme";

use([BarChart, AriaComponent, GridComponent, TooltipComponent, SVGRenderer]);
const compact = (value) =>
  new Intl.NumberFormat("en", {
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(value);
const exact = (value) => new Intl.NumberFormat("en-US").format(value);

// Geometry and chart styling come from the accepted QueueWorkbench prototype.
export function TokenBars({ group }) {
  const ref = useRef(null);
  const description = `${group.label}: ${group.values.map((item) => `${item.label} ${item.value == null ? "not provided" : exact(item.value)}`).join(", ")}`;
  useEffect(() => {
    const chart = init(ref.current, null, { renderer: "svg" });
    const values = group.values;
    const palette = [
      "dd-interactive-900",
      "dd-interactive-500",
      "dd-interactive-300",
      "dd-interactive-200",
    ];
    chart.setOption({
      animation: false,
      textStyle: { fontFamily: "Inter, sans-serif" },
      aria: { enabled: true, label: { description } },
      grid: { top: 2, bottom: 2, left: 72, right: 62 },
      tooltip: {
        trigger: "item",
        renderMode: "richText",
        formatter: (p) =>
          `${p.name}: ${p.value == null ? "Not provided" : exact(p.value)} ${group.unit || ""}`,
      },
      xAxis: {
        type: "value",
        min: 0,
        axisLabel: { show: false },
        axisLine: { show: false },
        axisTick: { show: false },
        splitLine: { show: false },
      },
      yAxis: {
        type: "category",
        inverse: true,
        data: values.map((item) => item.label),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: adminColor("text"), fontSize: 10 },
      },
      series: [
        {
          type: "bar",
          barMaxWidth: 12,
          data: values.map((item, i) => ({
            value: item.value,
            itemStyle: { color: adminColor(palette[i % palette.length]) },
          })),
          label: {
            show: true,
            position: "right",
            fontSize: 11,
            formatter: (p) => (p.value == null ? "—" : compact(p.value)),
            color: adminColor("text"),
          },
        },
      ],
    });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(ref.current);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [group, description]);
  return (
    <>
      <div
        className="wb-token-chart"
        style={{ minHeight: Math.max(2, group.values.length) * 26 }}
        ref={ref}
        role="img"
        aria-label={description}
      />
      {group.values.some((item) => item.value == null) && (
        <div className="wb-token-caption">
          Not provided:{" "}
          {group.values
            .filter((item) => item.value == null)
            .map((item) => item.label)
            .join(", ")}
        </div>
      )}
    </>
  );
}
