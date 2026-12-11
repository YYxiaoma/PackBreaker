<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { Copy, Search } from '@lucide/vue';
import { toApiProblem } from '../../api/client';
import {
  listCrossSeedRuns,
  reconcileCrossSeedRun,
  retryCrossSeedRun,
  waitForCrossSeedRun,
  type CrossSeedRun,
} from '../../api/crossSeeding';
import RunDetailDrawer from './RunDetailDrawer.vue';
import SiteChips from './SiteChips.vue';
import { RUN_RESULT_LABELS as resultLabels, runResultTagType as resultTagType } from './labels';

const props = defineProps<{ visible: boolean; taskId: string | null }>();
const emit = defineEmits<{ 'update:visible': [value: boolean]; changed: [] }>();

const runs = ref<CrossSeedRun[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const loading = ref(false);
const counts = ref<{ success: number; failed: number; skipped: number }>({
  success: 0,
  failed: 0,
  skipped: 0,
});
const errorText = ref('');
const busy = ref<string | null>(null);

const sourceFilter = ref('');
const resultFilter = ref('');
const strategyFilter = ref('');
const keyword = ref('');
const detailVisible = ref(false);
const detailRunId = ref<string | null>(null);

const strategyLabels: Record<string, string> = {
  AUTO: '自动',
  PIECES_FIRST: '优先 pieces-hash',
  NAME_ONLY: '仅名称',
  KNOWN_MAPPING: '已知映射',
  PIECES_HASH: 'pieces-hash',
  NAME: '名称召回',
};

const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));

function formatTime(value: string | null): string {
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleString('zh-CN', { hour12: false });
}

/** 补跑运行覆盖的调度窗口范围，例如「补跑 02:00–03:30，共 3 个窗口」。 */
function windowText(run: CrossSeedRun): string {
  const start = run.schedule_window_start ? formatTime(run.schedule_window_start) : '—';
  const end = run.schedule_window_end ? formatTime(run.schedule_window_end) : '—';
  return `补跑 ${start} – ${end}，共 ${run.catch_up_windows} 个窗口`;
}

