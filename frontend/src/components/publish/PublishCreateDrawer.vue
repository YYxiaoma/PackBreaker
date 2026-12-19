<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import {
  createPublishTask,
  inspectLocalPath,
  listPublishCandidates,
  type LocalInspectResult,
  type PublishCandidate,
  type PublishCatalogItem,
  type PublishTaskType,
} from '../../api/publish';

const props = defineProps<{
  modelValue: boolean;
  defaultType: PublishTaskType;
  sites: PublishCatalogItem[];
}>();
const emit = defineEmits<{
  (event: 'update:modelValue', value: boolean): void;
  (event: 'created', taskId: string): void;
}>();

const type = ref<PublishTaskType>(props.defaultType);
const loading = ref(false);
const submitting = ref(false);

const editingSites = computed(() =>
  props.sites.filter((site) => site.enabled && site.adapter_ready),
);

// ---- 一种多站 / 一站多种 来源 ----
const sourceTab = ref<'seeding' | 'published' | 'site'>('seeding');
const candidates = reactive<{ seeding: PublishCandidate[]; published: PublishCandidate[] }>({
  seeding: [],
  published: [],
});
const candidateLoading = ref(false);
const selectedSource = ref<PublishCandidate | null>(null);
const siteInfohash = ref('');
const siteTorrentBase64 = ref('');
const siteTorrentName = ref('');
const multiSelected = ref<string[]>([]);

// ---- 自制发种 ----
const localPath = ref('');
const inspecting = ref(false);
const inspectResult = ref<LocalInspectResult | null>(null);
const localFormat = ref<'v1' | 'v2' | 'hybrid'>('v1');
const localSourceTag = ref('');
const localTitle = ref('');

// ---- 目标站 ----
const targetSiteIds = ref<string[]>([]);
const manyToOneSiteId = ref('');

function alreadyPublishedToTarget(item: PublishCandidate): boolean {
  return Boolean(manyToOneSiteId.value && item.published_sites.includes(manyToOneSiteId.value));
}

const title = computed(() => {
  if (type.value === 'ONE_SEED_MULTI_SITE') return '新建发种任务 · 一种多站';
  if (type.value === 'MULTI_SEED_ONE_SITE') return '新建发种任务 · 一站多种';
  return '新建发种任务 · 自制发种';
});

function reset(): void {
  type.value = props.defaultType;
  selectedSource.value = null;
  siteInfohash.value = '';
  siteTorrentBase64.value = '';
  siteTorrentName.value = '';
  multiSelected.value = [];
  localPath.value = '';
  inspectResult.value = null;
  localFormat.value = 'v1';
  localSourceTag.value = '';
  localTitle.value = '';
  targetSiteIds.value = [];
  manyToOneSiteId.value = '';
  sourceTab.value = 'seeding';
  if (props.defaultType === 'LOCAL_MEDIA_MULTI_SITE') localFormat.value = 'v1';
  void loadCandidates();
}

async function loadCandidates(): Promise<void> {
  if (candidates.seeding.length || candidates.published.length) return;
  candidateLoading.value = true;
  try {
    const [seeding, published] = await Promise.all([
      listPublishCandidates('seeding'),
      listPublishCandidates('published'),
    ]);
    candidates.seeding = seeding;
    candidates.published = published;
  } catch {
    candidates.seeding = [];
    candidates.published = [];
  } finally {
    candidateLoading.value = false;
  }
}

async function inspectLocal(): Promise<void> {
  const path = localPath.value.trim();
  if (!path) {
    ElMessage.warning('请填写本地影片路径');
    return;
  }
  inspecting.value = true;
  inspectResult.value = null;
  try {
    inspectResult.value = await inspectLocalPath(path);
    if (inspectResult.value.exists && inspectResult.value.title_guess) {
      localTitle.value = inspectResult.value.title_guess;
    }
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    inspecting.value = false;
  }
}

function onTorrentFile(event: Event): void {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  siteTorrentName.value = file.name;
  const reader = new FileReader();
  reader.onload = () => {
    const result = String(reader.result || '');
    siteTorrentBase64.value = result.includes(',') ? result.split(',')[1] : result;
  };
  reader.readAsDataURL(file);
}

