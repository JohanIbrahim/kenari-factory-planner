import { credentials } from "../utils/credentials";

// Refuse to start with missing, short or reused secrets instead of failing on the first request.
export default defineNitroPlugin(() => {
  try {
    credentials();
  } catch (error) {
    console.error(`planner configuration error: ${(error as Error).message}`);
    process.exit(1);
  }
});
