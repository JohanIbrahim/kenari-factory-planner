<script setup lang="ts">
import { computed } from "vue";
import { prefs } from "~/composables/usePlanner";
import { fmt, fmtChange, labelDay, money, outcomeLabel, revisionLabel, titleCase } from "~/utils/format";

const props = defineProps<{ workspace: any; state: any }>();
const diff = computed(() => props.workspace.diff);
const explanation = computed(() => props.state.explanation || {});
const reasonGroups = computed<Array<[string, string[]]>>(() => [
  ["Changes", explanation.value.changes || []],
  ["Production", explanation.value.runs || []],
  ["Purchases", explanation.value.purchases || []],
]);
const accepted = computed(() => props.state.accepted);
const acceptedLines = computed(() => {
  const value = accepted.value;
  if (!value) return [];
  const lines = [outcomeLabel(value.outcome),
    `${value.plan.runs.length} production runs · ${value.plan.purchases.length} purchase lines`,
    "Approved draft " + revisionLabel(value.revision)];
  if (value.actual) {
    const good = value.actual.runs.reduce((sum: number, run: any) => sum + run.done, 0);
    lines.push(`${fmt(good)} good units across station runs · ${money(value.actual.cost_so_far)} cost to date`);
  }
  const overtime = Object.entries(value.plan.overtime as Record<string, number>);
  if (overtime.length) lines.push("Overtime · " + overtime.map(([station, mins]) => `${station} ${fmt(mins)} min`).join(", "));
  return lines;
});
const events = computed(() => props.workspace.events.filter((event: any) => prefs.eventScope === "all"
  || event.status !== "recorded" || event.sources.some((source: any) => source.day === props.state.day)));
const eventWindow = (event: any) =>
  event.end === null ? "From " + labelDay(event.start) : labelDay(event.start) + " – " + labelDay(event.end);
</script>

<template>
  <div class="grid">
    <div class="stack">
      <UiPanel title="Before and after" :subtitle="diff ? 'Compared with the previous verified ' + labelDay(diff.from_day) + ' draft.' : ''">
        <div class="table-wrap diff-wrap">
          <table aria-label="Plan changes">
            <thead><tr><th scope="col">Change</th><th scope="col">Before</th><th scope="col">After</th></tr></thead>
            <tbody>
              <tr v-for="(change, index) in diff?.rows || []" :key="index">
                <td><div class="value">{{ change.item }}<span class="secondary-text">{{ change.kind }}</span></div></td>
                <td>{{ fmtChange(change.before, change.unit) }}</td>
                <td>{{ fmtChange(change.after, change.unit) }}</td>
              </tr>
              <tr v-if="!diff?.rows.length">
                <td class="empty" colspan="3">{{ diff ? "The draft’s runs, overtime and purchases are unchanged."
                  : "A comparison appears after the next verified draft." }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </UiPanel>
      <UiPanel title="Planning reasons">
        <div v-for="[title, items] in reasonGroups" :key="title" class="panel-body">
          <details :open="title === 'Changes'">
            <summary>{{ title }} ({{ items.length }})</summary>
            <ReasonList :items="items" :empty="'No ' + title.toLowerCase() + ' to explain.'" />
          </details>
        </div>
      </UiPanel>
    </div>
    <div class="stack">
      <UiPanel title="Approval and submission">
        <ReasonList :items="explanation.approvals || []" empty="No additional review flags." />
        <div class="table-wrap">
          <table aria-label="Decision history">
            <thead><tr><th scope="col">Day / Draft</th><th scope="col">Decision</th><th scope="col">Simulator</th></tr></thead>
            <tbody>
              <tr v-for="(entry, index) in state.decisions || []" :key="index">
                <td>{{ labelDay(entry.day) }} · {{ revisionLabel(entry.revision) }}</td>
                <td><UiBadge :text="titleCase(entry.decision)" :tone="entry.decision === 'approved' ? 'positive' : 'danger'" /></td>
                <td>{{ outcomeLabel(entry.simulator_outcome) }}</td>
              </tr>
              <tr v-if="!state.decisions?.length"><td class="empty" colspan="3">No approval or rejection recorded.</td></tr>
            </tbody>
          </table>
        </div>
        <div v-if="accepted" class="panel-body">
          <details>
            <summary>Simulator accepted · {{ labelDay(accepted.day) }}</summary>
            <ReasonList :items="acceptedLines" empty="" />
            <details>
              <summary>Accepted runs</summary>
              <div class="table-wrap diff-wrap">
                <table aria-label="Simulator accepted runs">
                  <thead><tr><th scope="col">Order</th><th scope="col">Station</th><th scope="col">Start</th><th scope="col">Good</th></tr></thead>
                  <tbody>
                    <tr v-for="(run, index) in accepted.actual?.runs || accepted.plan.runs" :key="index">
                      <td>{{ run.order }}</td><td>{{ run.station }}</td><td>{{ fmt(run.requested ?? run.qty) }}</td><td>{{ fmt(run.done) }}</td>
                    </tr>
                    <tr v-if="!accepted.plan.runs.length"><td class="empty" colspan="4">No production runs were accepted.</td></tr>
                  </tbody>
                </table>
              </div>
            </details>
            <details>
              <summary>Accepted purchases</summary>
              <div class="table-wrap diff-wrap">
                <table aria-label="Simulator accepted purchases">
                  <thead><tr><th scope="col">Material</th><th scope="col">Supplier</th><th scope="col">Qty</th><th scope="col">Promised</th></tr></thead>
                  <tbody>
                    <tr v-for="(buy, index) in accepted.actual?.purchases || accepted.plan.purchases" :key="index">
                      <td>{{ buy.material }}</td><td>{{ buy.supplier }}</td><td>{{ fmt(buy.qty) }}</td><td>{{ labelDay(buy.arrival_day) }}</td>
                    </tr>
                    <tr v-if="!accepted.plan.purchases.length"><td class="empty" colspan="4">No purchases were accepted.</td></tr>
                  </tbody>
                </table>
              </div>
            </details>
          </details>
        </div>
      </UiPanel>
      <UiPanel title="Inbox evidence">
        <template #head>
          <select id="event-scope" v-model="prefs.eventScope" aria-label="Inbox evidence filter">
            <option value="current">Current or active</option>
            <option value="all">Run history</option>
          </select>
        </template>
        <div>
          <article v-for="event in events" :key="event.id" class="event">
            <div class="event-head">
              <strong>{{ titleCase(event.kind) }} · {{ event.id }}</strong>
              <UiBadge :text="titleCase(event.status)" :tone="event.status === 'review' ? 'warning' : 'neutral'" />
              <UiBadge :text="titleCase(event.confidence) + ' confidence'" />
            </div>
            <p v-if="event.start !== null" class="secondary-text">{{ eventWindow(event) }}</p>
            <p v-if="event.unknowns.length" class="secondary-text">Unknown fields include {{ event.unknowns.join(", ").replaceAll("_", " ") }}</p>
            <!-- Evidence is untrusted inbox text: rendered with text interpolation, never as HTML. -->
            <blockquote v-for="source in event.sources" :key="source.id">
              <span class="source">{{ source.id }} · {{ labelDay(source.day) }}</span>{{ source.evidence || "Evidence withheld." }}
            </blockquote>
          </article>
          <p v-if="!events.length" class="empty">No inbox events in this view.</p>
        </div>
      </UiPanel>
    </div>
  </div>
</template>
