import { computed, ref } from 'vue';
import { defineStore } from 'pinia';

import { toApiProblem } from '../api/client';
import {
  getOnboardingState,
  updateOnboardingPreferences,
  type OnboardingPreferencesUpdate,
  type OnboardingState,
} from '../api/onboarding';

export const useOnboardingStore = defineStore('onboarding', () => {
  const state = ref<OnboardingState | null>(null);
  const loading = ref(false);
  const saving = ref(false);
  const error = ref('');
  const tourOpen = ref(false);
  let loadSequence = 0;

  const checklist = computed(() => state.value?.checklist ?? null);
  const preferences = computed(() => state.value?.preferences ?? null);
  const shouldAutoStart = computed(() => state.value?.tour.should_auto_start ?? false);

  async function load(): Promise<void> {
    const sequence = ++loadSequence;
    loading.value = true;
    try {
      const next = await getOnboardingState();
      if (sequence !== loadSequence) return;
      state.value = next;
      error.value = '';
    } catch (caught) {
      if (sequence !== loadSequence) return;
      error.value = toApiProblem(caught).message;
    } finally {
      if (sequence === loadSequence) loading.value = false;
    }
  }

  async function updatePreferences(patch: OnboardingPreferencesUpdate): Promise<void> {
    saving.value = true;
    try {
      const next = await updateOnboardingPreferences(patch);
      loadSequence += 1;
      loading.value = false;
      state.value = next;
      error.value = '';
    } catch (caught) {
      error.value = toApiProblem(caught).message;
    } finally {
      saving.value = false;
    }
  }

  async function markTourSeen(): Promise<void> {
    const tour = state.value?.tour;
    if (!tour || tour.seen_version >= tour.current_version) return;
    await updatePreferences({ tour_seen_version: tour.current_version });
  }

  function openTour(): void {
    tourOpen.value = true;
  }

  function closeTour(): void {
    tourOpen.value = false;
  }

  function reset(): void {
    loadSequence += 1;
    state.value = null;
    loading.value = false;
    saving.value = false;
    error.value = '';
    tourOpen.value = false;
  }

  return {
    state,
    loading,
    saving,
    error,
    tourOpen,
    checklist,
    preferences,
    shouldAutoStart,
    load,
    updatePreferences,
    markTourSeen,
    openTour,
    closeTour,
    reset,
  };
});
