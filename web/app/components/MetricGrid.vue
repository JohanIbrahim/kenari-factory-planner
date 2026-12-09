<script setup lang="ts">
import { fmt } from "~/utils/format";

defineProps<{ entries: Array<[string, number, string?]> }>();
</script>

<template>
  <div class="metric-grid">
    <div v-for="[label, value, tone] in entries" :key="label" :class="['metric', tone || '']">
      <strong>{{ fmt(value) }}</strong><span>{{ label }}</span>
    </div>
  </div>
</template>
