import { apiClient } from './client';
import type { components } from './generated/schema';

export type CrossSeedSummary = components['schemas']['CrossSeedSummaryResponse'];
export type CrossSeedSource = components['schemas']['CrossSeedSourceResponse'];
export type CrossSeedTask = components['schemas']['CrossSeedTaskResponse'];
export type CrossSeedTaskList = components['schemas']['CrossSeedTaskListResponse'];
export type CrossSeedCandidate = components['schemas']['CrossSeedCandidateResponse'];
export type CrossSeedRun = components['schemas']['CrossSeedRunResponse'];
export type CrossSeedRunDetail = components['schemas']['CrossSeedRunDetailResponse'];
export type CrossSeedRunList = components['schemas']['CrossSeedRunListResponse'];
export type CrossSeedPreview = components['schemas']['CrossSeedPreviewResponse'];
export type CrossSeedExecute = components['schemas']['CrossSeedExecuteResponse'];
export type CrossSeedSettings = components['schemas']['CrossSeedSettingsResponse'];
export type CrossSeedScanJob = components['schemas']['CrossSeedScanJobResponse'];
export type CrossSeedBatch = components['schemas']['CrossSeedBatchResponse'];
export type CrossSeedBatchDetail = components['schemas']['CrossSeedBatchDetailResponse'];
export type CrossSeedBatchList = components['schemas']['CrossSeedBatchListResponse'];
export type CrossSeedBatchAccepted = components['schemas']['CrossSeedBatchAcceptedResponse'];
export type CrossSeedFacets = components['schemas']['CrossSeedFacetResponse'];
export type CrossSeedScopePreview = components['schemas']['CrossSeedScopePreviewResponse'];
export type CrossSeedBatchItem = components['schemas']['CrossSeedBatchItemResponse'];

const BASE = '/cross-seeding';

export async function getCrossSeedSummary(): Promise<CrossSeedSummary> {
  const response = await apiClient.get<CrossSeedSummary>(`${BASE}/summary`);
  return response.data;
}

export async function listCrossSeedSources(keyword = ''): Promise<CrossSeedSource[]> {
  const response = await apiClient.get<CrossSeedSource[]>(`${BASE}/sources`, {
    params: { keyword: keyword || undefined },
  });
  return response.data;
}

export async function scanCrossSeedSources(
  downloaderIds: string[] = [],
): Promise<CrossSeedScanJob> {
  const response = await apiClient.post<CrossSeedScanJob>(`${BASE}/sources/scan`, {
    downloader_ids: downloaderIds,
  });
  return response.data;
}

/** 过滤条件候选值：标签、分类、目录，直接读下载器当前列表。 */
export async function getCrossSeedFacets(downloaderIds: string[] = []): Promise<CrossSeedFacets> {
  const response = await apiClient.get<CrossSeedFacets>(`${BASE}/sources/facets`, {
    params: { downloader_ids: downloaderIds.length ? downloaderIds : undefined },
  });
  return response.data;
}

/** 按作用域试算：命中多少、被哪条规则挡掉多少、样例是什么。只读。 */
export async function previewCrossSeedScope(payload: {
  source_downloader_ids: string[];
  source_filters: CrossSeedFilterPayload;
}): Promise<CrossSeedScopePreview> {
  const response = await apiClient.post<CrossSeedScopePreview>(
    `${BASE}/tasks/scope-preview`,
    payload,
  );
  return response.data;
}

export async function getCrossSeedScan(scanId: string): Promise<CrossSeedScanJob> {
  const response = await apiClient.get<CrossSeedScanJob>(`${BASE}/sources/scan/${scanId}`);
  return response.data;
}

