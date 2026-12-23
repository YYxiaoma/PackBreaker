import { apiClient } from './client';

export type PublishTaskType =
  | 'ONE_SEED_MULTI_SITE'
  | 'LOCAL_MEDIA_MULTI_SITE'
  | 'MULTI_SEED_ONE_SITE';

export type PublishSourceKind =
  | 'SEEDING_TORRENT'
  | 'PUBLISHED_SEED'
  | 'SITE_TORRENT'
  | 'LOCAL_MEDIA';

export interface PublishSourceSummary {
  id: string;
  name: string;
  source_kind: PublishSourceKind;
  data_state: string;
  error_code: string | null;
  error_detail: string | null;
  torrent_build_state: string;
  torrent_build_progress: Record<string, unknown>;
  local_ready: boolean;
}

export interface PublishTaskItemSummary {
  id: string;
  source_id: string;
  target_site_id: string;
  target_site_name: string;
  status: string;
  reason_code: string | null;
  error_message: string | null;
  remote_url: string | null;
  seed_hash: string | null;
  queue_state: string | null;
  attempts: number;
}

export interface PublishTaskSummary {
  id: string;
  type: PublishTaskType;
  title: string;
  status: string;
  raw_status: string;
  locked: boolean;
  source_count: number;
  target_sites: string[];
  target_site_ids: string[];
  published: number;
  failed: number;
  total_items: number;
  status_counts: Record<string, number>;
  created_at: string;
  updated_at: string;
  sources: PublishSourceSummary[];
  items?: PublishTaskItemSummary[];
}