function toggleTarget(siteId: string): void {
  const index = targetSiteIds.value.indexOf(siteId);
  if (index >= 0) targetSiteIds.value.splice(index, 1);
  else targetSiteIds.value.push(siteId);
}

function currentSource(): PublishCandidate | null {
  const pool = sourceTab.value === 'published' ? candidates.published : candidates.seeding;
  if (!selectedSource.value) return null;
  return pool.find((item) => item.infohash === selectedSource.value?.infohash) ?? null;
}

async function submit(): Promise<void> {
  if (!editingSites.value.length) {
    ElMessage.warning('没有可用目标站：请先在「配置中心 → 站点配置」启用发种');
    return;
  }
  let payload: Parameters<typeof createPublishTask>[0];
  if (type.value === 'ONE_SEED_MULTI_SITE') {
    if (!targetSiteIds.value.length) return void ElMessage.warning('请至少选择一个目标站点');
    let source: Record<string, unknown>;
    if (sourceTab.value === 'site') {
      if (!siteInfohash.value.trim() && !siteTorrentBase64.value) {
        return void ElMessage.warning('请填写 infohash 或上传 .torrent 文件');
      }
      source = {
        kind: 'SITE_TORRENT',
        infohash: siteInfohash.value.trim() || undefined,
        torrent_bytes: siteTorrentBase64.value || undefined,
        name: siteTorrentName.value.replace(/\.torrent$/i, '') || undefined,
      };
    } else {
      const picked = currentSource();
      if (!picked) return void ElMessage.warning('请选择一个来源种子');
      source = {
        kind: sourceTab.value === 'published' ? 'PUBLISHED_SEED' : 'SEEDING_TORRENT',
        infohash: picked.infohash,
        name: picked.name,
        downloader_id: picked.downloader_id ?? undefined,
      };
    }
    payload = {
      type: 'ONE_SEED_MULTI_SITE',
      target_site_ids: [...targetSiteIds.value],
      sources: [source],
    };
  } else if (type.value === 'LOCAL_MEDIA_MULTI_SITE') {
    if (!localPath.value.trim()) return void ElMessage.warning('请选择本地影片');
    if (!targetSiteIds.value.length) return void ElMessage.warning('请至少选择一个目标站点');
    payload = {
      type: 'LOCAL_MEDIA_MULTI_SITE',
      target_site_ids: [...targetSiteIds.value],
      sources: [
        {
          kind: 'LOCAL_MEDIA',
          local_path: localPath.value.trim(),
          name: localTitle.value.trim() || undefined,
          format: localFormat.value,
          source_tag: localSourceTag.value.trim() || undefined,
        },
      ],
      title: localTitle.value.trim() || undefined,
    };
  } else {
    if (!manyToOneSiteId.value) return void ElMessage.warning('请选择目标站点');
    const selectedHashes = multiSelected.value.filter((hash) => {
      const found = candidates.published.find((item) => item.infohash === hash);
      return found ? !alreadyPublishedToTarget(found) : true;
    });
    if (!selectedHashes.length) {
      return void ElMessage.warning('所选种子均已发布到目标站，请重新选择');
    }
    const sources = selectedHashes.map((hash) => {
      const found = candidates.published.find((item) => item.infohash === hash);
      return {
        kind: 'PUBLISHED_SEED' as const,
        infohash: hash,
        name: found?.name,
        downloader_id: found?.downloader_id ?? undefined,
      };
    });
    payload = {
      type: 'MULTI_SEED_ONE_SITE',
      target_site_ids: [manyToOneSiteId.value],
      sources,
    };
  }
  submitting.value = true;
  try {
    const task = await createPublishTask(payload);
    emit('update:modelValue', false);
    emit('created', task.id);
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    submitting.value = false;
  }
}

function formatSize(bytes: number): string {
  if (!bytes) return '—';
  if (bytes >= 1024 ** 4) return `${(bytes / 1024 ** 4).toFixed(2)} TB`;
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  return `${(bytes / 1024 ** 2).toFixed(0)} MB`;
}

