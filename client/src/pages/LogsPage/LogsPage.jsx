/* eslint-disable react/prop-types */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ActionIcon, Badge, Button, Chip, CloseButton, Container, Group, Kbd, Paper, SegmentedControl, Tabs, TagsInput, Text, TextInput,
  Tooltip,
} from "@mantine/core";
import { DateTimePicker } from "@mantine/dates";
import { useDebouncedValue, useHotkeys } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import { FaSearch, FaSyncAlt } from "react-icons/fa";
import PageHeader from "../../components/PageHeader/PageHeader";
import { Select } from "../../components/HoverSelect/HoverSelect";
import { fetchOverview } from "../../api/Logs";
import useLogFilters, {
  FILTER_LABELS, LogFiltersContext, MULTI_FILTERS, RANGES, splitValues, toggled,
} from "./useLogFilters";
import HealthStrip from "./HealthStrip";
import KpiTiles from "./KpiTiles";
import ActivityChart from "./ActivityChart";
import ErrorsTab from "./ErrorsTab";
import IssueDrawer from "./IssueDrawer";
import RequestsTab from "./RequestsTab";
import SecurityTab from "./SecurityTab";
import ActivityTab from "./ActivityTab";
import UserActivityTab from "./UserActivityTab";
import LiveTail from "./LiveTail";
import { APP_LABELS, errorMessage, ist } from "./format";

const APPS = ["fusion", "sysadmin"];

const Toolbar = ({ f, searchRef, autoRefresh, setAutoRefresh }) => {
  const { filters, update, refresh, clearAll } = f;
  const [search, setSearch] = useState(filters.q || "");
  const [debounced] = useDebouncedValue(search, 300);
  const apps = (filters.app || "fusion,sysadmin").split(",").filter(Boolean);

  useEffect(() => {
    if ((filters.q || "") !== debounced) update({ q: debounced });
  }, [debounced, filters.q, update]);
  useEffect(() => setSearch(filters.q || ""), [filters.q]);

  const active = Object.keys(FILTER_LABELS).filter((key) => filters[key]);
  const shown = active.filter((key) => key !== "user" && key !== "ip");

  return (
    <Paper withBorder p="sm" radius="md" mb="md" pos="sticky" top="var(--app-shell-header-offset, 0px)" style={{ zIndex: 5 }}>
      <Group gap="sm" wrap="wrap">
        <SegmentedControl size="xs" value={filters.range} data={RANGES.map(({ value, label }) => ({ value, label }))}
          onChange={(value) =>
            value === "custom"
              ? update({ range: "custom", from: f.window.from, to: f.window.to })
              : update({ range: value, from: null, to: null })
          } />
        {filters.range === "custom" && (
          <Group gap={4}>
            <DateTimePicker size="xs" w={170} valueFormat="DD-MM-YYYY HH:mm" placeholder="From"
              value={filters.from ? new Date(filters.from) : null}
              onChange={(d) => d && update({ from: d.toISOString() })} />
            <Text size="xs">to</Text>
            <DateTimePicker size="xs" w={170} valueFormat="DD-MM-YYYY HH:mm" placeholder="To"
              value={filters.to ? new Date(filters.to) : null}
              onChange={(d) => d && update({ to: d.toISOString() })} />
          </Group>
        )}
        <Chip.Group multiple value={apps}
          onChange={(value) => update({ app: value.length === 0 || value.length === APPS.length ? null : value.join(",") })}>
          <Group gap={4}>
            {APPS.map((app) => (
              <Chip key={app} value={app} size="xs">{APP_LABELS[app]}</Chip>
            ))}
          </Group>
        </Chip.Group>
        <TextInput ref={searchRef} size="xs" w={260} leftSection={<FaSearch size={12} />} placeholder="Search messages, paths, users, IPs"
          rightSection={<Kbd size="xs">/</Kbd>} value={search} onChange={(e) => setSearch(e.currentTarget.value)} />
        {[["user", "Users", 200], ["ip", "IPs", 170]].map(([key, label, width]) => (
          <TagsInput key={key} size="xs" w={width} placeholder={splitValues(filters[key]).length ? "" : `${label}: type, Enter`}
            aria-label={`Filter by ${label}`} value={splitValues(filters[key])} clearable splitChars={[",", " "]}
            onChange={(values) => update({ [key]: values.map((v) => v.trim()).filter(Boolean).join(",") || null })} />
        ))}
        <Group gap={4} ml="auto">
          <Select size="xs" w={130} value={autoRefresh} allowDeselect={false} onChange={setAutoRefresh}
            data={[{ value: "0", label: "Auto: off" }, { value: "30", label: "Every 30 s" }, { value: "60", label: "Every 1 min" }]} />
          <Tooltip label="Refresh now"><ActionIcon variant="default" onClick={refresh} aria-label="Refresh"><FaSyncAlt /></ActionIcon></Tooltip>
        </Group>
      </Group>
      {(active.length > 0 || filters.range === "custom") && (
        <Group gap={6} mt="xs">
          <Text size="xs" c="dimmed">
            {ist(f.window.from, "DD-MM-YYYY HH:mm")} – {ist(f.window.to, "DD-MM-YYYY HH:mm")} IST
          </Text>
          {shown.flatMap((key) =>
            (MULTI_FILTERS.includes(key) ? splitValues(filters[key]) : [filters[key]]).map((value) => (
              <Badge key={`${key}:${value}`} variant="light" radius="sm" tt="none" pr={2}
                rightSection={(
                  <CloseButton size="xs" aria-label={`Remove ${key} ${value} filter`}
                    onClick={() => update({ [key]: MULTI_FILTERS.includes(key) ? toggled(filters[key], value) : null })} />
                )}>
                {FILTER_LABELS[key]}: {value}
              </Badge>
            )))}
          {active.length > 0 && (
            <Button size="compact-xs" variant="subtle" color="red" onClick={clearAll}>Clear all filters</Button>
          )}
          {active.length > 0 && (
            <Text size="xs" c="dimmed">Click a value again to remove it; several of one kind show any of them.</Text>
          )}
        </Group>
      )}
    </Paper>
  );
};

