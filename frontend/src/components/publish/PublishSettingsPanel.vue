<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue';
import { Activity, Bot, DatabaseBackup, HardDrive, RefreshCw, Settings2 } from '@lucide/vue';
import { ElMessage } from 'element-plus';
import { toApiProblem } from '../../api/client';
import { listDownloaders, type Downloader } from '../../api/downloaders';
import {
  getPublishPtGenNodes,
  getPublishSettings,
  savePublishSettings,
  testPublishImageHost,
  testPublishPtGen,
  type PublishPtGenCustomNode,
  type PublishPtGenNodeConfig,
  type PublishPtGenNodeMeta,
  type PublishPtGenTestResult,
  type PublishSettingsPayload,
} from '../../api/publish';

const loading = ref(true);
const saving = ref(false);
const error = ref<string | null>(null);
const version = ref(1);
const downloaders = ref<Downloader[]>([]);
const testingImageHost = ref(false);
const imageHostMessage = ref('');
const imageHostOk = ref(false);
const nodeMeta = ref<PublishPtGenNodeMeta[]>([]);
const ptgenTestInput = ref('');
const testingPtgen = ref(false);
const ptgenTestResults = ref<PublishPtGenTestResult[]>([]);
const ptgenTestSummary = ref('');
const nodeListRef = ref<HTMLElement | null>(null);
let customSeq = 1;

const form = reactive<PublishSettingsPayload['data']>({
  screenshots: {
    default_count: 10,
    filter_black_frames: true,
    hdr_tonemap: 'auto',
    concurrency: 2,
    asset_retention_days: 30,
  },
  metadata: {
    ptgen_url: '',
    timeout_seconds: 10,
    max_retries: 1,
    tokens: { cspt_ptgen_token: '', doubaninfo_appkey: '' },
    nodes: [],
    custom_nodes: [],
  },
  image_host: {
    provider: 'pixhost',
    pixhost_domain: 'img2.pixhost.cc',
    endpoint: '',
    field_name: 'file',
    response_path: '',
    auth_header: 'Authorization',
    auth_token: '',
    timeout_seconds: 30,
    max_retries: 1,
    block_publish_on_failure: true,
  },
  prechecks: {
    dupe_enabled: true,
    dupe_size_tolerance_mb: 1024,
    transfer_check_enabled: true,
  },
  ai: { enabled: false, model: '', timeout_seconds: 60 },
  queue: {
    wave_interval_minutes: 0,
    max_sites_per_wave: 0,
    site_concurrency: 1,
    max_submit_retries: 0,
  },
  seeding: {
    auto_seed: true,
    default_downloader_id: null,
    verify_mode: 'AUTO',
    retry_intervals_minutes: [30, 60, 180, 360],
  },
  retention: { record_days: 180, journal_days: 90 },
});

function assignForm(data: PublishSettingsPayload['data']): void {
  Object.assign(form.screenshots, data.screenshots);
  Object.assign(form.metadata, data.metadata);
  Object.assign(form.image_host, data.image_host);
  if (data.prechecks) Object.assign(form.prechecks, data.prechecks);
  Object.assign(form.ai, data.ai);
  Object.assign(form.queue, data.queue);
  // 自动加种默认开启；仅在用户显式保存为 false 时保持关闭
  Object.assign(
    form.seeding,
    {
      auto_seed: true,
      default_downloader_id: null,
      verify_mode: 'AUTO',
      retry_intervals_minutes: [30, 60, 180, 360],
    },
    data.seeding ?? {},
  );
  if (typeof form.seeding.auto_seed !== 'boolean') form.seeding.auto_seed = true;
  Object.assign(form.retention, data.retention);
  ensureMetadataShape();
}

function ensureMetadataShape(): void {
  const meta = form.metadata;
  if (!meta.tokens || typeof meta.tokens !== 'object') meta.tokens = {};
  if (!Array.isArray(meta.nodes)) meta.nodes = [];
  if (!Array.isArray(meta.custom_nodes)) meta.custom_nodes = [];
  if (typeof meta.ptgen_url !== 'string') meta.ptgen_url = '';
  for (const item of nodeMeta.value) {
    if (meta.tokens[item.token_key] === undefined) meta.tokens[item.token_key] = '';
    if (!meta.nodes.some((entry) => entry.id === item.id)) {
      meta.nodes.push({ id: item.id, enabled: item.default_enabled });
    }
  }
  const validIds = new Set<string>([
    ...nodeMeta.value.map((item) => item.id),
    ...meta.custom_nodes.map((item) => item.id),
  ]);
  if (nodeMeta.value.length) {
    meta.nodes = meta.nodes.filter((entry) => validIds.has(entry.id));
  }
  for (const custom of meta.custom_nodes) {
    custom.name = custom.name ?? '';
    custom.url_template = custom.url_template ?? '';
    custom.token = custom.token ?? '';
    custom.method = custom.method ?? 'GET';
    custom.enabled = custom.enabled ?? true;
    if (!meta.nodes.some((entry) => entry.id === custom.id)) {
      meta.nodes.push({ id: custom.id, enabled: custom.enabled });
    }
  }
}

