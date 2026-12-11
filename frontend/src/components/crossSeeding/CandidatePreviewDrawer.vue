<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { RefreshCw } from '@lucide/vue';
import { toApiProblem } from '../../api/client';
import {
  executeCrossSeed,
  previewCrossSeed,
  waitForCrossSeedRun,
  type CrossSeedCandidate,
  type CrossSeedSource,
} from '../../api/crossSeeding';

const props = defineProps<{
  visible: boolean;
  source: CrossSeedSource | null;
  sites: Array<{ key: string; label: string }>;
}>();

const emit = defineEmits<{
  'update:visible': [value: boolean];
  executed: [runId: string | null];
  'open-records': [taskId: string | null];
}>();

const targetSites = ref<string[]>([]);
const strategy = ref<'AUTO' | 'PIECES_FIRST' | 'NAME_ONLY'>('AUTO');
const candidates = ref<CrossSeedCandidate[]>([]);
const planDigest = ref('');
const layers = ref<string[]>([]);
const previewing = ref(false);
const executing = ref(false);
const errorText = ref('');

const strategyLabels: Record<string, string> = {
  KNOWN_MAPPING: '已知映射',
  PIECES_HASH: 'pieces-hash',
  NAME: '名称召回',
};
const confidenceLabels: Record<string, string> = {
  HIGH: '高',
  MEDIUM: '中',
  LOW: '低',
};
const statusLabels: Record<string, string> = {
  PENDING: '待验证',
  VERIFIED: '已验证',
  REJECTED: '已拒绝',
  ADDED: '已加入',
  SKIPPED: '已跳过',
  FAILED: '失败',
};

const fingerprint = computed(() => {
  const value = (props.source?.fingerprint ?? {}) as Record<string, unknown>;
  const pieces = String(value.pieces_hash ?? '');
  if (pieces) return `pieces:${pieces.slice(0, 16)}`;
  const merkle = String(value.v2_merkle_root ?? '');
  if (merkle) return `merkle:${merkle.slice(0, 16)}`;
  return '仅名称（无内容指纹）';
});

const fileCount = computed(() => {
  const value = (props.source?.fingerprint ?? {}) as Record<string, unknown>;
  return Number(value.file_count ?? 1);
});

function reset(): void {
  const own = props.source?.site_key ?? '';
  targetSites.value = props.sites.map((item) => item.key).filter((key) => key !== own);
  strategy.value = 'AUTO';
  candidates.value = [];
  planDigest.value = '';
  layers.value = [];
  errorText.value = '';
}

watch(
  () => props.visible,
  (value) => {
    if (value) reset();
  },
);

function close(): void {
  emit('update:visible', false);
}

async function runPreview(): Promise<void> {
  if (!props.source) return;
  if (!targetSites.value.length) {
    ElMessage.warning('至少选择一个目标站点');
    return;
  }
  previewing.value = true;
  errorText.value = '';
  try {
    const result = await previewCrossSeed({
      source_key: props.source.source_key,
      target_sites: targetSites.value,
      recall_strategy: strategy.value,
      dry_run: true,
    });
    candidates.value = result.candidates;
    planDigest.value = result.plan_digest;
    layers.value = result.layers ?? [];
    if (!result.candidates.length) {
      ElMessage.info('未找到可用候选，可切换召回策略或检查站点凭证');
    }
  } catch (error) {
    errorText.value = toApiProblem(error).message;
  } finally {
    previewing.value = false;
  }
}

