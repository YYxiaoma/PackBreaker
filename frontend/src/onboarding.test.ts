import { describe, expect, it } from 'vitest';

import { TOUR_STEPS, buildTourSteps, filterAvailableSteps, isChecklistVisible } from './onboarding';

interface FakeRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

function fakeDocument(
  rects: Record<string, FakeRect | null>,
  viewport: { width: number; height: number } = { width: 1280, height: 800 },
): Document {
  return {
    defaultView: { innerWidth: viewport.width, innerHeight: viewport.height },
    querySelector: (selector: string) => {
      const rect = rects[selector];
      if (!rect) return null;
      return {
        getBoundingClientRect: () => ({
          ...rect,
          right: rect.left + rect.width,
          bottom: rect.top + rect.height,
        }),
      };
    },
  } as unknown as Document;
}

const VISIBLE_TARGETS: Record<string, FakeRect> = {
  '[data-tour="getting-started"]': { left: 220, top: 120, width: 900, height: 260 },
  '[data-tour="nav"]': { left: 0, top: 56, width: 220, height: 700 },
  '[data-tour="nav-config"]': { left: 10, top: 260, width: 200, height: 40 },
  '[data-tour="nav-tasks"]': { left: 10, top: 160, width: 200, height: 40 },
  '[data-tour="user-menu"]': { left: 1160, top: 8, width: 180, height: 44 },
};

describe('onboarding tour steps', () => {
  it('defines the approved eight-step order with unique keys', () => {
    expect(TOUR_STEPS.map((step) => step.key)).toEqual([
      'welcome',
      'checklist',
      'navigation',
      'config',
      'tasks',
      'publish',
      'publish-review',
      'account',
    ]);
    expect(new Set(TOUR_STEPS.map((step) => step.key)).size).toBe(TOUR_STEPS.length);
    expect(TOUR_STEPS[0].target).toBe('');
    expect(TOUR_STEPS.every((step) => step.title && step.description)).toBe(true);
  });

  it('keeps every step when all targets are visible', () => {
    expect(filterAvailableSteps(TOUR_STEPS, () => true)).toEqual(TOUR_STEPS);
  });

  it('drops steps whose target is hidden but keeps targetless steps', () => {
    const steps = filterAvailableSteps(TOUR_STEPS, (selector) => selector === '[data-tour="nav"]');
    expect(steps.map((step) => step.key)).toEqual([
      'welcome',
      'navigation',
      'publish',
      'publish-review',
    ]);
  });

  it('falls back to the welcome step when no target is visible', () => {
    const steps = filterAvailableSteps(TOUR_STEPS, () => false);
    expect(steps.map((step) => step.key)).toEqual(['welcome', 'publish', 'publish-review']);
  });

  it('builds all steps when every target exists inside the viewport', () => {
    const steps = buildTourSteps(fakeDocument(VISIBLE_TARGETS));
    expect(steps.map((step) => step.key)).toEqual(TOUR_STEPS.map((step) => step.key));
  });

  it('drops missing, zero-size, off-screen and below-fold targets in the DOM', () => {
    const steps = buildTourSteps(
      fakeDocument({
        '[data-tour="getting-started"]': VISIBLE_TARGETS['[data-tour="getting-started"]'],
        '[data-tour="nav"]': { left: -220, top: 56, width: 220, height: 700 },
        '[data-tour="nav-config"]': { left: 10, top: 260, width: 0, height: 40 },
        '[data-tour="nav-tasks"]': { left: 10, top: 160, width: 200, height: 40 },
        '[data-tour="user-menu"]': { left: 1160, top: 820, width: 180, height: 44 },
      }),
    );
    expect(steps.map((step) => step.key)).toEqual([
      'welcome',
      'checklist',
      'tasks',
      'publish',
      'publish-review',
    ]);
  });

  it('keeps only the welcome step when no DOM target is visible', () => {
    const steps = buildTourSteps(fakeDocument({ '[data-tour="nav"]': null }));
    expect(steps.map((step) => step.key)).toEqual(['welcome', 'publish', 'publish-review']);
  });
});

describe('onboarding checklist visibility', () => {
  const incomplete = { all_completed: false };
  const complete = { all_completed: true };

  it('hides the card when data is missing', () => {
    expect(isChecklistVisible(null, null)).toBe(false);
    expect(isChecklistVisible(null, { checklist_hidden: false })).toBe(false);
  });

  it('shows the card unless it was hidden after full completion', () => {
    expect(isChecklistVisible(incomplete, null)).toBe(true);
    expect(isChecklistVisible(complete, { checklist_hidden: false })).toBe(true);
    expect(isChecklistVisible(complete, { checklist_hidden: true })).toBe(false);
  });

  it('brings the card back when completed progress regresses after hiding', () => {
    expect(isChecklistVisible(incomplete, { checklist_hidden: true })).toBe(true);
  });
});
