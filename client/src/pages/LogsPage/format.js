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
