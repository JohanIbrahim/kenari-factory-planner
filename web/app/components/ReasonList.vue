<script setup lang="ts">
defineProps<{ items: string[]; empty: string }>();
</script>

<template>
  <p v-if="!items.length" class="empty">{{ empty }}</p>
  <div v-else class="panel-body">
    <ul class="reason-list">
      <li v-for="(item, index) in items" :key="index">{{ item }}</li>
    </ul>
  </div>
</template>
