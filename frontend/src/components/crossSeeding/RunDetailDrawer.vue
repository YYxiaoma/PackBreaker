<script setup lang="ts">
import { ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import { getCrossSeedRun, type CrossSeedRunDetail } from '../../api/crossSeeding';
import { RUN_RESULT_LABELS as resultLabels, runResultTagType as resultTagType } from './labels';

const props = defineProps<{ visible: boolean; runId: string | null }>();
const emit = defineEmits<{ 'update:visible': [value: boolean] }>();

const detail = ref<CrossSeedRunDetail | null>(null);
const loading = ref(false);

const strategyLabels: Record<string, string> = {
  KNOWN_MAPPING: '已知映射',
  PIECES_HASH: 'pieces-hash',
  NAME: '名称召回',
  AUTO: '自动',
};
const statusLabels: Record<string, string> = {
  PENDING: '待验证',
  VERIFIED: '已验证',
  REJECTED: '已拒绝',
  ADDED: '已加入',
  SKIPPED: '已跳过',
  FAILED: '失败',
};

function candidateTagType(value: string): 'success' | 'warning' | 'danger' | 'info' {
  if (value === 'ADDED' || value === 'VERIFIED') return 'success';
  if (value === 'REJECTED' || value === 'FAILED') return 'danger';
  if (value === 'PENDING') return 'warning';
  return 'info';
}

async function load(): Promise<void> {
  if (!props.runId) return;
  loading.value = true;
  try {
    detail.value = await getCrossSeedRun(props.runId);
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    loading.value = false;
  }
}

watch(
  () => [props.visible, props.runId],
  ([visible]) => {
    if (visible) void load();
  },
);

function evidenceText(evidence: Record<string, unknown>): string {
  const execution = evidence.execution as Record<string, unknown> | undefined;
  if (execution?.reason) return String(execution.reason);
  const note = evidence.note;
  return note ? String(note) : '—';
}

const triggerLabels: Record<string, string> = {
  MANUAL: '手动执行',
  SCHEDULE: '准点触发',
  CATCH_UP: '停机补跑',
  RETRY: '失败重试',
};

function formatTime(value: string | null): string {
  if (!value) return '—';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? '—' : parsed.toLocaleString('zh-CN', { hour12: false });
}

/** 一条运行代表的窗口范围；正常触发时只显示单个窗口。 */
function windowText(run: CrossSeedRunDetail): string {
  const start = formatTime(run.schedule_window_start ?? run.started_at);
  if (run.catch_up_windows <= 1) return start;
  const end = formatTime(run.schedule_window_end);
  return `${start} – ${end}（共 ${run.catch_up_windows} 个窗口）`;
}
</script>

<template>
  <el-drawer
    :model-value="visible"
    title="执行详情"
    size="52%"
    append-to-body
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-loading="loading" class="detail">
      <template v-if="detail">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="来源">
            {{ detail.source === 'TASK' ? '计划任务' : '手动辅种' }} · {{ detail.trigger_label }}
          </el-descriptions-item>
          <el-descriptions-item label="触发">
            {{ triggerLabels[detail.trigger_kind] ?? detail.trigger_kind }}
          </el-descriptions-item>
          <el-descriptions-item label="调度窗口" :span="2">
            {{ windowText(detail) }}
          </el-descriptions-item>
          <el-descriptions-item label="结果">
            <el-tag :type="resultTagType(detail.result)" effect="light">
              {{ resultLabels[detail.result ?? ''] ?? detail.result ?? '执行中' }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="源种子">{{
            detail.source_torrent_name
          }}</el-descriptions-item>
          <el-descriptions-item label="目标站点">{{
            detail.target_site_key || '—'
          }}</el-descriptions-item>
          <el-descriptions-item label="召回策略">
            {{ strategyLabels[detail.strategy ?? ''] ?? detail.strategy ?? '—' }}
          </el-descriptions-item>
          <el-descriptions-item label="耗时">{{ detail.duration_ms }} ms</el-descriptions-item>
          <el-descriptions-item label="错误码">{{ detail.error_code ?? '—' }}</el-descriptions-item>
          <el-descriptions-item label="种子 hash">{{
            detail.torrent_hash ?? '—'
          }}</el-descriptions-item>
          <el-descriptions-item label="说明" :span="2">{{
            detail.error_detail ?? '—'
          }}</el-descriptions-item>
        </el-descriptions>

        <h3>候选证据</h3>
        <el-table :data="detail.candidates" empty-text="本次执行没有候选">
          <el-table-column prop="site_key" label="站点" width="90" />
          <el-table-column prop="title" label="种子标题" min-width="170" show-overflow-tooltip />
          <el-table-column label="命中方式" width="110">
            <template #default="{ row }">{{
              strategyLabels[row.strategy ?? ''] ?? row.strategy ?? '—'
            }}</template>
          </el-table-column>
          <el-table-column label="状态" width="86">
            <template #default="{ row }">
              <el-tag :type="candidateTagType(row.status)" effect="light">
                {{ statusLabels[row.status] ?? row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="证据" min-width="180">
            <template #default="{ row }">{{ evidenceText(row.evidence ?? {}) }}</template>
          </el-table-column>
        </el-table>
      </template>
      <p v-else class="empty">尚未加载执行详情</p>
    </div>
  </el-drawer>
</template>

<style scoped>
:deep(.el-tag) {
  font-size: 10px;
  height: 24px;
}
.detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
h3 {
  margin: 8px 0 0;
  font-size: 13px;
}
.empty {
  color: var(--muted);
  font-size: 13px;
}
</style>
