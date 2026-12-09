import { BASE_POLICY } from "../utils/csp";

// Same response policy as the Flask workspace: no caching, no framing, no referrer, no MIME sniffing.
// The HTML page replaces this policy with one that also lists its inline script hashes (plugins/page-csp.ts).
export default defineEventHandler((event) => {
  setResponseHeaders(event, {
    "Cache-Control": "no-store",
    "Content-Security-Policy": BASE_POLICY,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
  });
});
