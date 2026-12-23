<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { Activity, BarChart3, Clock3, Link2, RefreshCw, UserRound } from '@lucide/vue';

import { toApiProblem } from '../api/client';
import { getPublishStats } from '../api/publish';
import {
  getSiteDetail,
  listSiteSeeding,
  listSiteSyncHistory,
  syncSiteDetail,
  type SiteDetail,
  type SiteSeeding,
  type SiteSyncHistoryItem,
} from '../api/sites';
import {
  formatSiteBytes as formatBytes,
  formatSiteDate,
  formatSiteRatio as formatRatio,
  formatSiteRelativeTime,
} from '../utils/siteStats';
import { siteSyncButtonLabel, siteSyncNeedsReset } from '../utils/siteSync';
import SiteIcon from './SiteIcon.vue';

const props = defineProps<{
  modelValue: boolean;
  siteId: string | null;
}>();

const emit = defineEmits<{
  'update:modelValue': [value: boolean];
  'profile-synced': [siteId: string];
}>();

const activeTab = ref('overview');
const detail = ref<SiteDetail | null>(null);
const detailCache = new Map<string, SiteDetail>();
let detailRequestSequence = 0;
let historyRequestSequence = 0;
let seedingRequestSequence = 0;
let publishStatsRequestSequence = 0;
const history = ref<SiteSyncHistoryItem[]>([]);
const seeding = ref<SiteSeeding | null>(null);
type SitePublishStats = {
  success: number;
  existing: number;
  failed: number;
  last_submitted_at: string | null;
};
const publishStats = ref<SitePublishStats | null>(null);
const loading = ref(false);
// 同步状态按站点记录：一个站点在同步时，不能让其他站点的「立即同步」也置灰。
const syncingSiteIds = ref<Set<string>>(new Set());
const syncing = computed(() => (props.siteId ? syncingSiteIds.value.has(props.siteId) : false));

function setSiteSyncing(siteId: string, active: boolean): void {
  const next = new Set(syncingSiteIds.value);
  if (active) next.add(siteId);
  else next.delete(siteId);
  syncingSiteIds.value = next;
}
const historyLoading = ref(false);
const seedingLoading = ref(false);
const error = ref('');

// 相对时间只在点击「立即同步」或抽屉打开时刷新，另外每分钟走一次，避免长期停留后文案过时。
const now = ref(Date.now());
let relativeClock: ReturnType<typeof setInterval> | undefined;

onMounted(() => {
  relativeClock = setInterval(() => {
    now.value = Date.now();
  }, 60_000);
});

onUnmounted(() => {
  if (relativeClock !== undefined) clearInterval(relativeClock);
  relativeClock = undefined;
});

const lastSyncLabel = computed(() => {
  const lastSyncAt = detail.value?.connection.last_sync_at ?? null;
  if (!lastSyncAt) return '尚未同步';
  return `上次同步 ${formatSiteRelativeTime(lastSyncAt, now.value)}`;
});

watch(
  () => [props.modelValue, props.siteId] as const,
  ([open, siteId], [wasOpen, previousSiteId]) => {
    if (!open) {
      // Invalidate in-flight requests when the drawer closes so late responses cannot
      // update state after the user has left the detail view.
      detailRequestSequence += 1;
      historyRequestSequence += 1;
      seedingRequestSequence += 1;
      publishStatsRequestSequence += 1;
      loading.value = false;
      historyLoading.value = false;
      seedingLoading.value = false;
      return;
    }

    if (siteId !== previousSiteId || !wasOpen) {
      historyRequestSequence += 1;
      seedingRequestSequence += 1;
      publishStatsRequestSequence += 1;
      history.value = [];
      seeding.value = null;
      publishStats.value = null;
      historyLoading.value = false;
      seedingLoading.value = false;
    }
    void loadDetail();
    if (activeTab.value === 'history') void loadHistory();
    if (activeTab.value === 'seeding') void loadSeeding();
  },
);

watch(activeTab, (tab) => {
  if (!props.modelValue || !props.siteId) return;
  if (tab === 'history') void loadHistory();
  if (tab === 'seeding') void loadSeeding();
});

