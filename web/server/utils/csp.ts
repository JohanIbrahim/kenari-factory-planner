import { createHash } from "node:crypto";

export const BASE_POLICY =
  "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";

// Executable inline scripts: no src attribute and not a JSON data block.
const INLINE_SCRIPT = /<script(?![^>]*\bsrc=)(?![^>]*type="application\/json")[^>]*>([\s\S]*?)<\/script>/g;

/** Allow only the exact inline scripts Nuxt rendered into this page, by SHA-256 hash. */
export function pagePolicy(html: string): string {
  const hashes = [...html.matchAll(INLINE_SCRIPT)]
    .map((match) => `'sha256-${createHash("sha256").update(match[1] ?? "").digest("base64")}'`);
  return `${BASE_POLICY}; script-src 'self' ${hashes.join(" ")}`.trimEnd();
}
