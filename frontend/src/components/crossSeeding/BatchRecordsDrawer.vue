<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  getCrossSeedBatch,
  listCrossSeedBatches,
  reconcileCrossSeedRun,
  retryCrossSeedRun,
  type CrossSeedBatch,
  type CrossSeedBatchDetail,
  type CrossSeedRun,
} from '../../api/crossSeeding';
import RunDetailDrawer from './RunDetailDrawer.vue';
import { RUN_RESULT_LABELS as resultLabels, runResultTagType as resultTagType } from './labels';

const props = defineProps<{ visible: boolean; taskId: string | null }>();
const emit = defineEmits<{ 'update:visible': [value: boolean] }>();

const batches = ref<CrossSeedBatch[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const loading = ref(false);
const resultFilter = ref('');
const errorText = ref('');

const detailVisible = ref(false);
const detailLoading = ref(false);
const detail = ref<CrossSeedBatchDetail | null>(null);
const runVisible = ref(false);
const runId = ref<string | null>(null);
const busyRun = ref<string | null>(null);

const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize.value)));

const skipReasonLabels: Record<string, string> = {
  NO_FILTER_MATCH: '不符合过滤',
  ALREADY_SEEDED: '已辅种过',
  NOT_NEW: '非新增',
  NAME_BUDGET: '名称召回预算用尽',
  ADD_BUDGET: 'ADD 预算用尽',
  SOURCE_BUDGET: '源处理上限用尽',
  SOURCE_MISSING: '源已消失',
  not_tag: '标签不匹配',
  not_category: '分类不匹配',
  not_path: '目录不匹配',
  not_site: '站点不匹配',
  not_name: '名称不匹配',
  not_size: '体积不匹配',
  not_hash: '不在固定种子内',
  not_seeding: '未完成做种',
  downloader_unavailable: '下载器不可用',
};

let listTimer: ReturnType<typeof setInterval> | null = null;
let detailTimer: ReturnType<typeof setInterval> | null = null;

function stopListPolling(): void {
  if (listTimer !== null) {
    clearInterval(listTimer);
    listTimer = null;
  }
}

function stopDetailPolling(): void {
  if (detailTimer !== null) {
    clearInterval(detailTimer);
    detailTimer = null;
  }
}

/** 列表里有 RUNNING 批次时自动刷新；全部到终态就停。 */
function ensureListPolling(): void {
  stopListPolling();
  if (!props.visible) return;
  if (!batches.value.some((item) => item.status === 'RUNNING')) return;
  listTimer = setInterval(() => {
    void load(true);
  }, 4000);
}

/** 详情抽屉停在进行中的批次时轮询，到终态或关掉抽屉即停。 */
function ensureDetailPolling(): void {
  stopDetailPolling();
  if (!detailVisible.value || detail.value?.status !== 'RUNNING') return;
  detailTimer = setInterval(() => {
    void (async () => {
      const current = detail.value;
      if (!current) {
        stopDetailPolling();
        return;
      }
      try {
        const next = await getCrossSeedBatch(current.id);
        detail.value = next;
        if (next.status !== 'RUNNING') {
          stopDetailPolling();
          void load(true);
        }
      } catch {
        stopDetailPolling();
      }
    })();
  }, 3000);
}

function formatTime(value: string | null): string {
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleString('zh-CN', { hour12: false });
}

function stat(batch: CrossSeedBatch, key: string): number {
  return Number((batch.stats ?? {})[key] ?? 0);
}

function skipSummary(batch: CrossSeedBatch): string {
  const entries = Object.entries(batch.skip_reasons ?? {});
  if (!entries.length) return '—';
  return entries
    .map(([key, value]) => `${skipReasonLabels[key] ?? key} ${value}`)
    .slice(0, 3)
    .join(' · ');
}

async function load(silent = false): Promise<void> {
  if (!silent) loading.value = true;
  try {
    const data = await listCrossSeedBatches({
      taskId: props.taskId ?? undefined,
      result: resultFilter.value || undefined,
      page: page.value,
      pageSize: pageSize.value,
    });
    batches.value = data.items;
    total.value = data.total;
    if (!silent) errorText.value = '';
  } catch (error) {
    if (!silent) errorText.value = toApiProblem(error).message;
  } finally {
    if (!silent) loading.value = false;
    ensureListPolling();
  }
}

async function openDetail(batch: CrossSeedBatch): Promise<void> {
  stopDetailPolling();
  detailVisible.value = true;
  detailLoading.value = true;
  detail.value = null;
  try {
    detail.value = await getCrossSeedBatch(batch.id);
    ensureDetailPolling();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    detailLoading.value = false;
  }
}

function openRun(id: string | null): void {
  if (!id) return;
  runId.value = id;
  runVisible.value = true;
}

/** 重试会另起一条独立运行（不归属当前批次），因此提示用户去执行记录里看结果。 */
async function retryRun(run: CrossSeedRun): Promise<void> {
  busyRun.value = run.id;
  try {
    const result = await retryCrossSeedRun(run.id);
    ElMessage.info(result.detail || '已入队，正在后台重试…');
    if (detail.value) detail.value = await getCrossSeedBatch(detail.value.id);
    else void load(true);
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    busyRun.value = null;
  }
}