export interface PublishTaskListResponse {
  items: PublishTaskSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface PublishPrecheck {
  id: string;
  kind: string;
  status: string;
  code: string;
  message: string;
  evidence: Record<string, unknown>;
}

export interface PublishItemDetail {
  id: string;
  task_id: string;
  source_id: string;
  target_site_id: string;
  target_site_name: string;
  target_site_code: string;
  status: string;
  reason_code: string | null;
  error_message: string | null;
  source_revision: number;
  override_fields: Record<string, unknown>;
  derived_snapshot: Record<string, unknown>;
  remote_url: string | null;
  remote_torrent_id: string | null;
  downloader_id: string | null;
  seed_hash: string | null;
  seed_path: string | null;
  submitted_at: string | null;
  seeded_at: string | null;
  prechecks: PublishPrecheck[];
  queue_state: string | null;
  attempts: number;
}

export interface PublishAiChange {
  before: unknown;
  after: unknown;
  reason: string;
  status: string;
}

export interface PublishScreenshot {
  id: string;
  ordinal: number;
  file_path: string;
  bytes: number;
  width: number | null;
  height: number | null;
  selected: boolean;
  warning: string | null;
  url: string;
}

export interface PublishDraft {
  source_id: string;
  revision: number;
  fields: Record<string, unknown>;
  ai_changes: Record<string, PublishAiChange>;
  screenshots: PublishScreenshot[];
  updated_at: string | null;
}

export interface PublishAiReview {
  id: string;
  status: string;
  summary: string;
  changes: Array<Record<string, unknown>>;
  warnings: string[];
  model: string;
  draft_revision: number;
  created_at: string;
}

export interface PublishSourceDetail {
  source: {
    id: string;
    task_id: string;
    task_type: PublishTaskType;
    ordinal: number;
    source_kind: PublishSourceKind;
    source_site_id: string | null;
    source_infohash: string | null;
    working_infohash: string | null;
    name: string;
    total_size: number;
    data_state: string;
    error_code: string | null;
    error_detail: string | null;
    local_root: string | null;
    local_evidence: Record<string, unknown>;
    torrent_build_state: string;
    torrent_build_progress: Record<string, unknown>;
    updated_at?: string;
  };
  task: {
    id: string;
    type: PublishTaskType;
    title: string;
    status: string;
    locked: boolean;
  } | null;
  draft: PublishDraft;
  ai_reviews: PublishAiReview[];
  items: PublishItemDetail[];
}

export interface PublishQueueRecord {
  entry_id: string;
  item_id: string;
  source_id: string;
  seed_title: string;
  target_site_id: string;
  target_site_name: string;
  item_status: string;
  state: string;
  attempts: number;
  scheduled_at: string;
  started_at: string | null;
  finished_at: string | null;
  remote_url: string | null;
  seed_hash: string | null;
  seed_path: string | null;
  error_code: string | null;
  error_message: string | null;
  can_retry: boolean;
  can_reconcile: boolean;
  can_re_add_seed: boolean;
  can_resolve_manual: boolean;
  can_cancel: boolean;
  journals: Array<{
    action: string;
    result: string;
    summary: string;
    at: string;
    remote_ref: string | null;
  }>;
}

export interface PublishQueueResponse {
  task_id: string;
  task_title: string;
  counts: {
    success: number;
    existing: number;
    failed: number;
    queued: number;
    publishing: number;
    needs_manual: number;
  };
  records: PublishQueueRecord[];
}

export interface PublishCatalogItem {
  site_id: string;
  name: string;
  base_url: string;
  site_type: string;
  site_code: string | null;
  profile_name: string | null;
  platform: string | null;
  adapter_ready: boolean;
  live_verified: boolean;
  enabled: boolean;
  info_source_tag: string | null;
}

export interface PublishCatalogResponse {
  items: PublishCatalogItem[];
  catalog: Array<{
    code: string;
    display_name: string;
    base_url: string;
    platform: string;
    adapter_ready: boolean;
    live_verified: boolean;
    info_source_tag: string | null;
  }>;
}

export interface PublishPtGenNodeConfig {
  id: string;
  enabled: boolean;
}

export interface PublishPtGenCustomNode {
  id: string;
  name: string;
  url_template: string;
  token: string;
  enabled: boolean;
  method: string;
}

export interface PublishMetadataSettings {
  timeout_seconds: number;
  max_retries: number;
  tokens: Record<string, string>;
  nodes: PublishPtGenNodeConfig[];
  custom_nodes: PublishPtGenCustomNode[];
  ptgen_url: string;
}

export interface PublishPtGenNodeMeta {
  id: string;
  name: string;
  description: string;
  need_token: boolean;
  token_key: string;
  default_enabled: boolean;
  douban_only: boolean;
  quota_per_minute: number;
  quota_per_day: number;
}

export interface PublishPtGenTestResult {
  id: string;
  name: string;
  description: string;
  need_token: boolean;
  enabled: boolean;
  status: 'success' | 'failed' | 'skipped' | string;
  url: string;
  http_status: number;
  method: string;
  elapsed_ms: number;
  error: string;
  response_preview: string;
  format_length: number;
  poster_url: string;
  intro_preview: string;
  imdb: string;
  douban: string;
  tmdb: string;
}

export interface PublishPtGenTestResponse {
  douban_id: string;
  results: PublishPtGenTestResult[];
  success_count: number;
  total_count: number;
}

export interface PublishSettingsPayload {
  version: number;
  data: {
    screenshots: {
      default_count: number;
      filter_black_frames: boolean;
      hdr_tonemap: string;
      concurrency: number;
      asset_retention_days: number;
    };
    metadata: PublishMetadataSettings;
    image_host: {
      provider: string;
      pixhost_domain: string;
      endpoint: string;
      field_name: string;
      response_path: string;
      auth_header: string;
      auth_token: string;
      timeout_seconds: number;
      max_retries: number;
      block_publish_on_failure: boolean;
    };
    prechecks: {
      dupe_enabled: boolean;
      dupe_size_tolerance_mb: number;
      transfer_check_enabled: boolean;
    };
    ai: { enabled: boolean; model: string; timeout_seconds: number };
    queue: {
      wave_interval_minutes: number;
      max_sites_per_wave: number;
      site_concurrency: number;
      max_submit_retries: number;
    };
    seeding: {
      auto_seed: boolean;
      default_downloader_id: string | null;
      verify_mode: string;
      retry_intervals_minutes: number[];
    };
    retention: { record_days: number; journal_days: number };
  };
}

export interface PublishCandidate {
  kind: string;
  infohash: string;
  name: string;
  size_bytes: number;
  downloader_id?: string | null;
  downloader_name?: string | null;
  save_path?: string | null;
  seed_path?: string | null;
  source_site_id?: string | null;
  site_id?: string | null;
  site_name?: string | null;
  site_key?: string | null;
  torrent_id?: string | null;
  url?: string | null;
  published_sites: string[];
  published_site_names?: string[];
  local_ready: boolean | null;
}

export interface PublishItemDerived {
  item_id: string;
  source_id: string;
  source_revision: number;
  current_draft_revision: number;
  target_site_id: string;
  target_site_name: string;
  target_site_code: string;
  status: string;
  base_fields: Record<string, unknown>;
  override_fields: Record<string, unknown>;
  override_active: boolean;
  effective_fields: Record<string, unknown>;
  derived: {
    title: string;
    subtitle: string;
    category: string;
    resolution: string;
    medium: string;
    description: string;
    statement: string;
    media_info: string;
    tags: unknown;
    description_format: string;
    screenshot_min: number;
    screenshot_max: number;
    title_max_length: number;
    selected_screenshot_count: number;
    standardized: Record<string, unknown>;
    form_fields: Record<string, string>;
    form_field_count: number;
    rejection: string | null;
  };
  prechecks: PublishPrecheck[];
}

export interface PublishCapabilities {
  media: {
    ffmpeg: string | null;
    ffprobe: string | null;
    mediainfo: string | null;
    zscale: boolean;
    libplacebo: boolean;
    ready: boolean;
  };
  image_host: {
    provider: string;
    pixhost_domain: string;
    endpoint_configured?: boolean;
    auth_configured?: boolean;
  };
  prechecks?: {
    dupe_enabled: boolean;
    transfer_check_enabled: boolean;
    dupe_size_tolerance_mb: number;
  };
  ptgen: {
    configured: boolean;
    enabled_nodes?: Array<{ id: string; name: string; ready: boolean; reason: string }>;
  };
  ai: { configured: boolean; revise_enabled: boolean };
}

export interface LocalInspectResult {
  exists: boolean;
  path: string;
  is_directory?: boolean;
  file_count?: number;
  total_bytes?: number;
  primary_video?: string | null;
  ignored_samples?: string[];
  existing_torrents?: string[];
  title_guess?: string;
  message?: string;
}

export async function listPublishTasks(params: {
  type?: string;
  status?: string;
  query?: string;
  page?: number;
  page_size?: number;
}): Promise<PublishTaskListResponse> {
  const response = await apiClient.get<PublishTaskListResponse>('/publish/tasks', { params });
  return response.data;
}

export async function getPublishTask(id: string): Promise<PublishTaskSummary> {
  const response = await apiClient.get<PublishTaskSummary>(
    `/publish/tasks/${encodeURIComponent(id)}`,
  );
  return response.data;
}

export async function createPublishTask(payload: {
  type: PublishTaskType;
  target_site_ids: string[];
  sources: Array<Record<string, unknown>>;
  title?: string;
}): Promise<PublishTaskSummary> {
  const response = await apiClient.post<PublishTaskSummary>('/publish/tasks', payload);
  return response.data;
}

export async function deletePublishTask(id: string, purgeAssets = false): Promise<void> {
  await apiClient.delete(`/publish/tasks/${encodeURIComponent(id)}`, {
    params: { purge_assets: purgeAssets },
  });
}

export async function getPublishQueue(taskId: string): Promise<PublishQueueResponse> {
  const response = await apiClient.get<PublishQueueResponse>(
    `/publish/tasks/${encodeURIComponent(taskId)}/queue`,
  );
  return response.data;
}

export interface PublishItemActionResult {
  item_id: string;
  result?: string;
  status?: string;
  message?: string;
  action?: string;
  remote_url?: string;
  reason_code?: string | null;
  seed_hash?: string | null;
  seed_path?: string | null;
}

export async function retryPublishItem(itemId: string): Promise<PublishItemActionResult> {
  const response = await apiClient.post<PublishItemActionResult>(
    `/publish/items/${encodeURIComponent(itemId)}/retry`,
  );
  return response.data;
}

export async function reAddSeed(itemId: string): Promise<PublishItemActionResult> {
  const response = await apiClient.post<PublishItemActionResult>(
    `/publish/items/${encodeURIComponent(itemId)}/re-add-seed`,
  );
  return response.data;
}

export async function reconcilePublishItem(itemId: string): Promise<PublishItemActionResult> {
  const response = await apiClient.post<PublishItemActionResult>(
    `/publish/items/${encodeURIComponent(itemId)}/reconcile`,
  );
  return response.data;
}

export async function resolveManualPublishItem(
  itemId: string,
  action: 'auto' | 'reconcile' | 're_add_seed' | 'retry' = 'auto',
): Promise<PublishItemActionResult> {
  const response = await apiClient.post<PublishItemActionResult>(
    `/publish/items/${encodeURIComponent(itemId)}/resolve-manual`,
    { action },
  );
  return response.data;
}

export async function cancelQueueEntry(entryId: string): Promise<void> {
  await apiClient.post(`/publish/queue/${encodeURIComponent(entryId)}/cancel`);
}

export async function reviewPublishItem(
  itemId: string,
  payload: {
    decision: 'APPROVE' | 'REJECT' | 'CANCEL';
    mode?: 'NOW' | 'QUEUE';
    downloader_id?: string | null;
    reason?: string;
    skip_dupe?: boolean;
  },
): Promise<{ items: string[] }> {
  const response = await apiClient.post<{ items: string[] }>(
    `/publish/items/${encodeURIComponent(itemId)}/review`,
    payload,
  );
  return response.data;
}

export async function approvePublishTask(
  taskId: string,
  payload: {
    item_ids?: string[];
    mode?: 'NOW' | 'QUEUE';
    downloader_id?: string | null;
    skip_dupe?: boolean;
  },
): Promise<{ items: string[] }> {
  const response = await apiClient.post<{ items: string[] }>(
    `/publish/tasks/${encodeURIComponent(taskId)}/approve`,
    payload,
  );
  return response.data;
}

export async function getPublishSource(sourceId: string): Promise<PublishSourceDetail> {
  const response = await apiClient.get<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}`,
  );
  return response.data;
}

export async function patchPublishDraft(
  sourceId: string,
  revision: number,
  fields: Record<string, unknown>,
): Promise<PublishDraft> {
  const response = await apiClient.patch<PublishDraft>(
    `/publish/sources/${encodeURIComponent(sourceId)}/draft`,
    { fields },
    { params: { if_match: `"${revision}"` } },
  );
  return response.data;
}

export async function rerunPublishPrecheck(sourceId: string): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/precheck`,
  );
  return response.data;
}