async function load(): Promise<void> {
  loading.value = true;
  errorText.value = '';
  try {
    const data = await listCrossSeedRuns({
      taskId: props.taskId ?? undefined,
      source: sourceFilter.value || undefined,
      result: resultFilter.value || undefined,
      strategy: strategyFilter.value || undefined,
      keyword: keyword.value || undefined,
      page: page.value,
      pageSize: pageSize.value,
    });
    runs.value = data.items;
    total.value = data.total;
    counts.value = {
      success: data.counts.success ?? 0,
      failed: data.counts.failed ?? 0,
      skipped: data.counts.skipped ?? 0,
    };
  } catch (error) {
    errorText.value = toApiProblem(error).message;
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.visible,
  (value) => {
    if (value) {
      page.value = 1;
      void load();
    }
  },
);

function applyFilters(): void {
  page.value = 1;
  void load();
}

async function retry(run: CrossSeedRun): Promise<void> {
  busy.value = run.id;
  try {
    const result = await retryCrossSeedRun(run.id);
    ElMessage.info(result.detail || '已入队，正在后台重试…');
    emit('changed');
    await load();
    const detail = await waitForCrossSeedRun(result.run_id);
    if (detail) {
      const summary = detail.error_detail || detail.result || '重试结束';
      if (detail.result === 'SUCCESS' || detail.result === 'EXISTS') {
        ElMessage.success(summary);
      } else {
        ElMessage.warning(summary);
      }
    } else {
      ElMessage.info('仍在后台执行，稍后刷新查看');
    }
    emit('changed');
    await load();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    busy.value = null;
  }
}

async function reconcile(run: CrossSeedRun): Promise<void> {
  busy.value = run.id;
  try {
    const result = await reconcileCrossSeedRun(run.id);
    ElMessage.success(`对账完成：处理 ${result.reconciled} 条，待处理 ${result.pending} 条`);
    emit('changed');
    await load();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    busy.value = null;
  }
}

async function copyLog(): Promise<void> {
  const lines = runs.value.map(
    (item) =>
      `${formatTime(item.started_at)} | ${item.source} | ${item.trigger_label} | ${item.source_torrent_name} | ${item.target_site_key} | ${item.strategy ?? '-'} | ${item.result ?? '执行中'} | ${item.error_code ?? '-'} | ${item.duration_ms}ms`,
  );
  try {
    await navigator.clipboard.writeText(lines.join('\n'));
    ElMessage.success('已复制当前页记录');
  } catch {
    ElMessage.warning('浏览器未允许写入剪贴板');
  }
}

function openDetail(run: CrossSeedRun): void {
  detailRunId.value = run.id;
  detailVisible.value = true;
}
</script>

<template>
  <el-dialog
    :model-value="visible"
    title="执行记录"
    width="86%"
    top="6vh"
    @update:model-value="emit('update:visible', $event)"
  >
    <p class="subtitle">汇总手动辅种与计划任务产生的全部辅种记录</p>
    <div v-if="errorText" class="banner danger" role="alert">{{ errorText }}</div>

    <div class="counts">
      <span>成功 {{ counts.success }}</span>
      <span>失败 {{ counts.failed }}</span>
      <span>跳过 {{ counts.skipped }}</span>
      <span>合计 {{ total }}</span>
    </div>

    <div class="filter-bar">
      <el-select v-model="sourceFilter" placeholder="来源" clearable size="small" class="narrow">
        <el-option label="手动辅种" value="MANUAL" />
        <el-option label="计划任务" value="TASK" />
      </el-select>
      <el-select v-model="resultFilter" placeholder="结果" clearable size="small" class="narrow">
        <el-option v-for="(label, key) in resultLabels" :key="key" :label="label" :value="key" />
      </el-select>
      <el-select
        v-model="strategyFilter"
        placeholder="召回策略"
        clearable
        size="small"
        class="narrow"
      >
        <el-option label="自动" value="AUTO" />
        <el-option label="优先 pieces-hash" value="PIECES_FIRST" />
        <el-option label="仅名称" value="NAME_ONLY" />
      </el-select>
      <el-input v-model="keyword" placeholder="搜索源种子" clearable size="small" class="search">
        <template #prefix><Search :size="14" /></template>
      </el-input>
      <el-button size="small" type="primary" @click="applyFilters">筛选</el-button>
      <el-button size="small" @click="copyLog"> <Copy :size="14" /> 复制日志 </el-button>
    </div>

    <el-table v-loading="loading" :data="runs" height="420" empty-text="还没有辅种记录">
      <el-table-column label="时间" width="152">
        <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
      </el-table-column>
      <el-table-column label="来源" width="150">
        <template #default="{ row }">
          <span>{{ row.source === 'TASK' ? `计划任务：${row.trigger_label}` : '手动辅种' }}</span>
          <el-tooltip v-if="row.catch_up_windows > 1" :content="windowText(row)" placement="top">
            <span class="catch-up-tag">补跑 {{ row.catch_up_windows }}</span>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column
        prop="source_torrent_name"
        label="源种子"
        min-width="170"
        show-overflow-tooltip
      />
      <el-table-column label="目标站点" width="120">
        <template #default="{ row }">
          <SiteChips :sites="row.target_site_key ? [row.target_site_key] : []" :max="1" />
        </template>
      </el-table-column>
      <el-table-column label="召回策略" width="120">
        <template #default="{ row }">{{
          strategyLabels[row.strategy ?? ''] ?? row.strategy ?? '—'
        }}</template>
      </el-table-column>
      <el-table-column label="结果" width="100">
        <template #default="{ row }">
          <el-tag :type="resultTagType(row.result)" effect="light">
            {{ row.result ? (resultLabels[row.result] ?? row.result) : '执行中' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="error_code" label="错误码" width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.error_code ?? '—' }}</template>
      </el-table-column>
      <el-table-column label="耗时" width="80">
        <template #default="{ row }">{{ row.duration_ms }} ms</template>
      </el-table-column>
      <el-table-column label="操作" width="184" fixed="right">
        <template #default="{ row }">
          <div class="table-row-actions">
            <el-button link size="small" @click="openDetail(row)">详情</el-button>
            <el-button
              link
              size="small"
              :loading="busy === row.id"
              :disabled="row.result !== 'FAILED'"
              @click="retry(row)"
            >
              重试
            </el-button>
            <el-button
              link
              size="small"
              :loading="busy === row.id"
              :disabled="row.result !== 'PENDING_RECONCILE'"
              @click="reconcile(row)"
            >
              对账
            </el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <div class="pager">
      <el-pagination
        v-model:current-page="page"
        :page-size="pageSize"
        :total="total"
        layout="prev, pager, next, total"
        @current-change="load"
      />
      <span class="hint">共 {{ pageCount }} 页</span>
    </div>

    <RunDetailDrawer v-model:visible="detailVisible" :run-id="detailRunId" />
  </el-dialog>
</template>

<style scoped>
:deep(.el-tag) {
  font-size: 10px;
  height: 24px;
}
.subtitle {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--muted);
}
.banner.danger {
  border: 1px solid #d9534f;
  background: rgba(217, 83, 79, 0.08);
  color: #d9534f;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
  margin-bottom: 10px;
}
.counts {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 10px;
}
.filter-bar {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.filter-bar :deep(.narrow) {
  width: 160px;
  flex: 0 0 160px;
}
.filter-bar :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  box-sizing: border-box;
}
.catch-up-tag {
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
.filter-bar :deep(.search) {
  width: 160px;
  flex: 0 0 160px;
}
.pager {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 10px;
  padding-top: 10px;
}
.hint {
  font-size: 12px;
  color: var(--muted);
}
</style>
