/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Center,
  Container,
  Group,
  Loader,
  Pagination,
  Paper,
  SegmentedControl,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import { DateInput } from "@mantine/dates";
import { useDebouncedValue } from "@mantine/hooks";
import dayjs from "dayjs";
import customParseFormat from "dayjs/plugin/customParseFormat";
import { FaExclamationTriangle, FaSearch } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { Select } from "../../components/HoverSelect/HoverSelect";
import PageHeader from "../../components/PageHeader/PageHeader";
import { fetchRoleHistory } from "../../api/RoleHistory";
import { toApiDate } from "../UserManagementPages/accountCreation";

dayjs.extend(customParseFormat);

const PAGE_SIZE = 20;
const DATE_FORMAT = "DD-MM-YYYY";
const DATE_TIME_FORMAT = "DD-MM-YYYY HH:mm";

// A typed date is day-first; without a strict parser 05-07-2026 reads as 7 May.
const parseTypedDate = (value) => {
  const parsed = dayjs(value.trim(), DATE_FORMAT, true);
  return parsed.isValid() ? parsed.toDate() : null;
};
const showDateTime = (iso) => dayjs(iso).format(DATE_TIME_FORMAT);
const errorMessage = (error, fallback) => error.response?.data?.message || fallback;

const AssignedOn = ({ row }) => {
  if (!row.assigned_at) return <Text size="sm" c="dimmed">unknown</Text>;
  if (!row.assigned_exact) return <Text size="sm">on or before {showDateTime(row.assigned_at)}</Text>;
  return <Text size="sm">{showDateTime(row.assigned_at)}</Text>;
};

const RemovedOn = ({ row }) =>
  row.removed_at ? (
    <Text size="sm">{showDateTime(row.removed_at)}</Text>
  ) : (
    <Badge color="green" variant="light" radius="sm" tt="none">
      Still holding
    </Badge>
  );