export async function regeneratePublishScreenshots(
  sourceId: string,
  revision: number,
): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/screenshots/regenerate`,
    { revision },
  );
  return response.data;
}

export async function pausePublishBuild(sourceId: string): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/build/pause`,
  );
  return response.data;
}

export async function resumePublishBuild(sourceId: string): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/build/resume`,
  );
  return response.data;
}

export async function cancelPublishBuild(sourceId: string): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/build/cancel`,
  );
  return response.data;
}

export async function rerunPublishAiRevise(sourceId: string): Promise<void> {
  await apiClient.post(`/publish/sources/${encodeURIComponent(sourceId)}/ai-revise`);
}

export async function revertPublishAiField(
  sourceId: string,
  reviewId: string,
  field?: string,
): Promise<PublishSourceDetail> {
  const response = await apiClient.post<PublishSourceDetail>(
    `/publish/sources/${encodeURIComponent(sourceId)}/ai-revise/${encodeURIComponent(reviewId)}/revert`,
    null,
    { params: field ? { field } : {} },
  );
  return response.data;
}

export async function listPublishCandidates(
  kind: 'seeding' | 'published' | 'site',
  query?: string,
  siteId?: string,
): Promise<PublishCandidate[]> {
  const response = await apiClient.get<{ items: PublishCandidate[] }>(
    '/publish/sources/candidates',
    { params: { kind, query, site_id: siteId } },
  );
  return response.data.items;
}