// 扫描要遍历下载器并逐条导出 .torrent，大库下远超请求超时，
// 所以后端只入队，这里轮询扫描任务直到终态。
export async function waitForCrossSeedScan(
  scanId: string,
  options: { intervalMs?: number; timeoutMs?: number } = {},
): Promise<CrossSeedScanJob | null> {
  const intervalMs = options.intervalMs ?? 2000;
  const deadline = Date.now() + (options.timeoutMs ?? 3 * 60_000);
  for (;;) {
    const job = await getCrossSeedScan(scanId);
    if (job.status === 'COMPLETED' || job.status === 'FAILED') return job;
    if (Date.now() + intervalMs > deadline) return null;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

export async function listCrossSeedTasks(
  params: {
    status?: string;
    targetSite?: string;
    keyword?: string;
    page?: number;
    pageSize?: number;
  } = {},
): Promise<CrossSeedTaskList> {
  const response = await apiClient.get<CrossSeedTaskList>(`${BASE}/tasks`, {
    params: {
      status: params.status || undefined,
      target_site: params.targetSite || undefined,
      keyword: params.keyword || undefined,
      page: params.page ?? 1,
      page_size: params.pageSize ?? 20,
    },
  });
  return response.data;
}

export interface CrossSeedFilterPayload {
  tags?: { mode: 'ANY' | 'ALL' | 'NONE'; values: string[] };
  categories?: { mode: 'INCLUDE' | 'EXCLUDE'; values: string[] };
  sites?: { mode: 'INCLUDE' | 'EXCLUDE'; values: string[] };
  paths?: { include: string[]; exclude: string[] };
  names?: { include: string[]; exclude: string[] };
  sizes?: { min_bytes: number | null; max_bytes: number | null };
  hashes?: string[];
}

export interface CrossSeedTaskInput {
  name: string;
  source_downloader_ids: string[];
  source_filters: CrossSeedFilterPayload;
  target_sites: string[];
  recall_strategy: 'AUTO' | 'PIECES_FIRST' | 'NAME_ONLY';
  max_sources_per_run: number;
  max_adds_per_run: number;
  max_name_search_per_run: number;
  skip_seeded_sites: boolean;
  only_new_since_last_run: boolean;
  schedule_mode: 'MANUAL' | 'CRON' | 'INTERVAL';
  cron_expression?: string | null;
  interval_minutes?: number | null;
  catch_up_mode?: 'NONE' | 'SINGLE' | 'PER_WINDOW';
  catch_up_max_windows?: number;
  catch_up_lookback_minutes?: number;
  dry_run: boolean;
  notify: boolean;
}

export async function createCrossSeedTask(payload: CrossSeedTaskInput): Promise<CrossSeedTask> {
  const response = await apiClient.post<CrossSeedTask>(`${BASE}/tasks`, payload);
  return response.data;
}

export async function updateCrossSeedTask(
  taskId: string,
  version: number,
  payload: Partial<CrossSeedTaskInput> & { status?: 'ENABLED' | 'PAUSED' },
): Promise<CrossSeedTask> {
  const response = await apiClient.put<CrossSeedTask>(`${BASE}/tasks/${taskId}`, payload, {
    headers: { 'If-Match': String(version) },
  });
  return response.data;
}

export async function deleteCrossSeedTask(
  taskId: string,
  version: number,
): Promise<{ deleted: boolean; id: string }> {
  const response = await apiClient.delete<{ deleted: boolean; id: string }>(
    `${BASE}/tasks/${taskId}`,
    { headers: { 'If-Match': String(version) } },
  );
  return response.data;
}

export async function runCrossSeedTaskNow(taskId: string): Promise<CrossSeedBatchAccepted> {
  const response = await apiClient.post<CrossSeedBatchAccepted>(`${BASE}/tasks/${taskId}/run`);
  return response.data;
}

export async function listCrossSeedBatches(
  params: { taskId?: string; result?: string; page?: number; pageSize?: number } = {},
): Promise<CrossSeedBatchList> {
  const response = await apiClient.get<CrossSeedBatchList>(`${BASE}/batches`, {
    params: {
      task_id: params.taskId || undefined,
      result: params.result || undefined,
      page: params.page ?? 1,
      page_size: params.pageSize ?? 20,
    },
  });
  return response.data;
}

export async function getCrossSeedBatch(
  batchId: string,
  itemLimit = 200,
): Promise<CrossSeedBatchDetail> {
  const response = await apiClient.get<CrossSeedBatchDetail>(`${BASE}/batches/${batchId}`, {
    params: { item_limit: itemLimit },
  });
  return response.data;
}

const TERMINAL_BATCH_STATUSES = new Set(['COMPLETED', 'FAILED', 'CANCELLED']);

/** 批次跨多个 tick 推进；轮询到终态再返回，超时返回 null（不是失败）。 */
export async function waitForCrossSeedBatch(
  batchId: string,
  options: { intervalMs?: number; timeoutMs?: number } = {},
): Promise<CrossSeedBatchDetail | null> {
  const intervalMs = options.intervalMs ?? 2000;
  const deadline = Date.now() + (options.timeoutMs ?? 5 * 60_000);
  for (;;) {
    const detail = await getCrossSeedBatch(batchId);
    if (TERMINAL_BATCH_STATUSES.has(detail.status)) return detail;
    if (Date.now() + intervalMs > deadline) return null;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

export async function previewCrossSeed(payload: {
  source_key: string;
  target_sites: string[];
  recall_strategy?: 'AUTO' | 'PIECES_FIRST' | 'NAME_ONLY';
  dry_run?: boolean;
}): Promise<CrossSeedPreview> {
  const response = await apiClient.post<CrossSeedPreview>(`${BASE}/preview`, payload);
  return response.data;
}

export async function executeCrossSeed(payload: {
  plan_digest: string;
  expected_candidate_count?: number;
  dry_run?: boolean;
}): Promise<CrossSeedExecute> {
  const response = await apiClient.post<CrossSeedExecute>(`${BASE}/execute`, payload);
  return response.data;
}

export async function listCrossSeedRuns(
  params: {
    taskId?: string;
    batchId?: string;
    source?: string;
    result?: string;
    targetSite?: string;
    strategy?: string;
    errorCode?: string;
    keyword?: string;
    page?: number;
    pageSize?: number;
  } = {},
): Promise<CrossSeedRunList> {
  const response = await apiClient.get<CrossSeedRunList>(`${BASE}/runs`, {
    params: {
      task_id: params.taskId || undefined,
      batch_id: params.batchId || undefined,
      source: params.source || undefined,
      result: params.result || undefined,
      target_site: params.targetSite || undefined,
      strategy: params.strategy || undefined,
      error_code: params.errorCode || undefined,
      keyword: params.keyword || undefined,
      page: params.page ?? 1,
      page_size: params.pageSize ?? 20,
    },
  });
  return response.data;
}

export async function getCrossSeedRun(runId: string): Promise<CrossSeedRunDetail> {
  const response = await apiClient.get<CrossSeedRunDetail>(`${BASE}/runs/${runId}`);
  return response.data;
}

export async function retryCrossSeedRun(runId: string): Promise<CrossSeedExecute> {
  const response = await apiClient.post<CrossSeedExecute>(`${BASE}/runs/${runId}/retry`);
  return response.data;
}

const TERMINAL_RUN_STATUSES = new Set(['COMPLETED', 'CANCELLED']);

/**
 * 执行类接口只入队，后台 driver 推进。轮询到终态再返回；超时返回 null，
 * 由调用方提示「仍在后台执行」，不要当成失败。
 */
export async function waitForCrossSeedRun(
  runId: string,
  options: { intervalMs?: number; timeoutMs?: number } = {},
): Promise<CrossSeedRunDetail | null> {
  const intervalMs = options.intervalMs ?? 2000;
  const deadline = Date.now() + (options.timeoutMs ?? 5 * 60_000);
  for (;;) {
    const detail = await getCrossSeedRun(runId);
    if (TERMINAL_RUN_STATUSES.has(detail.status)) return detail;
    if (Date.now() + intervalMs > deadline) return null;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
}

export async function reconcileCrossSeedRun(
  runId: string,
): Promise<{ run_id: string; reconciled: number; pending: number }> {
  const response = await apiClient.post<{ run_id: string; reconciled: number; pending: number }>(
    `${BASE}/runs/${runId}/reconcile`,
  );
  return response.data;
}

export async function getCrossSeedSettings(): Promise<CrossSeedSettings> {
  const response = await apiClient.get<CrossSeedSettings>(`${BASE}/settings`);
  return response.data;
}

export async function clearCrossSeedCache(): Promise<{
  cleared: boolean;
  plans_cleared: number;
}> {
  const response = await apiClient.post<{ cleared: boolean; plans_cleared: number }>(
    `${BASE}/cache/clear`,
  );
  return response.data;
}

export type CrossSeedIndexSettings = components['schemas']['CrossSeedIndexSettingResponse'];
export type CrossSeedIndexProbe = components['schemas']['CrossSeedIndexProbeResponse'];
export type CrossSeedIndexRefresh = components['schemas']['CrossSeedIndexRefreshResponse'];
export type CrossSeedIndexStatus = components['schemas']['CrossSeedIndexStatusResponse'];

export type CrossSeedIndexSettingsInput = {
  enabled: boolean;
  token_action: 'KEEP' | 'SET' | 'CLEAR';
  token?: string | null;
  base_url: string;
  batch_size: number;
  sid_map: Record<string, string>;
  auto_refresh_enabled: boolean;
  refresh_interval_minutes: number;
  refresh_batch_size: number;
  expected_version?: number | null;
};

export async function getCrossSeedIndexSettings(): Promise<CrossSeedIndexSettings> {
  const response = await apiClient.get<CrossSeedIndexSettings>(`${BASE}/index/settings`);
  return response.data;
}

export async function updateCrossSeedIndexSettings(
  payload: CrossSeedIndexSettingsInput,
): Promise<CrossSeedIndexSettings> {
  const response = await apiClient.put<CrossSeedIndexSettings>(`${BASE}/index/settings`, payload);
  return response.data;
}

export async function probeCrossSeedIndex(payload: {
  token?: string | null;
  base_url?: string | null;
}): Promise<CrossSeedIndexProbe> {
  const response = await apiClient.post<CrossSeedIndexProbe>(
    `${BASE}/index/settings/probe`,
    payload,
  );
  return response.data;
}

export async function refreshCrossSeedIndex(limit = 200): Promise<CrossSeedIndexRefresh> {
  const response = await apiClient.post<CrossSeedIndexRefresh>(`${BASE}/index/refresh`, null, {
    params: { limit },
  });
  return response.data;
}

export async function getCrossSeedIndexStatus(): Promise<CrossSeedIndexStatus> {
  const response = await apiClient.get<CrossSeedIndexStatus>(`${BASE}/index/status`);
  return response.data;
}
