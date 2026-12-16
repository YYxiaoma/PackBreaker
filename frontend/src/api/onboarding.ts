import { apiClient } from './client';
import type { components } from './generated/schema';

export type OnboardingState = components['schemas']['OnboardingStateResponse'];
export type OnboardingChecklistItem = components['schemas']['OnboardingChecklistItemResponse'];
export type OnboardingPreferencesUpdate =
  components['schemas']['OnboardingPreferencesUpdateRequest'];

export async function getOnboardingState(): Promise<OnboardingState> {
  const response = await apiClient.get<OnboardingState>('/onboarding');
  return response.data;
}

export async function updateOnboardingPreferences(
  payload: OnboardingPreferencesUpdate,
): Promise<OnboardingState> {
  const response = await apiClient.put<OnboardingState>('/onboarding/preferences', payload);
  return response.data;
}
