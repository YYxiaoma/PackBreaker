<script setup lang="ts">
import { ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  cancelQueueEntry,
  getPublishQueue,
  reAddSeed,
  reconcilePublishItem,
  resolveManualPublishItem,
  retryPublishItem,
  type PublishQueueRecord,
  type PublishQueueResponse,
} from '../../api/publish';

const props = defineProps<{ modelValue: boolean; taskId: string; taskTitle?: string }>();
const emit = defineEmits<{ (event: 'update:modelValue', value: boolean): void }>();

const loading = ref(false);
const error = ref<string | null>(null);
const queue = ref<PublishQueueResponse | null>(null);
const busyId = ref('');
const expanded = ref<string[]>([]);

const STATUS_LABEL: Record<string, string> = {
  WAITING: '排队中',
  RUNNING: '发布中',
  DONE: '已完成',
  FAILED: '失败',
  CANCELED: '已取消',
  APPROVED: '待发布',
  PUBLISHING: '发布中',
  SUBMITTED: '已提交',
  SEEDING: '做种中',
  NEEDS_MANUAL: '需人工',
  REJECTED: '已驳回',
  FAILED_ITEM: '失败',
  CANCELED_ITEM: '已取消',
};

function statusLabel(record: PublishQueueRecord): string {
  if (record.item_status === 'SEEDING') return '做种中';
  if (record.item_status === 'SUBMITTED') return '已提交';
  if (record.item_status === 'NEEDS_MANUAL') return '需人工';
  if (record.item_status === 'FAILED') return '失败';
  if (record.item_status === 'REJECTED') return '已驳回';
  if (record.item_status === 'PUBLISHING') return '发布中';
  if (record.state === 'WAITING') return '排队中';
  if (record.state === 'RUNNING') return '发布中';
  if (record.state === 'CANCELED') return '已取消';
  if (record.state === 'DONE') return '已完成';
  return STATUS_LABEL[record.state] ?? record.item_status;
}

function tone(record: PublishQueueRecord): string {
  if (record.item_status === 'SEEDING' || record.item_status === 'SUBMITTED') return 'success';
  if (
    record.item_status === 'NEEDS_MANUAL' ||
    record.state === 'WAITING' ||
    record.state === 'RUNNING' ||
    record.item_status === 'PUBLISHING'
  )
    return 'warning';
  if (record.item_status === 'FAILED' || record.item_status === 'REJECTED') return 'danger';
  return 'info';
}

function seedName(record: PublishQueueRecord): string {
  return record.seed_title || '（未命名种子）';
}

async function load(): Promise<void> {
  if (!props.taskId) return;
  loading.value = true;
  error.value = null;
  try {
    queue.value = await getPublishQueue(props.taskId);
    const alive = new Set(queue.value.records.map((item) => item.item_id));
    expanded.value = expanded.value.filter((id) => alive.has(id));
  } catch (caught) {
    error.value = toApiProblem(caught).message;
  } finally {
    loading.value = false;
  }
}

async function act(
  record: PublishQueueRecord,
  kind: 'retry' | 're-add' | 'reconcile' | 'cancel' | 'manual',
): Promise<void> {
  busyId.value = record.item_id;
  try {
    if (kind === 'retry') {
      await retryPublishItem(record.item_id);
      ElMessage.success('已重新加入发布队列');
    } else if (kind === 're-add') {
      const result = await reAddSeed(record.item_id);
      ElMessage.success(result.action === 'ADD_TRACKERS' ? '已追加目标站 tracker' : '已重新加种');
    } else if (kind === 'reconcile') {
      const result = await reconcilePublishItem(record.item_id);
      if (result.result === 'NOT_FOUND') {
        ElMessage.warning(result.message || '回查未找到已提交种子，已保留需人工处理');
      } else {
        ElMessage.success(result.message || '回查成功，已确认提交');
      }
    } else if (kind === 'manual') {
      const result = await resolveManualPublishItem(record.item_id, 'auto');
      const actionLabels: Record<string, string> = {
        reconcile: '已自动回查并确认结果',
        re_add_seed: '已自动执行加种补偿',
        retry: '已自动重新加入发布队列',
      };
      if (result.result === 'NOT_FOUND') {
        ElMessage.warning(result.message || '回查未找到已提交种子，仍保留需人工处理');
      } else {
        ElMessage.success(result.message || actionLabels[result.action ?? ''] || '人工处理已执行');
      }
    } else {
      await cancelQueueEntry(record.entry_id);
      ElMessage.success('已取消排队');
    }
    await load();
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    busyId.value = '';
  }
}

async function retryAllFailed(): Promise<void> {
  const failed = queue.value?.records.filter((item) => item.can_retry) ?? [];
  if (!failed.length) {
    ElMessage.info('没有可重试的失败记录');
    return;
  }
  for (const record of failed) {
    try {
      await retryPublishItem(record.item_id);
    } catch (caught) {
      ElMessage.error(`${record.target_site_name}：${toApiProblem(caught).message}`);
    }
  }
  ElMessage.success(`已重试 ${failed.length} 条失败记录`);
  await load();
}

