/* eslint-disable react/prop-types */
import { useMemo } from "react";
import { Group, Paper, Text } from "@mantine/core";
import { BarChart } from "@mantine/charts";
import dayjs from "dayjs";
import { IST, unitLabel } from "./format";

// Two bars per time slot would hide errors under thousands of requests, so
// errors get their own short chart on the same time axis.
const ActivityChart = ({ overview, onZoom }) => {
  const { rows, byLabel, deployLines } = useMemo(() => {
    const series = overview?.series || [];
    const size = overview?.bucket_seconds || 900;
    const format = size >= 86400 ? "DD-MM" : "DD-MM HH:mm";
    const out = series.map((b) => ({ ...b, label: dayjs(b.t).tz(IST).format(format), ok: b.requests - b.server_errors }));
    const map = Object.fromEntries(out.map((b) => [b.label, b]));
    const lines = (overview?.deploys || []).map((d) => {
      const at = dayjs(d.ts).valueOf();
      const bucket = [...out].reverse().find((b) => dayjs(b.t).valueOf() <= at);
      return bucket && { x: bucket.label, color: "violet.6", label: `Restart: ${unitLabel(d.unit)}`, labelPosition: "insideTopLeft", strokeDasharray: "4 2" };
    });
    return { rows: out, byLabel: map, deployLines: lines.filter(Boolean) };
  }, [overview]);

  const zoom = (state) => {
    const bucket = state?.activeLabel && byLabel[state.activeLabel];
    if (!bucket) return;
    const from = dayjs(bucket.t);
    onZoom(from.toISOString(), from.add(overview.bucket_seconds, "second").toISOString());
  };

  return (
    <Paper withBorder p="md" radius="md" mb="md">
      <Group justify="space-between" mb="xs">
        <Text fw={600}>Activity</Text>
        <Text size="xs" c="dimmed">
          Click a bar to zoom in · violet lines are restarts (deploys)
        </Text>
      </Group>
      <Text size="xs" c="dimmed">Requests</Text>
      <BarChart
        h={180}
        data={rows}
        dataKey="label"
        type="stacked"
        series={[
          { name: "ok", label: "Requests", color: "blue.5" },
          { name: "server_errors", label: "5xx", color: "red.6" },
        ]}
        referenceLines={deployLines}
        barChartProps={{ onClick: zoom, style: { cursor: "zoom-in" } }}
        withLegend={false}
        tickLine="x"
        xAxisProps={{ minTickGap: 24 }}
      />
      <Text size="xs" c="dimmed" mt="xs">Errors</Text>
      <BarChart
        h={90}
        data={rows}
        dataKey="label"
        series={[{ name: "errors", label: "Errors", color: "red.6" }]}
        referenceLines={deployLines.map((l) => ({ ...l, label: undefined }))}
        barChartProps={{ onClick: zoom, style: { cursor: "zoom-in" } }}
        tickLine="none"
        withXAxis={false}
      />
    </Paper>
  );
};

export default ActivityChart;
