<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { listDownloaders, type Downloader } from '../../api/downloaders';
import { toApiProblem } from '../../api/client';
import {
  approvePublishTask,
  cancelPublishBuild,
  getPublishSource,
  getPublishTask,
  pausePublishBuild,
  patchPublishDraft,
  refreshPublishMetadata,
  regeneratePublishScreenshots,
  rerunPublishAiRevise,
  resumePublishBuild,
  revertPublishAiField,
  reviewPublishItem,
  type PublishDraft,
  type PublishItemDetail,
  type PublishPrecheck,
  type PublishScreenshot,
  type PublishSourceDetail,
  type PublishTaskSummary,
} from '../../api/publish';

const props = defineProps<{ taskId: string }>();
const emit = defineEmits<{ (event: 'back'): void; (event: 'queue', taskId: string): void }>();

const loading = ref(true);
const error = ref<string | null>(null);
const busy = ref(false);
const task = ref<PublishTaskSummary | null>(null);
const currentSourceId = ref('');
const detail = ref<PublishSourceDetail | null>(null);
const detailLoading = ref(false);
const fields = ref<Record<string, unknown>>({});
const dirty = ref(false);
const activeTab = ref<'main' | 'poster' | 'screenshots' | 'intro' | 'mediainfo'>('main');
const viewSite = ref<'all' | string>('all');
const confirmVisible = ref(false);
const downloaders = ref<Downloader[]>([]);
const confirmDownloaderId = ref('');
const confirmMode = ref<'QUEUE' | 'NOW'>('QUEUE');
const confirmSelected = ref<string[]>([]);
const confirmSkipDupe = ref(false);
const confirming = ref(false);
const refreshingMetadata = ref(false);
const regeneratingScreenshots = ref(false);
const buildBusy = ref(false);
let timer: number | undefined;

const STATUS_LABEL: Record<string, string> = {
  ANALYZING: '分析中',
  PENDING_REVIEW: '待审核',
  APPROVED: '待发布',
  PUBLISHING: '发布中',
  SUBMITTED: '已提交',
  SEEDING: '做种中',
  NEEDS_FIX: '需修正',
  NEEDS_MANUAL: '需人工处理',
  REJECTED: '已驳回',
  FAILED: '失败',
  CANCELED: '已取消',
  PENDING: '等待分析',
  READY: '就绪',
  LOCAL_MISSING: '本地数据缺失',
  QUEUED: '排队中',
  BUILDING: '制种中',
  PAUSED: '已暂停',
  NOT_REQUIRED: '无需制种',
};

const TYPE_LABEL: Record<string, string> = {
  ONE_SEED_MULTI_SITE: '一种多站',
  MULTI_SEED_ONE_SITE: '一站多种',
  LOCAL_MEDIA_MULTI_SITE: '自制发种',
};

const sources = computed(() => task.value?.sources ?? []);
const items = computed(() => detail.value?.items ?? []);
const draft = computed<PublishDraft | null>(() => detail.value?.draft ?? null);
const screenshots = computed<PublishScreenshot[]>(() => detail.value?.draft.screenshots ?? []);
const aiChanges = computed(() => detail.value?.draft.ai_changes ?? {});
const locked = computed(() => Boolean(task.value?.locked));
const multiSource = computed(() => task.value?.type === 'MULTI_SEED_ONE_SITE');
const currentSource = computed(
  () => sources.value.find((item) => item.id === currentSourceId.value) ?? null,
);
const buildState = computed(() => {
  const source = detail.value?.source;
  if (!source || currentSource.value) {
    return (
      source?.torrent_build_state ?? currentSource.value?.torrent_build_state ?? 'NOT_REQUIRED'
    );
  }
  return source.torrent_build_state ?? 'NOT_REQUIRED';
});
const buildPercent = computed(() => {
  const progress =
    detail.value?.source.torrent_build_progress ??
    currentSource.value?.torrent_build_progress ??
    {};
  return Number((progress as Record<string, unknown>).percent ?? 0);
});
const buildEta = computed(() => {
  const progress =
    detail.value?.source.torrent_build_progress ??
    currentSource.value?.torrent_build_progress ??
    {};
  const seconds = Number((progress as Record<string, unknown>).eta_seconds ?? 0);
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (seconds < 60) return `预计 ${Math.ceil(seconds)} 秒`;
  return `预计 ${Math.ceil(seconds / 60)} 分钟`;
});

const selectedSiteItem = computed(() =>
  viewSite.value === 'all'
    ? null
    : (items.value.find((item) => item.id === viewSite.value) ?? null),
);
const selectedSourceName = computed(
  () => detail.value?.source.name || currentSource.value?.name || task.value?.title || '',
);
const taskTitle = computed(() => task.value?.title || selectedSourceName.value);
const draftRevision = computed(() => detail.value?.draft.revision ?? 0);

const canConfirmCurrent = computed(() => {
  if (!detail.value || !items.value.length) return false;
  if (locked.value) return false;
  if (!['NOT_REQUIRED', 'READY'].includes(buildState.value)) return false;
  return items.value.some(
    (item) =>
      item.status === 'PENDING_REVIEW' &&
      !item.prechecks.some((p) => p.kind !== 'DUPE' && p.status === 'BLOCK'),
  );
});

function label(value: string | null | undefined): string {
  return value ? (STATUS_LABEL[value] ?? value) : '—';
}

function sourceStatus(sourceId: string): { text: string; tone: string } {
  const source = sources.value.find((item) => item.id === sourceId);
  const sourceItems = (task.value?.items ?? []).filter((item) => item.source_id === sourceId);
  const statuses = sourceItems.map((item) => item.status);
  if (source && ['PENDING', 'ANALYZING'].includes(source.data_state)) {
    if (['QUEUED', 'BUILDING'].includes(source.torrent_build_state)) {
      return {
        text: `制种中 ${source.torrent_build_state === 'QUEUED' ? '排队' : `${source.torrent_build_progress?.percent ?? 0}%`}`,
        tone: 'primary',
      };
    }
    return { text: '分析中', tone: 'primary' };
  }
  if (source && source.error_code) {
    return { text: '本地数据缺失', tone: 'danger' };
  }
  if (statuses.includes('SEEDING')) return { text: '已确认 · 做种中', tone: 'success' };
  if (statuses.includes('SUBMITTED')) return { text: '已确认 · 已提交', tone: 'success' };
  if (statuses.includes('NEEDS_MANUAL')) return { text: '需人工处理', tone: 'warning' };
  if (statuses.includes('REJECTED')) return { text: '已驳回', tone: 'info' };
  if (statuses.includes('FAILED')) return { text: '失败', tone: 'danger' };
  if (statuses.includes('NEEDS_FIX')) return { text: '需修正', tone: 'warning' };
  if (statuses.includes('PENDING_REVIEW')) return { text: '待审核', tone: 'primary' };
  return { text: '处理中', tone: 'info' };
}

function sourceStatusLabel(sourceId: string): string {
  return sourceStatus(sourceId).text;
}

