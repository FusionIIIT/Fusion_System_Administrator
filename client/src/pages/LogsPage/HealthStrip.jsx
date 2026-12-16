/* eslint-disable react/prop-types */
import { useEffect, useState } from "react";
import { Alert, Badge, Group, Paper, Text, Tooltip } from "@mantine/core";
import { FaExclamationTriangle } from "react-icons/fa";
import { fetchHealth } from "../../api/Logs";
import { UNIT_LABELS, bytes, ist, unitLabel } from "./format";

const COLLECTOR_STALE_SECONDS = 60;
const UNIT_COLORS = { active: "green", failed: "red", inactive: "red", unknown: "gray" };
const NIGHTLY = {
  ok: { color: "green", text: "copied to Dell and verified" },
  local_only: { color: "yellow", text: "kept on this server only (Dell copy missing)" },
  failed: { color: "red", text: "failed or did not run in the last 26 hours" },
  unknown: { color: "gray", text: "no backup log found" },
};

// The data-change audit: red when the hash chain no longer matches, amber on any warning.
const auditPill = (audit) => {
  if (!audit || !audit.warn) return { color: "gray", tip: "No audit check yet (the log collector records one every minute)." };
  if (audit.chain_broken_at || audit.seal_broken) return { color: "red", tip: audit.warn.join(" · ") };
  if (audit.warn.length) return { color: "yellow", tip: audit.warn.join(" · ") };
  const seal = audit.last_seal;
  return {
    color: "green",
    tip: `Every database change is being recorded and the chain checks out.${seal ? ` Last daily seal: ${seal.day}${seal.emailed ? ", emailed" : ""}.` : ""}`,
  };
};

const Pill = ({ color, label, tip }) => (
  <Tooltip label={tip} withArrow multiline w={260} disabled={!tip}>
    <Badge color={color} variant="dot" size="lg" radius="sm" tt="none">
      {label}
    </Badge>
  </Tooltip>
);

const HealthStrip = ({ tick }) => {
  const [health, setHealth] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    const load = () =>
      fetchHealth()
        .then((data) => {
          if (!alive) return;
          setHealth(data);
          setFailed(false);
        })
        .catch(() => alive && setFailed(true));
    load();
    const timer = setInterval(load, 30000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [tick]);

  const latest = health?.latest;
  const age = health?.collector_age_seconds;
  const collectorDown = health && (age === null || age > COLLECTOR_STALE_SECONDS);
  const units = latest?.units || {};
  const unitNames = Object.keys(UNIT_LABELS).filter((u) => u in units || !latest);
  const nightly = NIGHTLY[latest?.nightly_backup_state || "unknown"];

  return (
    <>
      {collectorDown && (
        <Alert color="red" icon={<FaExclamationTriangle />} mb="sm" title="Log collector is not running">
          {age === null
            ? "No data has been collected yet. Start fusion-log-collector on the server (see DEPLOYMENT.md, Logs dashboard)."
            : `Last heartbeat ${Math.round(age / 60)} minute(s) ago. New log lines are not arriving.`}
        </Alert>
      )}
      {failed && (
        <Alert color="orange" mb="sm">
          Could not load service health.
        </Alert>
      )}
      <Paper withBorder p="sm" mb="md" radius="md">
        <Group gap="xs" wrap="wrap">
          {unitNames.map((unit) => {
            const state = units[unit] || "unknown";
            return (
              <Pill key={unit} color={UNIT_COLORS[state] || "gray"} label={unitLabel(unit)}
                tip={`${unit}: ${state}${latest ? ` (checked ${ist(latest.ts, "HH:mm:ss")})` : ""}`} />
            );
          })}
          <Pill
            color={latest?.sysadmin_backup_ok ? "green" : latest?.sysadmin_backup_at ? "red" : "gray"}
            label="System Admin backup"
            tip={latest?.sysadmin_backup_at ? `Last success ${ist(latest.sysadmin_backup_at)}` : "No successful backup recorded"}
          />
          <Pill color={nightly.color} label="Nightly NAS backup"
            tip={`${latest?.nightly_backup_at ? ist(latest.nightly_backup_at) + ": " : ""}${nightly.text}`} />
          <Pill {...auditPill(latest?.audit)} label="Audit" />
          <Text size="sm" c="dimmed" ml="auto">
            Disk free {bytes(latest?.disk_free_bytes)} of {bytes(latest?.disk_total_bytes)} · ERP DB{" "}
            {bytes(latest?.erp_db_bytes)} · System DB {bytes(latest?.system_db_bytes)}
          </Text>
        </Group>
      </Paper>
    </>
  );
};

export default HealthStrip;
