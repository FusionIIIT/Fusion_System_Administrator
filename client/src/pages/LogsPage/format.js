import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import timezone from "dayjs/plugin/timezone";

dayjs.extend(utc);
dayjs.extend(timezone);

export const IST = "Asia/Kolkata";
export const ist = (iso, format = "DD-MM-YYYY HH:mm:ss") => (iso ? dayjs(iso).tz(IST).format(format) : "—");

export const bytes = (value) => {
  if (value === null || value === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = value;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i += 1;
  }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
};

export const UNIT_LABELS = {
  "fusion-client-backend.service": "Fusion backend",
  "fusion-sysadmin.service": "System Admin",
  "fusion-backup-scheduler.service": "Backup scheduler",
  "fusion-log-collector.service": "Log collector",
};
export const unitLabel = (unit) => UNIT_LABELS[unit] || unit;

export const APP_LABELS = { fusion: "Fusion", sysadmin: "System Admin" };

export const levelColor = (level) =>
  ({ critical: "red", error: "red", warning: "orange", info: "blue", debug: "gray" })[level] || "gray";

export const statusColor = (status) => {
  if (!status) return "gray";
  if (status >= 500) return "red";
  if (status >= 400) return "orange";
  if (status >= 300) return "blue";
  return "green";
};

export const errorMessage = (error, fallback) => error?.response?.data?.message || fallback;

// A value from the data-change audit. Sensitive columns arrive masked by the database trigger.
export const auditValue = (value) => {
  if (value === null || value === undefined) return "empty";
  if (value === "***") return "hidden";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "object") {
    if (value.last4 !== undefined) return `••••${value.last4}`;
    if (value.changed) return `file changed (${Number(value.bytes || 0).toLocaleString("en-IN")} bytes)`;
    if (value.truncated) return `long text changed (${Number(value.bytes || 0).toLocaleString("en-IN")} chars)`;
    return JSON.stringify(value);
  }
  const text = String(value);
  return text === "" ? "empty" : text;
};

export const RESULT_COLORS = { ok: "green", refused: "orange", error: "red" };
export const USER_TYPE_COLORS = { student: "cyan", faculty: "indigo", staff: "grape" };
export const SOURCE_COLORS = { website: "blue", sysadmin: "teal", script: "violet", outside: "red" };
export const SOURCE_LABELS = { website: "Website", sysadmin: "System Admin", script: "Script", outside: "Outside the website" };