async function loadDetail() {
  const siteId = props.siteId;
  if (!siteId) return;
  void loadPublishStats(siteId);

  const requestSequence = ++detailRequestSequence;
  const cached = detailCache.get(siteId);
  if (cached) detail.value = cached;
  else if (detail.value?.site.id !== siteId) detail.value = null;

  loading.value = true;
  error.value = '';
  try {
    const loaded = await getSiteDetail(siteId);
    if (requestSequence !== detailRequestSequence || props.siteId !== siteId || !props.modelValue) {
      return;
    }
    detailCache.set(siteId, loaded);
    detail.value = loaded;
    now.value = Date.now();
  } catch (caught) {
    if (requestSequence !== detailRequestSequence || props.siteId !== siteId) return;
    const latestSuccessful = detailCache.get(siteId);
    if (latestSuccessful) detail.value = latestSuccessful;
    else if (detail.value?.site.id !== siteId) detail.value = null;
    error.value = toApiProblem(caught).message;
  } finally {
    if (requestSequence === detailRequestSequence) loading.value = false;
  }
}

const syncNeedsReset = computed(() => siteSyncNeedsReset(detail.value, props.siteId));
const syncButtonLabel = computed(() =>
  siteSyncButtonLabel(syncNeedsReset.value, detail.value?.connection.circuit_state),
);

async function syncNow(siteId = props.siteId) {
  // 只拦「同一站点重复点击」，不同站点允许并行同步。
  if (!siteId || syncingSiteIds.value.has(siteId)) return;
  setSiteSyncing(siteId, true);
  error.value = '';
  try {
    const configuredTimeoutSeconds =
      detail.value?.site.id === siteId ? detail.value.site.request_timeout_seconds : 120;
    // A profile sync can make several sequential tracker requests (profile, bonus, seeding, uploads).
    // Allow six configured request budgets plus a response margin so the global 60s API timeout
    // cannot abort a legitimate slow-site sync before its own request timeout expires.
    const syncTimeoutMs = Math.max(60_000, (configuredTimeoutSeconds * 6 + 30) * 1000);
    // 正常站点走普通同步（不额外探测）；熔断或连接异常时才强制重试，
    // 先重置熔断并验证连接，才能拿到真实失败原因而不是一句「熔断保护中」。
    const forceRetry = siteSyncNeedsReset(detail.value, siteId);
    const synced = await syncSiteDetail(siteId, forceRetry, syncTimeoutMs);
    detailCache.set(siteId, synced);
    emit('profile-synced', siteId);
    if (props.siteId === siteId) {
      detail.value = synced;
      now.value = Date.now();
      await loadHistory();
      ElMessage.success('站点用户信息同步完成');
    }
  } catch (caught) {
    if (props.siteId !== siteId) return;
    const problem = toApiProblem(caught);
    error.value = problem.traceId
      ? problem.message + ' · trace_id ' + problem.traceId
      : problem.message;
    ElMessage.error(error.value);
  } finally {
    setSiteSyncing(siteId, false);
  }
}
async function loadHistory() {
  const siteId = props.siteId;
  if (!siteId || !props.modelValue) return;
  const requestSequence = ++historyRequestSequence;
  historyLoading.value = true;
  try {
    const loaded = await listSiteSyncHistory(siteId);
    if (
      requestSequence !== historyRequestSequence ||
      props.siteId !== siteId ||
      !props.modelValue
    ) {
      return;
    }
    history.value = loaded;
  } catch (caught) {
    if (requestSequence === historyRequestSequence && props.siteId === siteId && props.modelValue) {
      ElMessage.error(toApiProblem(caught).message);
    }
  } finally {
    if (requestSequence === historyRequestSequence) historyLoading.value = false;
  }
}

