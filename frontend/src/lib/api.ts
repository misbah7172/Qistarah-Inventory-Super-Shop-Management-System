import { BRANCH_HEADER, getActiveBranch } from "@/lib/branch";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  /** Machine-readable reason sent by some errors, e.g. `session_idle`. */
  code: string | null;

  constructor(message: string, status: number, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.code =
      typeof detail === "object" &&
      detail !== null &&
      "code" in detail &&
      typeof detail.code === "string"
        ? detail.code
        : null;
  }
}

export const CODE_PASSWORD_CHANGE_REQUIRED = "password_change_required";

/** Their own forms handle these errors: a wrong password at login is not an ended session. */
const AUTH_FORM_PATHS = ["/auth/login", "/auth/logout"];

let authFailureHandler: ((error: ApiError) => void) | null = null;
let sessionEpoch = 0;

/** Called for a 401 or `password_change_required` from any call (see features/auth/session). */
export function setAuthFailureHandler(handler: ((error: ApiError) => void) | null): void {
  authFailureHandler = handler;
}

/** Every sign-in and sign-out starts a new epoch; late answers of an older one are ignored. */
export function bumpSessionEpoch(): void {
  sessionEpoch += 1;
}

export function getSessionEpoch(): number {
  return sessionEpoch;
}

function readCookie(name: string): string | null {
  const escaped = name.replace(/[-[\]{}()*+?.,\\^$|#\s]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|; )${escaped}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

export async function apiRequest<T>(
  path: string,
  init: RequestInit = {}
): Promise<T> {
  const response = await apiFetch(path, init);
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

/** Response header naming the branches a report covers: branch codes or `all`. */
export const BRANCH_SCOPE_HEADER = "X-Branch-Scope";

/** GET a report and also return the branch scope it covers (`X-Branch-Scope` header). */
export async function apiRequestWithScope<T>(
  path: string
): Promise<{ data: T; branchScope: string | null }> {
  const response = await apiFetch(path, {});
  return {
    data: (await response.json()) as T,
    branchScope: response.headers.get(BRANCH_SCOPE_HEADER),
  };
}

/** Download a CSV export with the active branch header (a plain link cannot send it). */
export async function downloadApiFile(
  path: string,
  filename: string,
  init: RequestInit = {}
): Promise<void> {
  const response = await apiFetch(path, init);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function apiFetch(path: string, init: RequestInit): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);

  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const activeBranch = getActiveBranch();
  if (activeBranch && !headers.has(BRANCH_HEADER)) {
    headers.set(BRANCH_HEADER, activeBranch);
  }

  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrfToken = readCookie("qistarah_csrf");
    if (csrfToken && !headers.has("X-CSRF-Token")) {
      headers.set("X-CSRF-Token", csrfToken);
    }
  }

  const epoch = sessionEpoch;
  const response = await fetch(`/api${path}`, {
    ...init,
    credentials: "include",
    headers,
  });

  if (!response.ok) {
    let payload: unknown = null;
    try {
      payload = await response.json();
    } catch {
      payload = await response.text().catch(() => null);
    }
    let message = `Request failed with status ${response.status}`;
    if (typeof payload === "object" && payload !== null && "detail" in payload) {
      const detail = (payload as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) {
        message = detail;
      } else if (Array.isArray(detail) && detail.length > 0) {
        const parts = detail
          .map((err) => {
            if (typeof err === "string") return err;
            if (typeof err === "object" && err !== null && "msg" in err) {
              const e = err as { loc?: unknown; msg?: unknown };
              const field = Array.isArray(e.loc)
                ? e.loc
                    .filter((seg) => seg !== "body")
                    .map(String)
                    .join(".")
                : "";
              const msg = String(e.msg ?? "").trim();
              return field ? `${field}: ${msg}` : msg;
            }
            return "";
          })
          .filter(Boolean);
        if (parts.length > 0) {
          message = parts.join("; ");
        }
      }
    }
    const error = new ApiError(message, response.status, payload);
    if (
      (error.status === 401 || error.code === CODE_PASSWORD_CHANGE_REQUIRED) &&
      epoch === sessionEpoch &&
      !AUTH_FORM_PATHS.includes(path)
    ) {
      authFailureHandler?.(error);
    }
    throw error;
  }

  return response;
}
