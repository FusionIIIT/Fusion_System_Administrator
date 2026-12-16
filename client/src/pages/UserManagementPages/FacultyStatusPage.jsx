/* eslint-disable react/prop-types */
import { useEffect, useMemo, useState } from "react";
import {
  Center,
  Container,
  Divider,
  Group,
  Loader,
  Modal,
  Pagination,
  Paper,
  Stack,
  Table,
  Text,
  TextInput,
} from "@mantine/core";
import dayjs from "dayjs";
import { FaSearch } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { Select } from "../../components/HoverSelect/HoverSelect";
import PageHeader from "../../components/PageHeader/PageHeader";
import StatusChangeForm, {
  LoginBadge,
  MismatchBadge,
  StatusBadge,
} from "../../components/FacultyStatus/StatusChangeForm";
import UpcomingNote from "../../components/FacultyStatus/UpcomingNote";
import { NOT_RECORDED, errorMessage, showDate } from "../../components/FacultyStatus/status";
import {
  fetchFacultyStatusHistory,
  fetchFacultyStatusList,
  setFacultyStatus,
} from "../../api/FacultyStatus";

const PAGE_SIZE = 20;

const showDateTime = (iso) => (iso ? dayjs(iso).format("DD-MM-YYYY HH:mm") : "—");

