import { createContext, useCallback, useContext, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

// Every filter lives in the URL, so a filtered view is a link you can share.
export const RANGES = [
  { value: "15m", label: "15 min", ms: 15 * 60 * 1000 },
  { value: "1h", label: "1 h", ms: 60 * 60 * 1000 },
  { value: "24h", label: "24 h", ms: 24 * 60 * 60 * 1000 },
  { value: "7d", label: "7 d", ms: 7 * 24 * 60 * 60 * 1000 },
  { value: "30d", label: "30 d", ms: 30 * 24 * 60 * 60 * 1000 },
  { value: "custom", label: "Custom" },
];

// Filters sent to the API as they are (the time window and app are added separately).
export const FIELD_FILTERS = ["q", "level", "status", "ip", "user", "path_pattern", "method"];
export const FILTER_LABELS = {
  level: "Level",
  status: "Status",
  ip: "IP",
  user: "User",
  path_pattern: "Page",
  method: "Method",
  // User activity tab
  user_type: "Type",
  role: "Role",
  ukind: "What",
  result: "Result",
  module: "Module",
  source: "Source",
  tbl: "Table",
  pk: "Record",
  request_id: "Request",
};

// Click-to-filter fields: each holds a comma-separated list, and a row matching any value shows.
export const MULTI_FILTERS = ["user", "ip", "status", "level", "method", "path_pattern", "role"];
// Page numbers of each list; any filter change goes back to page 1.
const PAGE_KEYS = ["rpage", "epage", "ipage", "apage", "upage", "cpage"];
const NOT_FILTERS = new Set([...PAGE_KEYS, "tab", "issue", "view"]);

export const splitValues = (raw) => (raw ? String(raw).split(",").filter(Boolean) : []);

// The list with value added, or removed when it is already there ("" when empty).
export const toggled = (raw, value) => {
  const values = splitValues(raw);
  const text = String(value);
  return (values.includes(text) ? values.filter((v) => v !== text) : [...values, text]).join(",");
};

// Lets any FilterChip show whether its value is an active filter.
export const LogFiltersContext = createContext({});
export const useActiveFilters = () => useContext(LogFiltersContext);

const useLogFilters = () => {
  const [params, setParams] = useSearchParams();
  const [tick, setTick] = useState(0);

  const filters = useMemo(() => {
    const out = Object.fromEntries(params.entries());
    out.range = out.range || "24h";
    out.tab = out.tab || "errors";
    return out;
  }, [params]);

  const update = useCallback(
    (changes) =>
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          if (Object.keys(changes).some((key) => !NOT_FILTERS.has(key))) {
            PAGE_KEYS.filter((key) => !(key in changes)).forEach((key) => next.delete(key));
          }
          Object.entries(changes).forEach(([key, value]) => {
            if (value === null || value === undefined || value === "") next.delete(key);
            else next.set(key, value);
          });
          return next;
        },
        { replace: false },
      ),
    [setParams],
  );

  // On a click-to-filter field a value is added to the list, or removed when already in it.
  const setFilter = useCallback(
    (key, value) =>
      update({ [key]: MULTI_FILTERS.includes(key) && value !== null && value !== undefined ? toggled(params.get(key), value) : value }),
    [update, params],
  );
  const clearAll = useCallback(
    () => update(Object.fromEntries(Object.keys(FILTER_LABELS).concat("q").map((key) => [key, null]))),
    [update],
  );
  const clearFilter = useCallback((key) => update({ [key]: null }), [update]);
  const refresh = useCallback(() => setTick((t) => t + 1), []);

  // The window is fixed when the range or a refresh changes, not on every render.
  const window = useMemo(() => {
    if (filters.range === "custom" && filters.from && filters.to) {
      return { from: filters.from, to: filters.to };
    }
    const range = RANGES.find((r) => r.value === filters.range && r.ms) || RANGES[2];
    const to = new Date();
    return { from: new Date(to.getTime() - range.ms).toISOString(), to: to.toISOString() };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.range, filters.from, filters.to, tick]);

  const apiParams = useMemo(() => {
    const out = { ...window, app: filters.app || "fusion,sysadmin" };
    FIELD_FILTERS.forEach((key) => {
      if (filters[key]) out[key] = filters[key];
    });
    return out;
  }, [window, filters]);

  return { filters, update, setFilter, clearFilter, clearAll, refresh, window, apiParams, tick };
};

export default useLogFilters;
