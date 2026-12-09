<script setup lang="ts">
import { computed } from "vue";
import { prefs } from "~/composables/usePlanner";
import { fmt, labelDay, money } from "~/utils/format";

const props = defineProps<{ workspace: any }>();
const entries = computed(() => props.workspace.jobs as any[]);
const metrics = computed<Array<[string, number, string?]>>(() => [
  ["Open jobs", entries.value.length],
  ["Rush jobs", entries.value.filter((job) => job.rush).length],
  ["Jobs at risk", entries.value.filter((job) => job.risk).length, "attention"],
]);
const filtered = computed(() => {
  const query = prefs.jobSearch.trim().toLowerCase();
  return entries.value.filter((job) => `${job.id} ${job.product}`.toLowerCase().includes(query));
});
const severity: Record<string, string> = { overdue: "Overdue", due_today: "Will miss today", at_risk: "At risk" };
const finishes = (job: any) => {
  const last = job.route.at(-1);
  return last.wip + last.good >= job.qty;
};
const runsAt = (station: string) => props.workspace.runs.filter((run: any) => run.station === station);
</script>

<template>
  <MetricGrid :entries="metrics" />
  <UiPanel title="Order queue" class="job-list">
    <template #head>
      <input id="job-search" v-model="prefs.jobSearch" type="search"
             placeholder="Search jobs or products" aria-label="Search jobs or products">
    </template>
    <div class="table-wrap catalog-wrap">
      <table aria-label="Open order queue">
        <thead>
          <tr><th scope="col">Order</th><th scope="col">Due</th><th scope="col">Priority</th>
            <th scope="col">Routed WIP and planned good units</th><th scope="col">Late risk</th></tr>
        </thead>
        <tbody>
          <tr v-for="job in filtered" :key="job.id">
            <td><div class="value">{{ job.id }}<span class="secondary-text">{{ job.product }} · {{ fmt(job.qty) }} units</span></div></td>
            <td>{{ labelDay(job.due) }}</td>
            <td>
              <div>
                <UiBadge :text="job.rush ? 'Rush' : 'Standard'" :tone="job.rush ? 'warning' : 'neutral'" />
                <span class="secondary-text">{{ money(job.penalty_per_day) }} / day late</span>
              </div>
            </td>
            <td>
              <div class="route">
                <span v-for="step in job.route" :key="step.station" class="route-step"><b>{{ step.station }}</b> {{ fmt(step.wip) }}{{ step.good ? " +" + fmt(step.good) : "" }}</span>
              </div>
            </td>
            <td>
              <div class="job-reason">
                <template v-if="job.risk">
                  <UiBadge :text="severity[job.risk.severity] || job.risk.severity"
                           :tone="job.risk.severity === 'at_risk' ? 'warning' : 'danger'" />
                  <span class="secondary-text">{{ fmt(job.risk.remaining) }} units remain. {{ job.risk.reasons.join(" ") }}</span>
                </template>
                <UiBadge v-else :text="finishes(job) ? 'Finishes in draft' : 'No near-term risk flagged'" tone="positive" />
              </div>
            </td>
          </tr>
          <tr v-if="!filtered.length"><td class="empty" colspan="5">No jobs match the search.</td></tr>
        </tbody>
      </table>
    </div>
  </UiPanel>
  <div class="machine-grid">
    <UiPanel v-for="machine in workspace.machines" :key="machine.station" :title="machine.station + ' runs'" :subtitle="machine.name">
      <div class="table-wrap">
        <table :aria-label="'Runs at ' + machine.station">
          <thead><tr><th scope="col">Order</th><th scope="col">Start</th><th scope="col">Good</th><th scope="col">Scrap</th></tr></thead>
          <tbody>
            <tr v-for="(run, index) in runsAt(machine.station)" :key="index">
              <td>{{ run.order }}</td><td>{{ fmt(run.requested) }}</td><td>{{ fmt(run.done) }}</td><td>{{ fmt(run.scrapped || 0) }}</td>
            </tr>
            <tr v-if="!runsAt(machine.station).length"><td class="empty" colspan="4">No runs in this draft.</td></tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
  </div>
</template>
