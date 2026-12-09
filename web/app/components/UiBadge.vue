<script setup lang="ts">
withDefaults(defineProps<{ text: string; tone?: string }>(), { tone: "neutral" });
</script>

<template>
  <span :class="['badge', tone]">{{ text }}</span>
</template>