export async function getPublishItemDerived(itemId: string): Promise<PublishItemDerived> {
  const response = await apiClient.get<PublishItemDerived>(
    `/publish/items/${encodeURIComponent(itemId)}/derived`,
  );
  return response.data;
}

export async function savePublishItemOverride(
  itemId: string,
  fields: Record<string, unknown>,
  revision?: number,
): Promise<PublishItemDerived> {
  const response = await apiClient.put<PublishItemDerived>(
    `/publish/items/${encodeURIComponent(itemId)}/override`,
    { fields, revision },
  );
  return response.data;
}

export async function inspectLocalPath(path: string): Promise<LocalInspectResult> {
  const response = await apiClient.post<LocalInspectResult>('/publish/sources/inspect-local', {
    path,
  });
  return response.data;
}

export async function getPublishCatalog(): Promise<PublishCatalogResponse> {
  const response = await apiClient.get<PublishCatalogResponse>('/publish/catalog');
  return response.data;
}

export async function getPublishSettings(): Promise<PublishSettingsPayload> {
  const response = await apiClient.get<PublishSettingsPayload>('/publish/settings');
  return response.data;
}

export async function savePublishSettings(
  data: PublishSettingsPayload['data'],
  version: number,
): Promise<PublishSettingsPayload> {
  const response = await apiClient.put<PublishSettingsPayload>('/publish/settings', {
    version,
    data,
  });
  return response.data;
}

