/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Center, Loader, Paper, SimpleGrid, Stack, Table, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { fetchSecurity } from "../../api/Logs";
import FilterChip from "./FilterChip";
import { errorMessage, ist } from "./format";

const SOURCE_LABELS = { fusion: "Fusion", sysadmin: "System Admin", iam: "IAM" };

const Block = ({ title, hint, children }) => (
  <Paper withBorder p="sm" radius="md">
    <Text fw={600} size="sm">{title}</Text>
    {hint && <Text size="xs" c="dimmed" mb="xs">{hint}</Text>}
    {children}
  </Paper>
);

const SecurityTab = ({ f, version }) => {
  const { apiParams, setFilter, update } = f;
  const [data, setData] = useState(null);
  useEffect(() => {
    let alive = true;
    fetchSecurity(apiParams)
      .then((fresh) => alive && setData(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load security data.") }));
    return () => {
      alive = false;
    };
  }, [apiParams, version]);

  if (!data) return <Center py="xl"><Loader /></Center>;
  const ipRequests = (ip) => update({ tab: "requests", ip });
  const none = <Text size="sm" c="dimmed">None in this period.</Text>;

  return (
    <Stack>
      <SimpleGrid cols={{ base: 1, md: 2 }}>
        <Block title="Failed logins by person" hint="Fusion, System Admin console and IAM">
          {data.failed_by_user.length === 0 ? none : (
            <Table verticalSpacing={4}>
              <Table.Tbody>
                {data.failed_by_user.map((r) => (
                  <Table.Tr key={r.username}>
                    <Table.Td style={{ whiteSpace: "nowrap", width: 1 }}><FilterChip field="user" value={r.username} onFilter={setFilter} /></Table.Td>
                    <Table.Td><Text size="xs" c="dimmed">{r.sources.map((s) => SOURCE_LABELS[s] || s).join(", ")}</Text></Table.Td>
                    <Table.Td ta="right"><Text size="sm" fw={600}>{r.count}</Text></Table.Td>
                    <Table.Td><Text size="xs">{ist(r.last_seen)}</Text></Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          )}
        </Block>
        <Block title="Failed logins by IP" hint="The server's own address is left out">
          {data.failed_by_ip.length === 0 ? none : (
            <Table verticalSpacing={4}>
              <Table.Tbody>
                {data.failed_by_ip.map((r) => (
                  <Table.Tr key={r.ip}>
                    <Table.Td style={{ whiteSpace: "nowrap", width: 1 }}><FilterChip field="ip" value={r.ip} onFilter={() => ipRequests(r.ip)} /></Table.Td>
                    <Table.Td><Text size="xs" c="dimmed" lineClamp={1}>{r.users.join(", ")}</Text></Table.Td>
                    <Table.Td ta="right"><Text size="sm" fw={600}>{r.count}</Text></Table.Td>
                    <Table.Td><Text size="xs">{ist(r.last_seen)}</Text></Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          )}
        </Block>
        <Block title="Scanner and probe traffic" hint="Requests for things like /wp-login.php or /.env">
          {data.probes.length === 0 ? none : (
            <Table verticalSpacing={4}>
              <Table.Tbody>
                {data.probes.map((r) => (
                  <Table.Tr key={r.ip}>
                    <Table.Td style={{ whiteSpace: "nowrap", width: 1 }}><FilterChip field="ip" value={r.ip} onFilter={() => ipRequests(r.ip)} /></Table.Td>
                    <Table.Td ta="right"><Text size="sm" fw={600}>{r.count}</Text></Table.Td>
                    <Table.Td><Text size="xs">{ist(r.first_seen)} – {ist(r.last_seen, "HH:mm")}</Text></Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          )}
          {data.recent_probes.length > 0 && (
            <Stack gap={0} mt="xs">
              {data.recent_probes.slice(0, 8).map((r) => (
                <Text key={r.id} size="xs" ff="monospace" lineClamp={1}>{ist(r.ts, "DD-MM HH:mm")} {r.ip} {r.method} {r.path} → {r.status}</Text>
              ))}
            </Stack>
          )}
        </Block>
        <Block title="Busiest IPs" hint="Click one to see all its requests">
          {data.top_ips.length === 0 ? none : (
            <Table verticalSpacing={4}>
              <Table.Thead>
                <Table.Tr><Table.Th>IP</Table.Th><Table.Th ta="right">Requests</Table.Th><Table.Th ta="right">4xx/5xx</Table.Th><Table.Th ta="right">Probes</Table.Th></Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {data.top_ips.map((r) => (
                  <Table.Tr key={r.ip}>
                    <Table.Td style={{ whiteSpace: "nowrap", width: 1 }}><FilterChip field="ip" value={r.ip} onFilter={() => ipRequests(r.ip)} /></Table.Td>
                    <Table.Td ta="right">{r.count.toLocaleString("en-IN")}</Table.Td>
                    <Table.Td ta="right">{r.errors.toLocaleString("en-IN")}</Table.Td>
                    <Table.Td ta="right">{r.probes}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          )}
        </Block>
      </SimpleGrid>
    </Stack>
  );
};

export default SecurityTab;
