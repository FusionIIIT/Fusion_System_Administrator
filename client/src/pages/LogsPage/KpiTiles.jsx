/* eslint-disable react/prop-types */
import { Group, Paper, SimpleGrid, Text, UnstyledButton } from "@mantine/core";
import { FaArrowDown, FaArrowUp } from "react-icons/fa";

const pct = (v) => `${(v * 100).toFixed(v > 0 && v < 0.01 ? 2 : 1)}%`;

// Up is bad for every tile here, so up is red.
const Change = ({ value, previous, format }) => {
  if (previous === undefined || previous === null || value === previous) {
    return <Text size="xs" c="dimmed">same as before</Text>;
  }
  const up = value > previous;
  return (
    <Group gap={4} c={up ? "red" : "green"}>
      {up ? <FaArrowUp size={10} /> : <FaArrowDown size={10} />}
      <Text size="xs">from {format(previous)} the period before</Text>
    </Group>
  );
};

const TILES = [
  { key: "errors", label: "Errors", format: (v) => v.toLocaleString("en-IN"), go: { tab: "errors" } },
  { key: "requests", label: "Requests", format: (v) => v.toLocaleString("en-IN"), go: { tab: "requests" } },
  { key: "server_error_rate", label: "5xx rate", format: pct, go: { tab: "requests", status: "5xx" } },
  { key: "failed_logins", label: "Failed logins", format: (v) => v.toLocaleString("en-IN"), go: { tab: "security" } },
];

const KpiTiles = ({ kpis, onOpen }) => (
  <SimpleGrid cols={{ base: 2, md: 4 }} mb="md">
    {TILES.map((tile) => {
      const kpi = kpis?.[tile.key];
      return (
        <UnstyledButton key={tile.key} onClick={() => onOpen(tile.go)} aria-label={`Open ${tile.label}`}>
          <Paper withBorder p="md" radius="md">
            <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
              {tile.label}
            </Text>
            <Text fz={28} fw={700}>
              {kpi ? tile.format(kpi.value) : "—"}
            </Text>
            {kpi && <Change value={kpi.value} previous={kpi.previous} format={tile.format} />}
          </Paper>
        </UnstyledButton>
      );
    })}
  </SimpleGrid>
);

export default KpiTiles;
