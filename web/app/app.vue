<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { usePlanner } from "~/composables/usePlanner";
import {
  labelDay, outcomeLabels, revisionLabel, sectionTitles, statusLabels, titleCase, type Section,
} from "~/utils/format";

const planner = usePlanner();
const { snapshot, signedIn, notice, decision, loginOpen, decisionStale, decisionError } = planner;

const navigation: Array<[Section, string]> = [["materials", "▦"], ["jobs", "☷"], ["machines", "⊞"], ["changes", "⇄"]];
const section = ref<Section>("materials");
const readSection = () => {
  const key = location.hash.slice(1);
  section.value = Object.hasOwn(sectionTitles, key) ? (key as Section) : "materials";
};
function show(key: Section) {
  section.value = key;
  history.replaceState(null, "", "#" + key);
}

const state = computed(() => snapshot.value);
const workspace = computed(() => state.value?.workspace);
const plan = computed(() => {
  const s = state.value;
  const [status, tone] = statusLabels[s?.status] || ["Signed out", "neutral"];
  const label = s?.revision ? "Draft " + revisionLabel(s.revision)
    : signedIn.value ? (s?.status === "finished" ? "Simulation complete" : "Waiting for a verified draft")
      : "Sign in to open the workspace";
  const detail = s?.next_action || (s?.last_commit
    ? labelDay(s.last_commit.day) + " · " + (outcomeLabels[s.last_commit.outcome] || titleCase(s.last_commit.outcome))
    : s?.model_fallback ? "Inbox extracted with local rules" : s?.scenario ? titleCase(s.scenario) : "");
  return { status, tone, label, detail };
});
const connection = computed(() => state.value?.stream_connected ? "Simulator live" : signedIn.value ? "Reconnecting" : "Offline");
const simDate = computed(() => state.value?.workspace?.calendar?.[state.value.day]
  || (state.value?.scenario ? titleCase(state.value.scenario) : ""));
const emptyMessage = computed(() => state.value?.status === "unavailable" ? "The planner will retry when the simulator is reachable."
  : !signedIn.value ? "Sign in to view the simulator and current draft."
    : state.value?.status === "finished" ? "No production days remain." : "A new draft is being checked against the simulator.");
const canDecide = computed(() => state.value?.role === "approver" && state.value?.submit_allowed);

// Sign-in dialog: the token field is cleared after every attempt and never leaves this component's memory.
const loginDialog = ref<HTMLDialogElement | null>(null);
const token = ref("");
const loginError = ref("");
const signingIn = ref(false);
async function submitLogin() {
  signingIn.value = true;
  loginError.value = "";
  const error = await planner.signIn(token.value);
  token.value = "";
  signingIn.value = false;
  if (error) loginError.value = error;
}
watch(loginOpen, (open) => {
  const dialog = loginDialog.value;
  if (!dialog) return;
  if (open && !dialog.open) { loginError.value = ""; dialog.showModal(); }
  if (!open && dialog.open) dialog.close();
});

const decisionDialog = ref<HTMLDialogElement | null>(null);
const cancelButton = ref<HTMLButtonElement | null>(null);
const copy = computed(() => planner.decisionCopy());
watch(() => decision.value !== null, async (open) => {
  const dialog = decisionDialog.value;
  if (!dialog) return;
  if (open && !dialog.open) { dialog.showModal(); await nextTick(); cancelButton.value?.focus(); }
  if (!open && dialog.open) dialog.close();
});

onMounted(() => {
  readSection();
  window.addEventListener("hashchange", readSection);
  if (loginOpen.value) loginDialog.value?.showModal();
});
onBeforeUnmount(() => window.removeEventListener("hashchange", readSection));
</script>

