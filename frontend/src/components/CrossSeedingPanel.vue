<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { ClipboardList, PlayCircle, Plus, RefreshCw, Settings2, Trash2 } from '@lucide/vue';
import { toApiProblem } from '../api/client';
import {
  clearCrossSeedCache,
  getCrossSeedSettings,
  getCrossSeedSummary,
  listCrossSeedSources,
  listCrossSeedTasks,
  scanCrossSeedSources,
  waitForCrossSeedScan,
  type CrossSeedSettings,
  type CrossSeedSource,
  type CrossSeedSummary,
  type CrossSeedTask,
} from '../api/crossSeeding';
import { listSites, type Site } from '../api/sites';
import { listDownloaders, type Downloader } from '../api/downloaders';
import PlanTaskTable from './crossSeeding/PlanTaskTable.vue';
import SourceSeedTable from './crossSeeding/SourceSeedTable.vue';
import CreatePlanTaskModal from './crossSeeding/CreatePlanTaskModal.vue';
import CandidatePreviewDrawer from './crossSeeding/CandidatePreviewDrawer.vue';
import BatchRecordsDrawer from './crossSeeding/BatchRecordsDrawer.vue';

const summary = ref<CrossSeedSummary | null>(null);
const sources = ref<CrossSeedSource[]>([]);
const tasks = ref<CrossSeedTask[]>([]);
const sites = ref<Site[]>([]);
const downloaders = ref<Downloader[]>([]);
const settings = ref<CrossSeedSettings | null>(null);

const loading = ref(false);
const scanning = ref(false);
const clearing = ref(false);
const settingsVisible = ref(false);
const errorText = ref('');
const sourceKeyword = ref('');
const lastRunLabel = ref('尚未运行');

const createVisible = ref(false);
const editingTask = ref<CrossSeedTask | null>(null);
const recordsVisible = ref(false);
const recordsTaskId = ref<string | null>(null);
const previewSource = ref<CrossSeedSource | null>(null);
const previewVisible = ref(false);

const panelSites = computed(() =>
  sites.value
    .filter((item) => item.enabled)
    .map((item) => ({
      key: item.type.toLowerCase(),
      label: item.name || item.type,
    })),
);

const downloaderOptions = computed(() =>
  downloaders.value.map((item) => ({ id: item.id, name: item.name, type: item.type })),
);

const downloaderCount = computed(() => downloaderOptions.value.length);

/** 源种子上次被（重新）扫描入库的时间：不扫就不知道「列表新不新」。 */
const lastScannedLabel = computed(() => {
  const value = summary.value?.last_scanned_at;
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleString('zh-CN', { hour12: false });
});

function formatNumber(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value)
    ? '—'
    : value.toLocaleString('zh-CN');
}

async function loadAll(): Promise<void> {
  loading.value = true;
  errorText.value = '';
  try {
    const [nextSummary, nextSources, nextTasks, nextSettings] = await Promise.all([
      getCrossSeedSummary(),
      listCrossSeedSources(),
      listCrossSeedTasks({ pageSize: 50 }),
      getCrossSeedSettings(),
    ]);
    summary.value = nextSummary;
    sources.value = nextSources;
    tasks.value = nextTasks.items;
    settings.value = nextSettings;
  } catch (error) {
    errorText.value = toApiProblem(error).message;
  } finally {
    loading.value = false;
  }
}

async function loadSites(): Promise<void> {
  try {
    sites.value = await listSites();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  }
}

async function loadDownloaders(): Promise<void> {
  try {
    downloaders.value = await listDownloaders();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  }
}

async function scan(): Promise<void> {
  scanning.value = true;
  try {
    const job = await scanCrossSeedSources();
    const done = await waitForCrossSeedScan(job.scan_id);
    if (!done) {
      ElMessage.warning('扫描仍在后台进行，稍后可刷新查看结果');
      return;
    }
    if (done.status === 'FAILED') {
      ElMessage.error(done.error_detail || '扫描失败');
      return;
    }
    lastRunLabel.value = `刚刚扫描 ${done.scanned} 组`;
    ElMessage.success(done.message || `已扫描 ${done.scanned} 组可辅种源种子`);
    await loadAll();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    scanning.value = false;
  }
}

