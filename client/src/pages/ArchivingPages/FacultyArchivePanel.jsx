/* eslint-disable react/prop-types */
import { useEffect, useMemo, useState } from "react";
import {
  Button,
  Center,
  Checkbox,
  Container,
  Group,
  Loader,
  Modal,
  Pagination,
  Paper,
  Table,
  Tabs,
  Text,
  TextInput,
} from "@mantine/core";
import { FaExchangeAlt, FaSearch, FaUndo, FaUserCheck, FaUserSlash } from "react-icons/fa";
import { notifications } from "@mantine/notifications";
import { Select } from "../../components/HoverSelect/HoverSelect";
import PageHeader from "../../components/PageHeader/PageHeader";
import StatusChangeForm, { MismatchBadge, StatusBadge } from "../../components/FacultyStatus/StatusChangeForm";
import UpcomingNote from "../../components/FacultyStatus/UpcomingNote";
import { NOT_RECORDED, errorMessage, showDate } from "../../components/FacultyStatus/status";
import { fetchArchiveList } from "../../api/Archive";
import { changeFacultyStatus, restoreFaculty } from "../../api/FacultyStatus";

const PAGE_SIZE = 20;
const TABS = { active: "Can log in", archived: "Login cut" };

// Faculty and non-teaching staff share this page: same statuses, same rule.
const KIND_TEXT = {
  faculty: {
    title: "Archive Faculty",
    subtitle: "Set a faculty member's service status. Only In Service and On Lien keep their login.",
    people: "faculty",
  },
  staff: {
    title: "Archive Staff",
    subtitle: "Set a staff member's service status. Only In Service and On Lien keep their login.",
    people: "staff",
  },
};

