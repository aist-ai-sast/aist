import { useMutation, useQueryClient } from "@tanstack/react-query";

import { useAuthStatus, type UserProfile } from "./auth";
import { fetchJson, fetchText } from "./api";
import { getRoute } from "./routes";

export type AccountProfile = Required<UserProfile>;
export const useAccountProfile = useAuthStatus;

export function useUpdateAccountProfile() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: Partial<Pick<AccountProfile, "first_name" | "last_name" | "username">>) =>
      fetchJson<AccountProfile>(getRoute("me_url"), {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["auth-status"] });
    },
  });
}

export function useChangePassword() {
  return useMutation({
    mutationFn: (payload: {
      current_password: string;
      new_password: string;
      new_password_confirm: string;
    }) =>
      fetchJson<{ ok: boolean }>(getRoute("me_change_password_url"), {
        method: "POST",
        body: JSON.stringify(payload),
      }),
  });
}

export function logoutAllDevices() {
  return fetchText(getRoute("logout_all_devices_url"), { method: "POST" });
}