watch(manyToOneSiteId, () => {
  multiSelected.value = multiSelected.value.filter((hash) => {
    const picked = candidates.published.find((item) => item.infohash === hash);
    return picked ? !alreadyPublishedToTarget(picked) : true;
  });
});
watch(
  () => props.modelValue,
  (visible) => {
    if (visible) reset();
  },
);
watch(
  () => props.defaultType,
  (next) => {
    if (props.modelValue) type.value = next;
  },
);
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    :title="title"
    size="720px"
    direction="rtl"
    destroy-on-close
    @update:model-value="(value: boolean) => emit('update:modelValue', value)"
  >
    <div class="drawer-body">
      <div class="type-tabs">
        <button
          type="button"
          :class="{ active: type === 'ONE_SEED_MULTI_SITE' }"
          @click="type = 'ONE_SEED_MULTI_SITE'"
        >
          一种多站
        </button>
        <button
          type="button"
          :class="{ active: type === 'MULTI_SEED_ONE_SITE' }"
          @click="type = 'MULTI_SEED_ONE_SITE'"
        >
          一站多种
        </button>
        <button
          type="button"
          :class="{ active: type === 'LOCAL_MEDIA_MULTI_SITE' }"
          @click="type = 'LOCAL_MEDIA_MULTI_SITE'"
        >
          自制发种
        </button>
      </div>

      <!-- 一种多站 -->
      <template v-if="type === 'ONE_SEED_MULTI_SITE'">
        <section class="block">
          <h3>1. 选择来源种子</h3>
          <div class="subtabs">
            <button
              type="button"
              :class="{ active: sourceTab === 'seeding' }"
              @click="sourceTab = 'seeding'"
            >
              本机做种种子
            </button>
            <button
              type="button"
              :class="{ active: sourceTab === 'published' }"
              @click="sourceTab = 'published'"
            >
              已发布种子
            </button>
            <button
              type="button"
              :class="{ active: sourceTab === 'site' }"
              @click="sourceTab = 'site'"
            >
              来源站种子
            </button>
          </div>
          <template v-if="sourceTab !== 'site'">
            <div v-if="candidateLoading" class="muted-line">正在读取种子列表…</div>
            <div
              v-else-if="
                !(sourceTab === 'published' ? candidates.published : candidates.seeding).length
              "
              class="empty-hint"
            >
              暂无可选种子。本机做种种子来自下载器巡查记录；已发布种子来自本工具的发种记录。
            </div>
            <label
              v-for="item in sourceTab === 'published' ? candidates.published : candidates.seeding"
              :key="item.infohash"
              class="pick-card"
              :class="{ selected: selectedSource?.infohash === item.infohash }"
            >
              <input
                type="radio"
                name="publish-source"
                :checked="selectedSource?.infohash === item.infohash"
                @change="selectedSource = item"
              />
              <div class="pick-main">
                <div class="pick-name">{{ item.name }}</div>
                <div class="pick-meta">
                  {{ formatSize(item.size_bytes) }}
                  <template v-if="item.downloader_name"> · {{ item.downloader_name }}</template>
                  <template v-if="item.published_sites.length">
                    · 已发布到 {{ item.published_sites.length }} 个站</template
                  >
                </div>
              </div>
              <span class="pick-tag" :class="item.local_ready === false ? 'warn' : 'ok'">
                {{ item.local_ready === false ? '本地数据待确认' : '本地数据就绪' }}
              </span>
            </label>
            <p class="muted-line">
              也可以选择「来源站种子」，粘贴详情页链接、种子 ID 或上传 .torrent 文件。
            </p>
          </template>
          <template v-else>
            <el-input
              v-model="siteInfohash"
              placeholder="种子 infohash（可选，上传 .torrent 时自动解析）"
            />
            <div class="file-row">
              <input type="file" accept=".torrent" @change="onTorrentFile" />
              <span class="muted-line">{{
                siteTorrentName
                  ? `已选择：${siteTorrentName}`
                  : '选择 .torrent 文件（必需，除非 infohash 已在本机做种记录中且有缓存）'
              }}</span>
            </div>
          </template>
        </section>

        <section class="block">
          <h3>
            2. 目标站点（可多选） <span class="hint">已选 {{ targetSiteIds.length }} 个</span>
          </h3>
          <div v-if="!editingSites.length" class="empty-hint">
            还没有启用发种的站点，请先到「站点配置」开启。
          </div>
          <div class="site-grid">
            <button
              v-for="site in editingSites"
              :key="site.site_id"
              type="button"
              class="site-card"
              :class="{ selected: targetSiteIds.includes(site.site_id) }"
              @click="toggleTarget(site.site_id)"
            >
              <span class="checkbox" :class="{ checked: targetSiteIds.includes(site.site_id) }" />
              <div>
                <div class="site-name">{{ site.name }}</div>
                <div class="site-spec">{{ site.profile_name }}（内置）· 截图 3–6 张 · BBCode</div>
              </div>
            </button>
          </div>
        </section>
      </template>

      <!-- 自制发种 -->
      <template v-else-if="type === 'LOCAL_MEDIA_MULTI_SITE'">
        <section class="block">
          <h3>1. 选择本地影片</h3>
          <div class="path-row">
            <el-input
              v-model="localPath"
              placeholder="本地影片目录或文件路径，例如 /mnt/media/Movies/Dune.Part.Two.2024"
            />
            <el-button :loading="inspecting" @click="inspectLocal">扫描目录</el-button>
          </div>
          <p class="muted-line">仅读取目录，不修改源文件。</p>
          <div v-if="inspectResult" class="scan-card" :class="{ error: !inspectResult.exists }">
            <template v-if="!inspectResult.exists">
              <span class="danger-text">{{ inspectResult.message || '路径不存在或不可访问' }}</span>
            </template>
            <template v-else>
              <div class="scan-cols">
                <div>
                  <span>文件</span><strong>{{ inspectResult.file_count }} 个</strong>
                </div>
                <div>
                  <span>总大小</span
                  ><strong>{{ formatSize(inspectResult.total_bytes || 0) }}</strong>
                </div>
                <div>
                  <span>主视频</span
                  ><strong>{{ inspectResult.primary_video || '未找到视频' }}</strong>
                </div>
              </div>
              <p v-if="inspectResult.ignored_samples?.length" class="muted-line">
                已忽略 sample 文件：{{ inspectResult.ignored_samples.slice(0, 3).join('、') }}
              </p>
              <p v-if="inspectResult.existing_torrents?.length" class="reuse-tip">
                检测到同目录已有种子文件
                {{ inspectResult.existing_torrents[0] }}（文件清单一致时可复用）
              </p>
            </template>
          </div>
          <label class="field-label">识别标题</label>
          <el-input v-model="localTitle" placeholder="留空自动由文件名生成" />
        </section>

        <section class="block">
          <h3>2. 制种设置</h3>
          <div class="form-grid">
            <div>
              <label class="field-label">种子格式</label>
              <el-radio-group v-model="localFormat">
                <el-radio-button value="v1">v1</el-radio-button>
                <el-radio-button value="v2">v2</el-radio-button>
                <el-radio-button value="hybrid">hybrid</el-radio-button>
              </el-radio-group>
            </div>
            <div>
              <label class="field-label">Source 标签</label>
              <el-input v-model="localSourceTag" placeholder="可选，写入 info.source" />
            </div>
          </div>
          <p class="muted-line">
            后台生成种子，大文件会显示进度与预计耗时；制种期间可先打开审核页查看素材与修改信息，种子生成完成后才能确认发布。
          </p>
        </section>

        <section class="block">
          <h3>
            3. 目标站点（可多选） <span class="hint">已选 {{ targetSiteIds.length }} 个</span>
          </h3>
          <div v-if="!editingSites.length" class="empty-hint">
            还没有启用发种的站点，请先到「站点配置」开启。
          </div>
          <div class="site-grid">
            <button
              v-for="site in editingSites"
              :key="site.site_id"
              type="button"
              class="site-card"
              :class="{ selected: targetSiteIds.includes(site.site_id) }"
              @click="toggleTarget(site.site_id)"
            >
              <span class="checkbox" :class="{ checked: targetSiteIds.includes(site.site_id) }" />
              <div>
                <div class="site-name">{{ site.name }}</div>
                <div class="site-spec">{{ site.profile_name }}（内置）· 截图 3–6 张 · BBCode</div>
              </div>
            </button>
          </div>
        </section>
      </template>

      <!-- 一站多种 -->
      <template v-else>
        <section class="block">
          <h3>1. 目标站点（单选）</h3>
          <p class="muted-line">仅显示已启用发种且内置规范可识别的站点。</p>
          <div class="site-grid">
            <button
              v-for="site in editingSites"
              :key="site.site_id"
              type="button"
              class="site-card"
              :class="{ selected: manyToOneSiteId === site.site_id }"
              @click="manyToOneSiteId = site.site_id"
            >
              <span class="radio" :class="{ checked: manyToOneSiteId === site.site_id }" />
              <div>
                <div class="site-name">{{ site.name }}</div>
                <div class="site-spec">{{ site.profile_name }}（内置）· 截图 3–6 张 · BBCode</div>
              </div>
            </button>
          </div>
        </section>

        <section class="block">
          <h3>
            2. 选择已发布种子（多选） <span class="hint">已选 {{ multiSelected.length }} 个</span>
          </h3>
          <div v-if="candidateLoading" class="muted-line">正在读取已发布种子…</div>
          <div v-else-if="!candidates.published.length" class="empty-hint">
            还没有已发布的种子记录；先完成一次「一种多站」发种后，这里会出现可选种子。
          </div>
          <div v-else class="multi-table">
            <div class="multi-head">
              <span style="width: 34px" />
              <span>种子</span>
              <span style="width: 86px">大小</span>
              <span style="width: 140px">已发布到</span>
              <span style="width: 92px">本地数据</span>
            </div>
            <label
              v-for="item in candidates.published"
              :key="item.infohash"
              class="multi-row"
              :class="{
                selected: multiSelected.includes(item.infohash),
                disabled: alreadyPublishedToTarget(item),
              }"
            >
              <input
                v-model="multiSelected"
                type="checkbox"
                :value="item.infohash"
                :disabled="alreadyPublishedToTarget(item)"
              />
              <span class="multi-name">{{ item.name }}</span>
              <span class="muted-line">{{ formatSize(item.size_bytes) }}</span>
              <span class="muted-line">{{ item.published_sites.length }} 个站</span>
              <span v-if="alreadyPublishedToTarget(item)" class="pick-tag warn">已发到该站</span>
              <span v-else class="pick-tag" :class="item.local_ready ? 'ok' : 'warn'">
                {{ item.local_ready ? '就绪' : '待确认' }}
              </span>
            </label>
          </div>
          <div class="tip-box">
            已选 {{ multiSelected.length }} 个种子 → 将生成 {{ multiSelected.length }} 个发布项发往
            {{
              editingSites.find((s) => s.site_id === manyToOneSiteId)?.name || '目标站点'
            }}。每个种子独立定位、素材提取、AI 修正与预检，失败互不影响。
          </div>
        </section>
      </template>

      <div class="drawer-foot">
        <el-button @click="emit('update:modelValue', false)">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">
          {{ type === 'ONE_SEED_MULTI_SITE' ? '创建并开始分析' : '创建任务' }}
        </el-button>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.type-tabs {
  display: flex;
  gap: 22px;
  border-bottom: 1px solid var(--line);
}
.type-tabs button {
  border: none;
  background: transparent;
  padding: 8px 2px 10px;
  font-size: 14px;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
}
.type-tabs button.active {
  color: var(--blue);
  border-bottom-color: var(--blue);
  font-weight: 600;
}
.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.block h3 {
  margin: 0;
  font-size: 14px;
  color: var(--ink);
}
.hint {
  margin-left: 8px;
  color: var(--muted);
  font-weight: 400;
  font-size: 12px;
}
.subtabs {
  display: flex;
  gap: 18px;
}
.subtabs button {
  border: none;
  background: transparent;
  color: var(--muted);
  padding: 4px 0;
  cursor: pointer;
  font-size: 13px;
  border-bottom: 2px solid transparent;
}
.subtabs button.active {
  color: var(--blue);
  border-bottom-color: var(--blue);
  font-weight: 600;
}
.pick-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 8px;
  cursor: pointer;
  background: #fff;
}
.pick-card.selected {
  border-color: var(--blue);
  background: var(--blue-soft);
}
.pick-main {
  flex: 1;
  min-width: 0;
}
.pick-name {
  font-size: 13px;
  color: var(--ink);
  line-height: 1.5;
  word-break: break-word;
}
.pick-meta {
  margin-top: 3px;
  font-size: 12px;
  color: var(--muted);
}
.pick-tag {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 4px;
  white-space: nowrap;
}
.pick-tag.ok {
  background: #e9f9ef;
  color: #15803d;
}
.pick-tag.warn {
  background: #fff7e6;
  color: #b45309;
}
.muted-line {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}
.empty-hint {
  padding: 14px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}