function itemTone(item: PublishItemDetail): string {
  if (item.status === 'NEEDS_REVIEW') return 'primary';
  if (item.prechecks.some((p) => p.kind === 'ORIGIN_RETURN' && p.status === 'BLOCK'))
    return 'danger';
  if (item.prechecks.some((p) => p.status === 'WARN')) return 'warning';
  if (item.prechecks.some((p) => p.status === 'BLOCK')) return 'danger';
  return 'success';
}

function siteState(item: PublishItemDetail): { text: string; tone: string } {
  if (item.prechecks.some((p) => p.status === 'BLOCK')) return { text: '被拦截', tone: 'danger' };
  if (item.prechecks.some((p) => p.status === 'WARN')) return { text: '需确认', tone: 'warning' };
  if (item.status === 'PENDING_REVIEW') return { text: '通过', tone: 'success' };
  return { text: label(item.status), tone: 'info' };
}

function precheckOf(item: PublishItemDetail | null, kind: string): PublishPrecheck | undefined {
  return item?.prechecks.find((p) => p.kind === kind);
}

function aiChange(
  field: string,
): { before: unknown; after: unknown; reason: string; status: string } | null {
  const change = aiChanges.value[field];
  return change ?? null;
}

function aiBadgeCount(fieldsGroup: string[]): number {
  return fieldsGroup.filter((name) => aiChanges.value[name]?.status === 'applied').length;
}

const aiAppliedCount = computed(
  () => Object.values(aiChanges.value).filter((change) => change.status === 'applied').length,
);

const toolbarTitle = computed(() => {
  if (!detail.value) return taskTitle.value;
  if (task.value?.type === 'MULTI_SEED_ONE_SITE') {
    const siteName = items.value[0]?.target_site_name ?? '';
    return `发往 ${siteName}`;
  }
  return fields.value.title
    ? String(fields.value.title)
    : detail.value.source.name || taskTitle.value;
});

const fullTitle = computed(() => {
  if (task.value?.type === 'MULTI_SEED_ONE_SITE') return toolbarTitle.value;
  return detail.value?.source.name || taskTitle.value;
});

function setFields(value: Record<string, unknown>): void {
  fields.value = { ...value };
  if (!Array.isArray(fields.value.selected_screenshot_ids)) {
    fields.value.selected_screenshot_ids = screenshots.value
      .filter((shot) => shot.selected)
      .map((shot) => shot.id);
  }
  dirty.value = false;
}

function markDirty(): void {
  dirty.value = true;
}

async function loadTask(): Promise<void> {
  try {
    const data = await getPublishTask(props.taskId);
    task.value = data;
    if (!currentSourceId.value && data.sources.length) {
      currentSourceId.value = data.sources[0]?.id ?? '';
    }
  } catch (caught) {
    error.value = toApiProblem(caught).message;
  }
}

async function loadDetail(force = false): Promise<void> {
  if (!currentSourceId.value) return;
  if (dirty.value && !force) return;
  detailLoading.value = true;
  try {
    const data = await getPublishSource(currentSourceId.value);
    detail.value = data;
    setFields(data.draft.fields);
    if (viewSite.value !== 'all' && !data.items.some((item) => item.id === viewSite.value)) {
      viewSite.value = 'all';
    }
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    detailLoading.value = false;
  }
}

async function refreshAll(force = false): Promise<void> {
  await loadTask();
  await loadDetail(force);
}

function selectSource(sourceId: string): void {
  if (currentSourceId.value === sourceId) return;
  if (dirty.value) {
    void ElMessageBox.confirm('当前草稿有未保存修改，切换来源将丢弃这些修改。', '切换来源', {
      type: 'warning',
      confirmButtonText: '丢弃并切换',
      cancelButtonText: '取消',
    })
      .then(() => {
        dirty.value = false;
        currentSourceId.value = sourceId;
        viewSite.value = 'all';
        void loadDetail(true);
      })
      .catch(() => undefined);
    return;
  }
  currentSourceId.value = sourceId;
  viewSite.value = 'all';
  void loadDetail(true);
}

async function saveDraft(silent = false): Promise<boolean> {
  if (!detail.value) return false;
  busy.value = true;
  try {
    const updated = await patchPublishDraft(
      detail.value.source.id,
      detail.value.draft.revision,
      fields.value,
    );
    detail.value = { ...detail.value, draft: updated };
    setFields(updated.fields);
    if (!silent) ElMessage.success(`草稿已保存（v${updated.revision}），确认发布需重新绑定新版本`);
    return true;
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
    if (toApiProblem(caught).code === 'PUBLISH_VERSION_CONFLICT') await loadDetail(true);
    return false;
  } finally {
    busy.value = false;
  }
}

async function doRevert(field: string): Promise<void> {
  if (!detail.value) return;
  const reviewId =
    detail.value.ai_reviews.find((item) => item.status === 'APPLIED')?.id ?? 'latest';
  try {
    const data = await revertPublishAiField(detail.value.source.id, reviewId, field);
    detail.value = data;
    setFields(data.draft.fields);
    ElMessage.success('已还原为修改前内容');
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  }
}

async function doRefreshMetadata(): Promise<void> {
  if (!detail.value) return;
  if (dirty.value) {
    const saved = await saveDraft(true);
    if (!saved) return;
  }
  if (!detail.value) return;
  refreshingMetadata.value = true;
  try {
    const result = await refreshPublishMetadata(
      detail.value.source.id,
      detail.value.draft.revision,
    );
    if (!result.ok) {
      ElMessage.warning(result.message || '未获取到有效简介');
      return;
    }
    ElMessage.success(`简介已更新（v${result.revision}）：${result.message}`);
    await loadDetail(true);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    refreshingMetadata.value = false;
  }
}

async function doRegenerateScreenshots(): Promise<void> {
  if (!detail.value) return;
  if (dirty.value) {
    const saved = await saveDraft(true);
    if (!saved) return;
  }
  if (!detail.value) return;
  regeneratingScreenshots.value = true;
  try {
    const data = await regeneratePublishScreenshots(
      detail.value.source.id,
      detail.value.draft.revision,
    );
    detail.value = data;
    setFields(data.draft.fields);
    dirty.value = false;
    ElMessage.success(`已重取 ${data.draft.screenshots.length} 张截图（v${data.draft.revision}）`);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
    if (toApiProblem(caught).code === 'PUBLISH_VERSION_CONFLICT') await loadDetail(true);
  } finally {
    regeneratingScreenshots.value = false;
  }
}

async function runBuildAction(kind: 'pause' | 'resume' | 'cancel'): Promise<void> {
  if (!detail.value) return;
  if (kind === 'cancel') {
    try {
      await ElMessageBox.confirm('取消后本次制种不会发布，是否继续？', '取消制种', {
        type: 'warning',
        confirmButtonText: '确认取消',
        cancelButtonText: '返回',
      });
    } catch {
      return;
    }
  }
  buildBusy.value = true;
  try {
    const data =
      kind === 'pause'
        ? await pausePublishBuild(detail.value.source.id)
        : kind === 'resume'
          ? await resumePublishBuild(detail.value.source.id)
          : await cancelPublishBuild(detail.value.source.id);
    detail.value = data;
    setFields(data.draft.fields);
    dirty.value = false;
    ElMessage.success(
      kind === 'pause' ? '已暂停制种' : kind === 'resume' ? '已继续制种' : '已取消制种',
    );
    await refreshAll(true);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    buildBusy.value = false;
  }
}

