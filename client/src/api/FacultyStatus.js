import axiosInstance from "../context/axiosInstance";

const BASE = "/faculty-status";

export const fetchFacultyStatusList = async () => {
  const { data } = await axiosInstance.get(`${BASE}/list/`);
  return data;
};

export const fetchFacultyStatusHistory = async (username) => {
  const { data } = await axiosInstance.get(`${BASE}/history/`, { params: { username } });
  return data;
};

export const setFacultyStatus = async ({ username, status, other_text, effective_from, remarks, returns_on }) => {
  const { data } = await axiosInstance.post(`${BASE}/set/`, {
    username,
    status,
    other_text,
    effective_from,
    remarks,
    returns_on,
  });
  return data;
};

export const changeFacultyStatus = async ({
  usernames,
  status,
  other_text,
  effective_from,
  remarks,
  returns_on,
  kind = "faculty",
}) => {
  const { data } = await axiosInstance.post(`${BASE}/change/`, {
    kind,
    usernames,
    status,
    other_text,
    effective_from,
    remarks,
    returns_on,
  });
  return data;
};

export const restoreFaculty = async (usernames, kind = "faculty") => {
  const { data } = await axiosInstance.post(`${BASE}/restore/`, { usernames, kind });
  return data;
};

export const cancelFacultyStatus = async (id, kind = "faculty") => {
  const { data } = await axiosInstance.post(`${BASE}/cancel/`, { id, kind });
  return data;
};
