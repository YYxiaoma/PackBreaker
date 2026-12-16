import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';

import type { OnboardingState } from '../api/onboarding';

const api = vi.hoisted(() => ({
  getOnboardingState: vi.fn<() => Promise<OnboardingState>>(),
  updateOnboardingPreferences:
    vi.fn<(payload: { tour_seen_version?: number }) => Promise<OnboardingState>>(),
}));

vi.mock('../api/onboarding', () => api);

import { useOnboardingStore } from './onboarding';

function state(overrides: Partial<OnboardingState> = {}): OnboardingState {
  return {
    generated_at: '2026-12-16T00:00:00Z',
    tour: { current_version: 1, seen_version: 0, should_auto_start: true },
    preferences: { checklist_collapsed: false, checklist_hidden: false },
    checklist: { items: [], completed_count: 0, total_count: 0, all_completed: false },
    ...overrides,
  };
}

describe('onboarding store', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    api.getOnboardingState.mockReset();
    api.updateOnboardingPreferences.mockReset();
  });

  it('keeps the latest load response when requests resolve out of order', async () => {
    let resolveFirst: (value: OnboardingState) => void = () => {};
    const first = new Promise<OnboardingState>((resolve) => {
      resolveFirst = resolve;
    });
    api.getOnboardingState
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce(
        state({ preferences: { checklist_collapsed: true, checklist_hidden: false } }),
      );
    const store = useOnboardingStore();

    const firstLoad = store.load();
    await store.load();
    resolveFirst(state());
    await firstLoad;

    expect(store.state?.preferences.checklist_collapsed).toBe(true);
    expect(store.loading).toBe(false);
  });

  it('records the current tour version only when the tour is unseen', async () => {
    const store = useOnboardingStore();
    store.state = state();
    api.updateOnboardingPreferences.mockResolvedValue(
      state({ tour: { current_version: 1, seen_version: 1, should_auto_start: false } }),
    );

    await store.markTourSeen();

    expect(api.updateOnboardingPreferences).toHaveBeenCalledTimes(1);
    expect(api.updateOnboardingPreferences).toHaveBeenCalledWith({ tour_seen_version: 1 });
    expect(store.state?.tour.should_auto_start).toBe(false);
  });

  it('does not write preferences when the tour was already seen or state is missing', async () => {
    const store = useOnboardingStore();
    await store.markTourSeen();
    expect(api.updateOnboardingPreferences).not.toHaveBeenCalled();

    store.state = state({
      tour: { current_version: 1, seen_version: 1, should_auto_start: false },
    });
    await store.markTourSeen();
    expect(api.updateOnboardingPreferences).not.toHaveBeenCalled();
  });

  it('clears state and closes the tour on reset', () => {
    const store = useOnboardingStore();
    store.state = state();
    store.openTour();

    store.reset();

    expect(store.state).toBeNull();
    expect(store.tourOpen).toBe(false);
    expect(store.loading).toBe(false);
  });
});
