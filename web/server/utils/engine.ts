import type { H3Event } from "h3";
import { credentials, roleForAuthorization, type Role } from "./credentials";

const MAX_BODY = 4096;
const ENGINE_TIMEOUT_MS = 30_000;

export function fail(event: H3Event, status: number, error: string, headers: Record<string, string> = {}) {
  setResponseStatus(event, status);
  setResponseHeaders(event, headers);
  return { error };
}

/** Authenticate the browser token. Returns the role, or null after writing a 401/403 response. */
export function authorize(event: H3Event, approverOnly = false): Role | { error: string } {
  const role = roleForAuthorization(getRequestHeader(event, "authorization"));
  if (!role) return fail(event, 401, "unauthorized", { "WWW-Authenticate": "Bearer" });
  if (approverOnly && role !== "approver") return fail(event, 403, "approver_required");
  return role;
}

/** Call the loopback planning engine with the engine credential for the caller's role. */
export function engineFetch(path: string, role: Role, init: RequestInit = {}): Promise<Response> {
  const { engine, engineUrl } = credentials();
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${engine[role]}`);
  return fetch(engineUrl + path, { ...init, headers, cache: "no-store" });
}

/** Forward an authenticated request and relay the engine's status and JSON body unchanged. */
export async function forward(event: H3Event, path: string, options: { method?: "GET" | "POST"; approverOnly?: boolean } = {}) {
  const role = authorize(event, options.approverOnly);
  if (typeof role !== "string") return role;
  const method = options.method || "GET";
  let body: string | undefined;
  if (method === "POST") {
    if (Number(getRequestHeader(event, "content-length") || 0) > MAX_BODY) return fail(event, 413, "request_too_large");
    body = (await readRawBody(event, "utf8")) || "";
    if (Buffer.byteLength(body) > MAX_BODY) return fail(event, 413, "request_too_large");
  }
  let upstream: Response;
  try {
    upstream = await engineFetch(path, role, {
      method,
      body: method === "POST" ? body : undefined,
      headers: method === "POST" && body ? { "Content-Type": "application/json" } : undefined,
      signal: AbortSignal.timeout(ENGINE_TIMEOUT_MS),
    });
  } catch {
    console.warn(`planner_engine_unavailable path=${path}`);
    return fail(event, 503, "dependency_unavailable");
  }
  if (upstream.status === 401) {
    // The engine refused our engine credential: a configuration fault, not a browser sign-in failure.
    console.warn(`planner_engine_rejected_credential path=${path}`);
    return fail(event, 503, "dependency_unavailable");
  }
  setResponseStatus(event, upstream.status);
  setResponseHeader(event, "Content-Type", upstream.headers.get("content-type") || "application/json");
  return upstream.text();
}