async function doAiRevise(): Promise<void> {
  if (!detail.value) return;
  try {
    await rerunPublishAiRevise(detail.value.source.id);
    ElMessage.success('已触发 AI 修正');
    await loadDetail(true);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  }
}

function toggleShot(id: string): void {
  const current = Array.isArray(fields.value.selected_screenshot_ids)
    ? [...(fields.value.selected_screenshot_ids as string[])]
    : [];
  const index = current.indexOf(id);
  if (index >= 0) current.splice(index, 1);
  else current.push(id);
  fields.value.selected_screenshot_ids = current;
  dirty.value = true;
}

function isShotSelected(id: string): boolean {
  return (
    Array.isArray(fields.value.selected_screenshot_ids) &&
    (fields.value.selected_screenshot_ids as string[]).includes(id)
  );
}

async function rejectCurrent(): Promise<void> {
  const pending = items.value.filter((item) => item.status === 'PENDING_REVIEW');
  if (!pending.length) {
    ElMessage.info('当前没有待审核的条目');
    return;
  }
  try {
    const result = await ElMessageBox.prompt('驳回原因（可选）', '驳回', {
      confirmButtonText: '驳回当前来源',
      cancelButtonText: '取消',
      inputType: 'textarea',
      inputPlaceholder: '例如：截图不清晰 / 简介需补充',
    });
    busy.value = true;
    for (const item of pending) {
      await reviewPublishItem(item.id, { decision: 'REJECT', reason: result.value || '' });
    }
    ElMessage.success('已驳回');
    await refreshAll(true);
  } catch {
    return;
  } finally {
    busy.value = false;
  }
}

function publishableItems(sourceItems: PublishItemDetail[]): PublishItemDetail[] {
  return sourceItems.filter(
    (item) =>
      item.status === 'PENDING_REVIEW' &&
      !item.prechecks.some((p) => p.kind !== 'DUPE' && p.status === 'BLOCK'),
  );
}

function openConfirm(): void {
  if (!detail.value) return;
  if (locked.value) {
    ElMessage.warning('站点发布中/已发布，不可审核');
    return;
  }
  if (dirty.value) {
    ElMessage.warning('请先保存草稿，再确认发布');
    return;
  }
  confirmSelected.value = publishableItems(items.value).map((item) => item.id);
  confirmSkipDupe.value = false;
  confirmMode.value = 'QUEUE';
  confirmVisible.value = true;
  void loadDownloaders();
}

async function loadDownloaders(): Promise<void> {
  try {
    const list = await listDownloaders();
    downloaders.value = list.filter((item) => item.enabled);
    if (!confirmDownloaderId.value && downloaders.value.length) {
      confirmDownloaderId.value = downloaders.value[0]?.id ?? '';
    }
  } catch {
    downloaders.value = [];
  }
}

async function submitConfirm(): Promise<void> {
  if (!confirmSelected.value.length) {
    ElMessage.warning('请至少选择一个要发布的站点');
    return;
  }
  confirming.value = true;
  let succeeded = 0;
  let failed = 0;
  for (const itemId of confirmSelected.value) {
    try {
      await reviewPublishItem(itemId, {
        decision: 'APPROVE',
        mode: confirmMode.value === 'NOW' ? 'NOW' : 'QUEUE',
        downloader_id: confirmDownloaderId.value || null,
        skip_dupe: confirmSkipDupe.value,
      });
      succeeded += 1;
    } catch (caught) {
      failed += 1;
      ElMessage.error(toApiProblem(caught).message);
    }
  }
  confirming.value = false;
  if (succeeded) {
    confirmVisible.value = false;
    ElMessage.success(
      `已确认 ${succeeded} 个站点${failed ? `，${failed} 个失败` : ''}，发布队列已开始处理`,
    );
  }
  await refreshAll(true);
}

async function batchConfirm(): Promise<void> {
  if (dirty.value) {
    ElMessage.warning('请先保存当前草稿');
    return;
  }
  if (locked.value) {
    ElMessage.warning('站点发布中/已发布，不可审核');
    return;
  }
  busy.value = true;
  try {
    const ids: string[] = [];
    for (const source of sources.value) {
      const data =
        source.id === currentSourceId.value && detail.value
          ? detail.value
          : await getPublishSource(source.id);
      ids.push(...publishableItems(data.items).map((item) => item.id));
    }
    if (!ids.length) {
      ElMessage.info('没有可确认的条目');
      return;
    }
    await approvePublishTask(props.taskId, {
      item_ids: ids,
      mode: 'QUEUE',
      downloader_id: confirmDownloaderId.value || null,
    });
    ElMessage.success(`已批量确认 ${ids.length} 个可发布条目`);
    await refreshAll(true);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    busy.value = false;
  }
}

function poll(): void {
  const active =
    sources.value.some((source) => ['PENDING', 'ANALYZING'].includes(source.data_state)) ||
    (task.value?.items ?? []).some((item) =>
      ['ANALYZING', 'APPROVED', 'PUBLISHING'].includes(item.status),
    ) ||
    ['QUEUED', 'BUILDING'].includes(buildState.value);
  if (active && !confirmVisible.value) void refreshAll(false);
}

function statusClass(tone: string): string {
  return `tone-${tone}`;
}

watch(
  () => props.taskId,
  () => {
    currentSourceId.value = '';
    task.value = null;
    detail.value = null;
    void initialize();
  },
);

async function initialize(): Promise<void> {
  loading.value = true;
  error.value = null;
  await loadTask();
  if (currentSourceId.value) await loadDetail(true);
  loading.value = false;
}

onMounted(async () => {
  await initialize();
  timer = window.setInterval(poll, 2500);
});

onUnmounted(() => {
  if (timer) window.clearInterval(timer);
});
</script>