const nodeMetaMap = computed<Record<string, PublishPtGenNodeMeta>>(() =>
  Object.fromEntries(nodeMeta.value.map((item) => [item.id, item])),
);

const customById = computed<Record<string, PublishPtGenCustomNode>>(() =>
  Object.fromEntries(form.metadata.custom_nodes.map((item) => [item.id, item])),
);

interface NodeEntryView {
  entry: PublishPtGenNodeConfig;
  id: string;
  name: string;
  description: string;
  need_token: boolean;
  token_key: string;
  custom: PublishPtGenCustomNode | null;
}

const providerLabel = computed(() => {
  const labels: Record<string, string> = {
    pixhost: 'pixhost（默认）',
    chevereto: 'chevereto（自建）',
    generic_http: '通用 HTTP API',
    none: 'none（仅预览）',
  };
  return labels[form.image_host.provider] || form.image_host.provider;
});

const nodeEntries = computed<NodeEntryView[]>(() =>
  form.metadata.nodes.map((entry) => {
    const meta = nodeMetaMap.value[entry.id];
    const custom = customById.value[entry.id] ?? null;
    if (meta) {
      return {
        entry,
        id: meta.id,
        name: meta.name,
        description: meta.description,
        need_token: meta.need_token,
        token_key: meta.token_key,
        custom: null,
      };
    }
    if (custom) {
      return {
        entry,
        id: custom.id,
        name: custom.name || '新增节点',
        description: `自定义节点：${custom.url_template || '未填写 URL 模板'}`,
        need_token: custom.url_template.includes('{token}'),
        token_key: '',
        custom,
      };
    }
    return {
      entry,
      id: entry.id,
      name: entry.id,
      description: '未识别的节点（保存后将被忽略）',
      need_token: false,
      token_key: '',
      custom: null,
    };
  }),
);

const enabledNodeCount = computed(
  () => nodeEntries.value.filter((item) => item.entry.enabled).length,
);

function moveNode(index: number, delta: number): void {
  const target = index + delta;
  const list = form.metadata.nodes;
  if (target < 0 || target >= list.length) return;
  const [moved] = list.splice(index, 1);
  if (moved) list.splice(target, 0, moved);
}

function addCustomNode(): void {
  let id = `custom${customSeq++}`;
  while (
    form.metadata.nodes.some((entry) => entry.id === id) ||
    form.metadata.custom_nodes.some((item) => item.id === id)
  ) {
    id = `custom${customSeq++}`;
  }
  form.metadata.custom_nodes.push({
    id,
    name: '',
    url_template: '',
    token: '',
    enabled: true,
    method: 'GET',
  });
  form.metadata.nodes.push({ id, enabled: true });
  void nextTick(() => {
    nodeListRef.value?.lastElementChild?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });
}

function removeCustomNode(id: string): void {
  form.metadata.custom_nodes = form.metadata.custom_nodes.filter((item) => item.id !== id);
  form.metadata.nodes = form.metadata.nodes.filter((entry) => entry.id !== id);
}

async function runPtgenTest(): Promise<void> {
  const value = ptgenTestInput.value.trim();
  if (!value) {
    ElMessage.warning('请输入豆瓣 ID 或豆瓣链接');
    return;
  }
  testingPtgen.value = true;
  ptgenTestSummary.value = '';
  try {
    const report = await testPublishPtGen(value);
    ptgenTestResults.value = report.results;
    ptgenTestSummary.value = `共 ${report.total_count} 个节点：成功 ${report.success_count} 个，其余 ${report.total_count - report.success_count} 个（检测使用已保存的配置）`;
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    testingPtgen.value = false;
  }
}

function pickDefaultDownloaderId(items: Downloader[]): string | null {
  const enabled = items.filter((item) => item.enabled);
  const qb = enabled.find((item) => item.type === 'QBITTORRENT');
  if (qb) return qb.id;
  if (enabled.length) return enabled[0]?.id ?? null;
  if (!items.length) return null;
  return items[Math.floor(Math.random() * items.length)]?.id ?? null;
}

function ensureDefaultDownloader(): void {
  const current = downloaders.value.find(
    (item) => item.id === form.seeding.default_downloader_id && item.enabled,
  );
  if (!current) {
    form.seeding.default_downloader_id = pickDefaultDownloaderId(downloaders.value);
  }
}

function downloaderLabel(item: Downloader): string {
  return item.enabled ? item.name : `${item.name}（未启用）`;
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    const [settings, downloaderList, catalog] = await Promise.all([
      getPublishSettings(),
      listDownloaders().catch(() => []),
      getPublishPtGenNodes().catch(() => ({ items: [] as PublishPtGenNodeMeta[] })),
    ]);
    version.value = settings.version;
    nodeMeta.value = catalog.items;
    downloaders.value = downloaderList;
    assignForm(settings.data);
    ensureDefaultDownloader();
  } catch (caught) {
    error.value = toApiProblem(caught).message;
  } finally {
    loading.value = false;
  }
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    const saved = await savePublishSettings({ ...form }, version.value);
    version.value = saved.version;
    assignForm(saved.data);
    ensureDefaultDownloader();
    ElMessage.success('发种配置已保存');
  } catch (caught) {
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    saving.value = false;
  }
}