const LogsPage = () => {
  const f = useLogFilters();
  const { filters, update, setFilter, clearFilter, apiParams, refresh, tick } = f;
  const [overview, setOverview] = useState(null);
  const [autoRefresh, setAutoRefresh] = useState("0");
  const [issueVersion, setIssueVersion] = useState(0);
  const searchRef = useRef(null);
  const version = tick + issueVersion;

  useHotkeys([["/", () => searchRef.current?.focus()]]);

  useEffect(() => {
    let alive = true;
    fetchOverview(apiParams)
      .then((fresh) => alive && setOverview(fresh))
      .catch((error) => notifications.show({ color: "red", message: errorMessage(error, "Could not load the overview.") }));
    return () => {
      alive = false;
    };
  }, [apiParams]);

  useEffect(() => {
    const seconds = Number(autoRefresh);
    if (!seconds) return undefined;
    const timer = setInterval(refresh, seconds * 1000);
    return () => clearInterval(timer);
  }, [autoRefresh, refresh]);

  const closeIssue = useCallback(() => clearFilter("issue"), [clearFilter]);
  const issueChanged = useCallback(() => setIssueVersion((v) => v + 1), []);
  const filterAndClose = useCallback(
    (key, value) => update({ [key]: MULTI_FILTERS.includes(key) ? toggled(filters[key], value) : value, issue: null }),
    [update, filters],
  );
  const fusionLoggingSeen = overview ? overview.fusion_logging_seen : true;

  return (
    <LogFiltersContext.Provider value={filters}>
    <Container size="xl" py="md">
      <PageHeader title="Logs" subtitle="Errors, requests, who logged in and what they changed, in Fusion and the System Admin. Times are IST." />
      <HealthStrip tick={tick} />
      <Toolbar f={f} searchRef={searchRef} autoRefresh={autoRefresh} setAutoRefresh={setAutoRefresh} />
      <KpiTiles kpis={overview?.kpis} onOpen={(go) => update(go)} />
      <ActivityChart overview={overview} onZoom={(from, to) => update({ range: "custom", from, to })} />
      <Tabs value={filters.tab} onChange={(tab) => setFilter("tab", tab)} keepMounted={false}>
        <Tabs.List mb="md">
          <Tabs.Tab value="errors">Errors</Tabs.Tab>
          <Tabs.Tab value="people">User activity</Tabs.Tab>
          <Tabs.Tab value="requests">Requests</Tabs.Tab>
          <Tabs.Tab value="security">Security</Tabs.Tab>
          <Tabs.Tab value="activity">Admin activity</Tabs.Tab>
          <Tabs.Tab value="tail">Live tail</Tabs.Tab>
        </Tabs.List>
        <Tabs.Panel value="errors">
          <ErrorsTab f={f} version={version} fusionLoggingSeen={fusionLoggingSeen}
            onOpenIssue={(id) => setFilter("issue", String(id))} />
        </Tabs.Panel>
        <Tabs.Panel value="people"><UserActivityTab f={f} version={version} /></Tabs.Panel>
        <Tabs.Panel value="requests"><RequestsTab f={f} version={version} /></Tabs.Panel>
        <Tabs.Panel value="security"><SecurityTab f={f} version={version} /></Tabs.Panel>
        <Tabs.Panel value="activity"><ActivityTab f={f} version={version} /></Tabs.Panel>
        <Tabs.Panel value="tail"><LiveTail f={f} /></Tabs.Panel>
      </Tabs>
      <IssueDrawer issueId={filters.issue} onClose={closeIssue} onFilter={filterAndClose} onChanged={issueChanged} />
    </Container>
    </LogFiltersContext.Provider>
  );
};

export default LogsPage;
