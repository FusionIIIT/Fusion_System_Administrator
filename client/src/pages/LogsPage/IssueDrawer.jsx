/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import {
  Alert, Badge, Button, Code, CopyButton, Drawer, Group, Loader, Paper, ScrollArea, Stack, Table, Text, Title,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { fetchIssue, setIssueStatus } from "../../api/Logs";
import FilterChip from "./FilterChip";
import { APP_LABELS, errorMessage, ist, levelColor, statusColor } from "./format";

const STATUS_COLORS = { open: "red", resolved: "green", ignored: "gray" };

const Field = ({ label, children }) => (
  <Group gap="xs" wrap="nowrap" align="flex-start">
    <Text size="sm" c="dimmed" w={90} style={{ flexShrink: 0 }}>{label}</Text>
    <div>{children}</div>
  </Group>
);

const IssueDrawer = ({ issueId, onClose, onFilter, onChanged }) => {
  const [data, setData] = useState(null);
  const [selected, setSelected] = useState(0);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!issueId) return undefined;
    let alive = true;
    setData(null);
    setSelected(0);
    fetchIssue(issueId)
      .then((fresh) => alive && setData(fresh))
      .catch((error) => {
        notifications.show({ color: "red", message: errorMessage(error, "Could not load this issue.") });
        onClose();
      });
    return () => {
      alive = false;
    };
  }, [issueId, onClose]);

  const change = async (status) => {
    setSaving(true);
    try {
      const { issue } = await setIssueStatus(issueId, status);
      setData((current) => ({ ...current, issue }));
      onChanged();
      notifications.show({ color: "green", message: `Marked ${status}.` });
    } catch (error) {
      notifications.show({ color: "red", message: errorMessage(error, "Could not change the status.") });
    } finally {
      setSaving(false);
    }
  };

  const issue = data?.issue;
  const occ = data?.occurrences?.[selected];
  // onFilter closes the drawer in the same URL update (two updates in a row would overwrite each other).
  const filter = onFilter;

  return (
    <Drawer opened={Boolean(issueId)} onClose={onClose} position="right" size="xl" title={<Text fw={600}>Error details</Text>}>
      {!data ? (
        <Group justify="center" mt="xl"><Loader /></Group>
      ) : (
        <Stack>
          <div>
            <Group gap="xs" mb={4}>
              <Badge color={STATUS_COLORS[issue.status]} radius="sm">{issue.status}</Badge>
              <Badge variant="light" radius="sm" tt="none">{APP_LABELS[issue.app]}</Badge>
            </Group>
            <Title order={4} style={{ wordBreak: "break-word" }}>{issue.title || issue.exc_type || "Error"}</Title>
            <Text size="sm" c="dimmed" ff="monospace">{issue.culprit}</Text>
            <Text size="sm" mt={4}>
              {issue.count.toLocaleString("en-IN")} times · first {ist(issue.first_seen)} · last {ist(issue.last_seen)}
            </Text>
            {issue.status === "resolved" && issue.resolved_by && (
              <Text size="xs" c="dimmed">Resolved by {issue.resolved_by} on {ist(issue.resolved_at)}; it reopens if it happens again.</Text>
            )}
          </div>
          <Group>
            {issue.status !== "resolved" && (
              <Button color="green" loading={saving} onClick={() => change("resolved")}>Resolve</Button>
            )}
            {issue.status !== "ignored" && (
              <Button variant="default" loading={saving} onClick={() => change("ignored")}>Ignore</Button>
            )}
            {issue.status !== "open" && (
              <Button variant="light" loading={saving} onClick={() => change("open")}>Reopen</Button>
            )}
          </Group>

          <Text fw={600}>Latest occurrences</Text>
          <ScrollArea.Autosize mah={180}>
            <Table highlightOnHover verticalSpacing={4}>
              <Table.Tbody>
                {data.occurrences.map((o, i) => (
                  <Table.Tr key={o.id} onClick={() => setSelected(i)} bg={i === selected ? "var(--mantine-color-blue-light)" : undefined}
                    style={{ cursor: "pointer" }}>
                    <Table.Td><Text size="sm">{ist(o.ts)}</Text></Table.Td>
                    <Table.Td><Text size="sm">{o.user || "—"}</Text></Table.Td>
                    <Table.Td><Text size="sm" ff="monospace" lineClamp={1}>{o.method} {o.path}</Text></Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </ScrollArea.Autosize>

          {occ && (
            <Paper withBorder p="sm" radius="md">
              <Stack gap={6}>
                <Field label="Time">{ist(occ.ts)}</Field>
                <Field label="Level"><FilterChip field="level" value={occ.level} color={levelColor(occ.level)} onFilter={filter} /></Field>
                <Field label="Request">
                  <Group gap={4}>
                    <FilterChip field="method" value={occ.method} onFilter={filter} />
                    <FilterChip field="path_pattern" value={occ.path_pattern} onFilter={filter} />
                    <FilterChip field="status" value={occ.status} color={statusColor(occ.status)} onFilter={filter} />
                  </Group>
                  <Text size="xs" ff="monospace" style={{ wordBreak: "break-all" }}>{occ.path}</Text>
                </Field>
                <Field label="User"><FilterChip field="user" value={occ.user} onFilter={filter} />{!occ.user && "—"}</Field>
                <Field label="IP"><FilterChip field="ip" value={occ.ip} onFilter={filter} />{!occ.ip && "—"}</Field>
                <Field label="Request id"><Text size="xs" ff="monospace">{occ.request_id || "—"}</Text></Field>
                <Field label="nginx">
                  {occ.request ? (
                    <Text size="xs" ff="monospace">
                      {occ.request.method} {occ.request.path} → {occ.request.status} in {occ.request.request_time_ms} ms
                      (upstream {occ.request.upstream_time_ms ?? "—"} ms) · {occ.request.user_agent}
                    </Text>
                  ) : (
                    <Text size="xs" c="dimmed">No matching request line.</Text>
                  )}
                </Field>
              </Stack>
            </Paper>
          )}
          {occ?.no_traceback_note && <Alert color="yellow">{occ.no_traceback_note}</Alert>}
          {occ?.traceback && (
            <div>
              <Group justify="space-between" mb={4}>
                <Text fw={600}>Traceback</Text>
                <CopyButton value={occ.traceback}>
                  {({ copied, copy }) => (
                    <Button size="xs" variant="light" onClick={copy}>{copied ? "Copied" : "Copy"}</Button>
                  )}
                </CopyButton>
              </Group>
              <ScrollArea.Autosize mah={420}>
                <Code block style={{ whiteSpace: "pre", fontSize: 12 }}>{occ.traceback}</Code>
              </ScrollArea.Autosize>
            </div>
          )}
          {occ && !occ.traceback && !occ.no_traceback_note && (
            <Code block style={{ whiteSpace: "pre-wrap" }}>{occ.message}</Code>
          )}
        </Stack>
      )}
    </Drawer>
  );
};

export default IssueDrawer;
