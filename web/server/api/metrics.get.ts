// Either role. Event-to-draft latency and queue counters.
export default defineEventHandler((event) => forward(event, "/metrics"));