async function testImageHost(): Promise<void> {
  testingImageHost.value = true;
  imageHostMessage.value = '';
  try {
    const result = await testPublishImageHost();
    imageHostOk.value = result.ok;
    imageHostMessage.value = result.message;
    ElMessage[result.ok ? 'success' : 'warning'](result.message);
  } catch (caught) {
    imageHostOk.value = false;
    imageHostMessage.value = toApiProblem(caught).message;
    ElMessage.error(imageHostMessage.value);
  } finally {
    testingImageHost.value = false;
  }
}

function resetDefaults(): void {
  assignForm({
    screenshots: {
      default_count: 10,
      filter_black_frames: true,
      hdr_tonemap: 'auto',
      concurrency: 2,
      asset_retention_days: 30,
    },
    metadata: {
      ptgen_url: '',
      timeout_seconds: 10,
      max_retries: 1,
      tokens: { cspt_ptgen_token: '', doubaninfo_appkey: '' },
      nodes: [],
      custom_nodes: [],
    },
    image_host: {
      provider: 'pixhost',
      pixhost_domain: 'img2.pixhost.cc',
      endpoint: '',
      field_name: 'file',
      response_path: '',
      auth_header: 'Authorization',
      auth_token: '',
      timeout_seconds: 30,
      max_retries: 1,
      block_publish_on_failure: true,
    },
    prechecks: {
      dupe_enabled: true,
      dupe_size_tolerance_mb: 1024,
      transfer_check_enabled: true,
    },
    ai: { enabled: false, model: '', timeout_seconds: 60 },
    queue: {
      wave_interval_minutes: 0,
      max_sites_per_wave: 0,
      site_concurrency: 1,
      max_submit_retries: 0,
    },
    seeding: {
      auto_seed: true,
      default_downloader_id: pickDefaultDownloaderId(downloaders.value),
      verify_mode: 'AUTO',
      retry_intervals_minutes: [30, 60, 180, 360],
    },
    retention: { record_days: 180, journal_days: 90 },
  });
  ElMessage.info('已恢复默认值，点击「保存配置」后生效');
}

onMounted(load);
</script>