async function submit(dryRun: boolean): Promise<void> {
  if (!planDigest.value) {
    ElMessage.warning('请先生成候选预览');
    return;
  }
  try {
    await ElMessageBox.confirm(
      dryRun
        ? `将按当前计划试运行，${candidates.value.length} 个候选只记录、不写入下载器。`
        : `将对 ${candidates.value.length} 个候选逐一做 Piece 验证，通过后以暂停状态加入下载器并启动做种。确认执行？`,
      dryRun ? '确认试运行' : '确认执行',
      { type: dryRun ? 'info' : 'warning', confirmButtonText: '确认', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  executing.value = true;
  try {
    const result = await executeCrossSeed({
      plan_digest: planDigest.value,
      expected_candidate_count: candidates.value.length,
      dry_run: dryRun,
    });
    if (dryRun) {
      ElMessage.success(result.detail || '试运行已记录');
      emit('executed', result.run_id);
      emit('open-records', null);
      close();
      return;
    }
    ElMessage.info('已入队，正在后台执行 Piece 验证与 ADD…');
    const detail = await waitForCrossSeedRun(result.run_id);
    if (detail) {
      const summary = detail.error_detail || detail.result || '执行结束';
      if (detail.result === 'SUCCESS' || detail.result === 'EXISTS') {
        ElMessage.success(summary);
      } else {
        ElMessage.warning(summary);
      }
    } else {
      ElMessage.info('仍在后台执行，可在执行记录里查看进度');
    }
    emit('executed', result.run_id);
    emit('open-records', null);
    close();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    executing.value = false;
  }
}

function sizeDelta(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—';
  if (value === 0) return '0.0%';
  const base = props.source?.size_bytes ?? 0;
  if (!base) return `${value} B`;
  return `${((value / base) * 100).toFixed(1)}%`;
}
</script>

<template>
  <el-drawer
    :model-value="visible"
    title="执行计划预览"
    size="46%"
    :close-on-click-modal="false"
    @update:model-value="emit('update:visible', $event)"
  >
    <div v-if="source" class="drawer-body">
      <div v-if="errorText" class="banner danger" role="alert">{{ errorText }}</div>

      <section>
        <h3>源与内容</h3>
        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="源种子">
            {{ source.name }} · {{ source.site_key || '未知站点' }}
          </el-descriptions-item>
          <el-descriptions-item label="内容指纹">{{ fingerprint }}</el-descriptions-item>
          <el-descriptions-item label="本地保存路径">{{ source.save_path }}</el-descriptions-item>
          <el-descriptions-item label="文件数量">{{ fileCount }}</el-descriptions-item>
          <el-descriptions-item label="可用召回策略">
            {{ source.strategies.map((item) => strategyLabels[item] ?? item).join('、') }}
          </el-descriptions-item>
        </el-descriptions>
      </section>

      <section>
        <h3>目标站点与候选</h3>
        <div class="preview-bar">
          <el-select
            v-model="targetSites"
            multiple
            filterable
            placeholder="选择 B 站"
            class="site-select"
          >
            <el-option
              v-for="item in sites"
              :key="item.key"
              :label="item.label"
              :value="item.key"
            />
          </el-select>
          <el-select v-model="strategy" class="strategy-select">
            <el-option label="自动" value="AUTO" />
            <el-option label="优先 pieces-hash" value="PIECES_FIRST" />
            <el-option label="仅名称" value="NAME_ONLY" />
          </el-select>
          <el-button :loading="previewing" type="primary" @click="runPreview">
            <RefreshCw :size="14" /> 生成候选
          </el-button>
        </div>

        <el-table :data="candidates" size="small" max-height="300" empty-text="尚未生成候选">
          <el-table-column prop="site_key" label="目标站" width="86" />
          <el-table-column prop="title" label="种子标题" min-width="170" show-overflow-tooltip />
          <el-table-column
            prop="remote_torrent_id"
            label="种子 ID"
            width="110"
            show-overflow-tooltip
          />
          <el-table-column label="命中方式" width="100">
            <template #default="{ row }">{{
              strategyLabels[row.strategy] ?? row.strategy
            }}</template>
          </el-table-column>
          <el-table-column label="大小差" width="80">
            <template #default="{ row }">{{ sizeDelta(row.size_delta_bytes) }}</template>
          </el-table-column>
          <el-table-column label="置信度" width="76">
            <template #default="{ row }">{{
              confidenceLabels[row.confidence ?? ''] ?? '—'
            }}</template>
          </el-table-column>
          <el-table-column label="状态" width="84">
            <template #default="{ row }">{{ statusLabels[row.status] ?? row.status }}</template>
          </el-table-column>
        </el-table>
        <p class="hint">
          <template v-if="layers.length">
            本次召回层：{{ layers.map((item) => strategyLabels[item] ?? item).join(' → ') }} ·
          </template>
          候选只做召回证据；加种前仍要过本地完整 Piece 验证。
        </p>
      </section>

      <section>
        <h3>执行边界</h3>
        <ul class="bounds">
          <li>仅复用原路径，不做 Hardlink / COPY 物化</li>
          <li>执行前进行 Piece 级内容验证，未达证据等级直接拒绝</li>
          <li>ADD 前查询下载器同 hash，已存在只记「已存在」</li>
          <li>写入 operation journal，响应丢失先对账不重发</li>
          <li>自动批准关闭时需要人工确认执行</li>
        </ul>
      </section>
    </div>

    <template #footer>
      <div class="footer">
        <el-button @click="close">取消</el-button>
        <el-button :loading="executing" :disabled="!planDigest" @click="submit(true)"
          >仅试运行</el-button
        >
        <el-button
          type="primary"
          :loading="executing"
          :disabled="!planDigest"
          @click="submit(false)"
        >
          确认执行
        </el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
h3 {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}
.preview-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}
.site-select {
  flex: 1 1 200px;
}
.strategy-select {
  width: 150px;
}
.bounds {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.8;
}
.hint {
  margin: 6px 0 0;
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
.footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