export async function getPublishPtGenNodes(): Promise<{ items: PublishPtGenNodeMeta[] }> {
  const response = await apiClient.get<{ items: PublishPtGenNodeMeta[] }>('/publish/ptgen/nodes');
  return response.data;
}

export async function testPublishPtGen(doubanId: string): Promise<PublishPtGenTestResponse> {
  const response = await apiClient.post<PublishPtGenTestResponse>('/publish/ptgen/test', {
    douban_id: doubanId,
  });
  return response.data;
}

export async function refreshPublishMetadata(
  sourceId: string,
  ifMatch: number,
): Promise<{ ok: boolean; status: string; message: string; revision: number }> {
  const response = await apiClient.post<{
    ok: boolean;
    status: string;
    message: string;
    revision: number;
  }>(`/publish/sources/${encodeURIComponent(sourceId)}/refresh-metadata`, undefined, {
    params: { if_match: `"${ifMatch}"` },
  });
  return response.data;
}

export async function testPublishImageHost(): Promise<{
  ok: boolean;
  message: string;
  url?: string;
}> {
  const response = await apiClient.post<{ ok: boolean; message: string; url?: string }>(
    '/publish/settings/image-host/test',
  );
  return response.data;
}

export async function getPublishCapabilities(): Promise<PublishCapabilities> {
  const response = await apiClient.get<PublishCapabilities>('/publish/capabilities');
  return response.data;
}

export async function getPublishStats(siteId?: string): Promise<{
  total_success: number;
  total_existing?: number;
  total_failed: number;
  sites: Array<{
    site_id: string;
    site_name: string;
    success: number;
    existing: number;
    failed: number;
    last_submitted_at: string | null;
  }>;
  todo?: {
    pending_review: number;
    needs_manual: number;
    publishing: number;
    failed_today: number;
  };
}> {
  const response = await apiClient.get('/publish/stats', {
    params: siteId ? { site_id: siteId } : {},
  });
  return response.data as never;
}

export function sourceAssetUrl(screenshot: { url: string }): string {
  return screenshot.url;
}