<template>
  <div v-loading="loading" class="publish-settings">
    <header class="iyuu-page-heading">
      <div class="iyuu-title-icon"><Settings2 :size="26" aria-hidden="true" /></div>
      <div>
        <h2>发种配置</h2>
        <p>发种规范内置在应用中，无需配置；这里只配置运行参数。</p>
      </div>
    </header>

    <section class="iyuu-status-grid" aria-label="发种配置概览">
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary">
          <HardDrive :size="24" aria-hidden="true" />
        </div>
        <div class="status-copy">
          <span>截图素材</span>
          <strong>{{ form.screenshots.default_count }} 张 / 来源</strong>
          <small>
            并发 {{ form.screenshots.concurrency }} · 保留
            {{ form.screenshots.asset_retention_days }}
            天
          </small>
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary">
          <Activity :size="24" aria-hidden="true" />
        </div>
        <div class="status-copy">
          <span>PTGen 节点</span>
          <strong>已启用 {{ enabledNodeCount }} / {{ nodeEntries.length }} 个</strong>
          <small
            >超时 {{ form.metadata.timeout_seconds }} 秒 · 重试
            {{ form.metadata.max_retries }} 次</small
          >
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary">
          <RefreshCw :size="24" aria-hidden="true" />
        </div>
        <div class="status-copy">
          <span>图床</span>
          <strong>{{ providerLabel }}</strong>
          <small
            >失败时{{
              form.image_host.block_publish_on_failure ? '阻止发布' : '降级为仅预览'
            }}</small
          >
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary"><Bot :size="24" aria-hidden="true" /></div>
        <div class="status-copy">
          <span>AI 自动修正</span>
          <strong>{{ form.ai.enabled ? '已开启' : '未开启' }}</strong>
          <small>{{ form.ai.model || '使用默认模型' }}</small>
        </div>
      </article>
      <article class="iyuu-status-card">
        <div class="status-icon status-icon-primary">
          <DatabaseBackup :size="24" aria-hidden="true" />
        </div>
        <div class="status-copy">
          <span>数据保留</span>
          <strong>记录 {{ form.retention.record_days }} 天</strong>
          <small
            >日志 {{ form.retention.journal_days }} 天 · 素材
            {{ form.screenshots.asset_retention_days }} 天</small
          >
        </div>
      </article>
    </section>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      class="iyuu-alert"
      title="站点发布规范（字段映射、分类、截图与简介格式、禁转规则）由应用内置维护，不在此配置。"
    />
    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      class="iyuu-alert"
      :title="error"
    >
      <template #default><el-button size="small" @click="load">重试</el-button></template>
    </el-alert>

    <template v-if="!loading">
      <section class="iyuu-form-card">
        <header class="iyuu-form-heading">
          <h3>素材与截图</h3>
          <p>控制每个来源的截图抽取、滤镜与素材保留周期。</p>
        </header>
        <el-form label-position="top" class="iyuu-form">
          <div class="iyuu-form-row">
            <el-form-item label="默认截图数量">
              <div class="inline-control">
                <el-input-number
                  v-model="form.screenshots.default_count"
                  :min="1"
                  :max="10"
                  controls-position="right"
                />
                <span>张</span>
              </div>
              <p class="iyuu-field-hint">
                默认生成 10 张；发种审核时默认勾选其中 5 张，其余 5 张可选替换。
              </p>
            </el-form-item>
            <el-form-item label="截图并发">
              <el-input-number
                v-model="form.screenshots.concurrency"
                :min="1"
                :max="8"
                controls-position="right"
              />
            </el-form-item>
            <el-form-item label="HDR 色调映射">
              <el-select v-model="form.screenshots.hdr_tonemap">
                <el-option label="自动（zscale → libplacebo）" value="auto" />
                <el-option label="zscale" value="zscale" />
                <el-option label="libplacebo" value="libplacebo" />
                <el-option label="关闭" value="off" />
              </el-select>
            </el-form-item>
            <el-form-item label="素材保留">
              <div class="inline-control">
                <el-input-number
                  v-model="form.screenshots.asset_retention_days"
                  :min="1"
                  :max="365"
                  controls-position="right"
                />
                <span>天</span>
              </div>
              <p class="iyuu-field-hint">已结束任务超过保留天数后，历史截图素材会被自动清理。</p>
            </el-form-item>
          </div>
          <el-form-item label="自动剔除黑帧 / 纯色 / 过暗 / 重复帧">
            <el-switch
              v-model="form.screenshots.filter_black_frames"
              active-text="开启"
              inactive-text="关闭"
            />
          </el-form-item>
        </el-form>
      </section>

      <div class="settings-main-grid">
        <section class="iyuu-form-card ptgen-settings-card">
          <header class="iyuu-form-heading">
            <h3>简介与元数据（PTGen）</h3>
            <p>
              按下列顺序依次请求，失败、空内容或本地限频时自动切换下一节点。未启用任何可用节点时，审核页只保留模板简介，可手填外链后点击「重新获取简介」。
            </p>
          </header>
          <el-form label-position="top" class="iyuu-form">
            <div class="ptgen-main-column">
              <div class="ptgen-panel-head">
                <div class="ptgen-panel-title">
                  <strong>启用节点</strong>
                  <el-button size="small" @click="addCustomNode">新增节点</el-button>
                </div>
                <span class="iyuu-field-hint">开关控制启用，↑↓ 调整请求顺序</span>
              </div>
              <div ref="nodeListRef" class="ptgen-node-list">
                <div
                  v-for="(item, index) in nodeEntries"
                  :key="item.id"
                  class="ptgen-node-row"
                  :class="{ 'ptgen-custom-row': item.custom }"
                >
                  <div class="node-enable">
                    <el-switch v-model="item.entry.enabled" />
                    <span class="node-order">{{ index + 1 }}</span>
                  </div>
                  <div class="node-main">
                    <div class="node-title">
                      <strong>{{ item.name }}</strong>
                      <el-tag v-if="item.custom" size="small" effect="plain" type="info"
                        >自定义</el-tag
                      >
                      <el-tag v-if="item.need_token" size="small" effect="plain">需 Token</el-tag>
                      <el-tag
                        v-if="nodeMetaMap[item.id]?.quota_per_day"
                        size="small"
                        effect="plain"
                        type="warning"
                      >
                        {{ nodeMetaMap[item.id]?.quota_per_minute }} 次/分 ·
                        {{ nodeMetaMap[item.id]?.quota_per_day }} 次/天
                      </el-tag>
                    </div>
                    <p v-if="!item.custom" class="node-desc">{{ item.description }}</p>
                    <template v-if="item.custom">
                      <div class="custom-grid">
                        <el-input v-model="item.custom.name" size="small" placeholder="显示名称" />
                        <el-select v-model="item.custom.method" size="small">
                          <el-option label="GET" value="GET" />
                          <el-option label="POST" value="POST" />
                        </el-select>
                        <el-input
                          v-model="item.custom.url_template"
                          class="custom-url"
                          size="small"
                          placeholder="https://ptgen.example.com/api?url={url}"
                        />
                        <el-input
                          v-model="item.custom.token"
                          class="custom-url"
                          type="password"
                          show-password
                          size="small"
                          placeholder="Token（可选，模板中用 {token} 引用）"
                        />
                      </div>
                      <p class="iyuu-field-hint custom-placeholders">
                        支持占位符：{url}、{douban_id}、{imdb_id}、{tmdb_id}、{token}
                      </p>
                    </template>
                    <el-input
                      v-else-if="item.need_token"
                      v-model="form.metadata.tokens[item.token_key]"
                      type="password"
                      show-password
                      size="small"
                      :placeholder="`${item.name} Token（已保存时回显 ********）`"
                    />
                  </div>
                  <div class="node-actions">
                    <el-button
                      size="small"
                      text
                      :disabled="index === 0"
                      @click="moveNode(index, -1)"
                    >
                      ↑
                    </el-button>
                    <el-button
                      size="small"
                      text
                      :disabled="index === nodeEntries.length - 1"
                      @click="moveNode(index, 1)"
                    >
                      ↓
                    </el-button>
                    <el-button
                      v-if="item.custom"
                      size="small"
                      text
                      type="danger"
                      @click="removeCustomNode(item.id)"
                    >
                      移除
                    </el-button>
                  </div>
                </div>
              </div>

              <div class="publish-subcard test-panel ptgen-test-panel">
                <div class="node-title">
                  <strong>节点连通性检测</strong>
                  <span class="iyuu-field-hint"
                    >输入豆瓣 ID 或豆瓣链接，并发检测全部节点（含已停用）</span
                  >
                </div>
                <div class="test-controls">
                  <el-input
                    v-model="ptgenTestInput"
                    placeholder="35593344 或 https://movie.douban.com/subject/35593344/"
                    clearable
                  />
                  <el-button :loading="testingPtgen" @click="runPtgenTest">测试节点</el-button>
                </div>
                <p v-if="ptgenTestSummary" class="iyuu-field-hint">{{ ptgenTestSummary }}</p>
                <div v-if="ptgenTestResults.length" class="test-results">
                  <div v-for="row in ptgenTestResults" :key="row.id" class="test-row">
                    <div class="node-title">
                      <strong>{{ row.name }}</strong>
                      <el-tag
                        size="small"
                        :type="
                          row.status === 'success'
                            ? 'success'
                            : row.status === 'failed'
                              ? 'danger'
                              : 'info'
                        "
                      >
                        {{
                          row.status === 'success'
                            ? '成功'
                            : row.status === 'failed'
                              ? '失败'
                              : '跳过'
                        }}
                      </el-tag>
                      <span class="iyuu-field-hint">{{ row.elapsed_ms }}ms</span>
                      <el-tag v-if="row.method" size="small" effect="plain">{{
                        row.method
                      }}</el-tag>
                      <el-tag v-if="!row.enabled" size="small" effect="plain" type="info"
                        >未启用</el-tag
                      >
                    </div>
                    <p v-if="row.douban || row.imdb || row.tmdb" class="node-desc">
                      豆瓣：{{ row.douban || '—' }} ｜ IMDb：{{ row.imdb || '—' }} ｜ TMDb：{{
                        row.tmdb || '—'
                      }}
                    </p>
                    <p v-if="row.intro_preview" class="node-desc">
                      简介预览：{{ row.intro_preview }}
                    </p>
                    <p v-if="row.poster_url" class="node-desc">海报：{{ row.poster_url }}</p>
                    <p v-if="row.error" class="node-error">{{ row.error }}</p>
                  </div>
                </div>
              </div>
            </div>

            <div class="ptgen-meta-grid">
              <el-form-item label="请求超时">
                <div class="inline-control">
                  <el-input-number
                    v-model="form.metadata.timeout_seconds"
                    :min="3"
                    :max="120"
                    controls-position="right"
                  />
                  <span>秒</span>
                </div>
              </el-form-item>
              <el-form-item label="重试次数">
                <div class="inline-control">
                  <el-input-number
                    v-model="form.metadata.max_retries"
                    :min="0"
                    :max="5"
                    controls-position="right"
                  />
                  <span>次</span>
                </div>
              </el-form-item>
              <el-form-item label="旧版 PTGen 地址（兼容）" class="wide-field">
                <el-input
                  v-model="form.metadata.ptgen_url"
                  placeholder="留空即不使用；新配置请用上方节点"
                />
                <p class="iyuu-field-hint">仅在未配置上方节点或作为兼容兜底时使用。</p>
              </el-form-item>
            </div>
          </el-form>
        </section>

        <div class="settings-side-stack">
          <section class="iyuu-form-card">
            <header class="iyuu-form-heading">
              <h3>图床</h3>
              <p>审核页截图上传使用。鉴权凭证加密保存，接口只回显「已配置」。</p>
            </header>
            <el-form label-position="top" class="iyuu-form">
              <div class="iyuu-form-row">
                <el-form-item label="Provider">
                  <el-select v-model="form.image_host.provider">
                    <el-option label="pixhost（默认）" value="pixhost" />
                    <el-option label="chevereto（自建）" value="chevereto" />
                    <el-option label="通用 HTTP API" value="generic_http" />
                    <el-option label="none（仅预览）" value="none" />
                  </el-select>
                </el-form-item>
                <el-form-item v-if="form.image_host.provider === 'pixhost'" label="pixhost 域名">
                  <el-input
                    v-model="form.image_host.pixhost_domain"
                    placeholder="img2.pixhost.cc"
                  />
                </el-form-item>
              </div>

              <template
                v-if="form.image_host.provider !== 'none' && form.image_host.provider !== 'pixhost'"
              >
                <div class="iyuu-form-row">
                  <el-form-item label="上传端点" class="wide-field">
                    <el-input
                      v-model="form.image_host.endpoint"
                      placeholder="https://your-image-host/upload"
                    />
                  </el-form-item>
                  <el-form-item label="文件字段名">
                    <el-input v-model="form.image_host.field_name" placeholder="file" />
                  </el-form-item>
                  <el-form-item label="响应路径（可选）">
                    <el-input
                      v-model="form.image_host.response_path"
                      placeholder="data.links.url（留空自动识别 url 字段）"
                    />
                  </el-form-item>
                </div>
                <div class="iyuu-form-row">
                  <el-form-item label="鉴权头">
                    <el-input v-model="form.image_host.auth_header" placeholder="Authorization" />
                  </el-form-item>
                  <el-form-item label="鉴权 Token">
                    <el-input
                      v-model="form.image_host.auth_token"
                      type="password"
                      show-password
                      placeholder="已保存时回显 ********"
                    />
                  </el-form-item>
                  <el-form-item label="超时 / 重试">
                    <div class="inline-control">
                      <el-input-number
                        v-model="form.image_host.timeout_seconds"
                        :min="5"
                        :max="180"
                        controls-position="right"
                      />
                      <span>秒</span>
                      <el-input-number
                        v-model="form.image_host.max_retries"
                        :min="0"
                        :max="3"
                        controls-position="right"
                      />
                      <span>次</span>
                    </div>
                  </el-form-item>
                </div>
              </template>

              <div class="iyuu-form-row">
                <el-form-item label="测试上传">
                  <div class="inline-control">
                    <el-button size="small" :loading="testingImageHost" @click="testImageHost"
                      >测试上传</el-button
                    >
                    <span v-if="imageHostMessage" :class="imageHostOk ? 'ok-text' : 'warn-text'">{{
                      imageHostMessage
                    }}</span>
                  </div>
                  <p class="iyuu-field-hint">检测使用已保存的图床配置，修改后请先保存。</p>
                </el-form-item>
                <el-form-item label="图床失败时阻止发布">
                  <el-switch
                    v-model="form.image_host.block_publish_on_failure"
                    active-text="阻止"
                    inactive-text="降级"
                  />
                  <p class="iyuu-field-hint">
                    关闭后降级为仅预览并提示警告；鉴权凭证已保存，不回显。
                  </p>
                </el-form-item>
              </div>
            </el-form>
          </section>

          <section class="iyuu-form-card">
            <header class="iyuu-form-heading">
              <h3>发布前预检</h3>
              <p>审核前自动执行查重与禁转检查，拦截明显重复或不允许转载的种子。</p>
            </header>
            <el-form label-position="top" class="iyuu-form">
              <div class="iyuu-form-row">
                <el-form-item label="目标站查重（Dupe）">
                  <el-switch
                    v-model="form.prechecks.dupe_enabled"
                    active-text="开启"
                    inactive-text="关闭"
                  />
                </el-form-item>
                <el-form-item label="查重体积容差">
                  <div class="inline-control">
                    <el-input-number
                      v-model="form.prechecks.dupe_size_tolerance_mb"
                      :min="0"
                      :max="102400"
                      :step="256"
                      controls-position="right"
                    />
                    <span>MB</span>
                  </div>
                </el-form-item>
                <el-form-item label="禁转 / 限转 / 分集检查">
                  <el-switch
                    v-model="form.prechecks.transfer_check_enabled"
                    active-text="开启"
                    inactive-text="关闭"
                  />
                </el-form-item>
              </div>
              <p class="iyuu-field-hint">
                查重在预检阶段请求目标站搜索并比对标题/体积；禁转检查读取来源站详情页声明标签。关闭后对应预检直接通过，请谨慎操作。
              </p>
            </el-form>
          </section>

          <section class="iyuu-form-card">
            <header class="iyuu-form-heading">
              <h3>AI 自动修正</h3>
              <p>
                审核前自动改写文本字段并标注，可逐项还原；复用现有 AI Provider 配置（含本地 Ollama /
                vLLM）。
              </p>
            </header>
            <el-form label-position="top" class="iyuu-form">
              <div class="iyuu-form-row">
                <el-form-item label="启用 AI 自动修正">
                  <el-switch v-model="form.ai.enabled" active-text="开启" inactive-text="关闭" />
                </el-form-item>
                <el-form-item label="模型" class="wide-field">
                  <el-input
                    v-model="form.ai.model"
                    placeholder="留空使用现有 AI 配置中的默认模型"
                  />
                </el-form-item>
                <el-form-item label="超时">
                  <div class="inline-control">
                    <el-input-number
                      v-model="form.ai.timeout_seconds"
                      :min="10"
                      :max="300"
                      controls-position="right"
                    />
                    <span>秒</span>
                  </div>
                </el-form-item>
              </div>
              <p class="iyuu-field-hint">失败策略：继续人工审核并警告；不阻塞发种。</p>
            </el-form>
          </section>

          <section class="iyuu-form-card">
            <header class="iyuu-form-heading">
              <h3>发布后加种</h3>
              <p>发布成功后自动把生成的种子添加到下载器并做种。</p>
            </header>
            <el-form label-position="top" class="iyuu-form">
              <div class="iyuu-form-row">
                <el-form-item label="自动加种">
                  <el-switch
                    v-model="form.seeding.auto_seed"
                    active-text="开启"
                    inactive-text="关闭"
                  />
                </el-form-item>
                <el-form-item label="默认下载器">
                  <el-select
                    v-model="form.seeding.default_downloader_id"
                    clearable
                    placeholder="默认自动选择"
                  >
                    <el-option
                      v-for="dl in downloaders"
                      :key="dl.id"
                      :label="downloaderLabel(dl)"
                      :value="dl.id"
                    />
                  </el-select>
                </el-form-item>
                <el-form-item label="校验方式">
                  <el-select v-model="form.seeding.verify_mode">
                    <el-option label="qB 可用时跳过校验，其余强制校验" value="AUTO" />
                    <el-option label="始终强制校验" value="ALWAYS" />
                  </el-select>
                </el-form-item>
              </div>
              <p class="iyuu-field-hint">
                补偿重试：30 / 60 / 180 / 360 分钟，约 10.5 小时后放弃。
              </p>
            </el-form>
          </section>
        </div>
      </div>

      <section class="iyuu-form-card">
        <header class="iyuu-form-heading">
          <h3>发布与队列</h3>
          <p>控制多站发布的分批节奏、并发与失败重试策略。</p>
        </header>
        <el-form label-position="top" class="iyuu-form">
          <div class="iyuu-form-row">
            <el-form-item label="每波间隔">
              <div class="inline-control">
                <el-input-number
                  v-model="form.queue.wave_interval_minutes"
                  :min="0"
                  :max="1440"
                  controls-position="right"
                />
                <span>分钟</span>
              </div>
              <p class="iyuu-field-hint">0 = 不分波</p>
            </el-form-item>
            <el-form-item label="每波最大站点数">
              <div class="inline-control">
                <el-input-number
                  v-model="form.queue.max_sites_per_wave"
                  :min="0"
                  :max="100"
                  controls-position="right"
                />
                <span>个</span>
              </div>
              <p class="iyuu-field-hint">0 = 不限</p>
            </el-form-item>
            <el-form-item label="单站并发">
              <el-input-number
                v-model="form.queue.site_concurrency"
                :min="1"
                :max="4"
                controls-position="right"
              />
            </el-form-item>
            <el-form-item label="非幂等失败重试次数">
              <el-input-number
                v-model="form.queue.max_submit_retries"
                :min="0"
                :max="5"
                controls-position="right"
              />
              <p class="iyuu-field-hint">0 = 仅回查后人工确认</p>
            </el-form-item>
          </div>
        </el-form>
      </section>

      <section class="iyuu-form-card">
        <header class="iyuu-form-heading">
          <h3>数据保留</h3>
          <p>发种产物存储于 config 目录下的 publish 子目录，随配置卷一起备份和持久化。</p>
        </header>
        <el-form label-position="top" class="iyuu-form">
          <div class="iyuu-form-row">
            <el-form-item label="发布记录与已发布种子缓存">
              <div class="inline-control">
                <el-input-number
                  v-model="form.retention.record_days"
                  :min="7"
                  :max="3650"
                  controls-position="right"
                />
                <span>天</span>
              </div>
              <p class="iyuu-field-hint">超期后删除任务记录及其发种产物目录。</p>
            </el-form-item>
            <el-form-item label="journal / 日志">
              <div class="inline-control">
                <el-input-number
                  v-model="form.retention.journal_days"
                  :min="7"
                  :max="3650"
                  controls-position="right"
                />
                <span>天</span>
              </div>
              <p class="iyuu-field-hint">超期发布日志自动清理，不影响任务记录。</p>
            </el-form-item>
          </div>
        </el-form>
      </section>

      <section class="iyuu-form-card publish-save-card">
        <div class="iyuu-actions">
          <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
          <el-button @click="resetDefaults">恢复默认</el-button>
          <el-button text @click="load">重新加载</el-button>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.publish-settings {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.iyuu-page-heading {
  display: flex;
  align-items: center;
  gap: 14px;
}

.iyuu-page-heading h2 {
  margin: 0;
  font-size: 22px;
}

.iyuu-page-heading p {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 13px;
}

.iyuu-title-icon {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  border-radius: 14px;
  color: var(--accent, #6366f1);
  background: color-mix(in srgb, var(--accent, #6366f1) 12%, transparent);
}

.iyuu-status-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 14px;
}

.iyuu-status-card {
  display: flex;
  gap: 12px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}

.status-icon {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  border-radius: 12px;
  flex: none;
  background: color-mix(in srgb, var(--muted) 12%, transparent);
}

.status-icon-primary {
  color: var(--accent, #6366f1);
  background: color-mix(in srgb, var(--accent, #6366f1) 12%, transparent);
}

.status-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.status-copy span {
  font-size: 12px;
  color: var(--muted);
}

.status-copy strong {
  font-size: 17px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-copy small {
  font-size: 12px;
  color: var(--muted);
}

.iyuu-form-card {
  padding: 20px 22px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}

.iyuu-form-heading h3 {
  margin: 0;
  font-size: 16px;
}

.iyuu-form-heading p {
  margin: 4px 0 14px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.iyuu-form-row {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
}

.iyuu-form-row > * {
  flex: 1 1 220px;
  min-width: 200px;
}

.iyuu-form-row > .wide-field {
  flex: 2 1 340px;
}

.iyuu-form :deep(.el-form-item) {
  margin-bottom: 16px;
}

.iyuu-form :deep(.el-select),
.iyuu-form :deep(.el-input-number) {
  width: 100%;
  max-width: 260px;
}

.iyuu-form .inline-control :deep(.el-input-number) {
  width: 130px;
  flex: none;
}

.inline-control {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  font-size: 12px;
  color: var(--muted);
}

.iyuu-field-hint {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

.node-title .iyuu-field-hint {
  margin: 0;
}

.iyuu-alert {
  border-radius: 12px;
}

.ok-text {
  color: #15803d;
}

.warn-text {
  color: #b45309;
}

.settings-main-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(380px, 0.95fr);
  gap: 18px;
  align-items: start;
}

.settings-side-stack {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
}

.settings-side-stack .iyuu-form-heading p {
  margin-bottom: 10px;
}

.ptgen-main-column {
  min-width: 0;
}

.ptgen-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--ink);
}

.ptgen-panel-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ptgen-node-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ptgen-node-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface-soft);
}

.node-enable {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  flex: none;
  padding-right: 8px;
  border-right: 1px solid var(--line);
}

.node-order {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--accent, #6366f1) 12%, transparent);
  color: var(--accent, #6366f1);
  font-size: 12px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
}

.node-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.node-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--ink);
}

.node-desc {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
  word-break: break-all;
}

.node-error {
  margin: 0;
  font-size: 12px;
  color: #b91c1c;
  line-height: 1.6;
  word-break: break-all;
}

.node-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: none;
}

.ptgen-custom-row {
  border-style: dashed;
  border-color: color-mix(in srgb, var(--accent, #6366f1) 40%, var(--line));
}

.custom-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 96px;
  gap: 8px;
  align-items: center;
}

.custom-grid .custom-url {
  grid-column: 1 / -1;
}

.custom-placeholders {
  margin-top: 0;
}

.ptgen-test-panel {
  margin-top: 12px;
  padding: 12px;
  gap: 8px;
}

.ptgen-test-panel .test-results {
  max-height: 220px;
}

.ptgen-meta-grid {
  display: grid;
  grid-template-columns: minmax(100px, 0.7fr) minmax(100px, 0.7fr) minmax(200px, 2fr);
  gap: 12px;
  align-items: start;
  margin-top: 12px;
}

.ptgen-meta-grid :deep(.el-form-item) {
  margin-bottom: 0;
}

.ptgen-meta-grid :deep(.el-input-number) {
  width: 100%;
  max-width: none;
}

.ptgen-meta-grid .inline-control :deep(.el-input-number) {
  width: 100%;
  max-width: 140px;
}

.ptgen-meta-grid .iyuu-field-hint {
  margin-top: 2px;
  line-height: 1.4;
}

.publish-subcard {
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 14px;
  background: var(--surface-soft);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.test-controls {
  display: flex;
  gap: 8px;
  min-width: 0;
}

.test-controls :deep(.el-input) {
  flex: 1;
  min-width: 0;
}

.test-results {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 280px;
  overflow: auto;
}

.test-row {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--surface);
}

.publish-save-card {
  position: sticky;
  bottom: 0;
  z-index: 2;
  padding: 14px 22px;
  box-shadow: 0 -8px 20px color-mix(in srgb, var(--ink) 6%, transparent);
}

.iyuu-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

@media (max-width: 1180px) {
  .settings-main-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .ptgen-meta-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .ptgen-meta-grid .wide-field {
    grid-column: 1 / -1;
  }
}

@media (max-width: 960px) {
  .custom-grid {
    grid-template-columns: 1fr;
  }

  .custom-grid .custom-url {
    grid-column: auto;
  }

  .iyuu-form-row > * {
    flex-basis: 100%;
    min-width: 0;
  }

  .iyuu-form :deep(.el-select),
  .iyuu-form :deep(.el-input-number) {
    max-width: none;
  }
}

@media (max-width: 560px) {
  .ptgen-meta-grid {
    grid-template-columns: 1fr;
  }

  .ptgen-meta-grid .wide-field {
    grid-column: auto;
  }
}
</style>
