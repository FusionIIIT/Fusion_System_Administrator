/* eslint-disable react/prop-types */
import { Fragment, useEffect, useState } from "react";
import {
  Badge, Button, Center, Code, Group, Loader, Pagination, Paper, SegmentedControl, Stack, Table, Text,
} from "@mantine/core";
import { Sparkline } from "@mantine/charts";
import { FaDownload } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { downloadCsv, fetchEvents, fetchIssues } from "../../api/Logs";
import { Select } from "../../components/HoverSelect/HoverSelect";
import FilterChip from "./FilterChip";
import { APP_LABELS, errorMessage, ist, levelColor, statusColor } from "./format";

const PAGE_SIZE = 50;
const NO_FUSION = "No Fusion errors yet — Fusion structured logging is not deployed";

const Empty = ({ children }) => (
  <Center py="xl"><Text c="dimmed" ta="center">{children}</Text></Center>
);

const Issues = ({ f, onOpenIssue, fusionLoggingSeen, version }) => {
  const { filters, apiParams, setFilter, update } = f;
  const status = filters.istatus || "open";
  const sort = filters.sort || "last_seen";
  const page = Number(filters.ipage || 1);
  const [data, setData] = useState(null);

  useEffect(() => {
    let alive = true;
    // `status` on this endpoint is the issue status; the HTTP status filter does not apply.
    const params = { ...apiParams, status, sort, page, page_size: PAGE_SIZE };
    fetchIssues(params)
      .then((fresh) => alive && setData(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load errors.") }));
    return () => {
      alive = false;
    };
  }, [apiParams, status, sort, page, version]);

  return (
    <Stack>
      <Group justify="space-between">
        <SegmentedControl size="xs" value={status} onChange={(v) => update({ istatus: v, ipage: null })}
          data={[{ value: "open", label: "Open" }, { value: "resolved", label: "Resolved" },
            { value: "ignored", label: "Ignored" }, { value: "all", label: "All" }]} />
        <Select size="xs" w={190} value={sort} allowDeselect={false} onChange={(v) => update({ sort: v, ipage: null })}
          data={[{ value: "last_seen", label: "Last seen" }, { value: "frequent", label: "Most frequent" },
            { value: "newest", label: "Newest first" }]} />
      </Group>
      {!data ? (
        <Center py="xl"><Loader /></Center>
      ) : data.results.length === 0 ? (
        <Empty>
          {status === "open" ? "No open errors in this period." : "Nothing here."}
          {!fusionLoggingSeen && <><br />{NO_FUSION}</>}
        </Empty>
      ) : (
        <Table highlightOnHover verticalSpacing="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Error</Table.Th>
              <Table.Th w={130}>Trend</Table.Th>
              <Table.Th w={80} ta="right">Events</Table.Th>
              <Table.Th w={70} ta="right">Users</Table.Th>
              <Table.Th w={170}>Last seen</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {data.results.map((issue) => (
              <Table.Tr key={issue.id} onClick={() => onOpenIssue(issue.id)} style={{ cursor: "pointer" }}>
                <Table.Td>
                  <Group gap={6} wrap="nowrap">
                    <FilterChip field="app" value={issue.app} label={APP_LABELS[issue.app]} color="blue" onFilter={setFilter} />
                    <Text fw={600} size="sm" lineClamp={1} style={{ wordBreak: "break-all" }}>{issue.title || issue.exc_type}</Text>
                  </Group>
                  <Text size="xs" c="dimmed" ff="monospace" lineClamp={1}>{issue.culprit}</Text>
                  <Text size="xs" c="dimmed">first seen {ist(issue.first_seen)}</Text>
                </Table.Td>
                <Table.Td><Sparkline w={120} h={30} data={issue.sparkline} color="red" fillOpacity={0.3} curveType="linear" /></Table.Td>
                <Table.Td ta="right">
                  <Text size="sm" fw={600}>{issue.count_in_range.toLocaleString("en-IN")}</Text>
                  <Text size="xs" c="dimmed">{issue.count.toLocaleString("en-IN")} total</Text>
                </Table.Td>
                <Table.Td ta="right">{issue.users_hit}</Table.Td>
                <Table.Td><Text size="sm">{ist(issue.last_seen)}</Text></Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {data && data.count > PAGE_SIZE && (
        <Pagination value={page} onChange={(p) => update({ ipage: String(p) })} total={Math.ceil(data.count / PAGE_SIZE)} />
      )}
    </Stack>
  );
};

export const EventsTable = ({ f, version, emptyText }) => {
  const { filters, apiParams, setFilter, update } = f;
  const page = Number(filters.epage || 1);
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);

  useEffect(() => {
    let alive = true;
    fetchEvents({ ...apiParams, page, page_size: PAGE_SIZE })
      .then((fresh) => alive && setData(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load log lines.") }));
    return () => {
      alive = false;
    };
  }, [apiParams, page, version]);

  const csv = () =>
    downloadCsv("/logs/events/", apiParams, "log-lines.csv")
      .then((cut) => cut && notifications.show({ message: "Only the first 50,000 rows were exported." }))
      .catch(() => notifications.show({ color: "red", message: "Could not export." }));

  if (!data) return <Center py="xl"><Loader /></Center>;
  return (
    <Stack>
      <Group justify="space-between">
        <Text size="sm" c="dimmed">{data.count.toLocaleString("en-IN")} {data.count === 1 ? "line" : "lines"} (warnings, errors, logins, restarts)</Text>
        <Button size="xs" variant="default" leftSection={<FaDownload />} onClick={csv}>CSV</Button>
      </Group>
      {data.results.length === 0 ? (
        <Empty>{emptyText || "No log lines in this period."}</Empty>
      ) : (
        <Table highlightOnHover verticalSpacing={6}>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={170}>Time</Table.Th><Table.Th w={90}>Level</Table.Th><Table.Th w={130}>App</Table.Th>
              <Table.Th>Message</Table.Th><Table.Th w={120}>User</Table.Th><Table.Th w={130}>IP</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {data.results.map((e) => (
              <Fragment key={e.id}>
                <Table.Tr onClick={() => setOpen(open === e.id ? null : e.id)} style={{ cursor: "pointer" }}>
                  <Table.Td><Text size="sm">{ist(e.ts)}</Text></Table.Td>
                  <Table.Td>
                    {e.kind === "log" ? <FilterChip field="level" value={e.level} color={levelColor(e.level)} onFilter={setFilter} />
                      : <Badge color="violet" variant="light" radius="sm" tt="none">{e.kind === "deploy" ? "restart" : "service"}</Badge>}
                  </Table.Td>
                  <Table.Td><FilterChip field="app" value={e.app} label={APP_LABELS[e.app]} color="blue" onFilter={setFilter} /></Table.Td>
                  <Table.Td><Text size="sm" lineClamp={1} style={{ wordBreak: "break-all" }}>{e.message}</Text></Table.Td>
                  <Table.Td><FilterChip field="user" value={e.user} onFilter={setFilter} /></Table.Td>
                  <Table.Td><FilterChip field="ip" value={e.ip} onFilter={setFilter} /></Table.Td>
                </Table.Tr>
                {open === e.id && (
                  <Table.Tr>
                    <Table.Td colSpan={6}>
                      <Paper p="sm" bg="var(--mantine-color-gray-0)">
                        <Group gap={6} mb="xs">
                          <Text size="xs" c="dimmed">{e.unit} · {e.logger}</Text>
                          <FilterChip field="method" value={e.method} onFilter={setFilter} />
                          <FilterChip field="path_pattern" value={e.path_pattern} onFilter={setFilter} />
                          <FilterChip field="status" value={e.status} color={statusColor(e.status)} onFilter={setFilter} />
                          {e.request_id && <Text size="xs" ff="monospace">request {e.request_id}</Text>}
                        </Group>
                        <Code block style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}>{e.traceback || e.message}</Code>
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
        <Pagination value={page} onChange={(p) => update({ epage: String(p) })} total={Math.ceil(data.count / PAGE_SIZE)} />
      )}
    </Stack>
  );
};

const ErrorsTab = ({ f, onOpenIssue, fusionLoggingSeen, version }) => {
  const view = f.filters.eview || "issues";
  return (
    <Stack>
      <SegmentedControl w={300} value={view} onChange={(v) => f.update({ eview: v })}
        data={[{ value: "issues", label: "Grouped errors" }, { value: "lines", label: "All log lines" }]} />
      {view === "issues" ? (
        <Issues f={f} onOpenIssue={onOpenIssue} fusionLoggingSeen={fusionLoggingSeen} version={version} />
      ) : (
        <EventsTable f={f} version={version} emptyText={!fusionLoggingSeen ? NO_FUSION : undefined} />
      )}
    </Stack>
  );
};

export default ErrorsTab;
