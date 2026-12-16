/* eslint-disable react/prop-types */
import { Fragment, useEffect, useState } from "react";
import {
  Button, Center, Group, Loader, Pagination, Paper, SimpleGrid, Stack, Table, Text, Tooltip, UnstyledButton,
} from "@mantine/core";
import { DonutChart } from "@mantine/charts";
import { FaDownload } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { downloadCsv, fetchRequests } from "../../api/Logs";
import FilterChip from "./FilterChip";
import { APP_LABELS, errorMessage, ist, statusColor } from "./format";

const PAGE_SIZE = 50;
const CLASS_COLORS = { "2xx": "green.6", "3xx": "blue.6", "4xx": "orange.6", "5xx": "red.6", other: "gray.6" };

const TopList = ({ title, rows, value, onFilter }) => (
  <Paper withBorder p="sm" radius="md">
    <Text fw={600} size="sm" mb="xs">{title}</Text>
    {rows.length === 0 ? <Text size="sm" c="dimmed">None</Text> : (
      <Stack gap={4}>
        {rows.slice(0, 6).map((r) => (
          <Group key={r.path_pattern} justify="space-between" wrap="nowrap" gap="xs">
            <Tooltip label={`Filter by ${r.path_pattern}`} openDelay={400}>
              <UnstyledButton onClick={() => onFilter("path_pattern", r.path_pattern)} style={{ flex: 1, minWidth: 0 }}>
                <Text size="xs" ff="monospace" truncate="end" c="blue.7">{r.path_pattern}</Text>
              </UnstyledButton>
            </Tooltip>
            <Text size="sm" fw={600} style={{ flexShrink: 0, whiteSpace: "nowrap" }}>{value(r)}</Text>
          </Group>
        ))}
      </Stack>
    )}
  </Paper>
);

