<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  deletePublishTask,
  getPublishCatalog,
  getPublishStats,
  listPublishTasks,
  type PublishCatalogItem,
  type PublishTaskSummary,
  type PublishTaskType,
} from '../../api/publish';
import PublishCreateDrawer from './PublishCreateDrawer.vue';
import PublishQueueDialog from './PublishQueueDialog.vue';
import PublishReviewPage from './PublishReviewPage.vue';

const tasks = ref<PublishTaskSummary[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const loading = ref(false);
const error = ref<string | null>(null);
const typeFilter = ref<'' | PublishTaskType>('');
const statusFilter = ref('');
const search = ref('');
const catalogSites = ref<PublishCatalogItem[]>([]);
const publishStats = ref<Awaited<ReturnType<typeof getPublishStats>> | null>(null);
const createVisible = ref(false);
const createType = ref<PublishTaskType>('ONE_SEED_MULTI_SITE');
const queueVisible = ref(false);
const queueTaskId = ref('');
const queueTaskTitle = ref('');
const reviewTaskId = ref('');
let timer: number | undefined;

const typeTabs = computed(() => [
  { value: '', label: '全部', count: total.value },
  { value: 'ONE_SEED_MULTI_SITE', label: '一种多站' },
  { value: 'MULTI_SEED_ONE_SITE', label: '一站多种' },
  { value: 'LOCAL_MEDIA_MULTI_SITE', label: '自制发种' },
]);

const TYPE_LABEL: Record<string, string> = {
  ONE_SEED_MULTI_SITE: '一种多站',
  MULTI_SEED_ONE_SITE: '一站多种',
  LOCAL_MEDIA_MULTI_SITE: '自制发种',
};

const STATUS_LABEL: Record<string, string> = {
  ANALYZING: '分析中',
  PENDING_REVIEW: '待审核',
  PUBLISHING: '发布中',
  NEEDS_MANUAL: '待人工处理',
  COMPLETED: '已完成',
  PARTIAL_SUCCESS: '部分成功',
  FAILED: '失败',
  CANCELED: '已取消',
  APPROVED: '待发布',
  SUBMITTED: '已提交',
  SEEDING: '做种中',
  NEEDS_FIX: '需修正',
  REJECTED: '已驳回',
  LOCAL_MISSING: '本地数据缺失',
  PENDING: '等待分析',
  READY: '就绪',
};

function statusLabel(value: string | null | undefined): string {
  return value ? (STATUS_LABEL[value] ?? value) : '—';
}

function typeLabel(value: string): string {
  return TYPE_LABEL[value] ?? value;
}

function statusTone(status: string): string {
  if (['COMPLETED', 'SEEDING', 'SUBMITTED'].includes(status)) return 'success';
  if (['NEEDS_MANUAL', 'PARTIAL_SUCCESS', 'NEEDS_FIX'].includes(status)) return 'warning';
  if (['FAILED', 'LOCAL_MISSING', 'REJECTED'].includes(status)) return 'danger';
  if (['PENDING_REVIEW', 'ANALYZING', 'PUBLISHING', 'APPROVED'].includes(status)) return 'primary';
  return 'info';
}

function progressText(task: PublishTaskSummary): string {
  const parts: string[] = [];
  if (task.published > 0) parts.push(`${task.published} 已发布`);
  if (task.failed > 0) parts.push(`${task.failed} 失败`);
  const building = task.sources.find(
    (item) => item.torrent_build_state === 'BUILDING' || item.torrent_build_state === 'QUEUED',
  );
  if (building) {
    const percent = Number(building.torrent_build_progress?.percent ?? 0);
    parts.push(building.torrent_build_state === 'QUEUED' ? '制种排队中' : `制种中 ${percent}%`);
  }
  if (!parts.length) {
    if (task.status === 'PENDING_REVIEW') parts.push(`待审核 · ${task.total_items} 站`);
    else parts.push(statusLabel(task.status));
  }
  return parts.join(' · ');
}

function sourceSummary(task: PublishTaskSummary): string {
  if (task.type === 'MULTI_SEED_ONE_SITE') return `${task.source_count} 个已发布种子`;
  const first = task.sources[0];
  if (!first) return '—';
  if (task.type === 'LOCAL_MEDIA_MULTI_SITE') return `本地影片 · ${first.name}`;
  return first.name;
}

function sourceSub(task: PublishTaskSummary): string {
  if (task.type === 'MULTI_SEED_ONE_SITE') return '已发布种子';
  if (task.type === 'LOCAL_MEDIA_MULTI_SITE') return '自制发种';
  return task.source_count > 1 ? `${task.source_count} 个来源` : '已有种子';
}

async function loadSites(): Promise<void> {
  try {
    const catalog = await getPublishCatalog();
    catalogSites.value = catalog.items;
  } catch {
    catalogSites.value = [];
  }
}

async function loadStats(): Promise<void> {
  try {
    publishStats.value = await getPublishStats();
  } catch {
    publishStats.value = null;
  }
}

async function loadTasks(): Promise<void> {
  loading.value = tasks.value.length === 0;
  error.value = null;
  try {
    const data = await listPublishTasks({
      type: typeFilter.value || undefined,
      status: statusFilter.value || undefined,
      query: search.value.trim() || undefined,
      page: page.value,
      page_size: pageSize.value,
    });
    tasks.value = data.items;
    total.value = data.total;
    void loadStats();
  } catch (caught) {
    error.value = toApiProblem(caught).message;
  } finally {
    loading.value = false;
  }
}

function openCreate(type: PublishTaskType): void {
  createType.value = type;
  createVisible.value = true;
}

async function handleCreated(taskId: string): Promise<void> {
  createVisible.value = false;
  ElMessage.success('发种任务已创建，正在分析来源');
  reviewTaskId.value = taskId;
  await loadTasks();
}

async function openReview(task: PublishTaskSummary): Promise<void> {
  if (task.locked) return;
  reviewTaskId.value = task.id;
}

function backToList(): void {
  reviewTaskId.value = '';
  void loadTasks();
}

function openQueueFromReview(taskId: string): void {
  queueTaskId.value = taskId;
  queueTaskTitle.value = tasks.value.find((item) => item.id === taskId)?.title ?? '';
  queueVisible.value = true;
}

function openQueue(task: PublishTaskSummary): void {
  queueTaskId.value = task.id;
  queueTaskTitle.value = task.title;
  queueVisible.value = true;
}

async function removeTask(task: PublishTaskSummary): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除发种任务「${task.title}」？只删除本工具记录与生成缓存，不会删除站点种子或下载器任务，也不会改动源媒体。`,
      '删除任务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  try {
    await deletePublishTask(task.id, true);
    ElMessage.success('任务已删除');
    await loadTasks();
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  }
}

async function refreshOnTimer(): Promise<void> {
  if (reviewTaskId.value) return;
  const active = tasks.value.some((task) =>
    ['ANALYZING', 'PUBLISHING', 'APPROVED'].includes(task.status),
  );
  if (active && !loading.value) await loadTasks();
}

onMounted(async () => {
  await Promise.all([loadSites(), loadTasks()]);
  timer = window.setInterval(() => void refreshOnTimer(), 4000);
});

onUnmounted(() => {
  if (timer) window.clearInterval(timer);
});
</script>

<template>
  <section class="publish-page">
    <PublishReviewPage
      v-if="reviewTaskId"
      :task-id="reviewTaskId"
      @back="backToList"
      @queue="openQueueFromReview"
    />

    <template v-else>
      <header class="page-head">
        <div>
          <p class="crumb">任务中心 / 发种任务</p>
          <h1 class="title">发种任务</h1>
          <p class="subtitle">把种子按站点规范发布到多个站点，发布后自动加种做种。</p>
        </div>
        <el-dropdown trigger="click" @command="(cmd: PublishTaskType) => openCreate(cmd)">
          <el-button type="primary">新建发种任务 ▾</el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="ONE_SEED_MULTI_SITE">
                <div class="dd-title">一种多站</div>
                <div class="dd-desc">1 个种子发到多个站点</div>
              </el-dropdown-item>
              <el-dropdown-item command="MULTI_SEED_ONE_SITE">
                <div class="dd-title">一站多种</div>
                <div class="dd-desc">把多个已发布种子转发到 1 个站点</div>
              </el-dropdown-item>
              <el-dropdown-item command="LOCAL_MEDIA_MULTI_SITE">
                <div class="dd-title">自制发种</div>
                <div class="dd-desc">本地影片制种后发多个站点</div>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </header>

      <div class="publish-stats">
        <div class="publish-stat">
          <span>累计发布成功</span>
          <strong>{{ publishStats?.total_success ?? 0 }}</strong>
        </div>
        <div class="publish-stat">
          <span>累计失败/待人工</span>
          <strong class="tone-danger">{{ publishStats?.total_failed ?? 0 }}</strong>
        </div>
        <div class="publish-stat">
          <span>覆盖站点</span>
          <strong>{{ publishStats?.sites.length ?? 0 }}</strong>
        </div>
      </div>

      <div class="filter-bar">
        <div class="pill-group">
          <button
            v-for="tab in typeTabs"
            :key="tab.value"
            type="button"
            class="pill"
            :class="{ active: typeFilter === tab.value }"
            @click="
              typeFilter = tab.value as '' | PublishTaskType;
              page = 1;
              loadTasks();
            "
          >
            {{ tab.label }}
            <span v-if="tab.count && tab.value === ''" class="pill-count">{{ tab.count }}</span>
          </button>
        </div>
        <div class="filter-right">
          <el-select
            v-model="statusFilter"
            placeholder="全部状态"
            clearable
            size="default"
            style="width: 150px"
            @change="loadTasks"
          >
            <el-option
              v-for="(label, key) in STATUS_LABEL"
              :key="key"
              :label="label"
              :value="key"
            />
          </el-select>
          <el-input
            v-model="search"
            placeholder="搜索种子名 / 站点"
            clearable
            style="width: 220px"
            @keyup.enter="loadTasks"
          />
          <el-button @click="loadTasks">刷新</el-button>
        </div>
      </div>

      <el-alert
        v-if="error"
        :title="error"
        type="error"
        :closable="false"
        show-icon
        class="block-gap"
      >
        <template #default><el-button size="small" @click="loadTasks">重试</el-button></template>
      </el-alert>

      <div v-if="loading" class="panel-card loading-card">
        <el-skeleton :rows="5" animated />
      </div>

      <div v-else-if="!tasks.length" class="panel-card empty-state">
        <div class="empty-title">还没有发种任务</div>
        <p class="empty-sub">
          把已有种子或自制影片，按站点规范发布到多个站点；发布前可 AI
          修正并人工审核，发布后自动加种做种。
        </p>
        <div class="entry-grid">
          <button type="button" class="entry-card" @click="openCreate('ONE_SEED_MULTI_SITE')">
            <strong>一种多站</strong>
            <span>1 个种子 → N 个站点；选择本机做种、已发布种子或来源站种子</span>
            <em>新建一种多站 →</em>
          </button>
          <button type="button" class="entry-card" @click="openCreate('MULTI_SEED_ONE_SITE')">
            <strong>一站多种</strong>
            <span>N 个已发布种子 → 1 个站点；新站点接入后把历史种子一次转过去</span>
            <em>新建一站多种 →</em>
          </button>
          <button type="button" class="entry-card" @click="openCreate('LOCAL_MEDIA_MULTI_SITE')">
            <strong>自制发种</strong>
            <span>本地影片 → 制种（v1 / v2 / hybrid）→ N 个站点；大文件后台制种可先审素材</span>
            <em>新建自制发种 →</em>
          </button>
        </div>
        <p class="prereq">
          前置条件：已连接下载器 · 已启用发种的站点 · （自制或本地做种时）本地影片数据
        </p>
      </div>

      <div v-else class="panel-card">
        <table class="task-table">
          <thead>
            <tr>
              <th style="width: 112px">任务类型</th>
              <th>来源</th>
              <th style="width: 200px">目标站</th>
              <th style="width: 220px">状态与进度</th>
              <th style="width: 150px">创建时间</th>
              <th style="width: 170px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in tasks" :key="task.id">
              <td>
                <span class="type-tag" :class="`type-${task.type}`">{{
                  typeLabel(task.type)
                }}</span>
              </td>
              <td>
                <div class="source-name">{{ sourceSummary(task) }}</div>
                <div class="source-sub">{{ sourceSub(task) }}</div>
              </td>
              <td>
                <div class="site-chips">
                  <span
                    v-for="site in task.target_sites.slice(0, 3)"
                    :key="site"
                    class="site-chip"
                    >{{ site }}</span
                  >
                  <span v-if="task.target_sites.length > 3" class="site-chip"
                    >+{{ task.target_sites.length - 3 }}</span
                  >
                </div>
              </td>
              <td>
                <span class="status-badge" :class="`tone-${statusTone(task.status)}`">
                  <i />{{ progressText(task) }}
                </span>
              </td>
              <td class="muted">{{ task.created_at.replace('T', ' ').slice(0, 16) }}</td>
              <td>
                <div class="row-actions">
                  <el-tooltip
                    :disabled="!task.locked"
                    content="站点发布中/已发布，不可审核"
                    placement="top"
                  >
                    <span>
                      <el-button
                        link
                        type="primary"
                        :disabled="task.locked"
                        @click="openReview(task)"
                        >审核</el-button
                      >
                    </span>
                  </el-tooltip>
                  <el-button link type="primary" @click="openQueue(task)">队列</el-button>
                  <el-button link type="danger" @click="removeTask(task)">删除</el-button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <footer class="table-foot">
          <span class="muted">共 {{ total }} 条</span>
          <el-pagination
            v-model:current-page="page"
            :page-size="pageSize"
            :total="total"
            layout="prev, pager, next"
            background
            @current-change="loadTasks"
          />
        </footer>
      </div>
    </template>

    <PublishCreateDrawer
      v-model="createVisible"
      :default-type="createType"
      :sites="catalogSites"
      @created="handleCreated"
    />
    <PublishQueueDialog
      v-model="queueVisible"
      :task-id="queueTaskId"
      :task-title="queueTaskTitle"
    />
  </section>
</template>

<style scoped>
.publish-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.crumb {
  margin: 0 0 4px;
  color: var(--muted);
  font-size: 12px;
}
.title {
  margin: 0;
  font-size: 22px;
  color: var(--ink);
}
.subtitle {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
}
.dd-title {
  font-weight: 600;
  color: var(--ink);
  line-height: 1.4;
}
.dd-desc {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.4;
}
.publish-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin: 14px 0 4px;
}
.publish-stat {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 14px;
  display: flex;
  align-items: baseline;
  justify-content: space-between;
}
.publish-stat span {
  color: var(--muted);
  font-size: 12px;
}
.publish-stat strong {
  font-size: 18px;
  color: var(--ink);
}
.publish-stat strong.tone-danger {
  color: var(--danger, #b42318);
}
.filter-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.pill-group {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.pill {
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink);
  border-radius: 999px;
  padding: 6px 14px;
  font-size: 13px;
  cursor: pointer;
}
.pill.active {
  background: var(--blue);
  border-color: var(--blue);
  color: #fff;
}
.pill-count {
  margin-left: 4px;
  opacity: 0.8;
}
.filter-right {
  display: flex;
  gap: 8px;
  align-items: center;
}
.panel-card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 16px;
}
.loading-card {
  padding: 24px;
}
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 56px 32px 40px;
}
.empty-title {
  font-size: 20px;
  font-weight: 600;
  color: var(--ink);
}
.empty-sub {
  max-width: 560px;
  margin: 8px 0 24px;
  color: var(--muted);
  line-height: 1.7;
}
.entry-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  width: 100%;
  max-width: 860px;
}
.entry-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  text-align: left;
  padding: 20px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: #fff;
  cursor: pointer;
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}
.entry-card:hover {
  border-color: var(--blue);
  box-shadow: 0 4px 16px rgba(33, 107, 229, 0.08);
}
.entry-card strong {
  font-size: 15px;
  color: var(--ink);
}
.entry-card span {
  font-size: 13px;
  color: var(--muted);
  line-height: 1.6;
  min-height: 42px;
}
.entry-card em {
  font-style: normal;
  font-size: 13px;
  color: var(--blue);
}
.prereq {
  margin: 22px 0 0;
  color: var(--muted);
  font-size: 12px;
}
.task-table {
  width: 100%;
  border-collapse: collapse;
}
.task-table th {
  text-align: left;
  font-size: 12px;
  color: var(--muted);
  font-weight: 500;
  padding: 10px 12px;
  background: #f7f9fc;
  border-bottom: 1px solid var(--line);
}
.task-table td {
  padding: 14px 12px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
  font-size: 13px;
  color: var(--ink);
}
.task-table tr:last-child td {
  border-bottom: none;
}
.type-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 5px;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 12px;
  white-space: nowrap;
}
.type-tag.type-MULTI_SEED_ONE_SITE {
  background: #eef2ff;
  color: #4f46e5;
}
.type-tag.type-LOCAL_MEDIA_MULTI_SITE {
  background: #f3e8ff;
  color: #7c3aed;
}
.source-name {
  line-height: 1.5;
  word-break: break-word;
}
.source-sub {
  margin-top: 4px;
  color: var(--muted);
  font-size: 12px;
}
.site-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.site-chip {
  padding: 2px 8px;
  border-radius: 5px;
  background: #eef4ff;
  color: #216be5;
  font-size: 12px;
  white-space: nowrap;
}
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.status-badge i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  display: inline-block;
}
.tone-primary {
  color: #216be5;
}
.tone-success {
  color: #16a34a;
}
.tone-warning {
  color: #d97706;
}
.tone-danger {
  color: #dc2626;
}
.tone-info {
  color: var(--muted);
}
.muted {
  color: var(--muted);
  font-size: 12px;
}
.row-actions {
  display: flex;
  gap: 10px;
  align-items: center;
  white-space: nowrap;
}
.table-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-top: 12px;
}
.block-gap {
  margin-bottom: 4px;
}
@media (max-width: 900px) {
  .entry-grid {
    grid-template-columns: 1fr;
  }
  .task-table {
    display: block;
    overflow-x: auto;
    white-space: nowrap;
  }
}
</style>
