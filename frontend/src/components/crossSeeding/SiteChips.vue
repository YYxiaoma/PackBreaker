<script setup lang="ts">
import { computed } from 'vue';

const props = defineProps<{
  sites: string[];
  max?: number;
}>();

const limit = computed(() => props.max ?? 2);
const visible = computed(() => props.sites.slice(0, limit.value));
const hidden = computed(() => Math.max(0, props.sites.length - limit.value));
</script>

<template>
  <span v-if="!sites.length" class="muted">—</span>
  <span v-else class="site-chips">
    <span v-for="item in visible" :key="item" class="site-chip" :title="item">{{ item }}</span>
    <el-popover
      v-if="hidden > 0"
      placement="top"
      trigger="click"
      :width="240"
      :persistent="false"
      popper-class="site-chips-popper"
    >
      <template #reference>
        <button type="button" class="site-chip site-chip-more" :title="sites.join('、')">
          +{{ hidden }}
        </button>
      </template>
      <div class="site-popover">
        <span v-for="item in sites" :key="item" class="site-chip">{{ item }}</span>
      </div>
    </el-popover>
  </span>
</template>

<style scoped>
.site-chips {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  max-width: 100%;
  overflow: visible;
}
.site-chip {
  display: inline-block;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 56px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eef0f3;
  color: #4b5563;
  font-size: 11px;
  line-height: 16px;
  cursor: default;
}
.site-chip-more {
  flex: 0 0 auto;
  border: 0;
  background: #e2e5ea;
  cursor: pointer;
}
.site-popover {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.muted {
  color: var(--muted);
}
</style>
