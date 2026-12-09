// Start the built Nuxt server with the planner's .env settings.
// `npm start` loads ../.env through Node's --env-file-if-exists; real environment variables win.
process.env.NITRO_HOST = process.env.PLANNER_BIND || "127.0.0.1";
process.env.NITRO_PORT = process.env.PLANNER_PORT || "8091";
await import("../.output/server/index.mjs");
