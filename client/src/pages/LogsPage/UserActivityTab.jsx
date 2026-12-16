/* eslint-disable react/prop-types */
import { Fragment, useEffect, useMemo, useState } from "react";
import {
  Autocomplete, Badge, Button, Center, Group, Loader, Pagination, Paper, SegmentedControl, SimpleGrid, Stack, Table,
  Text, Tooltip,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { FaBan, FaCheckCircle, FaDownload, FaExclamationCircle } from "react-icons/fa";
import { downloadCsv, fetchChanges, fetchUserActivity } from "../../api/Logs";
import { Select } from "../../components/HoverSelect/HoverSelect";
import ChangeList from "./ChangeList";
import FilterChip from "./FilterChip";
import PersonCard from "./PersonCard";
import RecordHistoryDrawer from "./RecordHistoryDrawer";
import {
  RESULT_COLORS, SOURCE_COLORS, SOURCE_LABELS, USER_TYPE_COLORS, errorMessage, ist,
} from "./format";

const PAGE_SIZE = 50;
const MODULES = ["Examination", "Academic procedures", "Academic information", "Programme curriculum",
  "Faculty profile", "Scholarships", "Account", "System Admin"];
const TABLES = [
  { value: "examination_student_grades", label: "Grades" },
  { value: "academic_procedures_course_registration", label: "Course registrations" },
  { value: "globals_holdsdesignation", label: "Roles" },
  { value: "auth_user", label: "User accounts" },
  { value: "globals_extrainfo", label: "Profiles" },
];
const RESULT_ICONS = { ok: FaCheckCircle, refused: FaBan, error: FaExclamationCircle };
const RESULT_TEXT = { ok: "Done", refused: "Refused", error: "Server error" };
const all = (options) => [{ value: "", label: "All" }, ...options];

const Kpi = ({ label, value, color }) => (
  <Paper withBorder p="sm" radius="md">
    <Text size="xs" c="dimmed" tt="uppercase" fw={700}>{label}</Text>
    <Text fz={24} fw={700} c={value && color ? color : undefined}>{value === undefined ? "—" : value.toLocaleString("en-IN")}</Text>
  </Paper>
);

const exportCsv = (path, params, name) =>
  downloadCsv(path, params, name)
    .then((cut) => cut && notifications.show({ message: "Only the first 50,000 rows were exported." }))
    .catch(() => notifications.show({ color: "red", message: "Could not export." }));

const HOUR = 60 * 60 * 1000;

// Changes one request made, loaded when its row is opened: looked for in the hour around
// the request (not the page's period, which may end just after it).
const RequestChanges = ({ row, onRecord, onAll }) => {
  const [data, setData] = useState(null);
  useEffect(() => {
    let alive = true;
    const at = new Date(row.ts).getTime();
    fetchChanges({ from: new Date(at - HOUR).toISOString(), to: new Date(at + HOUR).toISOString(),
      request_id: row.request_id, page_size: 200 })
      .then((fresh) => alive && setData(fresh))
      .catch(() => alive && setData({ count: 0, results: [] }));
    return () => {
      alive = false;
    };
  }, [row.request_id, row.ts]);
  if (data === null) return <Loader size="xs" />;
  return (
    <>
      <ChangeList rows={data.results} onRecord={onRecord} />
      {data.count > data.results.length && (
        <Button size="compact-xs" variant="subtle" mt={4} onClick={onAll}>
          Showing {data.results.length} of {data.count.toLocaleString("en-IN")} changes: see them all in Data changes
        </Button>
      )}
    </>
  );
};

const RoleCell = ({ row, onFilter }) => {
  if (!row.role) return <Text size="sm" c="dimmed">—</Text>;
  return (
    <Stack gap={2} align="flex-start">
      <FilterChip field="role" value={row.role} color={row.role_verified === false ? "yellow" : "blue"} onFilter={onFilter} />
      {row.role_verified === false && (
        <Tooltip withArrow multiline w={280}
          label="The browser said this role, but the person did not hold it when they acted. The server checks each action itself.">
          <Badge size="xs" color="yellow" variant="filled" tt="none">not held</Badge>
        </Tooltip>
      )}
    </Stack>
  );
};

const ActionsTable = ({ data, open, setOpen, onFilter, onRecord, onAllChanges }) => (
  <Table highlightOnHover verticalSpacing={6}>
    <Table.Thead>
      <Table.Tr>
        <Table.Th w={150}>Time</Table.Th><Table.Th w={200}>Person</Table.Th><Table.Th w={150}>Role</Table.Th>
        <Table.Th>What</Table.Th><Table.Th w={70}>Result</Table.Th><Table.Th w={130}>IP</Table.Th>
      </Table.Tr>
    </Table.Thead>
    <Table.Tbody>
      {data.results.map((r) => {
        const Icon = RESULT_ICONS[r.result];
        const canOpen = r.changes_count > 0;
        return (
          <Fragment key={r.id}>
            <Table.Tr onClick={() => canOpen && setOpen(open === r.id ? null : r.id)} style={{ cursor: canOpen ? "pointer" : "default" }}>
              <Table.Td><Text size="sm">{ist(r.ts)}</Text></Table.Td>
              <Table.Td>
                <Stack gap={2} align="flex-start">
                  <FilterChip field="user" value={r.user} label={r.name ? `${r.name} (${r.user})` : r.user} color="dark" onFilter={onFilter} />
                  {r.user_type && <Badge size="xs" variant="light" color={USER_TYPE_COLORS[r.user_type] || "gray"} tt="none">{r.user_type}</Badge>}
                </Stack>
              </Table.Td>
              <Table.Td><RoleCell row={r} onFilter={onFilter} /></Table.Td>
              <Table.Td>
                <Stack gap={2}>
                  <Text size="sm"><Text span c="dimmed">{r.module} · </Text>{r.action || r.kind}</Text>
                  {(r.subject || canOpen) && (
                    <Group gap={6}>
                      {r.subject && <Badge size="sm" variant="outline" tt="none" style={{ flexShrink: 0 }}>{r.subject}</Badge>}
                      {canOpen && <Text size="xs" c="blue">{r.changes_count} {r.changes_count === 1 ? "change" : "changes"} (click to see)</Text>}
                    </Group>
                  )}
                </Stack>
              </Table.Td>
              <Table.Td>
                <Tooltip label={`${RESULT_TEXT[r.result]}${r.status ? ` (${r.status})` : ""}`} withArrow>
                  <span><Icon color={`var(--mantine-color-${RESULT_COLORS[r.result]}-6)`} aria-label={RESULT_TEXT[r.result]} /></span>
                </Tooltip>
              </Table.Td>
              <Table.Td><FilterChip field="ip" value={r.ip} onFilter={onFilter} /></Table.Td>
            </Table.Tr>
            {open === r.id && (
              <Table.Tr>
                <Table.Td colSpan={6}>
                  <Paper p="sm" bg="var(--mantine-color-gray-0)">
                    <Text size="xs" c="dimmed" mb={4} ff="monospace" style={{ wordBreak: "break-all" }}>
                      {r.method} {r.path} · request id {r.request_id}
                    </Text>
                    <RequestChanges row={r} onRecord={onRecord} onAll={() => onAllChanges(r)} />
                  </Paper>
                </Table.Td>
              </Table.Tr>
            )}
          </Fragment>
        );
      })}
    </Table.Tbody>
  </Table>
);

const ChangesTable = ({ data, onFilter, onRecord }) => (
  <Table highlightOnHover verticalSpacing={6}>
    <Table.Thead>
      <Table.Tr>
        <Table.Th w={160}>Time</Table.Th><Table.Th>Change</Table.Th><Table.Th w={180}>Source</Table.Th><Table.Th>Who</Table.Th>
      </Table.Tr>
    </Table.Thead>
    <Table.Tbody>
      {data.results.map((r) => (
        <Table.Tr key={r.id}>
          <Table.Td><Text size="sm">{ist(r.ts)}</Text></Table.Td>
          <Table.Td><ChangeList rows={[r]} onRecord={onRecord} /></Table.Td>
          <Table.Td>
            <FilterChip field="source" value={r.source} label={SOURCE_LABELS[r.source]} color={SOURCE_COLORS[r.source]} onFilter={onFilter} />
          </Table.Td>
          <Table.Td><Text size="xs">{r.source_text}</Text></Table.Td>
        </Table.Tr>
      ))}
    </Table.Tbody>
  </Table>
);

const UserActivityTab = ({ f, version }) => {
  const { filters, apiParams, update, setFilter, window } = f;
  const view = filters.view === "changes" ? "changes" : "actions";
  const page = Number((view === "changes" ? filters.cpage : filters.upage) || 1);
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(null);
  const [record, setRecord] = useState(null);
  const [role, setRole] = useState(filters.role || "");
  const [debouncedRole] = useDebouncedValue(role, 400);
  const [roleOptions, setRoleOptions] = useState([]);

  useEffect(() => {
    if ((filters.role || "") !== debouncedRole) update({ role: debouncedRole });
  }, [debouncedRole, filters.role, update]);
  useEffect(() => setRole(filters.role || ""), [filters.role]);

  // Replaces a single-choice filter (any filter change goes back to page 1, see useLogFilters).
  const filter = (key, value) => update({ [key]: value });
  const singlePerson = filters.user && !filters.user.includes(",");

  const params = useMemo(() => {
    if (view === "changes") {
      const out = { from: window.from, to: window.to };
      if (filters.q) out.q = filters.q;
      if (filters.user) out.actor = filters.user;
      ["source", "tbl", "pk", "request_id"].forEach((key) => {
        if (filters[key]) out[key] = filters[key];
      });
      return out;
    }
    const out = { ...apiParams };
    if (filters.ukind) out.kind = filters.ukind;
    ["user_type", "role", "result", "module"].forEach((key) => {
      if (filters[key]) out[key] = filters[key];
    });
    return out;
  }, [view, apiParams, window, filters]);

  useEffect(() => {
    let alive = true;
    setData(null);
    setOpen(null);
    const load = view === "changes" ? fetchChanges : fetchUserActivity;
    load({ ...params, page, page_size: PAGE_SIZE })
      .then((fresh) => {
        if (!alive) return;
        setData(fresh);
        if (view === "actions") {
          setRoleOptions((old) => [...new Set([...old, ...fresh.results.map((r) => r.role).filter(Boolean)])].sort());
        }
      })
      .catch((error) => {
        if (alive) setData({ count: 0, results: [] });
        notifications.show({ color: "red", message: errorMessage(error, "Could not load user activity.") });
      });
    return () => {
      alive = false;
    };
  }, [view, params, page, version]);

  const openRecord = (tbl, pk) => setRecord({ tbl, pk });
  const csv = () => (view === "changes"
    ? exportCsv("/logs/changes/", params, "data-changes.csv")
    : exportCsv("/logs/activity-users/", params, "user-activity.csv"));

  return (
    <Stack>
      <Group gap="sm" wrap="wrap">
        <SegmentedControl size="xs" value={view} onChange={(v) => update({ view: v === "actions" ? null : v, upage: null, cpage: null })}
          data={[{ value: "actions", label: "Actions" }, { value: "changes", label: "Data changes" }]} />
        {view === "actions" ? (
          <>
            <SegmentedControl size="xs" value={filters.user_type || ""} onChange={(v) => filter("user_type", v)}
              data={all([{ value: "student", label: "Students" }, { value: "faculty", label: "Faculty" }, { value: "staff", label: "Staff" }])} />
            <SegmentedControl size="xs" value={filters.ukind || ""} onChange={(v) => filter("ukind", v)}
              data={all([{ value: "write", label: "Changes" }, { value: "login", label: "Logins" },
                { value: "login_failed", label: "Failed logins" }, { value: "logout", label: "Logouts" }])} />
            <SegmentedControl size="xs" value={filters.result || ""} onChange={(v) => filter("result", v)}
              data={all([{ value: "ok", label: "Done" }, { value: "refused", label: "Refused" }, { value: "error", label: "Error" }])} />
            <Autocomplete size="xs" w={190} placeholder="Role (e.g. HOD (CSE))" value={role} onChange={setRole}
              data={roleOptions} limit={20} />
            <Select size="xs" w={190} placeholder="Module" clearable value={filters.module || null}
              onChange={(v) => filter("module", v)} data={MODULES} />
          </>
        ) : (
          <>
            <SegmentedControl size="xs" value={filters.source || ""} onChange={(v) => filter("source", v)}
              data={all(Object.entries(SOURCE_LABELS).map(([value, label]) => ({ value, label })))} />
            <Select size="xs" w={210} placeholder="Table" clearable searchable value={filters.tbl || null}
              onChange={(v) => update({ tbl: v, pk: null, cpage: null })} data={TABLES} />
          </>
        )}
        <Button size="xs" variant="default" leftSection={<FaDownload />} onClick={csv} ml="auto">CSV</Button>
      </Group>

      {view === "actions" && singlePerson && (
        <PersonCard user={filters.user} params={window} version={version} onFilter={setFilter} onClose={() => filter("user", null)} />
      )}
      {view === "actions" && (
        <SimpleGrid cols={{ base: 2, md: 4 }}>
          <Kpi label="Active users" value={data?.summary?.active_users} />
          <Kpi label="Logins" value={data?.summary?.logins} />
          <Kpi label="Changes" value={data?.summary?.changes} />
          <Kpi label="Refused" value={data?.summary?.refused} color="orange" />
        </SimpleGrid>
      )}

      {!data ? <Center py="xl"><Loader /></Center> : (
        <>
          <Text size="sm" c="dimmed">
            {data.count.toLocaleString("en-IN")} {view === "changes" ? (data.count === 1 ? "data change" : "data changes")
              : (data.count === 1 ? "action" : "actions")}
            {view === "changes" && " · Website = through Fusion pages; Script = a manage.py command; Outside the website = a direct database connection."}
          </Text>
          {data.results.length === 0 ? (
            <Center py="xl">
              <Text c="dimmed">
                {view === "changes"
                  ? "No data changes in this period. The audit trigger may not be installed yet (manage.py audit_install, see DEPLOYMENT.md)."
                  : "No logins or changes in this period."}
              </Text>
            </Center>
          ) : view === "changes" ? (
            <ChangesTable data={data} onFilter={filter} onRecord={openRecord} />
          ) : (
            <ActionsTable data={data} open={open} setOpen={setOpen} onFilter={setFilter} onRecord={openRecord}
              onAllChanges={(r) => update({ view: "changes", request_id: r.request_id })} />
          )}
          {data.count > PAGE_SIZE && (
            <Pagination value={page} total={Math.ceil(data.count / PAGE_SIZE)}
              onChange={(p) => update({ [view === "changes" ? "cpage" : "upage"]: String(p) })} />
          )}
        </>
      )}
      <RecordHistoryDrawer record={record} onClose={() => setRecord(null)} />
    </Stack>
  );
};

export default UserActivityTab;
