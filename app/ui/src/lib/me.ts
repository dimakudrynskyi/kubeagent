import { useQuery } from "@tanstack/react-query";
import { api } from "../api";

/** The signed-in user (shared with App's auth gate through the query key). */
export const useMe = () => useQuery({ queryKey: ["me"], queryFn: api.me, retry: false, staleTime: 60_000 });
export const useIsStaff = () => useMe().data?.is_staff ?? false;