const RequestsTab = ({ f, version }) => {
  const { filters, apiParams, setFilter, update } = f;
  const page = Number(filters.rpage || 1);
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);

  useEffect(() => {
    let alive = true;
    fetchRequests({ ...apiParams, page, page_size: PAGE_SIZE })
      .then((fresh) => alive && setData(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load requests.") }));
    return () => {
      alive = false;
    };
  }, [apiParams, page, version]);

  if (!data) return <Center py="xl"><Loader /></Center>;
  const classes = {};
  data.summary.statuses.forEach(({ status, count }) => {
    const key = status ? `${String(status)[0]}xx` : "other";
    classes[key] = (classes[key] || 0) + count;
  });
  const donut = Object.entries(classes).map(([name, value]) => ({ name, value, color: CLASS_COLORS[name] || "gray.6" }));
  const csv = () =>
    downloadCsv("/logs/requests/", apiParams, "requests.csv")
      .then((cut) => cut && notifications.show({ message: "Only the first 50,000 rows were exported." }))
      .catch(() => notifications.show({ color: "red", message: "Could not export." }));

  return (
    <Stack>
      <SimpleGrid cols={{ base: 1, sm: 2, xl: 4 }}>
        <TopList title="Slowest pages (p95)" rows={data.summary.slowest} value={(r) => `${r.p95_ms} ms`} onFilter={setFilter} />
        <TopList title="Most 4xx" rows={data.summary.most_4xx} value={(r) => r.count} onFilter={setFilter} />
        <TopList title="Most 5xx" rows={data.summary.most_5xx} value={(r) => r.count} onFilter={setFilter} />
        <Paper withBorder p="sm" radius="md">
          <Text fw={600} size="sm" mb="xs">Status codes</Text>
          <Group wrap="nowrap" gap="sm" align="flex-start">
            <DonutChart size={100} thickness={18} data={donut.length ? donut : [{ name: "none", value: 1, color: "gray.3" }]}
              withTooltip={donut.length > 0} />
            <Stack gap={2}>
              {data.summary.statuses.slice(0, 7).map((s) => (
                <FilterChip key={String(s.status)} field="status" value={s.status} color={statusColor(s.status)}
                  label={`${s.status ?? "—"}: ${s.count}`} onFilter={setFilter} />
              ))}
            </Stack>
          </Group>
        </Paper>
      </SimpleGrid>
      <Group justify="space-between">
        <Text size="sm" c="dimmed">{data.count.toLocaleString("en-IN")} {data.count === 1 ? "request" : "requests"}</Text>
        <Button size="xs" variant="default" leftSection={<FaDownload />} onClick={csv}>CSV</Button>
      </Group>
      {data.results.length === 0 ? (
        <Center py="xl"><Text c="dimmed">No requests in this period. If nginx is not writing the JSON log yet, see DEPLOYMENT.md (Logs dashboard).</Text></Center>
      ) : (
        <Table highlightOnHover verticalSpacing={6}>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={170}>Time</Table.Th><Table.Th w={130}>App</Table.Th><Table.Th w={90}>Method</Table.Th>
              <Table.Th>Path</Table.Th><Table.Th w={70}>Status</Table.Th><Table.Th w={80} ta="right">ms</Table.Th>
              <Table.Th w={130}>IP</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {data.results.map((r) => (
              <Fragment key={r.id}>
                <Table.Tr onClick={() => setOpen(open === r.id ? null : r.id)} style={{ cursor: "pointer" }}>
                  <Table.Td><Text size="sm">{ist(r.ts)}</Text></Table.Td>
                  <Table.Td><FilterChip field="app" value={r.app} label={APP_LABELS[r.app]} color="blue" onFilter={setFilter} /></Table.Td>
                  <Table.Td><FilterChip field="method" value={r.method} onFilter={setFilter} /></Table.Td>
                  <Table.Td><Text size="sm" ff="monospace" lineClamp={1} style={{ wordBreak: "break-all" }}>{r.path}</Text></Table.Td>
                  <Table.Td><FilterChip field="status" value={r.status} color={statusColor(r.status)} onFilter={setFilter} /></Table.Td>
                  <Table.Td ta="right"><Text size="sm" c={r.request_time_ms > 2000 ? "red" : undefined}>{r.request_time_ms ?? "—"}</Text></Table.Td>
                  <Table.Td><FilterChip field="ip" value={r.ip} onFilter={setFilter} /></Table.Td>
                </Table.Tr>
                {open === r.id && (
                  <Table.Tr>
                    <Table.Td colSpan={7}>
                      <Paper p="sm" bg="var(--mantine-color-gray-0)">
                        <Group gap="xs" mb={4}>
                          <FilterChip field="path_pattern" value={r.path_pattern} onFilter={setFilter} />
                          {r.probe && <Text size="xs" c="red">scanner / probe traffic</Text>}
                        </Group>
                        <Text size="xs" ff="monospace" style={{ wordBreak: "break-all" }}>{r.path}</Text>
                        <Text size="xs">Upstream {r.upstream_time_ms ?? "—"} ms · {r.bytes ?? "—"} bytes · request id {r.request_id || "—"}</Text>
                        <Text size="xs">Forwarded for: {r.forwarded_for || "—"} · Referer: {r.referer || "—"}</Text>
                        <Text size="xs" c="dimmed">{r.user_agent}</Text>
                        {r.request_id && (
                          <Button size="compact-xs" variant="subtle" mt={4}
                            onClick={() => update({ tab: "errors", eview: "lines", q: r.request_id })}>
                            Errors logged for this request
                          </Button>
                        )}
                      </Paper>
                    </Table.Td>
                  </Table.Tr>
                )}
              </Fragment>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {data.count > PAGE_SIZE && (
        <Pagination value={page} onChange={(p) => update({ rpage: String(p) })} total={Math.ceil(data.count / PAGE_SIZE)} />
      )}
    </Stack>
  );
};

export default RequestsTab;
