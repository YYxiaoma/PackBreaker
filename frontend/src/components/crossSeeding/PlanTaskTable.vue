<script setup lang="ts">
import { computed, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { Search } from '@lucide/vue';
import { toApiProblem } from '../../api/client';
import {
  deleteCrossSeedTask,
  runCrossSeedTaskNow,
  updateCrossSeedTask,
  waitForCrossSeedBatch,
  type CrossSeedTask,
} from '../../api/crossSeeding';
import SiteChips from './SiteChips.vue';

const props = defineProps<{
  tasks: CrossSeedTask[];
  loading: boolean;
  sites: Array<{ key: string; label: string }>;
  downloaders: Array<{ id: string; name: string }>;
}>();

const emit = defineEmits<{
  records: [taskId: string | null];
  changed: [];
  edit: [task: CrossSeedTask];
}>();

const statusFilter = ref('');
const siteFilter = ref('');
const nameFilter = ref('');
const downloaderFilter = ref('');
const keyword = ref('');
const running = ref<string | null>(null);

const nameOptions = computed(() =>
  Array.from(new Set(props.tasks.map((item) => item.name).filter(Boolean))).sort(),
);

const strategyLabels: Record<string, string> = {
  AUTO: '自动',
  PIECES_FIRST: '优先 pieces-hash',
  NAME_ONLY: '仅名称',
};
const statusLabels: Record<string, string> = {
  ENABLED: '启用',
  PAUSED: '暂停',
};
const resultLabels: Record<string, string> = {
  SUCCESS: '成功',
  EXISTS: '已存在',
  FAILED: '失败',
  SKIPPED: '跳过',
  DRY_RUN: '试运行命中',
  PENDING_RECONCILE: '待对账',
};

const downloaderNames = computed(() => {
  const map = new Map<string, string>();
  for (const item of props.downloaders) map.set(item.id, item.name);
  return map;
});

function downloaderLabel(task: CrossSeedTask): string {
  const names = (task.source_downloader_ids ?? []).map(
    (id) => downloaderNames.value.get(id) ?? id.slice(0, 8),
  );
  if (!names.length) return '未选择';
  if (names.length <= 2) return names.join('、');
  return `${names.slice(0, 2).join('、')} 等 ${names.length} 个`;
}

const rows = computed(() =>
  props.tasks.filter((task) => {
    if (statusFilter.value && task.status !== statusFilter.value) return false;
    if (siteFilter.value && !task.target_sites.includes(siteFilter.value)) return false;
    if (nameFilter.value && task.name !== nameFilter.value) return false;
    if (downloaderFilter.value && !task.source_downloader_ids.includes(downloaderFilter.value)) {
      return false;
    }
    const needle = keyword.value.trim().toLowerCase();
    if (!needle) return true;
    return (
      task.name.toLowerCase().includes(needle) ||
      (task.filter_summary ?? []).join(' ').toLowerCase().includes(needle)
    );
  }),
);

function scheduleText(task: CrossSeedTask): string {
  if (task.schedule_mode === 'MANUAL') return '手动';
  if (task.schedule_mode === 'CRON') return task.cron_expression || 'cron 未设置';
  return `每 ${task.interval_minutes ?? '—'} 分钟`;
}

function formatTime(value: string | null): string {
  if (!value) return '—';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return '—';
  return parsed.toLocaleString('zh-CN', { hour12: false });
}

/** 停机补跑摘要：没有补跑记录时返回空串，表格据此决定是否显示徽标。 */
function catchUpBadge(task: CrossSeedTask): string {
  const missed = Number(task.last_catch_up?.missed ?? 0);
  if (!missed) return '';
  return `补跑 ${missed}`;
}

function catchUpDetail(task: CrossSeedTask): string {
  const summary = task.last_catch_up ?? {};
  const enqueued = Number(summary.enqueued ?? 0);
  const dropped = Number(summary.dropped ?? 0);
  const at = typeof summary.at === 'string' ? formatTime(summary.at) : '—';
  const droppedText = dropped > 0 ? `，${dropped} 个超出回看已跳过` : '';
  return `最近补跑于 ${at}：入队 ${enqueued} 批${droppedText}`;
}

async function toggleStatus(task: CrossSeedTask): Promise<void> {
  const next = task.status === 'ENABLED' ? 'PAUSED' : 'ENABLED';
  try {
    await updateCrossSeedTask(task.id, task.version, { status: next });
    ElMessage.success(next === 'ENABLED' ? '已启用' : '已暂停');
    emit('changed');
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  }
}

async function remove(task: CrossSeedTask): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除计划任务「${task.name}」？批次与执行记录会保留，已入队的批次不会被取消。`,
      '删除计划任务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  try {
    await deleteCrossSeedTask(task.id, task.version);
    ElMessage.success('计划任务已删除');
    emit('changed');
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  }
}

async function runNow(task: CrossSeedTask): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `将扫描「${downloaderLabel(task)}」中符合条件的种子，逐源做三层召回与内容验证，只在验证通过时加入下载器。`,
      '立即执行',
      { confirmButtonText: '执行', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  running.value = task.id;
  try {
    const result = await runCrossSeedTaskNow(task.id);
    emit('changed');
    emit('records', task.id);
    ElMessage.info(result.detail || '已入队，正在后台扫描…');
    const detail = await waitForCrossSeedBatch(result.batch_id);
    if (detail) {
      const stats = detail.stats ?? {};
      const summary =
        detail.error_detail ||
        `扫描 ${stats.sources ?? 0} 组 · 派发 ${stats.runs ?? 0} 个源 · 新增 ${stats.added ?? 0}`;
      if (detail.result === 'SUCCESS' || detail.result === 'EXISTS') {
        ElMessage.success(summary);
      } else {
        ElMessage.warning(summary);
      }
      emit('changed');
    } else {
      ElMessage.info('仍在后台执行，可在批次记录里查看进度');
    }
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    running.value = null;
  }
}
</script>

<template>
  <section class="card">
    <div class="card-title">
      <h2>计划任务</h2>
      <span class="hint">按下载器作用域执行：每轮自动纳入新增种子</span>
    </div>

    <div class="filter-bar">
      <el-select
        v-model="nameFilter"
        placeholder="任务名"
        clearable
        filterable
        size="small"
        class="narrow"
      >
        <el-option v-for="item in nameOptions" :key="item" :label="item" :value="item" />
      </el-select>
      <el-select
        v-model="downloaderFilter"
        placeholder="下载器"
        clearable
        filterable
        size="small"
        class="narrow"
      >
        <el-option v-for="item in downloaders" :key="item.id" :label="item.name" :value="item.id" />
      </el-select>
      <el-select v-model="siteFilter" placeholder="目标站点" clearable size="small" class="narrow">
        <el-option v-for="item in sites" :key="item.key" :label="item.label" :value="item.key" />
      </el-select>
      <el-select v-model="statusFilter" placeholder="状态" clearable size="small" class="narrow">
        <el-option label="启用" value="ENABLED" />
        <el-option label="暂停" value="PAUSED" />
      </el-select>
      <el-input
        v-model="keyword"
        placeholder="搜索任务名称..."
        clearable
        size="small"
        class="search"
      >
        <template #prefix><Search :size="14" /></template>
      </el-input>
    </div>

    <el-table
      v-loading="loading"
      :data="rows"
      max-height="640"
      empty-text="还没有计划任务，点击上方「新建辅种任务」"
    >
      <el-table-column prop="name" label="任务名" min-width="140" show-overflow-tooltip />
      <el-table-column label="扫描下载器" width="150" show-overflow-tooltip>
        <template #default="{ row }">{{ downloaderLabel(row) }}</template>
      </el-table-column>
      <el-table-column label="过滤条件" min-width="180">
        <template #default="{ row }">
          <el-tooltip
            :content="(row.filter_summary || []).join('；')"
            placement="top"
            :disabled="(row.filter_summary || []).length <= 1"
          >
            <span class="filter-summary">
              {{ (row.filter_summary || []).join('；') || '全部做种' }}
            </span>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="目标站点" width="150">
        <template #default="{ row }">
          <SiteChips :sites="row.target_sites || []" :max="2" />
        </template>
      </el-table-column>
      <el-table-column label="召回策略" width="110">
        <template #default="{ row }">{{
          strategyLabels[row.recall_strategy] ?? row.recall_strategy
        }}</template>
      </el-table-column>
      <el-table-column label="调度" width="120">
        <template #default="{ row }">
          <span>{{ scheduleText(row) }}</span>
          <el-tooltip v-if="catchUpBadge(row)" :content="catchUpDetail(row)" placement="top">
            <span class="catch-up-badge">{{ catchUpBadge(row) }}</span>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="76">
        <template #default="{ row }">
          <el-tag :type="row.status === 'ENABLED' ? 'success' : 'info'" effect="light">
            {{ statusLabels[row.status] ?? row.status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="上次执行" width="140">
        <template #default="{ row }">{{ formatTime(row.last_run_at) }}</template>
      </el-table-column>
      <el-table-column label="下次执行" width="140">
        <template #default="{ row }">
          {{ row.schedule_mode === 'MANUAL' ? '手动' : formatTime(row.next_run_at) }}
        </template>
      </el-table-column>
      <el-table-column label="最近结果" width="96">
        <template #default="{ row }">
          {{ row.last_result ? (resultLabels[row.last_result] ?? row.last_result) : '—' }}
        </template>
      </el-table-column>
      <el-table-column label="操作" width="252" fixed="right">
        <template #default="{ row }">
          <div class="table-row-actions">
            <el-button
              link
              type="primary"
              size="small"
              :loading="running === row.id"
              @click="runNow(row)"
              >执行</el-button
            >
            <el-button link size="small" @click="emit('edit', row)">编辑</el-button>
            <el-button link size="small" @click="emit('records', row.id)">批次记录</el-button>
            <el-button link size="small" @click="toggleStatus(row)">
              {{ row.status === 'ENABLED' ? '暂停' : '启用' }}
            </el-button>
            <el-button link type="danger" size="small" @click="remove(row)">删除</el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>

<style scoped>
:deep(.el-tag) {
  font-size: 10px;
  height: 24px;
}
.card {
  border: 1px solid var(--border, #d8dde6);
  border-radius: 8px;
  padding: 14px 16px 12px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.card-title {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}
.card-title h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
}
.hint {
  font-size: 11px;
  color: var(--muted);
}
.filter-summary {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}
.filter-bar {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.filter-bar :deep(.narrow),
.filter-bar :deep(.search) {
  width: 160px;
  flex: 0 0 160px;
}
.filter-bar :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  box-sizing: border-box;
}
.catch-up-badge {
  display: inline-block;
  margin-left: 6px;
  padding: 0 5px;
  border-radius: 8px;
  font-size: 11px;
  line-height: 16px;
  color: #b26a00;
  background: rgba(255, 176, 32, 0.16);
  border: 1px solid rgba(255, 176, 32, 0.4);
  cursor: default;
}
</style>
