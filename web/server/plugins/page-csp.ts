import { pagePolicy } from "../utils/csp";

// Nuxt renders a small import map and runtime config inline. Instead of allowing all inline
// scripts, the page response lists the hash of each one, so injected markup still cannot run.
export default defineNitroPlugin((nitroApp) => {
  nitroApp.hooks.hook("render:response", (response) => {
    if (typeof response.body !== "string") return;
    response.headers = { ...response.headers, "content-security-policy": pagePolicy(response.body) };
  });
});
