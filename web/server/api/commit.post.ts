// Approver only. Body: {"revision": "<current revision>"}. Approves and submits that exact draft.
export default defineEventHandler((event) => forward(event, "/commit", { method: "POST", approverOnly: true }));