// kind: "faculty" or "staff".
const FacultyArchivePanel = ({ kind = "faculty" }) => {
  const text = KIND_TEXT[kind];
  const [tab, setTab] = useState("active");
  const [lists, setLists] = useState({ active: [], archived: [] });
  const [options, setOptions] = useState([]);
  const [loading, setLoading] = useState(false);
  const [search, setSearch] = useState("");
  const [filters, setFilters] = useState({});
  const [selected, setSelected] = useState([]);
  const [dialog, setDialog] = useState(null); // "change" | "restore"
  const [submitting, setSubmitting] = useState(false);
  const [page, setPage] = useState(1);

  const load = () => {
    setLoading(true);
    setSelected([]);
    return Promise.all([fetchArchiveList(kind, "active"), fetchArchiveList(kind, "archived")])
      .then(([active, archived]) => {
        setLists({ active: active.results || [], archived: archived.results || [] });
        setOptions(active.options || archived.options || []);
      })
      .catch((error) =>
        notifications.show({ title: "Error", message: errorMessage(error, `Failed to load ${text.people}.`), color: "red" }),
      )
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
  }, []);

  useEffect(() => {
    setSelected([]);
    setFilters({});
    setSearch("");
  }, [tab]);

  const rows = lists[tab];

  const filterOptions = useMemo(() => {
    const distinct = (values) => [...new Set(values.filter(Boolean))].sort();
    return {
      department: distinct(rows.map((r) => r.department)),
      designation: distinct(rows.flatMap((r) => (r.designation ? r.designation.split(", ") : []))),
      // Every status, not only those on this tab, with how many people on this tab hold it.
      status: [
        ...options,
        ...rows.filter((r) => !options.some((o) => o.value === r.status)).map((r) => ({ value: r.status, label: r.status_label })),
      ]
        .filter((o, i, all) => all.findIndex((x) => x.value === o.value) === i)
        .map((o) => ({ value: o.value, label: `${o.label} (${rows.filter((r) => r.status === o.value).length})` })),
    };
  }, [rows, options]);

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return rows.filter((r) => {
      if (term && !`${r.full_name} ${r.username} ${r.pf_no || ""}`.toLowerCase().includes(term)) return false;
      if (filters.department && r.department !== filters.department) return false;
      if (filters.designation && !(r.designation || "").split(", ").includes(filters.designation)) return false;
      if (filters.status && r.status !== filters.status) return false;
      return true;
    });
  }, [rows, search, filters]);

  useEffect(() => {
    setPage(1);
  }, [search, filters, rows]);

  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const currentPage = Math.min(page, pageCount);
  const paged = filtered.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  const allVisibleSelected = paged.length > 0 && paged.every((r) => selected.includes(r.username));
  const toggleAll = () =>
    setSelected((prev) => {
      const ids = paged.map((r) => r.username);
      return allVisibleSelected ? prev.filter((u) => !ids.includes(u)) : [...new Set([...prev, ...ids])];
    });
  const toggleOne = (username) =>
    setSelected((prev) => (prev.includes(username) ? prev.filter((u) => u !== username) : [...prev, username]));

  const finish = (res) => {
    notifications.show({ title: "Done", message: res.message, color: res.failed?.length ? "yellow" : "green" });
    setDialog(null);
    load();
  };

  const change = async (values) => {
    setSubmitting(true);
    try {
      finish(await changeFacultyStatus({ usernames: selected, kind, ...values }));
      return true;
    } catch (error) {
      notifications.show({ title: "Error", message: errorMessage(error, "Could not change the status."), color: "red" });
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const restore = async () => {
    setSubmitting(true);
    try {
      finish(await restoreFaculty(selected, kind));
    } catch (error) {
      notifications.show({ title: "Error", message: errorMessage(error, "Could not restore."), color: "red" });
    } finally {
      setSubmitting(false);
    }
  };

  const count = selected.length;
  const cutCount = lists.archived.filter((r) => selected.includes(r.username)).length;

  return (
    <Container size="xl">
      <PageHeader
        title={text.title}
        subtitle={text.subtitle}
      />

      <Paper p="lg" radius="md" withBorder>
        <Tabs value={tab} onChange={setTab} variant="pills" radius="md" keepMounted={false}>
          <Tabs.List mb="md">
            <Tabs.Tab value="active" leftSection={<FaUserCheck size={12} />}>
              {TABS.active} ({lists.active.length})
            </Tabs.Tab>
            <Tabs.Tab value="archived" leftSection={<FaUserSlash size={12} />}>
              {TABS.archived} ({lists.archived.length})
            </Tabs.Tab>
          </Tabs.List>

          <Group justify="space-between" align="flex-end" wrap="wrap" gap="sm" mb="md">
            <Group gap="sm" wrap="wrap">
              <TextInput
                placeholder="Search name, username or PF No."
                leftSection={<FaSearch size={12} />}
                value={search}
                onChange={(e) => setSearch(e.currentTarget.value)}
                w={240}
              />
              {[
                ["department", "Department"],
                ["designation", "Designation"],
                ["status", "Status"],
              ].map(([key, label]) => (
                <Select
                  key={key}
                  placeholder={label}
                  data={filterOptions[key]}
                  value={filters[key] || null}
                  onChange={(v) => setFilters((prev) => ({ ...prev, [key]: v }))}
                  clearable
                  searchable
                  w={180}
                />
              ))}
            </Group>
            <Group gap="sm">
              <Button leftSection={<FaExchangeAlt size={12} />} disabled={!count} onClick={() => setDialog("change")}>
                Change status ({count})
              </Button>
              {tab === "archived" && (
                <Button
                  color="green"
                  leftSection={<FaUndo size={12} />}
                  disabled={!count}
                  onClick={() => setDialog("restore")}
                >
                  Restore ({count})
                </Button>
              )}
            </Group>
          </Group>

          {loading && rows.length === 0 ? (
            <Center h={200}>
              <Loader />
            </Center>
          ) : filtered.length === 0 ? (
            <Text ta="center" c="dimmed" py="xl">
              No {text.people} match.
            </Text>
          ) : (
            <>
              <Text size="sm" c="dimmed" mb="xs">
                {filtered.length} {text.people}{count ? ` · ${count} selected` : ""}
              </Text>
              <Table.ScrollContainer minWidth={980}>
                <Table highlightOnHover verticalSpacing="sm" stickyHeader>
                  <Table.Thead style={{ background: "var(--mantine-color-gray-0)" }}>
                    <Table.Tr>
                      <Table.Th w={40}>
                        <Checkbox checked={allVisibleSelected} onChange={toggleAll} aria-label="Select all" />
                      </Table.Th>
                      <Table.Th w={60}>S.No.</Table.Th>
                      <Table.Th>Name</Table.Th>
                      <Table.Th>Username</Table.Th>
                      <Table.Th>PF No.</Table.Th>
                      <Table.Th>Department</Table.Th>
                      <Table.Th>Designation</Table.Th>
                      <Table.Th>Status</Table.Th>
                      <Table.Th>Since</Table.Th>
                      <Table.Th>Upcoming</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {paged.map((r, i) => (
                      <Table.Tr
                        key={r.username}
                        bg={selected.includes(r.username) ? "var(--mantine-color-blue-0)" : undefined}
                      >
                        <Table.Td>
                          <Checkbox
                            checked={selected.includes(r.username)}
                            onChange={() => toggleOne(r.username)}
                            aria-label={`Select ${r.username}`}
                          />
                        </Table.Td>
                        <Table.Td>{(currentPage - 1) * PAGE_SIZE + i + 1}</Table.Td>
                        <Table.Td>{r.full_name}</Table.Td>
                        <Table.Td>{r.username}</Table.Td>
                        <Table.Td>{r.pf_no || "—"}</Table.Td>
                        <Table.Td>{r.department || "—"}</Table.Td>
                        <Table.Td>{r.designation || "—"}</Table.Td>
                        <Table.Td>
                          <Group gap={4} wrap="nowrap">
                            <StatusBadge status={r.status} label={r.status_label} />
                            <MismatchBadge row={r} />
                          </Group>
                        </Table.Td>
                        <Table.Td style={{ whiteSpace: "nowrap" }}>
                          {r.status === NOT_RECORDED ? "—" : showDate(r.effective_from)}
                        </Table.Td>
                        <Table.Td>
                          {r.upcoming ? <UpcomingNote upcoming={r.upcoming} onCancelled={load} prefix={false} kind={kind} /> : "—"}
                        </Table.Td>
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
        </Tabs>
      </Paper>

      <Modal
        opened={dialog === "change"}
        onClose={() => setDialog(null)}
        title={`Change status of ${count} ${text.people}`}
        centered
      >
        <StatusChangeForm
          options={options}
          count={count}
          cutCount={cutCount}
          onSubmit={change}
          onCancel={() => setDialog(null)}
          submitting={submitting}
        />
      </Modal>

      <Modal opened={dialog === "restore"} onClose={() => setDialog(null)} title={`Restore ${count} ${text.people}`} centered>
        <Text size="sm">
          They are recorded as In Service from today and can log in again. The change shows in their status history.
        </Text>
        <Group justify="flex-end" mt="md">
          <Button variant="default" onClick={() => setDialog(null)}>
            Cancel
          </Button>
          <Button color="green" loading={submitting} onClick={restore}>
            Restore
          </Button>
        </Group>
      </Modal>
    </Container>
  );
};

export default FacultyArchivePanel;
