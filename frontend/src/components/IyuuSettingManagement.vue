<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { CheckCircle2, KeyRound, RefreshCw, ShieldCheck, XCircle } from '@lucide/vue';
import { ElMessage } from 'element-plus';

import { ApiProblem, toApiProblem } from '../api/client';
import {
  getCrossSeedIndexSettings,
  getCrossSeedIndexStatus,
  probeCrossSeedIndex,
  refreshCrossSeedIndex,
  updateCrossSeedIndexSettings,
  type CrossSeedIndexProbe,
  type CrossSeedIndexSettings,
  type CrossSeedIndexStatus,
} from '../api/crossSeeding';

interface Draft {
  enabled: boolean;
  token: string;
  clearToken: boolean;
  baseUrl: string;
  batchSize: number;
  sidMapText: string;
  autoRefreshEnabled: boolean;
  refreshIntervalMinutes: number;
  refreshBatchSize: number;
}

const settings = ref<CrossSeedIndexSettings>();
const indexStatus = ref<CrossSeedIndexStatus>();
const loading = ref(false);
const saving = ref(false);
const probing = ref(false);
const refreshing = ref(false);
const probeResult = ref<CrossSeedIndexProbe | null>(null);
const probeError = ref('');
const formError = ref('');

const draft = reactive<Draft>({
  enabled: false,
  token: '',
  clearToken: false,
  baseUrl: 'https://2025.iyuu.cn',
  batchSize: 200,
  sidMapText: '',
  autoRefreshEnabled: false,
  refreshIntervalMinutes: 30,
  refreshBatchSize: 200,
});

const connectionTone = computed(() => {
  if (!settings.value) return 'neutral';
  if (probeResult.value) return probeResult.value.status === 'OK' ? 'ok' : 'failed';
  return settings.value.connection_status === 'OK'
    ? 'ok'
    : settings.value.connection_status === 'FAILED'
      ? 'failed'
      : 'neutral';
});

const connectionText = computed(() => {
  if (probeResult.value) return probeResult.value.status === 'OK' ? '连接正常' : '连接失败';
  if (!settings.value) return '未知';
  if (settings.value.connection_status === 'OK') return '连接正常';
  if (settings.value.connection_status === 'FAILED') return '连接失败';
  return '尚未测试';
});

const connectionDetail = computed(() => {
  if (probeResult.value) {
    return probeResult.value.status === 'OK'
      ? `可访问 ${probeResult.value.site_count} 个站点`
      : `错误码 ${probeResult.value.error_code ?? 'UNKNOWN'}`;
  }
  if (!settings.value) return '';
  if (settings.value.last_test_at) return `上次测试：${formatTime(settings.value.last_test_at)}`;
  return '配置 Token 后建议先测试连接';
});

const progressPercent = computed(() => {
  const total = settings.value?.refresh_total ?? 0;
  if (total <= 0) return 0;
  const processed = Math.min(settings.value?.refresh_processed ?? 0, total);
  return Math.round((processed / total) * 100);
});

const tokenPlaceholder = computed(() =>
  settings.value?.token_configured ? '已保存 Token，留空表示不修改' : '粘贴 IYUU Token',
);

const validHint = computed(() => {
  if (!settings.value?.enabled) return '索引未启用：跨站辅种只会走关键词搜索。';
  if (!settings.value.token_configured) return '索引已启用但缺少 Token，实际不会发起查询。';
  return '索引已启用：命中站点会跳过关键词搜索，仍需取种校验。';
});

function formatTime(value: string | null | undefined): string {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return '—';
  return parsed.toLocaleString('zh-CN', { hour12: false });
}

function parseSidMap(text: string): Record<string, string> {
  const map: Record<string, string> = {};
  for (const rawLine of text.split('\n')) {
    const line = rawLine.trim();
    if (!line) continue;
    const separator = line.includes('=') ? '=' : line.includes(':') ? ':' : '';
    if (!separator) {
      throw new Error(`无法解析「${line}」，请使用 站点id=站点键 的格式`);
    }
    const [left, ...rest] = line.split(separator);
    const sid = left.trim();
    const siteKey = rest.join(separator).trim();
    if (!/^\d+$/.test(sid) || !siteKey) {
      throw new Error(`无法解析「${line}」，站点 id 必须是数字`);
    }
    map[sid] = siteKey;
  }
  return map;
}

