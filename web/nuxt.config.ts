// The planner workspace is token-gated, so the page renders in the browser after sign-in.
// Nitro serves the page, the authenticated API and the live update stream.
export default defineNuxtConfig({
  compatibilityDate: "2026-12-01",
  ssr: false,
  devtools: { enabled: false },
  telemetry: false,
  css: ["~/assets/planner.css"],
  app: {
    head: {
      title: "Planning Desk · Kenari Electronics",
      htmlAttrs: { lang: "en" },
      meta: [{ name: "theme-color", content: "#152623" }],
    },
  },
  nitro: { preset: "node-server" },
});