<template>
  <section class="review-page">
    <header class="review-head">
      <div class="head-left">
        <button type="button" class="back-btn" @click="emit('back')">←</button>
        <div class="head-titles">
          <p class="crumb">任务中心 / 发种任务 / 审核</p>
          <div class="title-line">
            <h1 class="title">{{ fullTitle }}</h1>
            <span v-if="task" class="type-tag" :class="`type-${task.type}`">{{
              TYPE_LABEL[task.type] ?? task.type
            }}</span>
            <span
              v-if="task"
              class="status-badge"
              :class="`tone-${task.status === 'PENDING_REVIEW' ? 'primary' : 'info'}`"
            >
              <i />{{ label(task.status) }}
            </span>
          </div>
        </div>
      </div>
      <el-button @click="emit('queue', props.taskId)">队列</el-button>
    </header>

    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <div v-if="loading" class="panel-card"><el-skeleton :rows="6" animated /></div>

    <template v-else-if="task && detail">
      <!-- 顶部 AI 状态条 -->
      <div v-if="aiAppliedCount > 0" class="ai-strip">
        <span class="ai-strip-text"
          >AI 已修正 {{ aiAppliedCount }} 处，请逐项确认（字段旁有「AI
          已修正」标记，可展开查看前后对照并还原）</span
        >
        <div class="ai-strip-actions">
          <el-button link type="primary" :disabled="locked" @click="doAiRevise"
            >重新 AI 修正</el-button
          >
        </div>
      </div>
      <div v-else class="ai-strip muted">
        <span class="ai-strip-text"
          >AI 修正未开启或未产生改动；可在「配置中心 → 发种配置」开启自动修正。</span
        >
        <div class="ai-strip-actions">
          <el-button link type="primary" :disabled="locked" @click="doAiRevise"
            >重新 AI 修正</el-button
          >
        </div>
      </div>

      <!-- 自制发种制种进度 -->
      <div v-if="buildState !== 'NOT_REQUIRED' && buildState !== 'READY'" class="build-card">
        <div class="build-head">
          <div>
            <strong>正在生成种子（{{ fields.format || 'v1' }}）</strong>
            <span class="tiny">后台运行中，可离开页面，完成后通知你</span>
          </div>
          <span class="build-percent">{{ buildPercent }}%</span>
        </div>
        <el-progress :percentage="buildPercent" :stroke-width="6" :show-text="false" />
        <div class="tiny">
          {{
            buildState === 'QUEUED'
              ? '等待制种队列空闲…'
              : buildState === 'PAUSED'
                ? '制种已暂停，确认发布暂不可用。'
                : buildState === 'CANCELED'
                  ? '制种已取消，可继续制种或删除任务。'
                  : '后台制种中…'
          }}
          <template v-if="buildEta && buildState === 'BUILDING'"> · {{ buildEta }}</template>
          · 需要等种子生成完成才能确认发布；现在可以先审核素材与修改信息。
        </div>
        <div class="build-actions">
          <el-button
            v-if="buildState === 'BUILDING' || buildState === 'QUEUED'"
            size="small"
            :loading="buildBusy"
            :disabled="buildBusy"
            @click="runBuildAction('pause')"
            >暂停制种</el-button
          >
          <el-button
            v-if="buildState === 'PAUSED' || buildState === 'CANCELED'"
            size="small"
            type="primary"
            :loading="buildBusy"
            :disabled="buildBusy"
            @click="runBuildAction('resume')"
            >继续制种</el-button
          >
          <el-button
            v-if="buildState === 'BUILDING' || buildState === 'QUEUED' || buildState === 'PAUSED'"
            size="small"
            type="danger"
            plain
            :loading="buildBusy"
            :disabled="buildBusy"
            @click="runBuildAction('cancel')"
            >取消制种</el-button
          >
        </div>
      </div>

      <div class="review-body" :class="{ 'with-sources': multiSource }">
        <!-- 左侧来源列表（一站多种） -->
        <aside v-if="multiSource" class="source-panel panel-card">
          <div class="panel-head">
            <strong>来源种子</strong>
            <span class="tiny">{{ task.source_count }} 个来源</span>
          </div>
          <div class="source-list">
            <button
              v-for="(source, index) in sources"
              :key="source.id"
              type="button"
              class="source-item"
              :class="{ active: source.id === currentSourceId }"
              @click="selectSource(source.id)"
            >
              <div class="source-item-top">
                <span class="source-index">{{ index + 1 }}</span>
                <span class="source-item-name">{{ source.name || '未命名种子' }}</span>
                <span class="mini-tag" :class="sourceStatus(source.id).tone">{{
                  sourceStatusLabel(source.id)
                }}</span>
              </div>
              <div v-if="source.error_code" class="source-error">
                <code>{{ source.error_code }}</code>
                <span>{{ source.error_detail || '' }}</span>
              </div>
              <div v-if="aiAppliedCount && source.id === currentSourceId" class="tiny">
                AI 已修正 {{ aiAppliedCount }} 处
              </div>
            </button>
          </div>
          <div class="tiny source-foot">已选 1 个来源 · 可批量确认全部可发布项</div>
        </aside>

        <!-- 主内容 -->
        <div class="review-main">
          <!-- 目标站切换 -->
          <div class="site-switch">
            <button
              v-if="!multiSource"
              type="button"
              class="site-tab"
              :class="{ active: viewSite === 'all' }"
              @click="viewSite = 'all'"
            >
              全部站点（主草稿）
            </button>
            <button
              v-for="item in items"
              :key="item.id"
              type="button"
              class="site-tab"
              :class="{ active: viewSite === item.id, blocked: siteState(item).tone === 'danger' }"
              @click="viewSite = item.id"
            >
              <span class="site-dot" :class="siteState(item).tone" />
              {{ item.target_site_name }}
              <span class="site-state-text">{{ siteState(item).text }}</span>
            </button>
            <div class="site-switch-grow" />
            <span v-if="multiSource" class="tiny">
              目标站：{{ items[0]?.target_site_name }} · 内置规范 NexusPHP 通用（内置）
            </span>
          </div>

          <div class="review-grid">
            <!-- 编辑区 -->
            <div class="panel-card editor-card">
              <div class="tabs">
                <button
                  type="button"
                  :class="{ active: activeTab === 'main' }"
                  @click="activeTab = 'main'"
                >
                  主要信息
                  <span v-if="aiBadgeCount(['title', 'subtitle', 'tags'])" class="badge">{{
                    aiBadgeCount(['title', 'subtitle', 'tags'])
                  }}</span>
                </button>
                <button
                  type="button"
                  :class="{ active: activeTab === 'poster' }"
                  @click="activeTab = 'poster'"
                >
                  海报与声明
                </button>
                <button
                  type="button"
                  :class="{ active: activeTab === 'screenshots' }"
                  @click="activeTab = 'screenshots'"
                >
                  视频截图
                </button>
                <button
                  type="button"
                  :class="{ active: activeTab === 'intro' }"
                  @click="activeTab = 'intro'"
                >
                  简介详情
                  <span v-if="aiBadgeCount(['description'])" class="badge">{{
                    aiBadgeCount(['description'])
                  }}</span>
                </button>
                <button
                  type="button"
                  :class="{ active: activeTab === 'mediainfo' }"
                  @click="activeTab = 'mediainfo'"
                >
                  媒体信息
                  <span v-if="aiBadgeCount(['media_info'])" class="badge">{{
                    aiBadgeCount(['media_info'])
                  }}</span>
                </button>
              </div>

              <!-- 主草稿提示 / 单站覆盖提示 -->
              <div
                v-if="!multiSource && viewSite !== 'all' && selectedSiteItem"
                class="site-preview-line"
              >
                <span
                  >当前站点：<strong>{{ selectedSiteItem.target_site_name }}</strong
                  >（{{ selectedSiteItem.target_site_code }}）</span
                >
                <span v-if="selectedSiteItem.status" class="tiny"
                  >状态：{{ label(selectedSiteItem.status) }}</span
                >
              </div>

              <!-- 主要信息 -->
              <div v-if="activeTab === 'main'" class="tab-body">
                <div class="field-row full">
                  <label class="field-label"
                    >标题
                    <span v-if="aiChange('title')?.status === 'applied'" class="ai-tag"
                      >AI 已修正</span
                    >
                  </label>
                  <el-input
                    v-model="fields.title"
                    :disabled="locked"
                    maxlength="300"
                    show-word-limit
                    @input="markDirty"
                  />
                  <div
                    v-if="aiChange('title') && aiChange('title')?.status === 'applied'"
                    class="ai-diff"
                  >
                    <div class="diff-row">
                      <span class="diff-key">修改前</span
                      ><span class="diff-before">{{ aiChange('title')?.before }}</span>
                    </div>
                    <div class="diff-row">
                      <span class="diff-key">修改后</span
                      ><span class="diff-after">{{ aiChange('title')?.after }}</span>
                    </div>
                    <div class="diff-row">
                      <span class="diff-key">原因</span><span>{{ aiChange('title')?.reason }}</span>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        class="revert-btn"
                        :disabled="locked"
                        @click="doRevert('title')"
                        >还原为原文</el-button
                      >
                    </div>
                  </div>
                </div>
                <div class="form-grid-two">
                  <div class="field-row">
                    <label class="field-label">类型</label>
                    <el-select v-model="fields.category" :disabled="locked" @change="markDirty">
                      <el-option label="电影（Movies）" value="movie" />
                      <el-option label="剧集（TV Series）" value="tv" />
                      <el-option label="纪录片（Documentaries）" value="documentary" />
                      <el-option label="动漫（Animation）" value="anime" />
                      <el-option label="音乐（Music）" value="music" />
                      <el-option label="其他（Other）" value="other" />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">分辨率</label>
                    <el-select v-model="fields.resolution" :disabled="locked" @change="markDirty">
                      <el-option
                        v-for="opt in ['2160p', '1080p', '1080i', '720p', 'SD', 'Other']"
                        :key="opt"
                        :label="opt"
                        :value="opt"
                      />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">媒介</label>
                    <el-select v-model="fields.medium" :disabled="locked" @change="markDirty">
                      <el-option
                        v-for="opt in [
                          'Blu-ray',
                          'REMUX',
                          'UHD Blu-ray',
                          'WEB-DL',
                          'HDTV',
                          'DVD',
                          'Encode',
                          'Other',
                        ]"
                        :key="opt"
                        :label="opt"
                        :value="opt"
                      />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">视频编码</label>
                    <el-select v-model="fields.video_codec" :disabled="locked" @change="markDirty">
                      <el-option
                        v-for="opt in [
                          'HEVC',
                          'H.264',
                          'AVC',
                          'AV1',
                          'VC-1',
                          'MPEG-2',
                          'XviD',
                          'Other',
                        ]"
                        :key="opt"
                        :label="opt"
                        :value="opt"
                      />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">音频编码</label>
                    <el-select v-model="fields.audio_codec" :disabled="locked" @change="markDirty">
                      <el-option
                        v-for="opt in [
                          'TrueHD',
                          'DTS-HD MA',
                          'DTS',
                          'DDP',
                          'DD',
                          'FLAC',
                          'AAC',
                          'Other',
                        ]"
                        :key="opt"
                        :label="opt"
                        :value="opt"
                      />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">制作组</label>
                    <el-input
                      v-model="fields.team"
                      :disabled="locked"
                      placeholder="例如 FGT"
                      @input="markDirty"
                    />
                  </div>
                  <div class="field-row">
                    <label class="field-label">来源</label>
                    <el-select v-model="fields.source" :disabled="locked" @change="markDirty">
                      <el-option
                        v-for="opt in ['Blu-ray', 'UHD Blu-ray', 'WEB-DL', 'HDTV', 'DVD', 'Other']"
                        :key="opt"
                        :label="opt"
                        :value="opt"
                      />
                    </el-select>
                  </div>
                  <div class="field-row">
                    <label class="field-label">标签</label>
                    <el-select
                      v-model="fields.tags"
                      multiple
                      filterable
                      allow-create
                      default-first-option
                      :reserve-keyword="false"
                      :disabled="locked"
                      placeholder="输入后回车添加标签"
                      @change="markDirty"
                    >
                      <el-option
                        v-for="tag in ['科幻', '冒险', '动作', '剧情', 'HDR10', '杜比视界', '中字']"
                        :key="tag"
                        :label="tag"
                        :value="tag"
                      />
                    </el-select>
                  </div>
                </div>
                <div class="field-row full">
                  <label class="field-label">外部链接</label>
                  <div class="link-grid">
                    <el-input
                      v-model="fields.douban"
                      :disabled="locked"
                      placeholder="豆瓣链接"
                      @input="markDirty"
                    >
                      <template #prepend>豆瓣</template>
                    </el-input>
                    <el-input
                      v-model="fields.imdb"
                      :disabled="locked"
                      placeholder="IMDb 链接"
                      @input="markDirty"
                    >
                      <template #prepend>IMDb</template>
                    </el-input>
                    <el-input
                      v-model="fields.tmdb"
                      :disabled="locked"
                      placeholder="TMDb 链接（可选）"
                      @input="markDirty"
                    >
                      <template #prepend>TMDb</template>
                    </el-input>
                  </div>
                </div>
                <div class="info-line">
                  当前为主草稿，修改将同步到所有目标站；单站差异可在目标站 Tab 中覆盖。
                </div>
              </div>

              <!-- 海报与声明 -->
              <div v-else-if="activeTab === 'poster'" class="tab-body">
                <div class="field-row full">
                  <label class="field-label"
                    >声明
                    <span v-if="aiChange('statement')?.status === 'applied'" class="ai-tag"
                      >AI 已修正</span
                    ></label
                  >
                  <el-input
                    v-model="fields.statement"
                    type="textarea"
                    :rows="5"
                    :disabled="locked"
                    @input="markDirty"
                  />
                  <div v-if="aiChange('statement')?.status === 'applied'" class="ai-diff">
                    <div class="diff-row">
                      <span class="diff-key">原因</span
                      ><span>{{ aiChange('statement')?.reason }}</span>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        class="revert-btn"
                        :disabled="locked"
                        @click="doRevert('statement')"
                        >还原</el-button
                      >
                    </div>
                  </div>
                </div>
                <p class="tiny">
                  海报与截图将按站点规范转存图床；默认图床为 pixhost，可在「发种配置」中更换。
                </p>
              </div>

              <!-- 视频截图 -->
              <div v-else-if="activeTab === 'screenshots'" class="tab-body">
                <div class="shots-head">
                  <span class="tiny"
                    >默认 5 张 · 站点要求 3–6 张 · 已选
                    {{
                      Array.isArray(fields.selected_screenshot_ids)
                        ? fields.selected_screenshot_ids.length
                        : 0
                    }}
                    张</span
                  >
                  <el-button
                    size="small"
                    :loading="regeneratingScreenshots"
                    :disabled="locked || regeneratingScreenshots"
                    @click="doRegenerateScreenshots"
                    >重取全部</el-button
                  >
                </div>
                <div v-if="!screenshots.length" class="empty-hint">
                  暂未生成截图（需要本地媒体工具 ffmpeg /
                  mediainfo；请查看总览「系统状态」能力检测）。
                </div>
                <div v-else class="shot-grid">
                  <label
                    v-for="(shot, index) in screenshots"
                    :key="shot.id"
                    class="shot-card"
                    :class="{ selected: isShotSelected(shot.id), disabled: locked }"
                  >
                    <input
                      type="checkbox"
                      :checked="isShotSelected(shot.id)"
                      :disabled="locked"
                      @change="toggleShot(shot.id)"
                    />
                    <img :src="shot.url" :alt="`截图 ${shot.ordinal}`" />
                    <span class="shot-index">{{ index + 1 }}</span>
                    <span v-if="shot.warning" class="shot-warning">{{ shot.warning }}</span>
                  </label>
                </div>
                <div v-if="screenshots.length" class="quality-ok">
                  已通过质量检查：无黑帧 / 纯色 / 过暗 / 重复帧
                </div>
              </div>

              <!-- 简介详情 -->
              <div v-else-if="activeTab === 'intro'" class="tab-body">
                <div class="field-row full">
                  <label class="field-label"
                    >简介正文
                    <span v-if="aiChange('description')?.status === 'applied'" class="ai-tag"
                      >AI 已修正</span
                    ></label
                  >
                  <el-input
                    v-model="fields.description"
                    type="textarea"
                    :rows="12"
                    :disabled="locked"
                    @input="markDirty"
                  />
                  <div v-if="aiChange('description')?.status === 'applied'" class="ai-diff">
                    <div class="diff-row">
                      <span class="diff-key">修改前</span
                      ><span class="diff-before">{{ aiChange('description')?.before }}</span>
                    </div>
                    <div class="diff-row">
                      <span class="diff-key">修改后</span
                      ><span class="diff-after">{{ aiChange('description')?.after }}</span>
                    </div>
                    <div class="diff-row">
                      <span class="diff-key">原因</span
                      ><span>{{ aiChange('description')?.reason }}</span>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        class="revert-btn"
                        :disabled="locked"
                        @click="doRevert('description')"
                        >还原</el-button
                      >
                    </div>
                  </div>
                </div>
                <div class="intro-source-row">
                  <p class="tiny">
                    简介来源：多节点 PTGen（按发种配置的节点顺序自动切换）→ 源站正文 → 本地 NFO →
                    手动； 外链可手填，未命中时按片名在豆瓣搜索匹配。
                  </p>
                  <el-button
                    size="small"
                    :loading="refreshingMetadata"
                    :disabled="locked"
                    @click="doRefreshMetadata"
                    >重新获取简介</el-button
                  >
                </div>
              </div>

              <!-- 媒体信息 -->
              <div v-else class="tab-body">
                <div class="field-row full">
                  <label class="field-label"
                    >MediaInfo
                    <span v-if="aiChange('media_info')?.status === 'applied'" class="ai-tag"
                      >AI 已修正</span
                    ></label
                  >
                  <el-input
                    v-model="fields.media_info"
                    type="textarea"
                    :rows="14"
                    :disabled="locked"
                    class="mono-input"
                    @input="markDirty"
                  />
                  <div v-if="aiChange('media_info')?.status === 'applied'" class="ai-diff">
                    <div class="diff-row">
                      <span class="diff-key">原因</span
                      ><span>{{ aiChange('media_info')?.reason }}</span>
                      <el-button
                        link
                        type="primary"
                        size="small"
                        class="revert-btn"
                        :disabled="locked"
                        @click="doRevert('media_info')"
                        >还原</el-button
                      >
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <!-- 右侧预检与 AI 记录 -->
            <aside class="side-panel">
              <div class="panel-card precheck-card">
                <div class="panel-head">
                  <strong>预检结果</strong>
                  <span class="tiny">{{
                    selectedSiteItem ? selectedSiteItem.target_site_name : '按站点'
                  }}</span>
                </div>
                <template v-if="selectedSiteItem">
                  <div v-for="pre in selectedSiteItem.prechecks" :key="pre.id" class="precheck-row">
                    <div class="precheck-left">
                      <strong>{{
                        {
                          NO_TRANSFER: '禁转 / 限转 / 分集',
                          DUPE: '重复检测',
                          ORIGIN_RETURN: '原路回发',
                          ADMISSION: '站点准入',
                          RULE: '发布规范',
                        }[pre.kind] ?? pre.kind
                      }}</strong>
                      <span class="tiny">{{ pre.message }}</span>
                    </div>
                    <span class="pre-tag" :class="pre.status.toLowerCase()">{{
                      pre.status === 'PASS' ? '通过' : pre.status === 'WARN' ? '需确认' : '被拦截'
                    }}</span>
                  </div>
                </template>
                <template v-else>
                  <div v-for="item in items" :key="item.id" class="precheck-site">
                    <button type="button" class="precheck-site-head" @click="viewSite = item.id">
                      <span class="site-dot" :class="siteState(item).tone" />
                      <strong>{{ item.target_site_name }}</strong>
                      <span class="pre-tag" :class="siteState(item).tone">{{
                        siteState(item).text
                      }}</span>
                    </button>
                    <p class="tiny">
                      {{
                        item.prechecks.find((p) => p.status === 'BLOCK')?.message ||
                        (item.prechecks.some((p) => p.status === 'WARN')
                          ? item.prechecks.find((p) => p.status === 'WARN')?.message
                          : '准入、规范、Dupe 均通过')
                      }}
                    </p>
                  </div>
                </template>
              </div>

              <div class="panel-card ai-log-card">
                <div class="panel-head">
                  <strong>AI 修改记录 {{ aiAppliedCount }} 处</strong>
                </div>
                <div v-if="!aiAppliedCount" class="tiny">暂无 AI 修改</div>
                <div v-for="(change, key) in aiChanges" :key="key" class="ai-row">
                  <div class="ai-row-top">
                    <span class="ai-tag">AI 已修正</span>
                    <strong>{{
                      {
                        title: '标题',
                        subtitle: '副标题',
                        description: '简介',
                        media_info: '媒体信息',
                        statement: '声明',
                        category: '分类',
                        tags: '标签',
                        resolution: '分辨率',
                        medium: '媒介',
                        video_codec: '视频编码',
                        audio_codec: '音频编码',
                      }[String(key)] ?? key
                    }}</strong>
                    <el-button
                      v-if="change.status === 'applied'"
                      link
                      type="primary"
                      size="small"
                      class="revert-btn"
                      :disabled="locked"
                      @click="doRevert(String(key))"
                      >还原</el-button
                    >
                  </div>
                  <p class="tiny">{{ change.reason }}</p>
                </div>
              </div>
            </aside>
          </div>
        </div>
      </div>

      <!-- 底部操作条 -->
      <footer class="review-foot">
        <span class="tiny"
          >确认将绑定当前草稿 v{{ draftRevision }}；保存草稿生成新版本后需重新确认</span
        >
        <div class="foot-actions">
          <el-button link type="primary" :disabled="locked || busy" @click="rejectCurrent"
            >驳回</el-button
          >
          <el-button :loading="busy" :disabled="locked || !dirty" @click="saveDraft(false)"
            >保存草稿</el-button
          >
          <el-button v-if="multiSource" :disabled="locked || busy" @click="batchConfirm"
            >批量确认全部可发布</el-button
          >
          <el-button type="primary" :disabled="!canConfirmCurrent || dirty" @click="openConfirm">
            {{ multiSource ? '确认发布（当前来源）' : `确认发布（已选 ${items.length} 站）` }}
          </el-button>
        </div>
      </footer>
    </template>

    <!-- 确认发布弹层 -->
    <el-dialog v-model="confirmVisible" title="确认发布" width="640px" destroy-on-close>
      <p class="tiny dialog-sub">
        将绑定当前草稿 v{{ draftRevision }} · 共 {{ items.length }} 个目标站
      </p>
      <div class="confirm-block">
        <h4>1. 选择要发布的站点</h4>
        <div
          v-for="item in items"
          :key="item.id"
          class="confirm-item"
          :class="{ disabled: !publishableItems([item]).length }"
        >
          <label class="confirm-check">
            <input
              v-model="confirmSelected"
              type="checkbox"
              :value="item.id"
              :disabled="!publishableItems([item]).length"
            />
            <div>
              <div class="confirm-name">{{ item.target_site_name }}</div>
              <div class="tiny">
                <template v-if="!publishableItems([item]).length">
                  {{
                    item.prechecks.find((p) => p.status === 'BLOCK')?.message || '当前状态不可发布'
                  }}
                </template>
                <template v-else>
                  {{
                    item.prechecks.some((p) => p.kind === 'DUPE' && p.status === 'BLOCK')
                      ? '命中重复种子，勾选「仍要发布」后可强制发布'
                      : item.prechecks.some((p) => p.kind === 'DUPE' && p.status === 'WARN')
                        ? '预检通过，但存在重复警告'
                        : '预检通过 · 截图已选 · ' + label(item.status)
                  }}
                </template>
              </div>
            </div>
            <span class="pre-tag" :class="siteState(item).tone">{{ siteState(item).text }}</span>
          </label>
          <div
            v-if="
              item.prechecks.some(
                (p) => p.kind === 'DUPE' && (p.status === 'WARN' || p.status === 'BLOCK'),
              ) && publishableItems([item]).length
            "
            class="skip-dupe"
          >
            <label
              ><input v-model="confirmSkipDupe" type="checkbox" />
              仍要发布（我已确认不是重复）</label
            >
          </div>
        </div>
      </div>
      <div class="confirm-block">
        <h4>2. 加种设置</h4>
        <div class="confirm-line">
          <span class="tiny">下载器</span>
          <el-select
            v-model="confirmDownloaderId"
            placeholder="选择下载器"
            style="width: 320px"
            :disabled="!downloaders.length"
          >
            <el-option
              v-for="dl in downloaders"
              :key="dl.id"
              :label="`${dl.name} · ${dl.base_url}`"
              :value="dl.id"
            />
          </el-select>
        </div>
        <p v-if="!downloaders.length" class="tiny warn-text">
          没有可用下载器：请先在「配置中心 → 下载器配置」启用；或在发种配置中关闭自动加种。
        </p>
        <div class="path-ok">
          <strong>✓ 源目录直接做种</strong>
          <div class="tiny">
            默认直接使用源目录做种，不复制文件；保存路径会按下载器路径映射反向换算。
          </div>
        </div>
      </div>
      <div class="confirm-block">
        <h4>3. 发布方式</h4>
        <div class="mode-grid">
          <label class="mode-card" :class="{ selected: confirmMode === 'QUEUE' }">
            <input v-model="confirmMode" type="radio" value="QUEUE" />
            <div>
              <strong>加入发布队列</strong
              ><span class="tiny">按配置的每波间隔与每波站点数错峰发布</span>
            </div>
          </label>
          <label class="mode-card" :class="{ selected: confirmMode === 'NOW' }">
            <input v-model="confirmMode" type="radio" value="NOW" />
            <div>
              <strong>立即发布</strong><span class="tiny">按站点顺序逐个提交，单站并发 1</span>
            </div>
          </label>
        </div>
      </div>
      <template #footer>
        <div class="confirm-foot">
          <span class="tiny">发布为外部写操作，提交后不可取消，只能回查对账。</span>
          <div>
            <el-button @click="confirmVisible = false">取消</el-button>
            <el-button type="primary" :loading="confirming" @click="submitConfirm"
              >确认发布（{{ confirmSelected.length }} 个站点）</el-button
            >
          </div>
        </div>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.review-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.review-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}
