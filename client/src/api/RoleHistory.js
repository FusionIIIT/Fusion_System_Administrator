import axiosInstance from "../context/axiosInstance";

// params: person, role, state (all|holding|removed), from, to (YYYY-MM-DD), include_students
export const fetchRoleHistory = async (params) => {
  const { data } = await axiosInstance.get("/role-history/", { params });
  return data;
};