const StatusForm = ({ faculty, options, onSaved, onClose }) => {
  const [history, setHistory] = useState([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [saving, setSaving] = useState(false);

  const loadHistory = () => {
    setLoadingHistory(true);
    fetchFacultyStatusHistory(faculty.username)
      .then((data) => setHistory(data.results || []))
      .catch((error) =>
        notifications.show({ title: "Error", message: errorMessage(error, "Failed to load history."), color: "red" }),
      )
      .finally(() => setLoadingHistory(false));
  };

  useEffect(() => {
    loadHistory();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [faculty.username]);

  const refresh = () => {
    loadHistory();
    onSaved();
  };

  const save = async (values) => {
    setSaving(true);
    try {
      const res = await setFacultyStatus({ username: faculty.username, ...values });
      notifications.show({ title: "Saved", message: res.message, color: "green" });
      refresh();
      return true;
    } catch (error) {
      notifications.show({ title: "Error", message: errorMessage(error, "Could not save the status."), color: "red" });
      return false;
    } finally {
      setSaving(false);
    }
  };

  return (
    <Stack gap="sm">
      <Group gap={6}>
        <Text size="sm" c="dimmed">
          {faculty.department || "No department"} · currently
        </Text>
        <StatusBadge status={faculty.status} label={faculty.status_label} />
        <LoginBadge canLogin={faculty.can_login} />
        <MismatchBadge row={faculty} />
      </Group>
      <UpcomingNote upcoming={faculty.upcoming} onCancelled={refresh} />
      <StatusChangeForm
        options={options}
        initialStatus={faculty.status === NOT_RECORDED ? null : faculty.status}
        cutCount={faculty.can_login ? 0 : 1}
        onSubmit={save}
        onCancel={onClose}
        submitting={saving}
      />

      <Divider label="History" labelPosition="left" mt="sm" />
      {loadingHistory ? (
        <Center h={60}>
          <Loader size="sm" />
        </Center>
      ) : history.length === 0 ? (
        <Text size="sm" c="dimmed">
          Nothing recorded yet.
        </Text>
      ) : (
        <Table verticalSpacing="xs" fz="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>S.No.</Table.Th>
              <Table.Th>Status</Table.Th>
              <Table.Th>From</Table.Th>
              <Table.Th>Remarks</Table.Th>
              <Table.Th>By</Table.Th>
              <Table.Th>Recorded</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {history.map((h, i) => (
              <Table.Tr
                key={h.id}
                style={h.cancelled ? { textDecoration: "line-through", color: "var(--mantine-color-dimmed)" } : undefined}
                title={h.cancelled ? "Cancelled before its date" : undefined}
              >
                <Table.Td>{i + 1}</Table.Td>
                <Table.Td>{h.status_label}{h.cancelled ? " (cancelled)" : ""}</Table.Td>
                <Table.Td style={{ whiteSpace: "nowrap" }}>{showDate(h.effective_from)}</Table.Td>
                <Table.Td>{h.remarks || "—"}</Table.Td>
                <Table.Td>{h.changed_by || "—"}</Table.Td>
                <Table.Td style={{ whiteSpace: "nowrap" }}>{showDateTime(h.changed_at)}</Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
    </Stack>
  );
};

const FacultyStatusPage = () => {
  const [rows, setRows] = useState([]);
  const [options, setOptions] = useState([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [department, setDepartment] = useState(null);
  const [status, setStatus] = useState(null);
  const [login, setLogin] = useState(null);
  const [page, setPage] = useState(1);
  const [editing, setEditing] = useState(null);

  const load = () => {
    setLoading(true);
    return fetchFacultyStatusList()
      .then((data) => {
        setRows(data.results || []);
        setOptions(data.options || []);
        return data.results || [];
      })
      .catch((error) => {
        notifications.show({ title: "Error", message: errorMessage(error, "Failed to load faculty."), color: "red" });
        return [];
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  const departments = useMemo(
    () => [...new Set(rows.map((r) => r.department).filter(Boolean))].sort(),
    [rows],
  );

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return rows.filter((r) => {
      if (term && !`${r.full_name} ${r.username}`.toLowerCase().includes(term)) return false;
      if (department && r.department !== department) return false;
      if (status && r.status !== status) return false;
      if (login && String(r.can_login) !== login) return false;
      return true;
    });
  }, [rows, search, department, status, login]);

  useEffect(() => {
    setPage(1);
  }, [search, department, status, login]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  // A save can move the last person on a page out of the filter; don't leave
  // the table on a page that no longer exists (the pager hides at one page).
  const currentPage = Math.min(page, pageCount);
  const paged = filtered.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  // Keep the open form's header in step with the refreshed list.
  const refreshAfterSave = () =>
    load().then((fresh) => {
      setEditing((current) => (current ? fresh.find((r) => r.username === current.username) || current : current));
    });

  return (
    <Container size="xl">
      <PageHeader
        title="Faculty Status"
        subtitle="Record each faculty member's service status. Only In Service and On Lien keep their Fusion login; any other status cuts it on its date."
      />

      <Paper p="lg" radius="md" withBorder>
        <Group gap="sm" wrap="wrap" mb="md">
          <TextInput
            placeholder="Search name or username"
            leftSection={<FaSearch size={12} />}
            value={search}
            onChange={(e) => setSearch(e.currentTarget.value)}
            w={260}
          />
          <Select
            placeholder="Department"
            data={departments}
            value={department}
            onChange={setDepartment}
            clearable
            searchable
            w={200}
          />
          <Select
            placeholder="Status"
            data={[...options, { value: NOT_RECORDED, label: "Status not recorded" }]}
            value={status}
            onChange={setStatus}
            clearable
            searchable
            w={240}
          />
          <Select
            placeholder="Login"
            data={[
              { value: "true", label: "Can log in" },
              { value: "false", label: "Login cut" },
            ]}
            value={login}
            onChange={setLogin}
            clearable
            w={160}
          />
        </Group>

        {loading && rows.length === 0 ? (
          <Center h={200}>
            <Loader />
          </Center>
        ) : filtered.length === 0 ? (
          <Text ta="center" c="dimmed" py="xl">
            No faculty match.
          </Text>
        ) : (
          <>
            <Text size="sm" c="dimmed" mb="xs">
              {filtered.length} faculty · click a row to change the status
            </Text>
            <Table.ScrollContainer minWidth={880}>
              <Table highlightOnHover verticalSpacing="sm" stickyHeader>
                <Table.Thead style={{ background: "var(--mantine-color-gray-0)" }}>
                  <Table.Tr>
                    <Table.Th w={60}>S.No.</Table.Th>
                    <Table.Th>Username</Table.Th>
                    <Table.Th>Name</Table.Th>
                    <Table.Th>Department</Table.Th>
                    <Table.Th>Status</Table.Th>
                    <Table.Th>With effect from</Table.Th>
                    <Table.Th>Login</Table.Th>
                    <Table.Th>Changed by</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {paged.map((r, i) => (
                    <Table.Tr key={r.username} onClick={() => setEditing(r)} style={{ cursor: "pointer" }}>
                      <Table.Td>{(currentPage - 1) * PAGE_SIZE + i + 1}</Table.Td>
                      <Table.Td>{r.username}</Table.Td>
                      <Table.Td>{r.full_name}</Table.Td>
                      <Table.Td>{r.department || "—"}</Table.Td>
                      <Table.Td>
                        <Stack gap={2}>
                          <StatusBadge status={r.status} label={r.status_label} />
                          <UpcomingNote upcoming={r.upcoming} onCancelled={load} />
                        </Stack>
                      </Table.Td>
                      <Table.Td>{showDate(r.effective_from)}</Table.Td>
                      <Table.Td>
                        <Stack gap={2}>
                          <LoginBadge canLogin={r.can_login} />
                          <MismatchBadge row={r} />
                        </Stack>
                      </Table.Td>
                      <Table.Td>{r.changed_by || "—"}</Table.Td>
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

      <Modal
        opened={!!editing}
        onClose={() => setEditing(null)}
        title={editing ? `${editing.full_name} (${editing.username})` : ""}
        size="lg"
        centered
      >
        {editing && (
          <StatusForm
            faculty={editing}
            options={options}
            onSaved={refreshAfterSave}
            onClose={() => setEditing(null)}
          />
        )}
      </Modal>
    </Container>
  );
};

export default FacultyStatusPage;