async function clearCache(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      '清除已生成的候选预览计划与执行幂等缓存。已保存的执行记录不受影响；清除后需要重新生成候选预览才能执行。',
      '清空缓存',
      { type: 'warning', confirmButtonText: '清空', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  clearing.value = true;
  try {
    const result = await clearCrossSeedCache();
    ElMessage.success(
      result.plans_cleared
        ? `缓存已清空，清除 ${result.plans_cleared} 个预览计划`
        : '缓存已清空，没有待清理的预览计划',
    );
    await loadAll();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    clearing.value = false;
  }
}

function trialRun(): void {
  if (!sources.value.length) {
    ElMessage.warning('请先扫描源种子');
    return;
  }
  openPreview(sources.value[0]);
}

function filterSources(keyword: string): void {
  sourceKeyword.value = keyword;
}

function openPreview(source: CrossSeedSource): void {
  previewSource.value = source;
  previewVisible.value = true;
}

function openCreate(): void {
  editingTask.value = null;
  createVisible.value = true;
}

function openEdit(task: CrossSeedTask): void {
  editingTask.value = task;
  createVisible.value = true;
}

function openRecords(taskId: string | null = null): void {
  recordsTaskId.value = taskId;
  recordsVisible.value = true;
}

async function afterMutation(): Promise<void> {
  await loadAll();
}

onMounted(async () => {
  await Promise.all([loadAll(), loadSites(), loadDownloaders()]);
});
</script>

<template>
  <section class="cross-seed">
    <header class="page-head">
      <div>
        <h1>辅种任务</h1>
        <p>
          从 A 站已种种子出发，在 B
          站查找同内容种子，复用本地文件直接做种；不复制、不硬链、不改动源文件。
        </p>
      </div>
      <div class="head-side">
        <div class="head-actions">
          <el-button type="primary" @click="openCreate">
            <Plus :size="15" /> 新建辅种任务
          </el-button>
          <el-button :loading="scanning" @click="scan">
            <RefreshCw :size="15" /> 扫描源种子
          </el-button>
          <el-button @click="trialRun"> <PlayCircle :size="15" /> 试运行 </el-button>
          <el-button @click="settingsVisible = true"> <Settings2 :size="15" /> 运行设置 </el-button>
          <el-button :loading="clearing" @click="clearCache">
            <Trash2 :size="15" /> 清空缓存
          </el-button>
          <el-button @click="openRecords(null)"> <ClipboardList :size="15" /> 执行记录 </el-button>
        </div>
        <div class="head-meta">
          <span>自动批准：{{ settings?.auto_approved ? '开启' : '关闭' }}</span>
          <span class="divider">|</span>
          <span>上次运行：{{ lastRunLabel }}</span>
        </div>
      </div>
    </header>

    <div v-if="errorText" class="banner danger" role="alert">{{ errorText }}</div>

    <div class="stat-grid">
      <article>
        <span>可辅种源种子</span>
        <strong>{{ formatNumber(summary?.source_count) }}</strong>
      </article>
      <article>
        <span>命中候选</span>
        <strong>{{ formatNumber(summary?.candidate_count) }}</strong>
      </article>
      <article>
        <span>今日成功辅种</span>
        <strong>{{ formatNumber(summary?.success_today) }}</strong>
      </article>
      <article>
        <span>失败 / 跳过</span>
        <strong>{{
          formatNumber((summary?.failed_today ?? 0) + (summary?.skipped_today ?? 0))
        }}</strong>
      </article>
      <article>
        <span>目标站点覆盖</span>
        <strong>{{ formatNumber(summary?.site_count) }}</strong>
      </article>
    </div>

    <p class="run-line">
      <Settings2 :size="14" />
      已扫描 {{ formatNumber(summary?.source_count) }} 组 · 最近扫描 {{ lastScannedLabel }} ·
      正在监控 {{ downloaderCount }} 个下载器 · {{ panelSites.length }} 个站点，每
      {{ settings?.request_interval_seconds ?? '—' }} 秒自动刷新一次 · 缓存
      {{ settings?.cache_ttl_hours ?? '—' }} 小时
    </p>

    <el-dialog v-model="settingsVisible" title="运行设置" width="480px">
      <el-descriptions :column="1" border size="small">
        <el-descriptions-item label="自动批准">
          {{ settings?.auto_approved ? '开启' : '关闭' }}
        </el-descriptions-item>
        <el-descriptions-item label="请求预算">
          {{ settings?.request_budget ?? '—' }} 次
        </el-descriptions-item>
        <el-descriptions-item label="请求间隔">
          {{ settings?.request_interval_seconds ?? '—' }} 秒
        </el-descriptions-item>
        <el-descriptions-item label="缓存时长">
          {{ settings?.cache_ttl_hours ?? '—' }} 小时
        </el-descriptions-item>
      </el-descriptions>
      <p class="hint">运行参数由服务端配置，修改需调整部署配置，不在页面内直接写入。</p>
    </el-dialog>

    <div class="panel-stack">
      <SourceSeedTable
        :sources="sources"
        :loading="loading"
        :keyword="sourceKeyword"
        @filter="filterSources"
        @seed="openPreview"
        @refresh="loadAll"
      />
      <PlanTaskTable
        :tasks="tasks"
        :loading="loading"
        :sites="panelSites"
        :downloaders="downloaderOptions"
        @records="openRecords"
        @changed="afterMutation"
        @edit="openEdit"
      />
    </div>

    <CreatePlanTaskModal
      v-model:visible="createVisible"
      :downloaders="downloaderOptions"
      :sites="panelSites"
      :task="editingTask"
      @created="afterMutation"
    />
    <CandidatePreviewDrawer
      v-model:visible="previewVisible"
      :source="previewSource"
      :sites="panelSites"
      @executed="afterMutation"
      @open-records="openRecords"
    />
    <BatchRecordsDrawer v-model:visible="recordsVisible" :task-id="recordsTaskId" />
  </section>
</template>

<style scoped>
.cross-seed {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px 24px;
}
.page-head {
  position: relative;
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 16px;
  flex-wrap: wrap;
}
.page-head h1 {
  margin: 0 0 2px;
  font-size: 18px;
}
.page-head p {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  max-width: 640px;
}
.head-side {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 8px;
  min-width: 0;
}
.head-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 10px;
  border: 1px solid var(--border, #d8dde6);
  border-radius: 6px;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}
.head-meta .divider {
  opacity: 0.5;
}
.head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.banner.danger {
  border: 1px solid #d9534f;
  background: rgba(217, 83, 79, 0.08);
  color: #d9534f;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
}
.stat-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
.stat-grid article {
  border: 1px solid var(--border, #d8dde6);
  border-radius: 6px;
  padding: 14px 14px;
  min-height: 72px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  background: #ffffff;
}
.stat-grid span {
  font-size: 13px;
  color: var(--muted);
}
.stat-grid strong {
  font-size: 24px;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}
.hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
}
.run-line {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
.panel-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
  align-items: stretch;
}
.panel-stack > * {
  width: 100%;
  min-width: 0;
}
@media (max-width: 1200px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
