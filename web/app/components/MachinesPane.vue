<script setup lang="ts">
import { computed } from "vue";
import { fmt, labelDay, titleCase } from "~/utils/format";

const props = defineProps<{ workspace: any }>();
const entries = computed(() => props.workspace.machines as any[]);
const metrics = computed<Array<[string, number, string?]>>(() => [
  ["Up", entries.value.filter((m) => m.status === "up").length],
  ["Degraded", entries.value.filter((m) => m.status === "degraded").length, "attention"],
  ["Down", entries.value.filter((m) => m.status === "down").length, "attention"],
]);
const basis: Record<string, string> = { dry_run: "Dry run", notice: "Notice estimate", nominal: "Nominal", unknown: "Unconfirmed" };
const tone = (status: string) => (status === "up" ? "positive" : status === "degraded" ? "warning" : "danger");
function note(item: any) {
  const repair = item.status === "up" ? "Normal operation"
    : item.return_day == null ? "Estimated return unknown" : "Estimated return " + labelDay(item.return_day);
  return repair + (item.status !== item.briefing_status ? " · Briefing reports " + item.briefing_status : "");
}
</script>

<template>
  <MetricGrid :entries="metrics" />
  <div class="machine-grid">
    <UiPanel v-for="item in entries" :key="item.station" :title="item.station + ' · ' + item.name">
      <template #head><UiBadge :text="titleCase(item.status)" :tone="tone(item.status)" /></template>
      <div class="panel-body">
        <p class="machine-note">{{ note(item) }}</p>
        <progress :max="Math.max(1, item.total)" :value="item.used" :aria-label="item.station + ' planned capacity usage'" />
        <div class="machine-metrics">
          <div v-for="[name, value] in [['Planned', item.used], ['Remaining', item.remaining], ['Overtime', item.overtime]]" :key="name">
            <strong>{{ fmt(value) }} min</strong><span class="secondary-text">{{ name }}</span>
          </div>
        </div>
      </div>
      <div class="table-wrap">
        <table :aria-label="'Capacity projection for ' + item.station">
          <thead><tr><th scope="col">Working day</th><th scope="col">Capacity</th><th scope="col">Basis</th></tr></thead>
          <tbody>
            <tr v-for="point in item.projections" :key="point.day">
              <td>{{ labelDay(point.day) }}</td>
              <td class="number">{{ point.minutes === null ? "Unknown" : fmt(point.minutes) + " min" }}</td>
              <td>{{ basis[point.basis] ?? "—" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
  </div>
</template>
