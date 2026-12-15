<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  createCrossSeedTask,
  getCrossSeedFacets,
  previewCrossSeedScope,
  updateCrossSeedTask,
  type CrossSeedFacets,
  type CrossSeedFilterPayload,
  type CrossSeedScopePreview,
  type CrossSeedTask,
  type CrossSeedTaskInput,
} from '../../api/crossSeeding';

interface DownloaderOption {
  id: string;
  name: string;
  type: string;
}

const props = defineProps<{
  visible: boolean;
  downloaders: DownloaderOption[];
  sites: Array<{ key: string; label: string }>;
  task?: CrossSeedTask | null;
}>();

const emit = defineEmits<{
  'update:visible': [value: boolean];
  created: [];
}>();

const saving = ref(false);
const previewing = ref(false);
const facets = ref<CrossSeedFacets | null>(null);
const facetsLoading = ref(false);
const preview = ref<CrossSeedScopePreview | null>(null);

const form = reactive({
  name: '',
  downloaderIds: [] as string[],
  targetSites: [] as string[],
  recallStrategy: 'AUTO' as 'AUTO' | 'PIECES_FIRST' | 'NAME_ONLY',
  tagMode: 'ANY' as 'ANY' | 'ALL' | 'NONE',
  tags: [] as string[],
  categoryMode: 'INCLUDE' as 'INCLUDE' | 'EXCLUDE',
  categories: [] as string[],
  includePaths: '',
  excludePaths: '',
  includeNames: '',
  excludeNames: '',
  minSizeGb: null as number | null,
  maxSizeGb: null as number | null,
  maxSources: 2000,
  maxAdds: 50,
  maxNameSearch: 20,
  skipSeeded: true,
  onlyNew: true,
  scheduleMode: 'MANUAL' as 'MANUAL' | 'CRON' | 'INTERVAL',
  cronExpression: '0 4 * * *',
  intervalMinutes: 1440,
  catchUpMode: 'SINGLE' as 'NONE' | 'SINGLE' | 'PER_WINDOW',
  catchUpMaxWindows: 6,
  catchUpLookbackMinutes: 1440,
  dryRun: false,
  notify: true,
  status: 'ENABLED' as 'ENABLED' | 'PAUSED',
});

const isEdit = computed(() => Boolean(props.task));
const title = computed(() => (isEdit.value ? '编辑辅种任务' : '新建辅种任务'));
const downloaderCount = computed(() => props.downloaders.length);

