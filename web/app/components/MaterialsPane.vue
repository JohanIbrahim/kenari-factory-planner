<script setup lang="ts">
import { computed, nextTick, ref, watchEffect } from "vue";
import { prefs } from "~/composables/usePlanner";
import { fmt, labelDay } from "~/utils/format";

const props = defineProps<{ workspace: any }>();
const items = computed(() => props.workspace.materials as any[]);

const metrics = computed<Array<[string, number, string?]>>(() => [
  ["Materials with firm shortages", items.value.filter((item) => item.first_firm_shortage != null).length, "attention"],
  ["Open purchase orders", items.value.reduce((total, item) => total + item.receipts.length, 0)],
  ["Proposed purchases", items.value.reduce((total, item) => total + item.buys.length, 0)],
]);

const filtered = computed(() => {
  const query = prefs.materialSearch.trim().toLowerCase();
  return items.value.filter((item) => (!prefs.shortageOnly || item.first_firm_shortage !== null)
    && `${item.id} ${item.name}`.toLowerCase().includes(query));
});
const selected = computed(() => filtered.value.find((item) => item.id === prefs.material) || filtered.value[0]);
watchEffect(() => { prefs.material = selected.value?.id || ""; });

const list = ref<HTMLElement | null>(null);
async function choose(id: string) {
  prefs.material = id;
  await nextTick();
  (list.value?.querySelector('button[aria-pressed="true"]') as HTMLButtonElement | null)?.focus();
}
</script>

<template>
  <MetricGrid :entries="metrics" />
  <div class="grid">
    <UiPanel title="Material ledger" subtitle="Shortages reflect projected coverage with this draft.">
      <template #head>
        <div class="filters">
          <input id="material-search" v-model="prefs.materialSearch" type="search"
                 placeholder="Search materials" aria-label="Search materials">
          <label class="filter-label"><input v-model="prefs.shortageOnly" type="checkbox"> Firm shortages</label>
        </div>
      </template>
      <div ref="list" class="table-wrap catalog-wrap">
        <table aria-label="Material inventory">
          <thead><tr><th scope="col">Material</th><th scope="col">On hand</th><th scope="col">Firm backlog from</th></tr></thead>
          <tbody>
            <tr v-for="item in filtered" :key="item.id" :aria-selected="item === selected ? 'true' : undefined">
              <td>
                <div>
                  <button type="button" class="row-select" :aria-pressed="String(item === selected)"
                          @click="choose(item.id)">{{ item.id }}</button>
                  <span class="secondary-text">{{ item.name }}</span>
                </div>
              </td>
              <td class="number">{{ fmt(item.stock) }}</td>
              <td>
                <UiBadge v-if="item.first_firm_shortage !== null" :text="labelDay(item.first_firm_shortage)" tone="danger" />
                <UiBadge v-else-if="item.first_firm_shortage_without_buys" text="Covered by buys" tone="positive" />
                <template v-else>—</template>
              </td>
            </tr>
            <tr v-if="!filtered.length"><td class="empty" colspan="3">No materials match the filters.</td></tr>
          </tbody>
        </table>
      </div>
    </UiPanel>
    <div>
      <MaterialDetail v-if="selected" :key="selected.id" :material="selected" :calendar="workspace.calendar" />
      <p v-else class="empty">Choose a material to inspect its inventory.</p>
    </div>
  </div>
</template>
