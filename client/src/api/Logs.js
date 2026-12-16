import axiosInstance from "../context/axiosInstance";

// Every list takes: from, to (ISO), app (fusion,sysadmin), q, level, status,
// ip, user, path_pattern, method, page, page_size. See Backend api/views/logs.py.
const get = async (path, params) => (await axiosInstance.get(path, { params })).data;

export const fetchOverview = (params) => get("/logs/overview/", params);
export const fetchHealth = () => get("/logs/health/");
// On this endpoint `status` is the issue status: open | resolved | ignored | all.
export const fetchIssues = (params) => get("/logs/issues/", params);
export const fetchIssue = (id) => get(`/logs/issues/${id}/`);
export const fetchEvents = (params) => get("/logs/events/", params);
export const fetchRequests = (params) => get("/logs/requests/", params);
export const fetchSecurity = (params) => get("/logs/security/", params);
export const fetchActivity = (params) => get("/logs/activity/", params);
export const fetchTail = (params) => get("/logs/tail/", params);

// User activity tab: logins and writes per person, and the data each write changed.
export const fetchUserActivity = (params) => get("/logs/activity-users/", params);
export const fetchPerson = (params) => get("/logs/activity-person/", params);
export const fetchChanges = (params) => get("/logs/changes/", params);
export const fetchRecordHistory = (tbl, pk) => get("/logs/record-history/", { tbl, pk });
export const fetchAuditHealth = () => get("/logs/audit-health/");

export const setIssueStatus = async (id, status) =>
  (await axiosInstance.post(`/logs/issues/${id}/status/`, { status })).data;

// Downloads one list as CSV (times in IST). Returns true when the server cut it at its cap.
export const downloadCsv = async (path, params, filename) => {
  const response = await axiosInstance.get(path, {
    params: { ...params, export: "csv" },
    responseType: "blob",
  });
  const url = URL.createObjectURL(response.data);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
  return response.headers["x-truncated"] === "1";
};
