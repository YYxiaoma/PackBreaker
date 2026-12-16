<script setup lang="ts">
import { computed, ref, watch } from 'vue';

import { buildTourSteps, type TourStepDefinition } from '../onboarding';

const props = defineProps<{ modelValue: boolean }>();
const emit = defineEmits<{
  'update:modelValue': [value: boolean];
  close: [];
}>();

const current = ref(0);
const steps = ref<TourStepDefinition[]>([]);

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
});

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return;
    current.value = 0;
    steps.value = buildTourSteps();
  },
  { immediate: true },
);

function skipTour(): void {
  visible.value = false;
  emit('close');
}
</script>

<template>
  <el-tour
    v-if="steps.length"
    v-model="visible"
    v-model:current="current"
    class="onboarding-tour"
    :gap="{ offset: 10, radius: 8 }"
    :z-index="4000"
    @close="emit('close')"
  >
    <el-tour-step
      v-for="(step, index) in steps"
      :key="step.key"
      :target="step.target || undefined"
      :title="step.title"
      :placement="step.placement ?? 'bottom'"
      :show-arrow="Boolean(step.target)"
      :prev-button-props="{ children: '上一步' }"
      :next-button-props="{ children: index === steps.length - 1 ? '完成' : '下一步' }"
    >
      <div class="onboarding-tour-body">
        <p>{{ step.description }}</p>
        <button
          v-if="index < steps.length - 1"
          type="button"
          class="onboarding-tour-skip"
          @click="skipTour"
        >
          跳过引导
        </button>
      </div>
    </el-tour-step>
  </el-tour>
</template>

<style>
.onboarding-tour .el-tour__content {
  width: min(380px, calc(100vw - 32px));
  border-radius: 12px;
}
.onboarding-tour .el-tour__title {
  font-size: 15px;
  font-weight: 600;
}
.onboarding-tour-body {
  display: grid;
  gap: 10px;
  line-height: 1.65;
}
.onboarding-tour-body p {
  margin: 0;
}
.onboarding-tour-skip {
  justify-self: start;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--el-color-primary);
  font-size: 12px;
  cursor: pointer;
}
.onboarding-tour-skip:hover {
  text-decoration: underline;
}
</style>