.head-left {
  display: flex;
  gap: 10px;
  min-width: 0;
}
.back-btn {
  border: 1px solid var(--line);
  background: #fff;
  width: 30px;
  height: 30px;
  border-radius: 6px;
  cursor: pointer;
  color: var(--ink);
  flex-shrink: 0;
  margin-top: 18px;
}
.crumb {
  margin: 0 0 2px;
  font-size: 12px;
  color: var(--muted);
}
.title-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.title {
  margin: 0;
  font-size: 20px;
  color: var(--ink);
  font-weight: 600;
  line-height: 1.4;
}
.type-tag {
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
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 5px;
  font-size: 12px;
}
.status-badge i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}
.tone-primary {
  color: #216be5;
  background: #edf4ff;
}
.tone-success {
  color: #15803d;
  background: #e9f9ef;
}
.tone-warning {
  color: #b45309;
  background: #fff7e6;
}
.tone-danger {
  color: #b91c1c;
  background: #fef2f2;
}
.tone-info {
  color: #64748b;
  background: #f1f5f9;
}
.ai-strip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  background: #edf4ff;
  border-radius: 8px;
  color: #1e40af;
  font-size: 13px;
}
.ai-strip.muted {
  background: #f7f9fc;
  color: var(--muted);
}
.ai-strip-actions {
  display: flex;
  gap: 8px;
}
.build-card {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.build-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
}
.build-head strong {
  font-size: 14px;
  color: var(--ink);
  margin-right: 8px;
}
.build-percent {
  color: var(--blue);
  font-weight: 600;
}
.build-actions {
  display: flex;
  gap: 8px;
  margin-top: 4px;
}
.review-body {
  display: grid;
  grid-template-columns: 1fr;
  gap: 14px;
  align-items: start;
}
.review-body.with-sources {
  grid-template-columns: 250px minmax(0, 1fr);
}
.panel-card {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 14px;
}
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 10px;
}
.source-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 74vh;
  overflow: auto;
}
.source-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.source-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
}
.source-item.active {
  border-color: var(--blue);
  background: var(--blue-soft);
}
.source-item-top {
  display: flex;
  align-items: flex-start;
  gap: 6px;
}
.source-index {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
}
.source-item-name {
  flex: 1;
  font-size: 12px;
  color: var(--ink);
  line-height: 1.5;
  word-break: break-word;
}
.mini-tag {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  white-space: nowrap;
}
.source-error {
  font-size: 11px;
  color: #b91c1c;
  line-height: 1.5;
  word-break: break-all;
}
.source-foot {
  border-top: 1px solid var(--line);
  padding-top: 8px;
}
.review-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}
.site-switch {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.site-tab {
  border: 1px solid var(--line);
  background: #fff;
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 12px;
  color: var(--ink);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.site-tab.active {
  border-color: var(--blue);
  background: var(--blue-soft);
  color: #1e40af;
}
.site-tab.blocked {
  color: #b91c1c;
}
.site-switch-grow {
  flex: 1;
}
.site-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
}
.site-dot.success {
  background: #16a34a;
}
.site-dot.warning {
  background: #d97706;
}
.site-dot.danger {
  background: #dc2626;
}
.site-dot.primary {
  background: #216be5;
}
.site-dot.info {
  background: #94a3b8;
}
.site-state-text {
  color: var(--muted);
}
.review-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 14px;
  align-items: start;
}
.editor-card {
  padding: 0;
  overflow: hidden;
}
.tabs {
  display: flex;
  gap: 4px;
  padding: 0 14px;
  border-bottom: 1px solid var(--line);
  overflow-x: auto;
}
.tabs button {
  border: none;
  background: transparent;
  padding: 12px 8px 10px;
  font-size: 13px;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  white-space: nowrap;
}
.tabs button.active {
  color: var(--blue);
  border-bottom-color: var(--blue);
  font-weight: 600;
}
.badge {
  display: inline-flex;
  min-width: 16px;
  height: 16px;
  border-radius: 8px;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 10px;
  align-items: center;
  justify-content: center;
  margin-left: 3px;
  padding: 0 4px;
}
.site-preview-line {
  display: flex;
  justify-content: space-between;
  padding: 8px 16px;
  background: #f7f9fc;
  border-bottom: 1px solid var(--line);
  font-size: 12px;
  color: var(--ink);
}
.tab-body {
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.field-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.field-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}
.form-grid-two {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 16px;
}
.link-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.ai-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 11px;
  white-space: nowrap;
}
.ai-diff {
  margin-top: 4px;
  background: var(--blue-soft);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #1e3a8a;
}
.diff-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  line-height: 1.6;
}
.diff-key {
  width: 46px;
  flex-shrink: 0;
  color: #64748b;
}
.diff-before {
  text-decoration: line-through;
  color: #94a3b8;
}
.diff-after {
  color: #1d4ed8;
  word-break: break-word;
}
.revert-btn {
  margin-left: auto;
  flex-shrink: 0;
}
.info-line {
  font-size: 12px;
  color: var(--muted);
  background: #f7f9fc;
  border-radius: 6px;
  padding: 8px 10px;
  line-height: 1.6;
}
.shots-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.shot-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.shot-card {
  position: relative;
  display: block;
  border-radius: 8px;
  overflow: hidden;
  border: 2px solid transparent;
  cursor: pointer;
  aspect-ratio: 16 / 9;
  background: #0f172a;
}
.shot-card.selected {
  border-color: var(--blue);
}
.shot-card.disabled {
  cursor: default;
}
.shot-card img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.shot-card input {
  position: absolute;
  top: 8px;
  left: 8px;
  z-index: 2;
}
.shot-index {
  position: absolute;
  right: 8px;
  bottom: 6px;
  color: #fff;
  font-size: 11px;
  background: rgba(15, 23, 42, 0.55);
  padding: 1px 6px;
  border-radius: 4px;
}
.shot-warning {
  position: absolute;
  left: 8px;
  top: 8px;
  background: #d97706;
  color: #fff;
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
}
.shot-card input + img {
  opacity: 0.96;
}
.quality-ok {
  background: #f0fdf4;
  color: #15803d;
  font-size: 12px;
  padding: 8px 10px;
  border-radius: 6px;
}
.empty-hint {
  padding: 22px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}