async function reconcileRun(run: CrossSeedRun): Promise<void> {
  busyRun.value = run.id;
  try {
    const result = await reconcileCrossSeedRun(run.id);
    ElMessage.success(`对账完成：处理 ${result.reconciled} 条，待处理 ${result.pending} 条`);
    if (detail.value) detail.value = await getCrossSeedBatch(detail.value.id);
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    busyRun.value = null;
  }
}

function changePage(next: number): void {
  page.value = next;
  void load();
}

function changePageSize(size: number): void {
  pageSize.value = size;
  page.value = 1;
  void load();
}

function closeDetail(): void {
  stopDetailPolling();
  detailVisible.value = false;
}

watch(detailVisible, (value) => {
  if (!value) stopDetailPolling();
});

watch(
  () => props.visible,
  (value) => {
    if (!value) {
      stopListPolling();
      stopDetailPolling();
      detailVisible.value = false;
      return;
    }
    page.value = 1;
    resultFilter.value = '';
    void load();
  },
);

watch(resultFilter, () => {
  page.value = 1;
  void load();
});

onBeforeUnmount(() => {
  stopListPolling();
  stopDetailPolling();
});
</script>

<template>
  <el-drawer
    :model-value="visible"
    :title="taskId ? '批次记录（当前任务）' : '批次记录'"
    size="86%"
    @update:model-value="emit('update:visible', $event)"
  >
    <div class="drawer-body">
      <div class="filter-bar">
        <el-select
          v-model="resultFilter"
          placeholder="结果"
          clearable
          size="small"
          class="narrow"
          @change="load"
        >
          <el-option
            v-for="(label, value) in resultLabels"
            :key="value"
            :label="label"
            :value="value"
          />
        </el-select>
        <span class="hint">一条批次 = 一个调度窗口的作用域执行，下挂逐源运行。</span>
      </div>

      <div v-if="errorText" class="banner danger" role="alert">{{ errorText }}</div>

      <el-table
        v-loading="loading"
        :data="batches"
        max-height="560"
        empty-text="还没有执行批次"
        @row-click="openDetail"
      >
        <el-table-column label="开始时间" width="160">
          <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column prop="trigger_label" label="触发" min-width="180" show-overflow-tooltip />
        <el-table-column label="下载器" width="88">
          <template #default="{ row }">{{ (row.downloader_ids || []).length }} 个</template>
        </el-table-column>
        <el-table-column label="目标站点" width="120">
          <template #default="{ row }">{{ (row.target_sites || []).length }} 个</template>
        </el-table-column>
        <el-table-column label="扫描" width="80">
          <template #default="{ row }">{{ stat(row, 'sources') }}</template>
        </el-table-column>
        <el-table-column label="派发" width="80">
          <template #default="{ row }">{{ stat(row, 'runs') }}</template>
        </el-table-column>
        <el-table-column label="新增" width="80">
          <template #default="{ row }">{{ stat(row, 'added') }}</template>
        </el-table-column>
        <el-table-column label="跳过" min-width="200" show-overflow-tooltip>
          <template #default="{ row }">{{ skipSummary(row) }}</template>
        </el-table-column>
        <el-table-column label="状态" width="96">
          <template #default="{ row }">
            <el-tag
              :type="
                row.status === 'COMPLETED' ? 'info' : row.status === 'FAILED' ? 'danger' : 'warning'
              "
              effect="light"
            >
              {{
                row.status === 'COMPLETED' ? '已完成' : row.status === 'FAILED' ? '失败' : '进行中'
              }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="结果" width="96">
          <template #default="{ row }">
            <el-tag v-if="row.result" :type="resultTagType(row.result)" effect="light">
              {{ resultLabels[row.result] ?? row.result }}
            </el-tag>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{
            row.finished_at
              ? `${Math.max(1, Math.round((new Date(row.finished_at).getTime() - new Date(row.started_at).getTime()) / 1000))}s`
              : '—'
          }}</template>
        </el-table-column>
      </el-table>

      <div class="pager">
        <span class="hint">共 {{ total }} 条</span>
        <el-pagination
          layout="sizes, prev, pager, next, jumper"
          :current-page="page"
          :page-size="pageSize"
          :page-sizes="[10, 20, 50, 100]"
          :total="total"
          :pager-count="5"
          @size-change="changePageSize"
          @current-change="changePage"
        />
        <span class="hint">第 {{ page }} / {{ pageCount }} 页</span>
      </div>
    </div>

    <el-drawer
      v-model="detailVisible"
      title="批次详情"
      size="72%"
      append-to-body
      @close="closeDetail"
    >
      <div v-loading="detailLoading" class="drawer-body">
        <template v-if="detail">
          <el-descriptions :column="3" border size="small">
            <el-descriptions-item label="批次">{{ detail.id.slice(0, 8) }}</el-descriptions-item>
            <el-descriptions-item label="状态">{{ detail.status }}</el-descriptions-item>
            <el-descriptions-item label="阶段">{{ detail.phase }}</el-descriptions-item>
            <el-descriptions-item label="扫描做种">{{
              stat(detail, 'considered')
            }}</el-descriptions-item>
            <el-descriptions-item label="命中文件">{{
              stat(detail, 'matched')
            }}</el-descriptions-item>
            <el-descriptions-item label="归并源">{{
              stat(detail, 'sources')
            }}</el-descriptions-item>
            <el-descriptions-item label="派发">{{ stat(detail, 'runs') }}</el-descriptions-item>
            <el-descriptions-item label="新增">{{ stat(detail, 'added') }}</el-descriptions-item>
            <el-descriptions-item label="已存在">{{
              stat(detail, 'existed')
            }}</el-descriptions-item>
            <el-descriptions-item label="失败">{{ stat(detail, 'failed') }}</el-descriptions-item>
            <el-descriptions-item label="跳过">{{ stat(detail, 'skipped') }}</el-descriptions-item>
            <el-descriptions-item label="试运行">{{
              detail.dry_run ? '是' : '否'
            }}</el-descriptions-item>
          </el-descriptions>

          <div v-if="Object.keys(detail.skip_reasons ?? {}).length" class="skip-block">
            <span class="block-title">跳过原因</span>
            <div class="tag-row">
              <el-tag
                v-for="(value, key) in detail.skip_reasons ?? {}"
                :key="key"
                size="small"
                type="info"
              >
                {{ skipReasonLabels[key] ?? key }} {{ value }}
              </el-tag>
            </div>
          </div>

          <div v-if="detail.error_detail" class="banner danger">{{ detail.error_detail }}</div>

          <span class="block-title">逐源运行（{{ (detail.runs ?? []).length }}）</span>
          <el-table :data="detail.runs ?? []" size="small" max-height="300" empty-text="尚未派发">
            <el-table-column
              prop="source_torrent_name"
              label="源种子"
              min-width="220"
              show-overflow-tooltip
            />
            <el-table-column label="目标站点" width="100" prop="target_site_key" />
            <el-table-column label="名称召回" width="90">
              <template #default="{ row }">{{
                row.allow_name_search ? '允许' : '仅索引'
              }}</template>
            </el-table-column>
            <el-table-column label="状态" width="90" prop="status" />
            <el-table-column label="结果" width="96">
              <template #default="{ row }">
                <el-tag v-if="row.result" :type="resultTagType(row.result)" effect="light">
                  {{ resultLabels[row.result] ?? row.result }}
                </el-tag>
                <span v-else>—</span>
              </template>
            </el-table-column>
            <el-table-column prop="error_code" label="错误码" width="180" show-overflow-tooltip />
            <el-table-column label="操作" width="150" fixed="right">
              <template #default="{ row }">
                <div class="table-row-actions">
                  <el-button link size="small" @click="openRun(row.id)">详情</el-button>
                  <el-button
                    link
                    size="small"
                    :loading="busyRun === row.id"
                    :disabled="row.result !== 'FAILED'"
                    @click="retryRun(row)"
                    >重试</el-button
                  >
                  <el-button
                    link
                    size="small"
                    :loading="busyRun === row.id"
                    :disabled="row.result !== 'PENDING_RECONCILE'"
                    @click="reconcileRun(row)"
                    >对账</el-button
                  >
                </div>
              </template>
            </el-table-column>
          </el-table>

          <span class="block-title"
            >源处置明细（共 {{ detail.item_total }}，展示前
            {{ (detail.items ?? []).length }}）</span
          >
          <el-table
            :data="detail.items ?? []"
            size="small"
            max-height="320"
            empty-text="没有命中源"
          >
            <el-table-column
              prop="source_name"
              label="源种子"
              min-width="240"
              show-overflow-tooltip
            />
            <el-table-column label="体积" width="96">
              <template #default="{ row }"
                >{{ (row.size_bytes / 1024 ** 3).toFixed(1) }} GiB</template
              >
            </el-table-column>
            <el-table-column label="状态" width="96" prop="state" />
            <el-table-column label="原因" width="150">
              <template #default="{ row }">
                {{
                  row.skip_reason === 'NONE'
                    ? '—'
                    : (skipReasonLabels[row.skip_reason] ?? row.skip_reason)
                }}
              </template>
            </el-table-column>
            <el-table-column
              prop="skip_detail"
              label="说明"
              min-width="140"
              show-overflow-tooltip
            />
          </el-table>
        </template>
      </div>
    </el-drawer>
  </el-drawer>

  <!-- 必须挂在最外层：嵌套在抽屉里会被父抽屉的层级/裁切吃掉 -->
  <RunDetailDrawer v-model:visible="runVisible" :run-id="runId" />
</template>

<style scoped>
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.filter-bar {
  display: flex;
  align-items: center;
  gap: 10px;
}
.filter-bar :deep(.narrow) {
  width: 160px;
  flex: 0 0 160px;
}
.filter-bar :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
}
.hint {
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
}
.pager {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}
.block-title {
  display: block;
  margin-top: 4px;
  font-size: 13px;
  font-weight: 600;
}
.skip-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
:deep(.el-table__row) {
  cursor: pointer;
}
</style>
