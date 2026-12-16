/* eslint-disable react/prop-types */
import { useEffect, useMemo, useState } from "react";
import {
  Badge,
  Button,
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
import { DateInput } from "@mantine/dates";
import dayjs from "dayjs";
import customParseFormat from "dayjs/plugin/customParseFormat";
import { FaSearch } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { Select } from "../../components/HoverSelect/HoverSelect";
import PageHeader from "../../components/PageHeader/PageHeader";
import { fetchFacultyStatusHistory, fetchFacultyStatusList, setFacultyStatus } from "../../api/FacultyStatus";
import { toApiDate } from "./accountCreation";

dayjs.extend(customParseFormat);

const PAGE_SIZE = 20;
const DATE_FORMAT = "DD-MM-YYYY";
const OTHER = "OTHER";
const OTHER_MAX = 100;
const REMARKS_MAX = 255;

const showDate = (iso) => (iso ? dayjs(iso).format(DATE_FORMAT) : "—");
// A typed date is day-first. Without a strict parser dayjs falls back to
// new Date(), which reads 05-07-2026 as 7 May.
const parseTypedDate = (value) => {
  const parsed = dayjs(value.trim(), DATE_FORMAT, true);
  return parsed.isValid() ? parsed.toDate() : null;
};
const showDateTime = (iso) => (iso ? dayjs(iso).format("DD-MM-YYYY HH:mm") : "—");
const errorMessage = (error, fallback) => error.response?.data?.message || fallback;

const StatusBadge = ({ status, label }) => (
  <Badge color={status === "IN_SERVICE" ? "green" : "orange"} variant="light" radius="sm" tt="none">
    {label}
  </Badge>
);

const emptyForm = { status: null, other_text: "", effective_from: null, remarks: "" };

const StatusForm = ({ faculty, options, onSaved, onClose }) => {
  const [form, setForm] = useState(emptyForm);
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
    setForm({ ...emptyForm, status: faculty.status });
    loadHistory();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [faculty.username]);

  const set = (key, value) => setForm((prev) => ({ ...prev, [key]: value }));
  const isOther = form.status === OTHER;
  const canSave = form.status && form.effective_from && (!isOther || form.other_text.trim());

  const save = async () => {
    setSaving(true);
    try {
      const res = await setFacultyStatus({
        username: faculty.username,
        status: form.status,
        other_text: isOther ? form.other_text.trim() : "",
        effective_from: toApiDate(form.effective_from),
        remarks: form.remarks.trim(),
      });
      notifications.show({ title: "Saved", message: res.message, color: "green" });
      setForm({ ...emptyForm, status: form.status });
      loadHistory();
      onSaved();
    } catch (error) {
      notifications.show({ title: "Error", message: errorMessage(error, "Could not save the status."), color: "red" });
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
      </Group>
      <Select
        label="Status"
        data={options}
        value={form.status}
        onChange={(v) => set("status", v)}
        allowDeselect={false}
        required
      />
      {isOther && (
        <TextInput
          label="Specify"
          placeholder="Describe the status"
          value={form.other_text}
          onChange={(e) => set("other_text", e.currentTarget.value)}
          maxLength={OTHER_MAX}
          required
        />
      )}
      <DateInput
        label="With effect from"
        placeholder="Pick a date"
        valueFormat={DATE_FORMAT}
        dateParser={parseTypedDate}
        value={form.effective_from}
        onChange={(v) => set("effective_from", v)}
        required
      />
      <TextInput
        label="Remarks / order no."
        placeholder="Optional"
        value={form.remarks}
        onChange={(e) => set("remarks", e.currentTarget.value)}
        maxLength={REMARKS_MAX}
      />
      <Group justify="flex-end">
        <Button variant="default" onClick={onClose}>
          Close
        </Button>
        <Button onClick={save} loading={saving} disabled={!canSave}>
          Save
        </Button>
      </Group>

      <Divider label="History" labelPosition="left" mt="sm" />
      {loadingHistory ? (
        <Center h={60}>
          <Loader size="sm" />
        </Center>
      ) : history.length === 0 ? (
        <Text size="sm" c="dimmed">
          Nothing recorded yet — shown as In Service.
        </Text>
      ) : (
        <Table verticalSpacing="xs" fz="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Status</Table.Th>
              <Table.Th>From</Table.Th>
              <Table.Th>Remarks</Table.Th>
              <Table.Th>By</Table.Th>
              <Table.Th>Recorded</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {history.map((h) => (
              <Table.Tr key={h.id}>
                <Table.Td>{h.status_label}</Table.Td>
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
      return true;
    });
  }, [rows, search, department, status]);

  useEffect(() => {
    setPage(1);
  }, [search, department, status]);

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
        subtitle="Record whether each faculty member is in service, on lien, on deputation and so on. This is a record only — it does not change login or roles."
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
            data={options}
            value={status}
            onChange={setStatus}
            clearable
            searchable
            w={240}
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
            <Table.ScrollContainer minWidth={760}>
              <Table highlightOnHover verticalSpacing="sm" stickyHeader>
                <Table.Thead style={{ background: "var(--mantine-color-gray-0)" }}>
                  <Table.Tr>
                    <Table.Th>Username</Table.Th>
                    <Table.Th>Name</Table.Th>
                    <Table.Th>Department</Table.Th>
                    <Table.Th>Status</Table.Th>
                    <Table.Th>With effect from</Table.Th>
                    <Table.Th>Changed by</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {paged.map((r) => (
                    <Table.Tr key={r.username} onClick={() => setEditing(r)} style={{ cursor: "pointer" }}>
                      <Table.Td>{r.username}</Table.Td>
                      <Table.Td>{r.full_name}</Table.Td>
                      <Table.Td>{r.department || "—"}</Table.Td>
                      <Table.Td>
                        <StatusBadge status={r.status} label={r.status_label} />
                      </Table.Td>
                      <Table.Td>{showDate(r.effective_from)}</Table.Td>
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
