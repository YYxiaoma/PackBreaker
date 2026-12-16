<script setup lang="ts">
import { computed } from 'vue';
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Circle,
  EyeOff,
  Sparkles,
} from '@lucide/vue';

import { isChecklistVisible } from '../onboarding';
import { useOnboardingStore } from '../stores/onboarding';

const emit = defineEmits<{ navigate: [route: string] }>();

const onboarding = useOnboardingStore();
const checklist = computed(() => onboarding.checklist);
const collapsed = computed(() => onboarding.preferences?.checklist_collapsed ?? false);
const visible = computed(() => isChecklistVisible(checklist.value, onboarding.preferences));
const allCompleted = computed(() => Boolean(checklist.value?.all_completed));
const completedCount = computed(() => checklist.value?.completed_count ?? 0);
const totalCount = computed(() => checklist.value?.total_count ?? 0);
const progressPercent = computed(() =>
  totalCount.value > 0 ? Math.round((completedCount.value / totalCount.value) * 100) : 0,
);

function go(route: string): void {
  emit('navigate', route);
}

function toggleCollapsed(): void {
  void onboarding.updatePreferences({ checklist_collapsed: !collapsed.value });
}

function hideChecklist(): void {
  if (!allCompleted.value) return;
  void onboarding.updatePreferences({ checklist_hidden: true });
}
</script>

<template>
  <section
    v-if="visible && checklist"
    class="onboarding-card"
    data-tour="getting-started"
    aria-label="快速上手"
  >
    <header class="onboarding-head">
      <div class="onboarding-heading">
        <span class="onboarding-icon" aria-hidden="true"><Sparkles :size="19" /></span>
        <div>
          <h2>快速上手</h2>
          <p v-if="allCompleted">全部完成。之后可从侧栏随时进入各功能页，也可以重播新手引导。</p>
          <p v-else>
            已完成 {{ completedCount }}/{{ totalCount }}
            项，按推荐顺序完成首次配置，进度会自动更新。
          </p>
        </div>
      </div>
      <div class="onboarding-tools">
        <div
          class="onboarding-progress"
          role="progressbar"
          aria-label="上手清单完成进度"
          aria-valuemin="0"
          :aria-valuemax="totalCount"
          :aria-valuenow="completedCount"
        >
          <span :style="{ width: `${progressPercent}%` }"></span>
        </div>
        <span class="onboarding-count">{{ completedCount }}/{{ totalCount }}</span>
        <button
          type="button"
          class="onboarding-toggle"
          :aria-expanded="!collapsed"
          :disabled="onboarding.saving"
          @click="toggleCollapsed"
        >
          <component :is="collapsed ? ChevronDown : ChevronUp" :size="15" />
          {{ collapsed ? '展开' : '收起' }}
        </button>
      </div>
    </header>

    <ol v-if="!collapsed" class="onboarding-items">
      <li
        v-for="item in checklist.items"
        :key="item.key"
        :class="['onboarding-item', { completed: item.completed }]"
      >
        <button type="button" class="onboarding-item-main" @click="go(item.route)">
          <component
            :is="item.completed ? CheckCircle2 : Circle"
            :size="20"
            class="onboarding-check"
            aria-hidden="true"
          />
          <span class="onboarding-item-copy">
            <strong>
              {{ item.title }}
              <em v-if="item.optional">可选</em>
              <span class="onboarding-visually-hidden">{{
                item.completed ? '（已完成）' : '（未完成）'
              }}</span>
            </strong>
            <small>{{ item.hint }}</small>
          </span>
          <ArrowRight :size="16" class="onboarding-arrow" aria-hidden="true" />
        </button>
      </li>
    </ol>

    <footer v-if="!collapsed && allCompleted" class="onboarding-foot">
      <span>清单依据真实配置与任务记录自动打勾，无需手动标记。</span>
      <el-button text size="small" :loading="onboarding.saving" @click="hideChecklist">
        <EyeOff :size="14" />隐藏清单
      </el-button>
    </footer>
  </section>
</template>

<style scoped>
.onboarding-card {
  display: grid;
  gap: 14px;
  min-width: 0;
  padding: 18px 20px;
  border: 1px solid color-mix(in srgb, var(--blue) 24%, var(--line));
  border-radius: 14px;
  background: linear-gradient(
    135deg,
    color-mix(in srgb, var(--blue) 7%, var(--surface)),
    var(--surface) 56%
  );
  box-shadow: 0 6px 22px rgba(33, 83, 158, 0.055);
  color: var(--ink);
}
.onboarding-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
}
.onboarding-heading {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.onboarding-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  flex-shrink: 0;
  border-radius: 10px;
  background: color-mix(in srgb, var(--blue) 13%, transparent);
  color: var(--blue);
}
.onboarding-heading h2 {
  margin: 0 0 4px;
  font-size: 16px;
  font-weight: 700;
  line-height: 1.3;
}
.onboarding-heading p {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.5;
}
.onboarding-tools {
  display: flex;
  align-items: center;
  gap: 10px;
}
.onboarding-progress {
  width: 96px;
  height: 6px;
  overflow: hidden;
  border-radius: 999px;
  background: color-mix(in srgb, var(--blue) 12%, var(--line));
}
.onboarding-progress span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--blue);
  transition: width 0.25s ease;
}
.onboarding-count {
  min-width: 30px;
  color: var(--muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  text-align: right;
}
.onboarding-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}
.onboarding-toggle:hover:not(:disabled) {
  background: color-mix(in srgb, var(--blue) 9%, transparent);
  color: var(--blue);
}
.onboarding-toggle:disabled {
  cursor: wait;
  opacity: 0.6;
}
.onboarding-items {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(255px, 1fr));
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.onboarding-item {
  min-width: 0;
}
.onboarding-item-main {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  height: 100%;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface) 82%, transparent);
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    border-color 0.18s ease,
    background 0.18s ease;
}
.onboarding-item-main:hover {
  border-color: color-mix(in srgb, var(--blue) 45%, var(--line));
  background: var(--surface);
}
.onboarding-check {
  flex-shrink: 0;
  margin-top: 1px;
  color: var(--muted);
}
.onboarding-item.completed .onboarding-check {
  color: var(--el-color-success);
}
.onboarding-item-copy {
  display: grid;
  gap: 3px;
  flex: 1;
  min-width: 0;
}
.onboarding-item-copy strong {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}
.onboarding-item-copy em {
  padding: 1px 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--blue) 12%, transparent);
  color: var(--blue);
  font-size: 11px;
  font-style: normal;
  font-weight: 500;
}
.onboarding-item-copy small {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}
.onboarding-arrow {
  flex-shrink: 0;
  margin-top: 2px;
  color: var(--muted);
  opacity: 0.7;
}
.onboarding-item-main:hover .onboarding-arrow {
  color: var(--blue);
  opacity: 1;
}
.onboarding-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  color: var(--muted);
  font-size: 12px;
}
.onboarding-foot .el-button {
  color: var(--muted);
}
.onboarding-visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
  border: 0;
}
@media (max-width: 640px) {
  .onboarding-card {
    padding: 16px;
  }
  .onboarding-progress {
    width: 68px;
  }
}
</style>
