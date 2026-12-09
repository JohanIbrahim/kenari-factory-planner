// Approver only. Body: {"revision": "...", "outcome": "not_applied"} after independent verification.
export default defineEventHandler((event) => forward(event, "/resolve-commit", { method: "POST", approverOnly: true }));
