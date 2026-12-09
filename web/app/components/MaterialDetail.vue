<script setup lang="ts">
import { computed, nextTick, ref, watch, watchEffect } from "vue";
import { prefs } from "~/composables/usePlanner";
import { fmt, labelDay, money } from "~/utils/format";

const props = defineProps<{ material: any; calendar: Record<string, string> }>();

const measures: Array<[string, string]> = [
  ["Opening stock", "opening_stock"], ["Receipts", "receipts"], ["Held", "held"],
  ["Firm demand", "firm_demand"], ["Forecast demand", "forecast_demand"],
  ["Firm backlog", "firm_shortage"], ["Forecast backlog", "forecast_shortage"], ["Closing stock", "closing_stock"],
];

const selectedDay = computed<number | null>(() => {
  const days = props.material.days as Array<{ day: number }>;
  if (days.some((part) => part.day === prefs.day)) return prefs.day;
  return props.material.first_firm_shortage ?? days[0]?.day ?? null;
});
watchEffect(() => { prefs.day = selectedDay.value; });

const dayIndex = computed(() => props.material.days.findIndex((part: any) => part.day === selectedDay.value) + 1);
const drivers = computed(() => props.material.drivers.filter((part: any) => part.day === selectedDay.value));

function receiptContext(receipt: any) {
  if (receipt.in_preview) return "Receipt confirmed in dry run";
  if (receipt.delay_fact_ids.length) return "Delay notice " + receipt.delay_fact_ids.join(", ");
  return receipt.overdue ? "Overdue estimate" : "Open purchase order";
}

// Keep the selected day in view, as the timeline is wider than the panel.
const timelineWrap = ref<HTMLElement | null>(null);
watch([dayIndex, () => props.material.id], async () => {
  await nextTick();
  requestAnimationFrame(() => {
    const header = timelineWrap.value?.querySelector("thead tr") as HTMLTableRowElement | null;
    const cell = header?.cells[dayIndex.value];
    if (cell && header && timelineWrap.value) {
      timelineWrap.value.scrollLeft = Math.max(0, cell.offsetLeft - header.cells[0]!.offsetWidth);
    }
  });
}, { immediate: true });
</script>

<template>
  <div class="stack">
    <UiPanel :title="material.id" :subtitle="material.name">
      <template #head>
        <select id="demand-day" aria-label="Demand driver day" :value="selectedDay"
                @change="prefs.day = Number(($event.target as HTMLSelectElement).value)">
          <option v-for="part in material.days" :key="part.day" :value="part.day" :title="calendar[part.day] || ''">
            {{ labelDay(part.day) }}
          </option>
        </select>
      </template>
      <div ref="timelineWrap" class="table-wrap timeline-wrap">
        <table class="timeline" :aria-label="'Daily inventory for ' + material.id">
          <thead>
            <tr>
              <th scope="col" :class="{ 'selected-day': dayIndex === 0 }">Inventory</th>
              <th v-for="(part, index) in material.days" :key="part.day" scope="col"
                  :class="{ 'selected-day': index + 1 === dayIndex }">{{ labelDay(part.day) }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="[name, key] in measures" :key="key">
              <th scope="row" :class="{ 'selected-day': dayIndex === 0 }">{{ name }}</th>
              <td v-for="(part, index) in material.days" :key="part.day"
                  :class="['number', { short: key.endsWith('_shortage') && part[key] > 0.000001,
                                       'selected-day': index + 1 === dayIndex }]">{{ fmt(part[key]) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
    <UiPanel title="Arrivals and proposed buys">
      <div class="table-wrap">
        <table :aria-label="'Arrivals for ' + material.id">
          <thead><tr><th scope="col">Source</th><th scope="col">Qty</th><th scope="col">Promised</th><th scope="col">Estimated</th></tr></thead>
          <tbody>
            <tr v-for="receipt in material.receipts" :key="receipt.id">
              <td><div class="value">{{ receipt.id }} · {{ receipt.supplier }}<span class="secondary-text">{{ receiptContext(receipt) }}</span></div></td>
              <td class="number">{{ fmt(receipt.qty) }}</td>
              <td>{{ labelDay(receipt.promised_day) }}</td>
              <td>{{ labelDay(receipt.estimated_day) }}</td>
            </tr>
            <tr v-for="(buy, index) in material.buys" :key="'buy-' + index">
              <td><div class="value">{{ buy.supplier }}<span class="secondary-text">{{ buy.expedite ? "Proposed expedite · " : "Proposed buy · " }}{{ money(buy.landed_cost) }}</span></div></td>
              <td class="number">{{ fmt(buy.qty) }}</td>
              <td>{{ labelDay(buy.promised_day) }}</td>
              <td>{{ labelDay(buy.estimated_day) }}</td>
            </tr>
            <tr v-if="!material.receipts.length && !material.buys.length">
              <td class="empty" colspan="4">No open arrivals or proposed purchases.</td>
            </tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
    <UiPanel title="Demand drivers">
      <div class="table-wrap">
        <table :aria-label="'Demand drivers for ' + material.id">
          <thead><tr><th scope="col">Order / Product</th><th scope="col">Consumes at</th><th scope="col">Units</th><th scope="col">Source</th></tr></thead>
          <tbody>
            <tr v-for="(part, index) in drivers" :key="index">
              <td>{{ part.order ? part.order + " · " + part.product : part.product }}</td>
              <td>{{ part.station ?? "—" }}</td>
              <td class="number">{{ fmt(part.qty) }}</td>
              <td>{{ part.order ? (part.planned ? "Planned run" : "Firm requirement") : "Forecast" }}</td>
            </tr>
            <tr v-if="!drivers.length"><td class="empty" colspan="4">No demand scheduled on {{ labelDay(selectedDay) }}.</td></tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
  </div>
</template>
