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

export const setFacultyStatus = async ({ username, status, other_text, effective_from, remarks }) => {
  const { data } = await axiosInstance.post(`${BASE}/set/`, { username, status, other_text, effective_from, remarks });
  return data;
};