async function loadPublishStats(siteId: string) {
  const requestSequence = ++publishStatsRequestSequence;
  try {
    const loaded = await getPublishStats(siteId);
    if (
      requestSequence !== publishStatsRequestSequence ||
      props.siteId !== siteId ||
      !props.modelValue
    ) {
      return;
    }
    const bucket = loaded.sites.find((item) => item.site_id === siteId);
    publishStats.value = bucket
      ? {
          success: bucket.success,
          existing: bucket.existing,
          failed: bucket.failed,
          last_submitted_at: bucket.last_submitted_at,
        }
      : { success: 0, existing: 0, failed: 0, last_submitted_at: null };
  } catch {
    if (requestSequence === publishStatsRequestSequence && props.siteId === siteId) {
      publishStats.value = null;
    }
  }
}

async function loadSeeding() {
  const siteId = props.siteId;
  if (!siteId || !props.modelValue) return;
  const requestSequence = ++seedingRequestSequence;
  seedingLoading.value = true;
  try {
    const loaded = await listSiteSeeding(siteId);
    if (
      requestSequence !== seedingRequestSequence ||
      props.siteId !== siteId ||
      !props.modelValue
    ) {
      return;
    }
    seeding.value = loaded;
  } catch (caught) {
    if (requestSequence === seedingRequestSequence && props.siteId === siteId && props.modelValue) {
      ElMessage.error(toApiProblem(caught).message);
    }
  } finally {
    if (requestSequence === seedingRequestSequence) seedingLoading.value = false;
  }
}

function close() {
  emit('update:modelValue', false);
}

