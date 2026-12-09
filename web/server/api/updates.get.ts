// Either role. Relays the engine's server-sent events so the browser knows when to reload /api/workspace.
// The browser reads this stream with fetch so the bearer token stays in a header, not the URL.
export default defineEventHandler(async (event) => {
  const role = authorize(event);
  if (typeof role !== "string") return role;
  const controller = new AbortController();
  event.node.req.on("close", () => controller.abort());
  let upstream: Response;
  try {
    upstream = await engineFetch("/updates", role, { signal: controller.signal });
  } catch {
    return fail(event, 503, "dependency_unavailable");
  }
  if (!upstream.ok || !upstream.body) {
    controller.abort();
    return fail(event, upstream.status === 401 ? 503 : upstream.status, "dependency_unavailable");
  }
  setResponseHeaders(event, { "Content-Type": "text/event-stream", "X-Accel-Buffering": "no" });
  return sendStream(event, upstream.body);
});
