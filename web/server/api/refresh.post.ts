// Either role. Queue a fresh briefing read.
export default defineEventHandler((event) => forward(event, "/refresh", { method: "POST" }));
