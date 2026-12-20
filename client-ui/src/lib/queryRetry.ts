import { ApiError, isAccessDeniedError, isAuthExpiredError } from "./api";

// Queries only. Mutations keep TanStack's default of no retries because a failed
// response can follow a committed write, such as sending an invitation.
export function shouldRetry(failureCount: number, error: unknown): boolean {
  if (isAuthExpiredError(error) || isAccessDeniedError(error)) {
    return false;
  }
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
    return false;
  }
  return failureCount < 2;
}
