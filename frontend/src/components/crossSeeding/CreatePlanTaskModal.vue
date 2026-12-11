<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  createCrossSeedTask,
  updateCrossSeedTask,
  type CrossSeedSource,
  type CrossSeedTask,
  type CrossSeedTaskInput,
} from '../../api/crossSeeding';

const props = defineProps<{
  visible: boolean;
  sources: CrossSeedSource[];
  sites: Array<{ key: string; label: string }>;
  task?: CrossSeedTask | null;
}>();

const emit = defineEmits<{
  'update:visible': [value: boolean];
  created: [];
}>();

const saving = ref(false);
const form = reactive({
  name: '',
  sourceKey: '',
  targetSites: [] as string[],
  recallStrategy: 'AUTO' as 'AUTO' | 'PIECES_FIRST' | 'NAME_ONLY',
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
const title = computed(() => (isEdit.value ? '编辑计划任务' : '新建辅种任务'));
const selectedSource = computed(
  () => props.sources.find((item) => item.source_key === form.sourceKey) ?? null,
);

/** 编辑时源种子可能已不在内存扫描结果里，但任务本身保留了源信息。 */
const sourceOptions = computed(() => {
  const options = props.sources.map((item) => ({
    value: item.source_key,
    label: `${item.name} · ${item.site_key || '未知站点'}`,
  }));
  if (props.task && !options.some((item) => item.value === props.task?.source_key)) {
    options.unshift({
      value: props.task.source_key,
      label: `${props.task.source_torrent_name}（历史记录）`,
    });
  }
  return options;
});

function reset(): void {
  const task = props.task;
  form.name = task?.name ?? '';
  form.sourceKey = task?.source_key ?? '';
  form.targetSites = [...(task?.target_sites ?? [])];
  form.recallStrategy = (task?.recall_strategy ?? 'AUTO') as typeof form.recallStrategy;
  form.scheduleMode = (task?.schedule_mode ?? 'MANUAL') as typeof form.scheduleMode;
  form.cronExpression = task?.cron_expression ?? '0 4 * * *';
  form.intervalMinutes = task?.interval_minutes ?? 1440;
  form.catchUpMode = (task?.catch_up_mode ?? 'SINGLE') as typeof form.catchUpMode;
  form.catchUpMaxWindows = task?.catch_up_max_windows ?? 6;
  form.catchUpLookbackMinutes = task?.catch_up_lookback_minutes ?? 1440;
  form.dryRun = task?.dry_run ?? false;
  form.notify = task?.notify ?? true;
  form.status = (task?.status ?? 'ENABLED') as typeof form.status;
}

watch(
  () => props.visible,
  (value) => {
    if (value) reset();
  },
);

watch(
  () => form.sourceKey,
  (value) => {
    if (isEdit.value) return;
    const source = props.sources.find((item) => item.source_key === value);
    if (source && !form.name) form.name = source.name;
  },
);

function close(): void {
  emit('update:visible', false);
}

function validate(): string | null {
  if (!form.name.trim()) return '请填写任务名';
  if (!form.sourceKey) return '请选择源种子';
  if (!form.targetSites.length) return '至少选择一个目标站点';
  if (form.scheduleMode === 'CRON' && !form.cronExpression.trim()) return '请填写 cron 表达式';
  if (
    form.scheduleMode === 'INTERVAL' &&
    (form.intervalMinutes < 5 || form.intervalMinutes > 10080)
  ) {
    return '固定间隔必须位于 5 到 10080 分钟之间';
  }
  if (form.catchUpMaxWindows < 1 || form.catchUpMaxWindows > 72) {
    return '单次补跑窗口数必须位于 1 到 72 之间';
  }
  if (form.catchUpLookbackMinutes < 60 || form.catchUpLookbackMinutes > 10080) {
    return '补跑回看时长必须位于 60 到 10080 分钟之间';
  }
  return null;
}

async function submit(): Promise<void> {
  const problem = validate();
  if (problem) {
    ElMessage.warning(problem);
    return;
  }
  saving.value = true;
  try {
    if (props.task) {
      await updateCrossSeedTask(props.task.id, props.task.version, {
        name: form.name.trim(),
        target_sites: form.targetSites,
        recall_strategy: form.recallStrategy,
        schedule_mode: form.scheduleMode,
        cron_expression: form.scheduleMode === 'CRON' ? form.cronExpression.trim() : null,
        interval_minutes: form.scheduleMode === 'INTERVAL' ? form.intervalMinutes : null,
        catch_up_mode: form.catchUpMode,
        catch_up_max_windows: form.catchUpMaxWindows,
        catch_up_lookback_minutes: form.catchUpLookbackMinutes,
        dry_run: form.dryRun,
        notify: form.notify,
        status: form.status,
      });
      ElMessage.success('计划任务已更新');
    } else {
      const source = selectedSource.value;
      if (!source) {
        ElMessage.warning('请选择已扫描的源种子');
        return;
      }
      const payload: CrossSeedTaskInput = {
        name: form.name.trim(),
        source_key: source.source_key,
        source_downloader_id: source.downloader_id,
        source_torrent_hash: source.torrent_hash,
        source_torrent_name: source.name,
        source_save_path: source.save_path,
        source_group: {
          member_count: source.member_count,
          seeded_sites: source.seeded_sites,
        },
        content_fingerprint: (source.fingerprint ?? {}) as Record<string, unknown>,
        target_sites: form.targetSites,
        recall_strategy: form.recallStrategy,
        schedule_mode: form.scheduleMode,
        cron_expression: form.scheduleMode === 'CRON' ? form.cronExpression.trim() : null,
        interval_minutes: form.scheduleMode === 'INTERVAL' ? form.intervalMinutes : null,
        catch_up_mode: form.catchUpMode,
        catch_up_max_windows: form.catchUpMaxWindows,
        catch_up_lookback_minutes: form.catchUpLookbackMinutes,
        dry_run: form.dryRun,
        notify: form.notify,
      };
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
</script>

<template>
  <el-dialog
    :model-value="visible"
    :title="title"
    width="620px"
    :close-on-click-modal="false"
    @update:model-value="emit('update:visible', $event)"
  >
    <el-form label-width="96px" label-position="right" size="default">
      <el-form-item label="任务名" required>
        <el-input v-model="form.name" maxlength="255" placeholder="例如：Movie.A.2024 跨站辅种" />
      </el-form-item>
      <el-form-item label="源种子" required>
        <el-select
          v-model="form.sourceKey"
          filterable
          :disabled="isEdit"
          placeholder="选择已扫描的源种子"
          style="width: 100%"
        >
          <el-option
            v-for="item in sourceOptions"
            :key="item.value"
            :label="item.label"
            :value="item.value"
          >
            <span class="source-option" :title="item.label">{{ item.label }}</span>
          </el-option>
        </el-select>
        <p v-if="selectedSource && selectedSource.member_count > 1" class="form-hint">
          该内容已归并 {{ selectedSource.member_count }} 个同内容种子，只为其一执行召回。
        </p>
      </el-form-item>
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
        <p class="form-hint">停机跨过的窗口按此策略补跑，合并模式只做一次站点召回。</p>
      </el-form-item>
      <el-form-item
        v-if="form.scheduleMode !== 'MANUAL' && form.catchUpMode !== 'NONE'"
        label="补跑上限"
      >
        <el-input-number v-model="form.catchUpMaxWindows" :min="1" :max="72" />
        <span class="form-hint">个窗口 / 次</span>
      </el-form-item>
      <el-form-item
        v-if="form.scheduleMode !== 'MANUAL' && form.catchUpMode !== 'NONE'"
        label="回看时长"
      >
        <el-input-number v-model="form.catchUpLookbackMinutes" :min="60" :max="10080" :step="60" />
        <span class="form-hint">分钟，更早的窗口只记录不补跑</span>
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
        <span class="form-hint">开启后只生成候选与执行记录，不写入下载器。</span>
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
.source-option {
  display: block;
  max-width: calc(620px - 190px);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 20px;
}
</style>