<template>
  <a class="skip" href="#main">Skip to workspace</a>
  <div class="shell">
    <aside class="sidebar">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">K<span>·</span></span>
        <div><strong>Planning Desk</strong><span>Kenari Electronics</span></div>
      </div>
      <nav aria-label="Planner sections" class="navigation">
        <button v-for="[key, icon] in navigation" :key="key" type="button"
                :aria-current="section === key ? 'page' : undefined" @click="show(key)">
          <span class="nav-icon" aria-hidden="true">{{ icon }}</span>{{ sectionTitles[key][0] }}
        </button>
      </nav>
      <div class="sidebar-footer">
        <span :class="['connection', { live: state?.stream_connected }]">{{ connection }}</span>
        <button type="button" @click="planner.signOut()">{{ signedIn ? "Sign out" : "Sign in" }}</button>
      </div>
    </aside>
    <div class="surface">
      <header class="topbar">
        <div class="day-context">
          <div><span class="micro">Simulator</span><strong>{{ state?.day == null ? "Day —" : labelDay(state.day) }}</strong></div>
          <span class="context-date">{{ simDate }}</span>
        </div>
        <div class="header-controls">
          <span v-if="state?.mode" class="badge neutral">{{ state.mode === "auto" ? "Auto mode" : "Manual mode" }}</span>
          <span v-if="state?.role" class="badge neutral">{{ titleCase(state.role) }}</span>
          <button class="button quiet" type="button" :disabled="!signedIn" @click="planner.refresh()">Refresh</button>
        </div>
      </header>
      <main id="main" tabindex="-1">
        <div class="section-heading">
          <div><h1 id="pane-title">{{ sectionTitles[section][0] }}</h1><p>{{ sectionTitles[section][1] }}</p></div>
          <span class="projection-window">{{ workspace && section === "materials" ? "Through " + labelDay(workspace.through_day) : "" }}</span>
        </div>
        <section class="plan-bar" aria-label="Current plan">
          <div class="plan-identity">
            <span :class="['badge', plan.tone]">{{ plan.status }}</span>
            <div><strong>{{ plan.label }}</strong><span>{{ plan.detail }}</span></div>
          </div>
          <div v-if="canDecide" class="actions">
            <button type="button" class="button secondary" @click="planner.openDecision('reject')">Reject draft</button>
            <button type="button" class="button primary" @click="planner.openDecision('commit')">Approve &amp; submit</button>
          </div>
        </section>
        <p v-if="notice.message" :class="['notice', { 'is-error': notice.error }]" role="status">{{ notice.message }}</p>
        <section id="pane" aria-labelledby="pane-title">
          <p v-if="!workspace" class="panel empty">{{ emptyMessage }}</p>
          <MaterialsPane v-else-if="section === 'materials'" :workspace="workspace" />
          <JobsPane v-else-if="section === 'jobs'" :workspace="workspace" />
          <MachinesPane v-else-if="section === 'machines'" :workspace="workspace" />
          <ChangesPane v-else :workspace="workspace" :state="state" />
        </section>
      </main>
    </div>
  </div>

  <dialog ref="loginDialog" aria-labelledby="login-title" @cancel.prevent>
    <form @submit.prevent="submitLogin">
      <div class="dialog-mark" aria-hidden="true">K<span>·</span></div>
      <h2 id="login-title">Open Planning Desk</h2>
      <p>Enter your planner or approver access token.</p>
      <label for="access-token">Access token</label>
      <input id="access-token" v-model="token" name="access-token" type="password" required autocomplete="off">
      <p v-if="loginError" class="error" role="alert">{{ loginError }}</p>
      <button class="button primary full" type="submit" :disabled="signingIn">Sign in</button>
    </form>
  </dialog>

  <dialog ref="decisionDialog" aria-labelledby="decision-title"
          @cancel="decision?.working && $event.preventDefault()" @close="planner.closeDecision()">
    <h2 id="decision-title">{{ copy.title }}</h2>
    <p>{{ copy.copy }}</p>
    <ul v-if="copy.flags.length" class="reason-list">
      <li v-for="(flag, index) in copy.flags" :key="index">{{ flag }}</li>
    </ul>
    <p v-if="decisionError" class="error" role="alert">{{ decisionError }}</p>
    <div class="actions">
      <button ref="cancelButton" type="button" class="button secondary" :disabled="decision?.working"
              @click="planner.closeDecision()">Cancel</button>
      <button type="button" :class="['button', decision?.action === 'commit' ? 'primary' : 'danger-action']"
              :disabled="decisionStale || decision?.working" @click="planner.confirmDecision()">
        {{ decision?.action === "commit" ? "Approve & submit" : "Reject draft" }}
      </button>
    </div>
  </dialog>
</template>
