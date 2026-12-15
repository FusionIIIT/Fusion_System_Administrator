/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Anchor, Badge, Button, Center, Group, Loader, Pagination, Stack, Table, Text, TextInput } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { Link } from "react-router-dom";
import { FaDownload } from "react-icons/fa";
import { downloadCsv, fetchActivity } from "../../api/Logs";
import { Select } from "../../components/HoverSelect/HoverSelect";
import { errorMessage, ist } from "./format";

const PAGE_SIZE = 50;
const KINDS = [
  { value: "backup", label: "Backups", color: "teal" },
  { value: "restore", label: "Restores", color: "red" },
  { value: "archive", label: "Archive", color: "grape" },
  { value: "faculty_status", label: "Faculty status", color: "indigo" },
  { value: "role", label: "Role changes", color: "blue" },
  { value: "console_login", label: "Console logins", color: "gray" },
  { value: "iam_login", label: "IAM failed logins", color: "orange" },
];
const KIND = Object.fromEntries(KINDS.map((k) => [k.value, k]));

const ActivityTab = ({ f, version }) => {
  const { filters, apiParams, update } = f;
  const kind = filters.kind || null;
  const page = Number(filters.apage || 1);
  const [actor, setActor] = useState(filters.actor || "");
  const [debouncedActor] = useDebouncedValue(actor, 300);
  const [data, setData] = useState(null);

  useEffect(() => {
    if ((filters.actor || "") !== debouncedActor) update({ actor: debouncedActor, apage: null });
  }, [debouncedActor, filters.actor, update]);

  useEffect(() => {
    let alive = true;
    const params = { ...apiParams, page, page_size: PAGE_SIZE };
    if (kind) params.kind = kind;
    if (filters.actor) params.actor = filters.actor;
    fetchActivity(params)
      .then((fresh) => alive && setData(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load activity.") }));
    return () => {
      alive = false;
    };
  }, [apiParams, kind, filters.actor, page, version]);

  const csv = () => {
    const params = { ...apiParams };
    if (kind) params.kind = kind;
    if (filters.actor) params.actor = filters.actor;
    downloadCsv("/logs/activity/", params, "admin-activity.csv").catch(() =>
      notifications.show({ color: "red", message: "Could not export." }));
  };

  return (
    <Stack>
      <Group>
        <Select w={220} placeholder="All kinds" clearable data={KINDS} value={kind}
          onChange={(v) => update({ kind: v, apage: null })} />
        <TextInput w={220} placeholder="Done by…" value={actor} onChange={(e) => setActor(e.currentTarget.value)} />
        <Button ml="auto" size="xs" variant="default" leftSection={<FaDownload />} onClick={csv}>CSV</Button>
      </Group>
      {!data ? (
        <Center py="xl"><Loader /></Center>
      ) : data.results.length === 0 ? (
        <Center py="xl"><Text c="dimmed">No admin activity in this period.</Text></Center>
      ) : (
        <Table verticalSpacing={6} highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={170}>Time</Table.Th><Table.Th w={150}>Kind</Table.Th><Table.Th>What</Table.Th>
              <Table.Th>Who / what for</Table.Th><Table.Th w={160}>Done by</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {data.results.map((item, i) => (
              <Table.Tr key={`${item.ts}-${item.kind}-${i}`}>
                <Table.Td><Text size="sm">{ist(item.ts)}</Text></Table.Td>
                <Table.Td><Badge variant="light" radius="sm" tt="none" color={KIND[item.kind]?.color}>{KIND[item.kind]?.label || item.kind}</Badge></Table.Td>
                <Table.Td>
                  {item.link ? <Anchor component={Link} to={item.link} size="sm">{item.action}</Anchor> : <Text size="sm">{item.action}</Text>}
                  {item.detail && <Text size="xs" c="dimmed" lineClamp={1}>{item.detail}</Text>}
                </Table.Td>
                <Table.Td><Text size="sm">{item.target}</Text></Table.Td>
                <Table.Td><Text size="sm">{item.actor || "—"}</Text></Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
      {data && data.count > PAGE_SIZE && (
        <Pagination value={page} onChange={(p) => update({ apage: String(p) })} total={Math.ceil(data.count / PAGE_SIZE)} />
      )}
    </Stack>
  );
};

export default ActivityTab;
