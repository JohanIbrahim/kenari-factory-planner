import { createHash, timingSafeEqual } from "node:crypto";
import { isIP } from "node:net";

export type Role = "planner" | "approver";

interface Credentials {
  planner: Buffer;
  approver: Buffer;
  engine: Record<Role, string>;
  engineUrl: string;
}

let cached: Credentials | null = null;

function secret(name: string): string {
  const value = process.env[name];
  if (typeof value !== "string" || value.length < 32 || /\s/.test(value)) {
    throw new Error(`set ${name} to a secret of at least 32 characters without whitespace`);
  }
  return value;
}

function digest(value: string): Buffer {
  return createHash("sha256").update(value).digest();
}

export function engineBaseUrl(raw = process.env.ENGINE_URL || "http://127.0.0.1:8092"): string {
  const url = new URL(raw);
  const host = url.hostname === "localhost" ? "127.0.0.1" : url.hostname.replace(/^\[|\]$/g, "");
  const loopback = isIP(host) === 4 ? host.startsWith("127.") : host === "::1";
  if (url.protocol !== "http:" || !url.port || !loopback || (url.pathname !== "/" && url.pathname !== "")) {
    throw new Error("ENGINE_URL must be a loopback address such as http://127.0.0.1:8092");
  }
  return `http://${isIP(host) === 6 ? `[${host}]` : host}:${url.port}`;
}

/** Read and check the four bearer secrets once. Browser and engine credentials must all differ. */
export function credentials(): Credentials {
  if (cached) return cached;
  const values = {
    planner: secret("PLANNER_TOKEN"),
    approver: secret("APPROVER_TOKEN"),
    enginePlanner: secret("ENGINE_PLANNER_TOKEN"),
    engineApprover: secret("ENGINE_APPROVER_TOKEN"),
  };
  if (new Set(Object.values(values)).size !== 4) {
    throw new Error("PLANNER_TOKEN, APPROVER_TOKEN, ENGINE_PLANNER_TOKEN and ENGINE_APPROVER_TOKEN must all differ");
  }
  cached = {
    planner: digest(values.planner),
    approver: digest(values.approver),
    engine: { planner: values.enginePlanner, approver: values.engineApprover },
    engineUrl: engineBaseUrl(),
  };
  return cached;
}

/** Return the role for a browser bearer token, comparing digests in constant time. */
export function roleForAuthorization(header: string | undefined): Role | null {
  const { planner, approver } = credentials();
  const [scheme, ...rest] = (header || "").split(" ");
  const offered = digest(rest.join(" "));
  const isPlanner = timingSafeEqual(offered, planner);
  const isApprover = timingSafeEqual(offered, approver);
  if ((scheme || "").toLowerCase() !== "bearer" || !(isPlanner || isApprover)) return null;
  return isApprover ? "approver" : "planner";
}
