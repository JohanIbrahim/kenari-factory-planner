// Approver only. Body: {"revision": "<current revision>"}. Nothing is sent to the simulator.
export default defineEventHandler((event) => forward(event, "/reject", { method: "POST", approverOnly: true }));