const RoleHistoryPage = () => {
  const [data, setData] = useState({ results: [], roles: [] });
  const [loading, setLoading] = useState(false);
  const [person, setPerson] = useState("");
  const [debouncedPerson] = useDebouncedValue(person, 300);
  const [role, setRole] = useState(null);
  const [state, setState] = useState("all");
  const [dateFrom, setDateFrom] = useState(null);
  const [dateTo, setDateTo] = useState(null);
  const [includeStudents, setIncludeStudents] = useState(false);
  const [page, setPage] = useState(1);

  useEffect(() => {
    let current = true;
    setLoading(true);
    const params = { person: debouncedPerson.trim(), state, include_students: includeStudents ? "1" : "" };
    if (role) params.role = role;
    if (dateFrom) params.from = toApiDate(dateFrom);
    if (dateTo) params.to = toApiDate(dateTo);
    fetchRoleHistory(params)
      .then((fresh) => current && setData(fresh))
      .catch(
        (error) =>
          current &&
          notifications.show({
            title: "Error",
            message: errorMessage(error, "Failed to load role history."),
            color: "red",
          }),
      )
      .finally(() => current && setLoading(false));
    setPage(1);
    return () => {
      current = false;
    };
  }, [debouncedPerson, role, state, dateFrom, dateTo, includeStudents]);

  const rows = data.results || [];
  const pageCount = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const currentPage = Math.min(page, pageCount);
  const paged = rows.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  return (
    <Container size="xl">
      <PageHeader
        title="Role History"
        subtitle="Every time a role was given or taken away, by whom and when. Changes made outside the System Admin are included."
      />

      {data.tracking_active === false && (
        <Alert color="red" icon={<FaExclamationTriangle />} title="Role tracking is not active" mb="md" radius="md">
          Run the role history install or repair on the server.
        </Alert>
      )}

      <Paper p="lg" radius="md" withBorder>
        <Stack gap="sm" mb="md">
          <Group gap="sm" wrap="wrap">
            <TextInput
              placeholder="Search name or username"
              leftSection={<FaSearch size={12} />}
              value={person}
              onChange={(e) => setPerson(e.currentTarget.value)}
              w={240}
            />
            <Select
              placeholder="Role"
              data={data.roles || []}
              value={role}
              onChange={setRole}
              clearable
              searchable
              w={220}
            />
            <DateInput
              placeholder="From"
              valueFormat={DATE_FORMAT}
              dateParser={parseTypedDate}
              value={dateFrom}
              onChange={setDateFrom}
              maxDate={dateTo || undefined}
              clearable
              w={150}
            />
            <DateInput
              placeholder="To"
              valueFormat={DATE_FORMAT}
              dateParser={parseTypedDate}
              value={dateTo}
              onChange={setDateTo}
              minDate={dateFrom || undefined}
              clearable
              w={150}
            />
          </Group>
          <Group gap="lg" wrap="wrap">
            <SegmentedControl
              value={state}
              onChange={setState}
              data={[
                { label: "All", value: "all" },
                { label: "Still holding", value: "holding" },
                { label: "Removed", value: "removed" },
              ]}
              size="sm"
            />
            <Switch
              label="Show student role"
              checked={includeStudents}
              onChange={(e) => setIncludeStudents(e.currentTarget.checked)}
            />
            {data.tracking_started && (
              <Text size="sm" c="dimmed">
                Tracking started {showDateTime(data.tracking_started)}
              </Text>
            )}
          </Group>
        </Stack>

        {loading && rows.length === 0 ? (
          <Center h={200}>
            <Loader />
          </Center>
        ) : rows.length === 0 ? (
          <Text ta="center" c="dimmed" py="xl">
            No role changes match.
          </Text>
        ) : (
          <>
            <Text size="sm" c="dimmed" mb="xs">
              {rows.length} {rows.length === 1 ? "period" : "periods"}
            </Text>
            <Table.ScrollContainer minWidth={980}>
              <Table highlightOnHover verticalSpacing="sm" stickyHeader>
                <Table.Thead style={{ background: "var(--mantine-color-gray-0)" }}>
                  <Table.Tr>
                    <Table.Th w={60}>S.No.</Table.Th>
                    <Table.Th>Person</Table.Th>
                    <Table.Th>Role</Table.Th>
                    <Table.Th>Assigned on</Table.Th>
                    <Table.Th>Removed on</Table.Th>
                    <Table.Th>Duration</Table.Th>
                    <Table.Th>Assigned by</Table.Th>
                    <Table.Th>Removed by</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {paged.map((r, index) => (
                    <Table.Tr key={`${r.username}-${r.role}-${r.assigned_at}-${r.removed_at}-${index}`}>
                      <Table.Td>{(currentPage - 1) * PAGE_SIZE + index + 1}</Table.Td>
                      <Table.Td>
                        <Text size="sm">{r.full_name}</Text>
                        <Text size="xs" c="dimmed">
                          {r.username}
                        </Text>
                        {r.acting && (
                          <Text size="xs" c="dimmed">
                            acting: {r.acting}
                          </Text>
                        )}
                      </Table.Td>
                      <Table.Td>{r.role || "—"}</Table.Td>
                      <Table.Td style={{ whiteSpace: "nowrap" }}>
                        <AssignedOn row={r} />
                      </Table.Td>
                      <Table.Td style={{ whiteSpace: "nowrap" }}>
                        <RemovedOn row={r} />
                      </Table.Td>
                      <Table.Td style={{ whiteSpace: "nowrap" }}>{r.duration || "—"}</Table.Td>
                      <Table.Td>{r.assigned_by}</Table.Td>
                      <Table.Td>{r.removed_by || "—"}</Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
            {pageCount > 1 && (
              <Group justify="center" mt="md">
                <Pagination total={pageCount} value={currentPage} onChange={setPage} size="sm" radius="md" />
              </Group>
            )}
          </>
        )}
      </Paper>
    </Container>
  );
};

export default RoleHistoryPage;
