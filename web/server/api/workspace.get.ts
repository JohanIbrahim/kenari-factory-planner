// Either role. The engine returns the role it authenticated, the plan and the read models.
export default defineEventHandler((event) => forward(event, "/workspace"));