.site-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.site-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  text-align: left;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  cursor: pointer;
}
.site-card.selected {
  border-color: var(--blue);
  background: var(--blue-soft);
}
.site-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.site-spec {
  margin-top: 3px;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.5;
}
.checkbox {
  width: 14px;
  height: 14px;
  border: 1px solid #c5ced9;
  border-radius: 3px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  margin-top: 2px;
}
.checkbox.checked {
  background: var(--blue);
  border-color: var(--blue);
}
.checkbox.checked::after {
  content: '';
  width: 4px;
  height: 8px;
  border: solid #fff;
  border-width: 0 2px 2px 0;
  transform: rotate(45deg);
  margin-top: -1px;
}
.radio {
  width: 14px;
  height: 14px;
  border: 1px solid #c5ced9;
  border-radius: 50%;
  display: inline-flex;
  flex-shrink: 0;
  margin-top: 3px;
}
.radio.checked {
  border-color: var(--blue);
  box-shadow: inset 0 0 0 3px #fff;
  background: var(--blue);
}
.path-row {
  display: flex;
  gap: 8px;
}
.scan-card {
  padding: 12px 14px;
  border-radius: 8px;
  background: #f7f9fc;
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.scan-card.error {
  background: #fff5f5;
  border-color: #fecaca;
}
.scan-cols {
  display: grid;
  grid-template-columns: 1fr 1fr 1.6fr;
  gap: 12px;
}
.scan-cols div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.scan-cols span {
  font-size: 11px;
  color: var(--muted);
}
.scan-cols strong {
  font-size: 12px;
  color: var(--ink);
  word-break: break-all;
}
.danger-text {
  color: #dc2626;
  font-size: 12px;
}
.reuse-tip {
  margin: 0;
  font-size: 12px;
  color: #1d4ed8;
}
.field-label {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 4px;
}
.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}
.file-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.multi-table {
  border: 1px solid var(--line);
  border-radius: 8px;
  overflow: hidden;
}
.multi-head,
.multi-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  font-size: 12px;
}
.multi-head {
  background: #f7f9fc;
  color: var(--muted);
}
.multi-row {
  border-top: 1px solid var(--line);
  cursor: pointer;
}
.multi-row.selected {
  background: var(--blue-soft);
}
.multi-row.disabled {
  opacity: 0.55;
  cursor: not-allowed;
  background: transparent;
}
.multi-name {
  flex: 1;
  min-width: 0;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tip-box {
  padding: 10px 12px;
  background: var(--blue-soft);
  color: #1e40af;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.6;
}
.drawer-foot {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
@media (max-width: 640px) {
  .site-grid {
    grid-template-columns: 1fr;
  }
  .scan-cols {
    grid-template-columns: 1fr;
  }
}
</style>
