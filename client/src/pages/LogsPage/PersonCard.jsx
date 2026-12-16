/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Badge, CloseButton, Group, Loader, Paper, SimpleGrid, Stack, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { fetchPerson } from "../../api/Logs";
import FilterChip from "./FilterChip";
import { USER_TYPE_COLORS, errorMessage, ist } from "./format";

const Count = ({ label, value, color }) => (
  <Stack gap={0}>
    <Text size="xs" c="dimmed" tt="uppercase" fw={700}>{label}</Text>
    <Text fz={22} fw={700} c={value && color ? color : undefined}>{value.toLocaleString("en-IN")}</Text>
  </Stack>
);

// Who this person is and what they did in the chosen period.
const PersonCard = ({ user, params, version, onFilter, onClose }) => {
  const [person, setPerson] = useState(null);

  useEffect(() => {
    let alive = true;
    setPerson(null);
    fetchPerson({ from: params.from, to: params.to, user })
      .then((data) => alive && setPerson(data))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load this person.") }));
    return () => {
      alive = false;
    };
  }, [user, params.from, params.to, version]);

  return (
    <Paper withBorder p="md" radius="md">
      {!person ? <Loader size="sm" /> : (
        <Stack gap="sm">
          <Group justify="space-between" align="flex-start">
            <Stack gap={2}>
              <Group gap="xs">
                <Text fw={700} size="lg">{person.name || person.user}</Text>
                <Text c="dimmed" size="sm">{person.user}</Text>
                {person.user_type && (
                  <Badge color={USER_TYPE_COLORS[person.user_type] || "gray"} variant="light" tt="none">{person.user_type}</Badge>
                )}
              </Group>
              <Text size="sm" c="dimmed">
                Last login in this period: {person.last_login ? `${ist(person.last_login)} IST` : "none"}
              </Text>
            </Stack>
            <CloseButton onClick={onClose} aria-label="Close person" />
          </Group>
          <Group gap={6}>
            <Text size="sm" fw={600}>Roles held now:</Text>
            {person.roles_held.length === 0 ? <Text size="sm" c="dimmed">none</Text>
              : person.roles_held.map((role) => <Badge key={role} variant="outline" tt="none">{role}</Badge>)}
          </Group>
          <SimpleGrid cols={{ base: 2, sm: 4 }}>
            <Count label="Logins" value={person.counts.logins} />
            <Count label="Failed logins" value={person.counts.failed_logins} color="orange" />
            <Count label="Changes" value={person.counts.writes} />
            <Count label="Refused" value={person.counts.refused} color="orange" />
          </SimpleGrid>
          <SimpleGrid cols={{ base: 1, sm: 2 }}>
            <Stack gap={4}>
              <Text size="sm" fw={600}>Changes by role used</Text>
              {person.by_role.length === 0 ? <Text size="sm" c="dimmed">No changes</Text> : (
                <Group gap={6}>
                  {person.by_role.map((r) => (
                    <FilterChip key={r.role} field="role" value={r.role} label={`${r.role}: ${r.count}`} color="blue" onFilter={onFilter} />
                  ))}
                </Group>
              )}
            </Stack>
            <Stack gap={4}>
              <Text size="sm" fw={600}>IP addresses</Text>
              {person.ips.length === 0 ? <Text size="sm" c="dimmed">None</Text> : (
                <Group gap={6}>
                  {person.ips.map((r) => (
                    <FilterChip key={r.ip} field="ip" value={r.ip} label={`${r.ip} (${r.count})`} onFilter={onFilter} />
                  ))}
                </Group>
              )}
            </Stack>
          </SimpleGrid>
        </Stack>
      )}
    </Paper>
  );
};

export default PersonCard;
