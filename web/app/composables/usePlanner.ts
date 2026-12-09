import { computed, reactive, ref, shallowRef } from "vue";
import { labelDay, outcomeLabels, revisionLabel } from "~/utils/format";

// The access token lives only in this module's memory for the open tab, never in reactive state,
// storage or URLs. Signing out or closing the tab discards it.
interface Session { token: string; controller: AbortController; reading: boolean; refreshNeeded: boolean }
type Decision = { action: "commit" | "reject"; revision: string; day: number; working: boolean; error: string };

let session: Session | null = null;
const signedIn = ref(false);
const snapshot = shallowRef<any>(null);
const notice = reactive({ message: "", error: false });
const decision = ref<Decision | null>(null);
const loginOpen = ref(true);
export const prefs = reactive({
  material: "", day: null as number | null, materialSearch: "", shortageOnly: false, jobSearch: "", eventScope: "current",
});

function request(path: string, active: Session, options: RequestInit = {}) {
  const headers: Record<string, string> = { Authorization: `Bearer ${active.token}` };
  if (options.body) headers["Content-Type"] = "application/json";
  return fetch(`/api${path}`, { ...options, headers, signal: active.controller.signal, cache: "no-store" });
}

function banner(message: string | null, error = false) {
  notice.message = message || "";
  notice.error = error;
}

async function synchronize(active: Session) {
  active.refreshNeeded = true;
  if (active.reading) return;
  active.reading = true;
  try {
    while (active.refreshNeeded && session === active) {
      active.refreshNeeded = false;
      const response = await request("/workspace", active);
      if (response.status === 401) return signOut();
      if (!response.ok) throw new Error("Workspace unavailable");
      const next = await response.json();
      if (session !== active) return;
      snapshot.value = next;
    }
  } catch {
    if (!active.controller.signal.aborted) banner("Could not load the workspace. Waiting for a connection.", true);
  } finally {
    active.reading = false;
  }
}

async function listen(active: Session) {
  while (!active.controller.signal.aborted) {
    try {
      const response = await request("/updates", active);
      if (response.status === 401) return signOut();
      if (!response.ok || !response.body) throw new Error("Updates unavailable");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      try {
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += value;
          const frames = buffer.split("\n\n");
          buffer = frames.pop() || "";
          if (frames.some((frame) => frame.startsWith("data:"))) synchronize(active);
        }
      } finally {
        reader.releaseLock();
      }
    } catch {
      if (active.controller.signal.aborted) return;
    }
    await new Promise((resolve) => setTimeout(resolve, 750));
    if (!active.controller.signal.aborted) synchronize(active);
  }
}

async function signIn(token: string): Promise<string | null> {
  const active: Session = { token: token.trim(), controller: new AbortController(), reading: false, refreshNeeded: false };
  try {
    const response = await request("/workspace", active);
    if (response.status === 401) return "The access token was not accepted.";
    if (!response.ok) return "The planner service is unavailable.";
    snapshot.value = await response.json();
    session = active;
    signedIn.value = true;
    loginOpen.value = false;
    listen(active);
    return null;
  } catch {
    return "Could not sign in.";
  }
}

function signOut() {
  session?.controller.abort();
  session = null;
  signedIn.value = false;
  snapshot.value = null;
  decision.value = null;
  Object.assign(prefs, { jobSearch: "", materialSearch: "", material: "" });
  banner(null);
  loginOpen.value = true;
}

async function refresh() {
  const active = session;
  if (!active) return;
  try {
    const response = await request("/refresh", active, { method: "POST" });
    if (!response.ok) throw new Error();
    banner("Refreshing the briefing.");
    synchronize(active);
  } catch {
    if (session === active) banner("The refresh request failed.", true);
  }
}

function openDecision(action: Decision["action"]) {
  const state = snapshot.value;
  if (!state?.submit_allowed || state.role !== "approver") return;
  decision.value = { action, revision: state.revision, day: state.day, working: false, error: "" };
}

const decisionStale = computed(() => {
  const pending = decision.value;
  return !!pending && (pending.revision !== snapshot.value?.revision || !snapshot.value?.submit_allowed);
});

const decisionError = computed(() => {
  const pending = decision.value;
  if (!pending) return "";
  return pending.error || (decisionStale.value && !pending.working
    ? "This revision was superseded. Review the current draft before deciding." : "");
});

async function confirmDecision() {
  const pending = decision.value;
  const active = session;
  if (!pending || !active || pending.working || decisionStale.value) return;
  pending.working = true;
  try {
    const response = await request(`/${pending.action}`, active,
      { method: "POST", body: JSON.stringify({ revision: pending.revision }) });
    const result = await response.json();
    if (session !== active) return;
    if (!response.ok) {
      pending.error = response.status === 409 ? "This revision is no longer actionable. Review the latest draft."
        : result.outcome === "uncertain" ? "The simulator result is unconfirmed. Do not resubmit."
          : "The decision could not be completed.";
      return;
    }
    decision.value = null;
    banner(pending.action === "reject" ? "Draft rejected. Nothing was sent to the simulator."
      : outcomeLabels[result.outcome] || "Approval recorded.");
  } catch {
    if (session === active) pending.error = "The decision response was interrupted. Check the latest submission status.";
  } finally {
    pending.working = false;
    synchronize(active);
  }
}

function decisionCopy() {
  const pending = decision.value;
  if (!pending) return { title: "", copy: "", flags: [] as string[] };
  const draft = `${labelDay(pending.day)} draft ${revisionLabel(pending.revision)}`;
  return pending.action === "commit"
    ? { title: "Approve and submit this draft?", copy: `Submit ${draft} to the simulator.`,
        flags: snapshot.value?.explanation?.approvals || [] }
    : { title: "Reject this draft?", copy: `Keep ${draft} out of the simulator.`, flags: [] };
}

export function usePlanner() {
  return {
    snapshot, signedIn, notice, decision, loginOpen, prefs, decisionStale, decisionError,
    signIn, signOut, refresh, openDecision, confirmDecision, decisionCopy,
    closeDecision: () => { if (!decision.value?.working) decision.value = null; },
  };
}