async function reAddAllFailed(): Promise<void> {
  const failed = queue.value?.records.filter((item) => item.can_re_add_seed) ?? [];
  if (!failed.length) {
    ElMessage.info('没有需要补加种的记录');
    return;
  }
  for (const record of failed) {
    try {
      await reAddSeed(record.item_id);
    } catch (caught) {
      ElMessage.error(`${record.target_site_name}：${toApiProblem(caught).message}`);
    }
  }
  ElMessage.success(`已补加种 ${failed.length} 条记录`);
  await load();
}

function toggleExpand(itemId: string): void {
  const index = expanded.value.indexOf(itemId);
  if (index >= 0) expanded.value.splice(index, 1);
  else expanded.value.push(itemId);
}

watch(
  () => [props.modelValue, props.taskId] as const,
  ([visible]) => {
    if (visible) void load();
  },
  { immediate: true },
);
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    width="1100px"
    top="6vh"
    destroy-on-close
    @update:model-value="(value: boolean) => emit('update:modelValue', value)"
  >
    <template #header>
      <div class="queue-head">
        <div>
          <span class="queue-title">发布队列</span>
          <span class="queue-sub">{{ taskTitle || queue?.task_title || '' }}</span>
        </div>
      </div>
    </template>

    <div v-if="error" class="queue-error">
      <el-alert :title="error" type="error" :closable="false" show-icon />
    </div>

    <div class="queue-stats">
      <div class="stat-chip success">
        <span class="queue-dot" /> 成功 <strong>{{ queue?.counts.success ?? 0 }}</strong>
      </div>
      <div class="stat-chip info">
        <span class="queue-dot" /> 已存在 <strong>{{ queue?.counts.existing ?? 0 }}</strong>
      </div>
      <div class="stat-chip danger">
        <span class="queue-dot" /> 失败 <strong>{{ queue?.counts.failed ?? 0 }}</strong>
      </div>
      <div class="stat-chip primary">
        <span class="queue-dot" /> 排队 <strong>{{ queue?.counts.queued ?? 0 }}</strong>
      </div>
      <div class="stat-chip warning">
        <span class="queue-dot" /> 待人工 <strong>{{ queue?.counts.needs_manual ?? 0 }}</strong>
      </div>
      <div class="stats-grow" />
      <el-button size="small" @click="retryAllFailed">重试全部失败</el-button>
      <el-button size="small" @click="reAddAllFailed">一键补加种</el-button>
      <el-button size="small" @click="load">刷新</el-button>
    </div>

    <el-skeleton v-if="loading && !queue" :rows="5" animated />
    <el-empty
      v-else-if="!queue || !queue.records.length"
      description="还没有发布记录"
      :image-size="72"
    />
    <div v-else class="queue-table-wrap">
      <table class="queue-table">
        <thead>
          <tr>
            <th style="width: 210px">种子 / 来源</th>
            <th style="width: 92px">目标站</th>
            <th style="width: 92px">状态</th>
            <th style="width: 52px">尝试</th>
            <th style="width: 130px">入队 → 完成</th>
            <th style="width: 150px">发布链接</th>
            <th style="width: 120px">加种结果</th>
            <th>错误摘要</th>
            <th style="width: 150px">操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="record in queue.records" :key="record.entry_id">
            <tr>
              <td class="seed-cell">
                <el-tooltip
                  :content="seedName(record)"
                  placement="top-start"
                  :show-after="250"
                  popper-class="seed-title-tooltip"
                >
                  <div class="seed-title">{{ seedName(record) }}</div>
                </el-tooltip>
                <div class="tiny">来源 ID {{ record.source_id.slice(0, 8) }}</div>
              </td>
              <td>{{ record.target_site_name }}</td>
              <td>
                <span class="q-status" :class="tone(record)"><i />{{ statusLabel(record) }}</span>
              </td>
              <td>{{ record.attempts }}</td>
              <td class="tiny">
                {{ record.scheduled_at.slice(11, 16) }} →
                {{ record.finished_at ? record.finished_at.slice(11, 16) : '—' }}
              </td>
              <td class="tiny">
                <a v-if="record.remote_url" :href="record.remote_url" target="_blank" rel="noopener"
                  >查看种子 ↗</a
                >
                <span v-else>—</span>
              </td>
              <td class="tiny">
                <template v-if="record.item_status === 'SEEDING'">
                  <span class="ok-text">已加种</span>
                  <div>{{ record.seed_hash?.slice(0, 10) }}…</div>
                </template>
                <template v-else-if="record.item_status === 'NEEDS_MANUAL'">
                  <span class="warn-text">待处理</span>
                  <div>补偿重试中</div>
                </template>
                <span v-else>—</span>
              </td>
              <td class="tiny error-text">
                <template v-if="record.error_code || record.error_message">
                  <code>{{ record.error_code }}</code> {{ record.error_message }}
                </template>
                <span v-else>—</span>
              </td>
              <td>
                <div class="row-ops">
                  <el-button
                    v-if="record.can_resolve_manual"
                    link
                    type="danger"
                    size="small"
                    :loading="busyId === record.item_id"
                    @click="act(record, 'manual')"
                    >人工处理</el-button
                  >
                  <el-button
                    v-if="record.can_reconcile"
                    link
                    type="primary"
                    size="small"
                    :loading="busyId === record.item_id"
                    @click="act(record, 'reconcile')"
                    >回查结果</el-button
                  >
                  <el-button
                    v-if="record.can_re_add_seed"
                    link
                    type="primary"
                    size="small"
                    :loading="busyId === record.item_id"
                    @click="act(record, 're-add')"
                    >重新加种</el-button
                  >
                  <el-button
                    v-if="record.can_retry"
                    link
                    type="primary"
                    size="small"
                    :loading="busyId === record.item_id"
                    @click="act(record, 'retry')"
                    >重试</el-button
                  >
                  <el-button
                    v-if="record.can_cancel"
                    link
                    type="warning"
                    size="small"
                    :loading="busyId === record.item_id"
                    @click="act(record, 'cancel')"
                    >取消排队</el-button
                  >
                  <el-button link type="primary" size="small" @click="toggleExpand(record.item_id)">
                    {{ expanded.includes(record.item_id) ? '收起日志' : '查看日志' }}
                  </el-button>
                </div>
              </td>
            </tr>
            <tr v-if="expanded.includes(record.item_id)" class="log-row">
              <td colspan="9">
                <div class="log-panel">
                  <div class="log-title">
                    发布日志 · {{ record.target_site_name }} <span class="tiny">已脱敏</span>
                  </div>
                  <div v-if="!record.journals.length" class="tiny">暂无日志</div>
                  <div v-for="(journal, index) in record.journals" :key="index" class="log-line">
                    <span class="log-time">{{ journal.at.slice(11, 19) }}</span>
                    <span class="log-action">{{ journal.action }}</span>
                    <span
                      :class="
                        journal.result === 'OK'
                          ? 'ok-text'
                          : journal.result === 'FAILED'
                            ? 'error-text'
                            : 'warn-text'
                      "
                      >{{ journal.result }}</span
                    >
                    <span>{{ journal.summary }}</span>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <template #footer>
      <div class="queue-foot">
        <span class="tiny">发布记录保留 180 天 · 日志保留 90 天</span>
        <el-button @click="emit('update:modelValue', false)">关闭</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.queue-head {
  display: flex;
  align-items: baseline;
  gap: 12px;
}
.queue-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--ink);
}
.queue-sub {
  margin-left: 10px;
  font-size: 12px;
  color: var(--muted);
}
.queue-stats {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.stat-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  background: #f7f9fc;
  border-radius: 8px;
  font-size: 12px;
  color: var(--ink);
}
.stat-chip strong {
  font-size: 14px;
  color: inherit;
}
.stat-chip.success {
  background: #ecfdf3;
  color: #15803d;
}
.stat-chip.info {
  background: #f1f5f9;
  color: #475569;
}
.stat-chip.danger {
  background: #fef2f2;
  color: #b91c1c;
}
.stat-chip.primary {
  background: #eff6ff;
  color: #1d4ed8;
}
.stat-chip.warning {
  background: #fff7e6;
  color: #b45309;
}
.queue-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
  flex-shrink: 0;
  background: currentColor;
}
.stats-grow {
  flex: 1;
}
.queue-table {
  width: 100%;
  border-collapse: collapse;
}
.queue-table th {
  text-align: left;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
  background: #f7f9fc;
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
}
.queue-table td {
  padding: 10px;
  border-bottom: 1px solid var(--line);
  font-size: 12px;
  vertical-align: top;
}
.seed-cell {
  width: 210px;
  max-width: 210px;
}
.seed-title {
  display: block;
  width: 100%;
  max-width: 190px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink);
  font-weight: 500;
  line-height: 1.5;
}
:global(.seed-title-tooltip) {
  max-width: 520px;
  line-height: 1.5;
  word-break: break-all;
}
.tiny {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}
.q-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  white-space: nowrap;
}
.q-status i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}
.q-status.success {
  background: #e9f9ef;
  color: #15803d;
}
.q-status.warning {
  background: #fff7e6;
  color: #b45309;
}
.q-status.danger {
  background: #fef2f2;
  color: #b91c1c;
}
.q-status.info {
  background: #f1f5f9;
  color: #475569;
}
.ok-text {
  color: #15803d;
}
.warn-text {
  color: #b45309;
}
.error-text {
  color: #b91c1c;
}
.row-ops {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
}
.row-ops .el-button + .el-button {
  margin-left: 0;
}
.log-row td {
  background: #fafbfd;
}
.log-panel {
  background: #f7f9fc;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
}
.log-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink);
  margin-bottom: 6px;
  display: flex;
  justify-content: space-between;
}
.log-line {
  display: flex;
  gap: 10px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 11px;
  line-height: 1.9;
  color: #334155;
  word-break: break-all;
}
.log-time {
  color: var(--muted);
  flex-shrink: 0;
}
.log-action {
  color: #216be5;
  flex-shrink: 0;
}
.queue-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.queue-error {
  margin-bottom: 10px;
}
.queue-table-wrap {
  max-height: 56vh;
  overflow: auto;
}
</style>