.mono-input :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
}
.side-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.precheck-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 0;
  border-top: 1px dashed var(--line);
}
.precheck-row:first-of-type {
  border-top: none;
}
.precheck-left {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.precheck-left strong {
  font-size: 12px;
  color: var(--ink);
  font-weight: 600;
}
.pre-tag {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 4px;
  white-space: nowrap;
  height: fit-content;
}
.pre-tag.pass,
.pre-tag.success {
  background: #e9f9ef;
  color: #15803d;
}
.pre-tag.warn,
.pre-tag.warning {
  background: #fff7e6;
  color: #b45309;
}
.pre-tag.block,
.pre-tag.danger {
  background: #fef2f2;
  color: #b91c1c;
}
.pre-tag.info {
  background: #f1f5f9;
  color: #475569;
}
.precheck-site {
  padding: 8px 0;
  border-top: 1px dashed var(--line);
}
.precheck-site:first-of-type {
  border-top: none;
}
.precheck-site-head {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: none;
  background: transparent;
  padding: 0 0 4px;
  cursor: pointer;
}
.precheck-site-head strong {
  flex: 1;
  text-align: left;
  font-size: 12px;
  color: var(--ink);
}
.ai-row {
  padding: 8px 0;
  border-top: 1px dashed var(--line);
}
.ai-row:first-of-type {
  border-top: none;
}
.ai-row-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ai-row-top strong {
  font-size: 12px;
  color: var(--ink);
}
.ai-row p {
  margin: 3px 0 0;
}
.review-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 14px;
  position: sticky;
  bottom: 0;
  z-index: 2;
}
.foot-actions {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}
.tiny {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}
.warn-text {
  color: #b45309;
}
.tone-primary.tiny,
.source-item .mini-tag.primary {
  background: #edf4ff;
  color: #216be5;
}
.source-item .mini-tag.success {
  background: #e9f9ef;
  color: #15803d;
}
.source-item .mini-tag.danger {
  background: #fef2f2;
  color: #b91c1c;
}
.source-item .mini-tag.warning {
  background: #fff7e6;
  color: #b45309;
}
.source-item .mini-tag.info {
  background: #f1f5f9;
  color: #64748b;
}
.dialog-sub {
  margin: 0 0 8px;
}
.confirm-block {
  margin-bottom: 14px;
}
.confirm-block h4 {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--ink);
}
.confirm-item {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 8px;
}
.confirm-item.disabled {
  background: #f8fafc;
  opacity: 0.85;
}
.confirm-check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
  font-size: 13px;
}
.confirm-check > div {
  flex: 1;
}
.confirm-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.skip-dupe {
  margin: 8px 0 0 22px;
  font-size: 12px;
  color: #b45309;
}
.confirm-line {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}
.path-ok {
  background: #f0fdf4;
  color: #166534;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12px;
}
.mode-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.mode-card {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px 12px;
  cursor: pointer;
}
.mode-card.selected {
  border-color: var(--blue);
  background: var(--blue-soft);
}
.mode-card div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.mode-card strong {
  font-size: 13px;
  color: var(--ink);
}
.confirm-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
@media (max-width: 1100px) {
  .review-grid {
    grid-template-columns: 1fr;
  }
  .review-body.with-sources {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 760px) {
  .form-grid-two,
  .link-grid,
  .mode-grid {
    grid-template-columns: 1fr;
  }
  .shot-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .review-foot {
    flex-direction: column;
    align-items: stretch;
  }
}
.intro-source-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.intro-source-row .tiny {
  flex: 1;
}
</style>