function valueOrDash(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

function formatDate(value: string | null | undefined): string {
  return formatSiteDate(value);
}

function connectionTagType(status: SiteDetail['site']['connection_status']) {
  if (status === 'OK') return 'success';
  if (status === 'FAILED') return 'danger';
  return 'info';
}

function connectionLabel(status: SiteDetail['site']['connection_status']) {
  if (status === 'OK') return '在线';
  if (status === 'FAILED') return '异常';
  return '未测试';
}

function syncStatusType(status: SiteSyncHistoryItem['status']) {
  return status === 'SUCCESS' ? 'success' : 'danger';
}

function hnrTagType(status: string | null | undefined) {
  return status === '正常' || status === 'Normal' ? 'success' : status ? 'danger' : 'info';
}

const FEATURE_CAPABILITY_LABELS: Record<keyof SiteDetail['capabilities'], string> = {
  search: '搜索',
  torrent_detail: '种子详情',
  torrent_download: '种子下载',
  user_info: '用户信息',
  seeding_info: '做种信息',
  api: 'API',
  cookie: 'Cookie',
  browser_emulation: '浏览器仿真',
  proxy: '代理',
};

function featureCapabilityLabels(capabilities: SiteDetail['capabilities']): string[] {
  return (Object.keys(FEATURE_CAPABILITY_LABELS) as Array<keyof SiteDetail['capabilities']>)
    .filter((key) => capabilities[key])
    .map((key) => FEATURE_CAPABILITY_LABELS[key]);
}

function supportStatusLabel(status: SiteDetail['support_status']): string {
  if (status === 'SUPPORTED') return '已支持';
  if (status === 'PENDING_REAL_VALIDATION') return '待真实验收';
  return '待适配';
}

function credentialKindLabel(kind: string): string {
  return kind === 'API_KEY' ? 'API Key' : kind === 'COOKIE' ? 'Cookie' : kind;
}

function siteTypeLabel(type: string): string {
  return type === 'MTEAM' ? '综合类' : type === 'HDTIME' || type === 'HDFANS' ? '高清影视' : type;
}
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    direction="rtl"
    size="min(720px, calc(100vw - 24px))"
    :with-header="false"
    class="site-detail-drawer"
    @update:model-value="emit('update:modelValue', $event)"
    @closed="close"
  >
    <div class="site-detail">
      <header class="site-detail-header">
        <div class="site-detail-heading">
          <span class="site-detail-logo">
            <SiteIcon
              v-if="detail"
              :kind="detail.site.type"
              :base-url="detail.site.base_url"
              :name="detail.site.name"
            />
          </span>
          <div class="site-detail-title">
            <div class="site-detail-name-row">
              <h2>{{ detail?.site.name ?? '站点详情' }}</h2>
              <el-tag v-if="detail" size="small">{{ siteTypeLabel(detail.site.type) }}</el-tag>
            </div>
            <div v-if="detail" class="site-detail-status-row">
              <el-tag size="small" :type="connectionTagType(detail.site.connection_status)">
                ● {{ connectionLabel(detail.site.connection_status) }}
              </el-tag>
              <span>{{ detail.site.base_url }}</span>
            </div>
          </div>
        </div>
        <div class="site-detail-header-actions">
          <div class="site-detail-sync">
            <el-button
              type="primary"
              :disabled="!detail || syncing"
              :aria-busy="syncing"
              :title="
                syncNeedsReset ? '站点处于熔断或连接异常状态，重试会先重置熔断并验证连接' : ''
              "
              @click="syncNow()"
            >
              <RefreshCw
                :size="15"
                class="sync-button-icon"
                :class="{ 'sync-button-icon--spinning': syncing }"
              />{{ syncButtonLabel }}
            </el-button>
            <span v-if="detail" class="site-detail-sync-hint">{{ lastSyncLabel }}</span>
          </div>
          <el-button text aria-label="关闭详情" @click="close">×</el-button>
        </div>
      </header>

      <div v-loading="loading" class="site-detail-body">
        <el-alert v-if="error" :title="error" type="warning" :closable="false" show-icon />

        <el-tabs v-model="activeTab" class="site-detail-tabs">
          <el-tab-pane label="概览" name="overview">
            <template v-if="detail">
              <section class="detail-section">
                <div class="detail-section-title"><UserRound :size="17" />账户信息</div>
                <dl class="detail-list">
                  <div>
                    <dt>用户名</dt>
                    <dd>{{ valueOrDash(detail.account.username) }}</dd>
                  </div>
                  <div>
                    <dt>用户 ID</dt>
                    <dd>{{ valueOrDash(detail.account.uid) }}</dd>
                  </div>
                  <div>
                    <dt>用户等级</dt>
                    <dd>{{ valueOrDash(detail.account.user_level) }}</dd>
                  </div>
                  <div>
                    <dt>加入时间</dt>
                    <dd>{{ formatDate(detail.account.join_time) }}</dd>
                  </div>
                  <div>
                    <dt>最后访问</dt>
                    <dd>{{ formatDate(detail.account.last_access_at) }}</dd>
                  </div>
                  <div>
                    <dt>H&R 状态</dt>
                    <dd>
                      <el-tag
                        v-if="detail.account.hnr_status"
                        size="small"
                        :type="hnrTagType(detail.account.hnr_status)"
                      >
                        {{ detail.account.hnr_status }}
                      </el-tag>
                      <span v-else>—</span>
                    </dd>
                  </div>
                  <div>
                    <dt>H&R 次数</dt>
                    <dd>{{ valueOrDash(detail.account.hnr_count) }}</dd>
                  </div>
                  <div>
                    <dt>消息数</dt>
                    <dd>{{ valueOrDash(detail.account.message_count) }}</dd>
                  </div>
                  <div>
                    <dt>备注</dt>
                    <dd>{{ valueOrDash(detail.account.remark) }}</dd>
                  </div>
                </dl>
              </section>

              <section class="detail-section">
                <div class="detail-section-title"><BarChart3 :size="17" />数据统计</div>
                <div class="stat-grid">
                  <div>
                    <span>上传量</span
                    ><strong>{{ formatBytes(detail.statistics.uploaded_bytes) }}</strong>
                  </div>
                  <div>
                    <span>下载量</span
                    ><strong>{{ formatBytes(detail.statistics.downloaded_bytes) }}</strong>
                  </div>
                  <div>
                    <span>分享率</span
                    ><strong>{{
                      formatRatio(
                        detail.statistics.ratio,
                        detail.statistics.uploaded_bytes,
                        detail.statistics.downloaded_bytes,
                      )
                    }}</strong>
                  </div>
                  <div>
                    <span>做种数</span
                    ><strong>{{ valueOrDash(detail.statistics.seeding_count) }}</strong>
                  </div>
                  <div>
                    <span>做种量</span
                    ><strong>{{ formatBytes(detail.statistics.seeding_size_bytes) }}</strong>
                  </div>
                  <div>
                    <span>发种数</span
                    ><strong>{{ valueOrDash(detail.statistics.torrents_posted) }}</strong>
                  </div>
                  <div>
                    <span>魔力值/积分</span
                    ><strong>{{ valueOrDash(detail.statistics.bonus) }}</strong>
                  </div>
                  <div>
                    <span>做种积分</span
                    ><strong>{{ valueOrDash(detail.statistics.seeding_points) }}</strong>
                  </div>
                  <div>
                    <span>每小时魔力值/积分</span
                    ><strong>{{ valueOrDash(detail.statistics.bonus_per_hour) }}</strong>
                  </div>
                </div>
              </section>

              <section class="detail-section">
                <div class="detail-section-title"><BarChart3 :size="17" />本工具发种</div>
                <div class="stat-grid">
                  <div>
                    <span>发布成功</span><strong>{{ publishStats?.success ?? 0 }}</strong>
                  </div>
                  <div>
                    <span>已存在</span><strong>{{ publishStats?.existing ?? 0 }}</strong>
                  </div>
                  <div>
                    <span>失败 / 待人工</span><strong>{{ publishStats?.failed ?? 0 }}</strong>
                  </div>
                  <div>
                    <span>最近发种时间</span
                    ><strong>{{
                      publishStats?.last_submitted_at
                        ? formatDate(publishStats.last_submitted_at)
                        : '—'
                    }}</strong>
                  </div>
                </div>
                <p class="publish-stats-hint">按本工具发种任务聚合，不替代站点自身发种数</p>
              </section>

              <section class="detail-section">
                <div class="detail-section-title"><Link2 :size="17" />站点信息</div>
                <dl class="detail-list">
                  <div>
                    <dt>站点类型</dt>
                    <dd>{{ siteTypeLabel(detail.site.type) }}</dd>
                  </div>
                  <div>
                    <dt>站点状态</dt>
                    <dd>{{ detail.site.enabled ? '启用' : '停用' }}</dd>
                  </div>
                  <div>
                    <dt>站点地址</dt>
                    <dd class="breakable">{{ detail.site.base_url }}</dd>
                  </div>
                  <div>
                    <dt>凭证类型</dt>
                    <dd>{{ credentialKindLabel(detail.site.credential_kind) }}</dd>
                  </div>
                  <div>
                    <dt>凭证状态</dt>
                    <dd>{{ detail.connection.credential_configured ? '已配置' : '未配置' }}</dd>
                  </div>
                  <div>
                    <dt>支持功能</dt>
                    <dd>{{ featureCapabilityLabels(detail.capabilities).join('、') || '—' }}</dd>
                  </div>
                </dl>
              </section>

              <section class="detail-section">
                <div class="detail-section-title"><Activity :size="17" />连接状态</div>
                <dl class="detail-list">
                  <div>
                    <dt>连接状态</dt>
                    <dd>
                      <el-tag
                        size="small"
                        :type="connectionTagType(detail.site.connection_status)"
                        >{{ connectionLabel(detail.site.connection_status) }}</el-tag
                      >
                    </dd>
                  </div>
                  <div>
                    <dt>最近测试</dt>
                    <dd>{{ formatDate(detail.connection.last_test_at) }}</dd>
                  </div>
                  <div>
                    <dt>最近同步</dt>
                    <dd>{{ formatDate(detail.connection.last_sync_at) }}</dd>
                  </div>
                  <div>
                    <dt>最近同步耗时</dt>
                    <dd>
                      {{
                        detail.connection.last_sync_duration_ms !== null
                          ? detail.connection.last_sync_duration_ms + ' ms'
                          : '—'
                      }}
                    </dd>
                  </div>
                  <div>
                    <dt>可靠性状态</dt>
                    <dd>{{ detail.connection.circuit_state }}</dd>
                  </div>
                  <div>
                    <dt>最近错误码</dt>
                    <dd>{{ valueOrDash(detail.connection.last_error_code) }}</dd>
                  </div>
                </dl>
              </section>
            </template>
            <el-empty v-else-if="!loading" description="暂无同步数据" />
          </el-tab-pane>

          <el-tab-pane label="详细信息" name="details">
            <template v-if="detail">
              <section class="detail-section">
                <div class="detail-section-title"><Globe :size="17" />站点基础</div>
                <dl class="detail-list">
                  <div>
                    <dt>站点名称</dt>
                    <dd>{{ detail.site.name }}</dd>
                  </div>
                  <div>
                    <dt>SiteKind</dt>
                    <dd>{{ detail.site.type }}（{{ siteTypeLabel(detail.site.type) }}）</dd>
                  </div>
                  <div>
                    <dt>Base URL</dt>
                    <dd class="breakable">{{ detail.site.base_url }}</dd>
                  </div>
                  <div>
                    <dt>凭证类型</dt>
                    <dd>{{ credentialKindLabel(detail.site.credential_kind) }}</dd>
                  </div>
                  <div>
                    <dt>支持状态</dt>
                    <dd>
                      <el-tag
                        size="small"
                        :type="detail.support_status === 'SUPPORTED' ? 'success' : 'warning'"
                      >
                        {{ supportStatusLabel(detail.support_status) }}
                      </el-tag>
                    </dd>
                  </div>
                  <div>
                    <dt>站点版本</dt>
                    <dd>{{ valueOrDash(detail.site_version) }}</dd>
                  </div>
                  <div>
                    <dt>配置版本</dt>
                    <dd>v{{ detail.config_version }}</dd>
                  </div>
                </dl>
              </section>
              <section class="detail-section">
                <div class="detail-section-title"><Clock3 :size="17" />访问配置</div>
                <dl class="detail-list">
                  <div>
                    <dt>请求超时</dt>
                    <dd>{{ detail.site.request_timeout_seconds }} 秒</dd>
                  </div>
                  <div>
                    <dt>搜索间隔</dt>
                    <dd>{{ detail.site.search_interval_seconds }} 秒</dd>
                  </div>
                  <div>
                    <dt>User-Agent</dt>
                    <dd>{{ detail.site.user_agent ? '已配置' : '未配置' }}</dd>
                  </div>
                  <div>
                    <dt>浏览器仿真</dt>
                    <dd>{{ detail.site.browser_emulation_enabled ? '已启用' : '未启用' }}</dd>
                  </div>
                  <div>
                    <dt>独立代理</dt>
                    <dd>
                      {{
                        detail.site.proxy_enabled
                          ? (detail.site.proxy_host ?? '—') + ':' + (detail.site.proxy_port ?? '—')
                          : '未启用'
                      }}
                    </dd>
                  </div>
                </dl>
              </section>
              <section class="detail-section">
                <div class="detail-section-title"><Link2 :size="17" />能力</div>
                <div class="capability-tags">
                  <el-tag
                    v-for="label in featureCapabilityLabels(detail.capabilities)"
                    :key="label"
                    size="small"
                    type="info"
                  >
                    {{ label }}
                  </el-tag>
                  <span
                    v-if="!featureCapabilityLabels(detail.capabilities).length"
                    class="empty-capabilities"
                  >
                    暂无已确认能力
                  </span>
                </div>
              </section>
            </template>
          </el-tab-pane>

          <el-tab-pane label="做种列表" name="seeding">
            <div v-loading="seedingLoading">
              <el-empty
                v-if="seeding && !seeding.supported"
                description="当前站点适配器未提供做种列表能力"
              />
              <el-table v-else-if="seeding?.items.length" :data="seeding.items" size="small">
                <el-table-column
                  prop="title"
                  label="种子名称"
                  min-width="180"
                  show-overflow-tooltip
                />
                <el-table-column label="大小" width="95">
                  <template #default="{ row }">{{ formatBytes(row.size_bytes) }}</template>
                </el-table-column>
                <el-table-column prop="status" label="状态" width="80" />
              </el-table>
              <el-empty v-else-if="!seedingLoading" description="暂无做种数据" />
            </div>
          </el-tab-pane>

          <el-tab-pane label="历史同步" name="history">
            <div v-loading="historyLoading">
              <el-table v-if="history.length" :data="history" size="small">
                <el-table-column label="同步时间" min-width="150">
                  <template #default="{ row }">{{ formatDate(row.started_at) }}</template>
                </el-table-column>
                <el-table-column label="状态" width="70">
                  <template #default="{ row }">
                    <el-tag size="small" :type="syncStatusType(row.status)">
                      {{ row.status === 'SUCCESS' ? '成功' : '失败' }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="耗时" width="70">
                  <template #default="{ row }">{{ row.duration_ms }} ms</template>
                </el-table-column>
                <el-table-column label="字段" width="55" prop="field_count" />
              </el-table>
              <el-empty v-else-if="!historyLoading" description="暂无同步记录" />
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.site-detail {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
}

.site-detail-header {
  display: flex;
  flex-wrap: nowrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 18px 20px 14px;
  border-bottom: 1px solid var(--line);
}

.site-detail-heading {
  display: flex;
  flex: 1 1 auto;
  min-width: 0;
  gap: 12px;
}

.site-detail-logo {
  position: relative;
  display: grid;
  place-items: center;
  flex: 0 0 52px;
  width: 52px;
  height: 52px;
  border-radius: 10px;
  background: var(--ink);
  color: #fff;
}

.site-detail-logo img {
  position: absolute;
  inset: 4px;
  width: calc(100% - 8px);
  height: calc(100% - 8px);
  border-radius: 8px;
  object-fit: contain;
  background: var(--surface);
}

.site-detail-title {
  min-width: 0;
}

.site-detail-name-row,
.site-detail-status-row {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.site-detail-name-row h2 {
  min-width: 0;
  margin: 0;
  font-size: 20px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.site-detail-status-row {
  margin-top: 7px;
  color: var(--muted);
  font-size: 12px;
}

.site-detail-status-row span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.site-detail-header-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
  margin-left: auto;
  white-space: nowrap;
}

.site-detail-sync {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.site-detail-sync-hint {
  font-size: 12px;
  line-height: 1.2;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}

.sync-button-icon {
  display: inline-block;
  flex: 0 0 auto;
  transform-origin: 50% 50%;
}

.sync-button-icon--spinning {
  animation: site-sync-spin 0.9s linear infinite;
}

@keyframes site-sync-spin {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

.site-detail-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 18px 22px;
}

.site-detail-tabs :deep(.el-tabs__header) {
  margin-bottom: 12px;
}

.detail-section {
  padding: 14px 0;
  border-bottom: 1px solid var(--line);
}

.detail-section:last-child {
  border-bottom: 0;
}

.detail-section-title {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 12px;
  font-weight: 650;
}

.detail-list {
  display: grid;
  gap: 9px;
  margin: 0;
}

.detail-list > div {
  display: grid;
  grid-template-columns: 110px minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  font-size: 13px;
}

.detail-list dt {
  color: var(--muted);
}

.detail-list dd {
  margin: 0;
  text-align: right;
  overflow-wrap: anywhere;
}

.detail-list dd.breakable {
  text-align: right;
}

.capability-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}

.empty-capabilities {
  color: var(--muted);
  font-size: 12px;
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
}

.stat-grid > div {
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--surface-soft);
}

.stat-grid span,
.stat-grid strong {
  display: block;
}

.stat-grid span {
  color: var(--muted);
  font-size: 11px;
}

.stat-grid strong {
  margin-top: 4px;
  font-size: 14px;
}

.publish-stats-hint {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
}

@media (max-width: 800px) {
  .site-detail-header {
    padding-inline: 14px;
  }

  .site-detail-body {
    padding-inline: 14px;
  }

  .site-detail-header-actions .el-button:not(.el-button--primary) {
    padding-inline: 5px;
  }

  .stat-grid {
    grid-template-columns: 1fr;
  }

  :global(.site-detail-drawer) {
    width: 100% !important;
  }
}
</style>