function sidMapToText(map: Record<string, string>): string {
  return Object.entries(map)
    .map(([sid, key]) => `${sid}=${key}`)
    .join('\n');
}

function applySettings(value: CrossSeedIndexSettings) {
  settings.value = value;
  draft.enabled = value.enabled;
  draft.baseUrl = value.base_url;
  draft.batchSize = value.batch_size;
  draft.sidMapText = sidMapToText(value.sid_map ?? {});
  draft.autoRefreshEnabled = value.auto_refresh_enabled;
  draft.refreshIntervalMinutes = value.refresh_interval_minutes;
  draft.refreshBatchSize = value.refresh_batch_size;
  draft.token = '';
  draft.clearToken = false;
}

async function load() {
  loading.value = true;
  formError.value = '';
  try {
    const [value, status] = await Promise.all([
      getCrossSeedIndexSettings(),
      getCrossSeedIndexStatus(),
    ]);
    applySettings(value);
    indexStatus.value = status;
  } catch (error) {
    formError.value = toApiProblem(error).message || '加载 IYUU 配置失败';
  } finally {
    loading.value = false;
  }
}

async function save() {
  saving.value = true;
  formError.value = '';
  try {
    const sidMap = parseSidMap(draft.sidMapText);
    const tokenAction = draft.clearToken ? 'CLEAR' : draft.token.trim() ? 'SET' : 'KEEP';
    const saved = await updateCrossSeedIndexSettings({
      enabled: draft.enabled,
      token_action: tokenAction,
      token: tokenAction === 'SET' ? draft.token.trim() : null,
      base_url: draft.baseUrl.trim(),
      batch_size: draft.batchSize,
      sid_map: sidMap,
      auto_refresh_enabled: draft.autoRefreshEnabled,
      refresh_interval_minutes: draft.refreshIntervalMinutes,
      refresh_batch_size: draft.refreshBatchSize,
      expected_version: settings.value?.version ?? null,
    });
    applySettings(saved);
    probeResult.value = null;
    probeError.value = '';
    indexStatus.value = await getCrossSeedIndexStatus();
    ElMessage.success('IYUU 配置已保存');
  } catch (error) {
    if (error instanceof Error && !(error instanceof ApiProblem)) {
      formError.value = error.message;
    } else {
      formError.value = toApiProblem(error).message || '保存失败';
    }
  } finally {
    saving.value = false;
  }
}

async function testConnection() {
  probing.value = true;
  probeError.value = '';
  probeResult.value = null;
  try {
    const token = draft.clearToken ? null : draft.token.trim() || null;
    probeResult.value = await probeCrossSeedIndex({
      token,
      base_url: draft.baseUrl.trim() || null,
    });
    if (probeResult.value.status === 'OK') {
      ElMessage.success(`连接正常，可访问 ${probeResult.value.site_count} 个站点`);
    } else {
      ElMessage.error(`连接失败：${probeResult.value.error_code ?? 'UNKNOWN'}`);
    }
  } catch (error) {
    probeError.value = toApiProblem(error).message || '测试失败';
  } finally {
    probing.value = false;
  }
}