function splitLines(value: string): string[] {
  return value
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function splitWords(value: string): string[] {
  return value
    .split(/[\s,，]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseFilters(payload: Record<string, unknown> | undefined): void {
  const filters = (payload ?? {}) as CrossSeedFilterPayload;
  form.tagMode = (filters.tags?.mode ?? 'ANY') as typeof form.tagMode;
  form.tags = [...(filters.tags?.values ?? [])];
  form.categoryMode = (filters.categories?.mode ?? 'INCLUDE') as typeof form.categoryMode;
  form.categories = [...(filters.categories?.values ?? [])];
  form.includePaths = (filters.paths?.include ?? []).join('\n');
  form.excludePaths = (filters.paths?.exclude ?? []).join('\n');
  form.includeNames = (filters.names?.include ?? []).join(' ');
  form.excludeNames = (filters.names?.exclude ?? []).join(' ');
  const min = filters.sizes?.min_bytes;
  const max = filters.sizes?.max_bytes;
  form.minSizeGb = min ? Math.round((min / 1024 ** 3) * 100) / 100 : null;
  form.maxSizeGb = max ? Math.round((max / 1024 ** 3) * 100) / 100 : null;
}

function reset(): void {
  const task = props.task;
  form.name = task?.name ?? '';
  form.downloaderIds = [...(task?.source_downloader_ids ?? [])];
  form.targetSites = [...(task?.target_sites ?? [])];
  form.recallStrategy = (task?.recall_strategy ?? 'AUTO') as typeof form.recallStrategy;
  form.maxSources = task?.max_sources_per_run ?? 2000;
  form.maxAdds = task?.max_adds_per_run ?? 50;
  form.maxNameSearch = task?.max_name_search_per_run ?? 20;
  form.skipSeeded = task?.skip_seeded_sites ?? true;
  form.onlyNew = task?.only_new_since_last_run ?? true;
  form.scheduleMode = (task?.schedule_mode ?? 'MANUAL') as typeof form.scheduleMode;
  form.cronExpression = task?.cron_expression ?? '0 4 * * *';
  form.intervalMinutes = task?.interval_minutes ?? 1440;
  form.catchUpMode = (task?.catch_up_mode ?? 'SINGLE') as typeof form.catchUpMode;
  form.catchUpMaxWindows = task?.catch_up_max_windows ?? 6;
  form.catchUpLookbackMinutes = task?.catch_up_lookback_minutes ?? 1440;
  form.dryRun = task?.dry_run ?? false;
  form.notify = task?.notify ?? true;
  form.status = (task?.status ?? 'ENABLED') as typeof form.status;
  parseFilters(task?.source_filters as Record<string, unknown> | undefined);
  preview.value = null;
  void loadFacets();
}

async function loadFacets(): Promise<void> {
  facetsLoading.value = true;
  try {
    facets.value = await getCrossSeedFacets(form.downloaderIds);
  } catch {
    // 候选值只是输入提示，拉不到不影响手填
    facets.value = null;
  } finally {
    facetsLoading.value = false;
  }
}

watch(
  () => props.visible,
  (value) => {
    if (value) reset();
  },
);

watch(
  () => form.downloaderIds.join(','),
  (value, previous) => {
    if (!props.visible || value === previous) return;
    preview.value = null;
    void loadFacets();
  },
);

function buildFilters(): CrossSeedFilterPayload {
  return {
    tags: { mode: form.tagMode, values: form.tags },
    categories: { mode: form.categoryMode, values: form.categories },
    paths: { include: splitLines(form.includePaths), exclude: splitLines(form.excludePaths) },
    names: { include: splitWords(form.includeNames), exclude: splitWords(form.excludeNames) },
    sizes: {
      min_bytes: form.minSizeGb ? Math.round(form.minSizeGb * 1024 ** 3) : null,
      max_bytes: form.maxSizeGb ? Math.round(form.maxSizeGb * 1024 ** 3) : null,
    },
    hashes: [],
  };
}

/** 试算只依赖下载器与过滤器，不要求任务名、目标站点或调度配置。 */
function validateScope(): string | null {
  if (!form.downloaderIds.length) return '至少选择一个要扫描的下载器';
  if (form.maxAdds < 1 || form.maxAdds > 500) return '单轮最多添加必须位于 1 到 500 之间';
  if (form.maxNameSearch < 0 || form.maxNameSearch > 500) {
    return '名称召回预算必须位于 0 到 500 之间';
  }
  if (form.minSizeGb && form.maxSizeGb && form.minSizeGb > form.maxSizeGb) {
    return '体积下限不能大于上限';
  }
  return null;
}

function validate(): string | null {
  if (!form.name.trim()) return '请填写任务名';
  if (!form.downloaderIds.length) return '至少选择一个要扫描的下载器';
  if (!form.targetSites.length) return '至少选择一个目标站点';
  if (form.scheduleMode === 'CRON' && !form.cronExpression.trim()) return '请填写 cron 表达式';
  if (
    form.scheduleMode === 'INTERVAL' &&
    (form.intervalMinutes < 5 || form.intervalMinutes > 10080)
  ) {
    return '固定间隔必须位于 5 到 10080 分钟之间';
  }
  if (form.maxAdds < 1 || form.maxAdds > 500) return '单轮最多添加必须位于 1 到 500 之间';
  if (form.maxNameSearch < 0 || form.maxNameSearch > 500) {
    return '名称召回预算必须位于 0 到 500 之间';
  }
  if (form.minSizeGb && form.maxSizeGb && form.minSizeGb > form.maxSizeGb) {
    return '体积下限不能大于上限';
  }
  return null;
}

async function runScopePreview(): Promise<void> {
  const problem = validateScope();
  if (problem) {
    ElMessage.warning(problem);
    return;
  }
  previewing.value = true;
  try {
    preview.value = await previewCrossSeedScope({
      source_downloader_ids: form.downloaderIds,
      source_filters: buildFilters(),
    });
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    previewing.value = false;
  }
}

function close(): void {
  emit('update:visible', false);
}

async function submit(): Promise<void> {
  const problem = validate();
  if (problem) {
    ElMessage.warning(problem);
    return;
  }
  const payload: CrossSeedTaskInput = {
    name: form.name.trim(),
    source_downloader_ids: form.downloaderIds,
    source_filters: buildFilters(),
    target_sites: form.targetSites,
    recall_strategy: form.recallStrategy,
    max_sources_per_run: form.maxSources,
    max_adds_per_run: form.maxAdds,
    max_name_search_per_run: form.maxNameSearch,
    skip_seeded_sites: form.skipSeeded,
    only_new_since_last_run: form.onlyNew,
    schedule_mode: form.scheduleMode,
    cron_expression: form.scheduleMode === 'CRON' ? form.cronExpression.trim() : null,
    interval_minutes: form.scheduleMode === 'INTERVAL' ? form.intervalMinutes : null,
    catch_up_mode: form.catchUpMode,
    catch_up_max_windows: form.catchUpMaxWindows,
    catch_up_lookback_minutes: form.catchUpLookbackMinutes,
    dry_run: form.dryRun,
    notify: form.notify,
  };
  saving.value = true;
  try {
    if (props.task) {
      await updateCrossSeedTask(props.task.id, props.task.version, {
        ...payload,
        status: form.status,
      });
      ElMessage.success('计划任务已更新');
    } else {
      await createCrossSeedTask(payload);
      ElMessage.success('计划任务已创建');
    }
    emit('created');
    close();
  } catch (error) {
    ElMessage.error(toApiProblem(error).message);
  } finally {
    saving.value = false;
  }
}

const reasonLabels: Record<string, string> = {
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

function formatSize(value: number): string {
  if (!value) return '—';
  const gib = value / 1024 ** 3;
  return gib >= 1 ? `${gib.toFixed(1)} GiB` : `${(value / 1024 ** 2).toFixed(0)} MiB`;
}
</script>

<template>
  <el-dialog
    :model-value="visible"
    :title="title"
    width="760px"
    top="5vh"
    class="scope-task-dialog"
    :close-on-click-modal="false"
    @update:model-value="emit('update:visible', $event)"
  >
    <el-form label-width="104px" label-position="right" size="default">
      <el-form-item label="任务名" required>
        <el-input v-model="form.name" maxlength="255" placeholder="例如：全站电影每日辅种" />
      </el-form-item>

      <el-form-item label="扫描下载器" required>
        <el-select
          v-model="form.downloaderIds"
          multiple
          filterable
          placeholder="选择要扫描的下载器（其中所有做种都会被评估）"
          style="width: 100%"
        >
          <el-option
            v-for="item in downloaders"
            :key="item.id"
            :label="`${item.name} · ${item.type}`"
            :value="item.id"
          />
        </el-select>
        <p class="form-hint">
          任务绑定「下载器 + 过滤条件」，每轮自动纳入新增种子；共
          {{ downloaderCount }} 个可用下载器。
        </p>
      </el-form-item>

      <el-divider content-position="left">过滤条件（留空表示不限）</el-divider>

      <el-form-item label="标签">
        <div class="inline-row">
          <el-select v-model="form.tagMode" style="width: 96px">
            <el-option label="任一" value="ANY" />
            <el-option label="全部" value="ALL" />
            <el-option label="排除" value="NONE" />
          </el-select>
          <el-select
            v-model="form.tags"
            multiple
            filterable
            allow-create
            default-first-option
            :loading="facetsLoading"
            placeholder="选择或输入标签"
            style="flex: 1"
          >
            <el-option
              v-for="item in facets?.tags ?? []"
              :key="item.value"
              :label="`${item.value}（${item.count}）`"
              :value="item.value"
            />
          </el-select>
        </div>
      </el-form-item>

      <el-form-item label="分类">
        <div class="inline-row">
          <el-select v-model="form.categoryMode" style="width: 96px">
            <el-option label="包含" value="INCLUDE" />
            <el-option label="排除" value="EXCLUDE" />
          </el-select>
          <el-select
            v-model="form.categories"
            multiple
            filterable
            allow-create
            default-first-option
            :loading="facetsLoading"
            placeholder="下载器分类（qB 分类 / TR 目录）"
            style="flex: 1"
          >
            <el-option
              v-for="item in facets?.categories ?? []"
              :key="item.value"
              :label="`${item.value}（${item.count}）`"
              :value="item.value"
            />
          </el-select>
        </div>
      </el-form-item>

      <el-form-item label="包含目录">
        <el-input
          v-model="form.includePaths"
          type="textarea"
          :rows="2"
          placeholder="每行一个路径前缀，例如 /downloads/movie"
        />
      </el-form-item>
      <el-form-item label="排除目录">
        <el-input
          v-model="form.excludePaths"
          type="textarea"
          :rows="2"
          placeholder="每行一个路径前缀，优先级高于包含目录"
        />
      </el-form-item>
      <el-form-item v-if="(facets?.paths ?? []).length" label="已有目录">
        <div class="path-chips">
          <el-tag
            v-for="item in facets?.paths ?? []"
            :key="item.value"
            size="small"
            class="path-chip"
            :title="item.value"
            @click="
              form.includePaths = form.includePaths
                ? `${form.includePaths}\n${item.value}`
                : item.value
            "
          >
            {{ item.value }}（{{ item.count }}）
          </el-tag>
        </div>
      </el-form-item>

      <el-form-item label="名称关键词">
        <div class="inline-row">
          <el-input v-model="form.includeNames" placeholder="包含任一关键词，空格分隔" />
          <el-input v-model="form.excludeNames" placeholder="排除关键词，空格分隔" />
        </div>
      </el-form-item>

      <el-form-item label="体积区间">
        <div class="inline-row">
          <el-input-number
            v-model="form.minSizeGb"
            class="size-input"
            :min="0"
            :precision="2"
            :controls="false"
            placeholder="最小"
          />
          <span class="unit">GiB 至</span>
          <el-input-number
            v-model="form.maxSizeGb"
            class="size-input"
            :min="0"
            :precision="2"
            :controls="false"
            placeholder="最大"
          />
          <span class="unit">GiB</span>
        </div>
      </el-form-item>

      <el-divider content-position="left">目标与预算</el-divider>

      <el-form-item label="目标站点" required>
        <el-select
          v-model="form.targetSites"
          multiple
          filterable
          placeholder="选择 B 站"
          style="width: 100%"
        >
          <el-option v-for="item in sites" :key="item.key" :label="item.label" :value="item.key" />
        </el-select>
      </el-form-item>

      <el-form-item label="召回策略">
        <el-radio-group v-model="form.recallStrategy">
          <el-radio-button value="AUTO">自动</el-radio-button>
          <el-radio-button value="PIECES_FIRST">优先 pieces-hash</el-radio-button>
          <el-radio-button value="NAME_ONLY">仅名称</el-radio-button>
        </el-radio-group>
      </el-form-item>

      <el-form-item label="单轮预算">
        <div class="inline-row">
          <el-input-number v-model="form.maxAdds" class="budget-input" :min="1" :max="500" />
          <span class="unit">个 ADD</span>
          <el-input-number v-model="form.maxNameSearch" class="budget-input" :min="0" :max="500" />
          <span class="unit">次名称召回</span>
          <el-input-number v-model="form.maxSources" class="budget-input" :min="0" :max="20000" />
          <span class="unit">个源（0=不限）</span>
        </div>
      </el-form-item>

      <el-form-item label="跳过已辅种">
        <el-switch v-model="form.skipSeeded" />
        <span class="form-hint">该源在目标站已辅种成功则不再重复召回；新加站点会自动回补。</span>
      </el-form-item>
      <el-form-item label="只跑新增">
        <el-switch v-model="form.onlyNew" />
        <span class="form-hint">首次执行必定全量，之后只处理新加入下载器的种子。</span>
      </el-form-item>

      <el-form-item label="试算">
        <el-button :loading="previewing" @click="runScopePreview">按当前条件试算</el-button>
        <span class="form-hint">只读：不写下载器，也不会保存任务。</span>
      </el-form-item>

      <div v-if="preview" class="preview-box">
        <p class="preview-head">
          扫描 {{ preview.considered }} 个做种 · 命中 {{ preview.matched }} 个 · 归并
          {{ preview.sources }} 组源种子
        </p>
        <p v-if="Object.keys(preview.filtered ?? {}).length" class="preview-filtered">
          被过滤：{{
            Object.entries(preview.filtered ?? {})
              .map(([key, value]) => `${reasonLabels[key] ?? key} ${value}`)
              .join(' · ')
          }}
        </p>
        <el-table
          v-if="(preview.samples ?? []).length"
          :data="preview.samples ?? []"
          size="small"
          max-height="220"
        >
          <el-table-column prop="name" label="种子" min-width="240" show-overflow-tooltip />
          <el-table-column
            prop="downloader_name"
            label="下载器"
            width="120"
            show-overflow-tooltip
          />
          <el-table-column prop="save_path" label="目录" min-width="180" show-overflow-tooltip />
          <el-table-column label="体积" width="96">
            <template #default="{ row }">{{ formatSize(row.size_bytes) }}</template>
          </el-table-column>
        </el-table>
        <p v-else class="form-hint">没有命中任何种子，请放宽过滤条件。</p>
      </div>

      <el-divider content-position="left">调度</el-divider>

      <el-form-item label="调度方式">
        <el-radio-group v-model="form.scheduleMode">
          <el-radio-button value="MANUAL">手动</el-radio-button>
          <el-radio-button value="CRON">cron</el-radio-button>
          <el-radio-button value="INTERVAL">固定间隔</el-radio-button>
        </el-radio-group>
      </el-form-item>
      <el-form-item v-if="form.scheduleMode === 'CRON'" label="cron">
        <el-input v-model="form.cronExpression" placeholder="0 4 * * *" />
      </el-form-item>
      <el-form-item v-if="form.scheduleMode === 'INTERVAL'" label="间隔（分钟）">
        <el-input-number v-model="form.intervalMinutes" :min="5" :max="10080" :step="30" />
      </el-form-item>
      <el-form-item v-if="form.scheduleMode !== 'MANUAL'" label="停机补跑">
        <el-select v-model="form.catchUpMode" style="width: 100%">
          <el-option label="合并补一次（推荐）" value="SINGLE" />
          <el-option label="每个窗口各补一次" value="PER_WINDOW" />
          <el-option label="不补，只跑最近一次" value="NONE" />
        </el-select>
      </el-form-item>
      <el-form-item
        v-if="form.scheduleMode !== 'MANUAL' && form.catchUpMode !== 'NONE'"
        label="补跑上限"
      >
        <div class="inline-row">
          <el-input-number v-model="form.catchUpMaxWindows" :min="1" :max="72" />
          <span class="unit">个窗口 / 次</span>
          <el-input-number
            v-model="form.catchUpLookbackMinutes"
            :min="60"
            :max="10080"
            :step="60"
          />
          <span class="unit">分钟回看</span>
        </div>
      </el-form-item>
      <el-form-item v-if="isEdit" label="状态">
        <el-switch
          :model-value="form.status === 'ENABLED'"
          active-text="启用"
          inactive-text="暂停"
          @update:model-value="form.status = $event ? 'ENABLED' : 'PAUSED'"
        />
      </el-form-item>
      <el-form-item label="试运行">
        <el-switch v-model="form.dryRun" />
        <span class="form-hint">开启后只生成候选与批次记录，不写入下载器。</span>
      </el-form-item>
      <el-form-item label="通知">
        <el-switch v-model="form.notify" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.form-hint {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}
.inline-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  flex-wrap: wrap;
}
.unit {
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}
.scope-task-dialog :deep(.el-dialog__body) {
  max-height: 72vh;
  overflow-y: auto;
  padding-right: 10px;
}
.size-input {
  width: 140px;
}
.budget-input {
  width: 110px;
}
.path-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-height: 96px;
  overflow-y: auto;
  padding: 2px 0;
}
.path-chip {
  cursor: pointer;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.preview-box {
  border: 1px solid var(--border, #d8dde6);
  border-radius: 6px;
  padding: 10px 12px;
  margin: 4px 0 12px;
  background: #ffffff;
}
.preview-head {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
}
.preview-filtered {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--muted);
}
</style>
