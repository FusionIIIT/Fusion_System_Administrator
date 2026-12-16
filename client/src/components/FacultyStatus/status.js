import dayjs from "dayjs";
import customParseFormat from "dayjs/plugin/customParseFormat";

dayjs.extend(customParseFormat);

// Only these keep their Fusion login; every other status cuts it.
export const KEEPS_LOGIN = ["IN_SERVICE", "ON_LIEN"];
// Temporary statuses (same list as the backend): the form offers a Returns on date.
export const TEMPORARY = ["ON_DEPUTATION", "ON_SABBATICAL", "ON_STUDY_LEAVE", "ON_EOL", "ON_LONG_LEAVE", "SUSPENDED"];
export const NOT_RECORDED = "NOT_RECORDED";
export const DATE_FORMAT = "DD-MM-YYYY";

export const showDate = (iso) => (iso ? dayjs(iso).format(DATE_FORMAT) : "—");
export const errorMessage = (error, fallback) => error.response?.data?.message || fallback;

/** "Retired from 31-12-2026" for a row's next scheduled change. */
export const upcomingText = (upcoming) =>
  upcoming ? `${upcoming.status_label} from ${showDate(upcoming.effective_from)}` : "";

export const badgeColor = (status) => {
  if (status === NOT_RECORDED) return "gray";
  if (status === "IN_SERVICE") return "green";
  if (status === "ON_LIEN") return "teal";
  return "red";
};