async function refreshBatch() {
  refreshing.value = true;
  formError.value = '';
  try {
    const result = await refreshCrossSeedIndex(draft.refreshBatchSize);
    ElMessage.success(
      `已提交 ${result.requested} 个种子，命中 ${result.hits} 条（进度 ${result.processed}/${result.total}）`,
    );
    const [value, status] = await Promise.all([
      getCrossSeedIndexSettings(),
      getCrossSeedIndexStatus(),
    ]);
    applySettings(value);
    indexStatus.value = status;
  } catch (error) {
    formError.value = toApiProblem(error).message || '刷新失败';
  } finally {
    refreshing.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div v-loading="loading" class="iyuu-management">
    <header class="iyuu-page-heading">
      <div class="iyuu-title-icon"><KeyRound :size="26" aria-hidden="true" /></div>
      <div>
        <h2>IYUU 配置</h2>
        <p>配置 IYUU Token，用批量 info hash 索引替代「逐站关键词搜索」的慢车道。</p>
      </div>
    </header>

    <section class="iyuu-status-grid" aria-label="IYUU 状态概览">
      <article class="iyuu-status-card">
        <div class="status-icon" :class="`status-icon-${connectionTone}`">
          <CheckCircle2 v-if="connectionTone === 'ok'" :size="24" />
          <XCircle v-else-if="connectionTone === 'failed'" :size="24" />
          <ShieldCheck v-else :size="24" />
        </div>
        <div class="status-copy">
          <span>连接状态</span>
          <strong :class="`status-text-${connectionTone}`">{{ connectionText }}</strong>
          <small>{{ connectionDetail }}</small>
          <small v-if="probeError" class="iyuu-probe-error">失败原因：{{ probeError }}</small>
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary"><RefreshCw :size="24" /></div>
        <div class="status-copy">
          <span>索引命中</span>
          <strong>{{ indexStatus?.valid_hits ?? 0 }}</strong>
          <small>有效命中缓存（7 天过期，需重新取种校验）</small>
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary"><RefreshCw :size="24" /></div>
        <div class="status-copy">
          <span>全量刷新进度</span>
          <strong
            >{{ settings?.refresh_processed ?? 0 }} / {{ settings?.refresh_total ?? 0 }}</strong
          >
          <small>最近刷新：{{ formatTime(settings?.refresh_last_at) }}</small>
        </div>
      </article>
    </section>

    <el-alert
      v-if="formError"
      type="error"
      :closable="false"
      show-icon
      class="iyuu-alert"
      :title="formError"
    />
    <el-alert type="info" :closable="false" show-icon class="iyuu-alert" :title="validHint" />

    <section class="iyuu-form-card">
      <header class="iyuu-form-heading">
        <h3>凭证与地址</h3>
        <p>Token 加密存储，接口只回显「已配置」，不会明文返回。</p>
      </header>

      <el-form label-position="top" class="iyuu-form">
        <div class="iyuu-form-row">
          <el-form-item label="启用 IYUU 索引">
            <el-switch v-model="draft.enabled" active-text="启用" inactive-text="停用" />
          </el-form-item>
          <el-form-item label="索引地址">
            <el-input v-model="draft.baseUrl" placeholder="https://2025.iyuu.cn" />
          </el-form-item>
        </div>

        <el-form-item label="IYUU Token">
          <div class="iyuu-token-row">
            <el-input
              v-model="draft.token"
              type="password"
              show-password
              autocomplete="new-password"
              :disabled="draft.clearToken"
              :placeholder="tokenPlaceholder"
            />
            <el-checkbox v-model="draft.clearToken">清除已保存 Token</el-checkbox>
          </div>
          <p class="iyuu-field-hint">
            在 IYUU 站点绑定账号后生成；连续请求过快会被限流，系统固定 3 秒最小间隔。
          </p>
        </el-form-item>

        <div class="iyuu-form-row">
          <el-form-item label="单批 hash 数">
            <el-input-number v-model="draft.batchSize" :min="1" :max="200" :step="10" />
            <p class="iyuu-field-hint">IYUU 单次最多 200 个，超过会被截断。</p>
          </el-form-item>
          <el-form-item label="sid 映射（可留空）">
            <el-input
              v-model="draft.sidMapText"
              type="textarea"
              :rows="4"
              placeholder="1=mteam&#10;9=ourbits"
            />
            <p class="iyuu-field-hint">
              每行「站点id=站点键」。留空时用 /reseed/sites 自动解析；无法解析的命中会被丢弃。
            </p>
          </el-form-item>
        </div>

        <el-divider />

        <header class="iyuu-form-heading">
          <h3>分批全量刷新</h3>
          <p>单次只推进一批，避免触发限流；扫到队尾会自动开始新一轮。</p>
        </header>

        <div class="iyuu-form-row">
          <el-form-item label="自动刷新">
            <el-switch v-model="draft.autoRefreshEnabled" active-text="开启" inactive-text="关闭" />
          </el-form-item>
          <el-form-item label="刷新间隔（分钟）">
            <el-input-number v-model="draft.refreshIntervalMinutes" :min="5" :max="1440" />
          </el-form-item>
          <el-form-item label="每批 hash 数">
            <el-input-number v-model="draft.refreshBatchSize" :min="1" :max="2000" :step="50" />
          </el-form-item>
        </div>

        <el-progress
          v-if="(settings?.refresh_total ?? 0) > 0"
          :percentage="progressPercent"
          :stroke-width="10"
          class="iyuu-progress"
        />

        <div class="iyuu-actions">
          <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
          <el-button :loading="probing" @click="testConnection">测试连接</el-button>
          <el-button :loading="refreshing" @click="refreshBatch">立即推进一批</el-button>
          <el-button text @click="load">重新加载</el-button>
        </div>
      </el-form>
    </section>

    <section class="iyuu-form-card">
      <header class="iyuu-form-heading">
        <h3>站点侧索引（SITE_API）</h3>
        <p>
          站点自有开放接口目前只实现了协议与装配：需要先在索引供给方表里为站点写入
          <code>api_path</code>，再启用该行，才会参与查询。
        </p>
      </header>
      <p class="iyuu-field-hint">
        当前参与查询的供给方：{{
          indexStatus?.providers?.length ? indexStatus.providers.join('、') : '无'
        }}
      </p>
    </section>
  </div>
</template>

<style scoped>
.iyuu-management {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.iyuu-page-heading {
  display: flex;
  align-items: center;
  gap: 14px;
}

.iyuu-page-heading h2 {
  margin: 0;
  font-size: 22px;
}

.iyuu-page-heading p {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 13px;
}

.iyuu-title-icon {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  border-radius: 14px;
  color: var(--accent, #6366f1);
  background: color-mix(in srgb, var(--accent, #6366f1) 12%, transparent);
}

.iyuu-status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 14px;
}

.iyuu-status-card {
  display: flex;
  gap: 12px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}

.status-icon {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 12px;
  background: color-mix(in srgb, var(--muted) 12%, transparent);
}

.status-icon-ok {
  color: #16a34a;
  background: color-mix(in srgb, #16a34a 14%, transparent);
}

.status-icon-failed {
  color: #dc2626;
  background: color-mix(in srgb, #dc2626 14%, transparent);
}

.status-icon-primary {
  color: var(--accent, #6366f1);
  background: color-mix(in srgb, var(--accent, #6366f1) 12%, transparent);
}

.status-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.status-copy span {
  font-size: 12px;
  color: var(--muted);
}

.status-copy strong {
  font-size: 18px;
}

.status-copy small {
  font-size: 12px;
  color: var(--muted);
}

.status-text-ok {
  color: #16a34a;
}

.status-text-failed {
  color: #dc2626;
}

.iyuu-probe-error {
  color: #dc2626;
}

.iyuu-form-card {
  padding: 20px 22px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}

.iyuu-form-heading h3 {
  margin: 0;
  font-size: 16px;
}

.iyuu-form-heading p {
  margin: 4px 0 12px;
  color: var(--muted);
  font-size: 13px;
}

.iyuu-form-row {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
}

.iyuu-form-row > * {
  flex: 1 1 220px;
  min-width: 200px;
}

.iyuu-token-row {
  display: flex;
  align-items: center;
  gap: 16px;
  width: 100%;
}

.iyuu-field-hint {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.iyuu-alert {
  border-radius: 12px;
}

.iyuu-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 8px;
}

.iyuu-progress {
  margin: 6px 0 14px;
}
</style>
