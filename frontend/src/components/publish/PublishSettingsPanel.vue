<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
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
let customSeq = 1;

const form = reactive<PublishSettingsPayload['data']>({
  screenshots: {
    default_count: 5,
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
  Object.assign(form.seeding, data.seeding);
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
        name: custom.name || custom.id,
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
    assignForm(settings.data);
    downloaders.value = downloaderList.filter((item) => item.enabled);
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
      default_count: 5,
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
  ElMessage.info('已恢复默认值，点击「保存配置」后生效');
}

onMounted(load);
</script>

<template>
  <section class="settings-page">
    <header class="page-head">
      <div>
        <p class="crumb">配置中心 / 发种配置</p>
        <h1 class="title">发种配置</h1>
        <p class="subtitle">发种规范内置在应用中，无需配置；这里只配置运行参数。</p>
      </div>
    </header>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="站点发布规范（字段映射、分类、截图与简介格式、禁转规则）由应用内置维护，不在此配置。"
    />
    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <template #default><el-button size="small" @click="load">重试</el-button></template>
    </el-alert>

    <el-skeleton v-if="loading" :rows="8" animated />

    <template v-else>
      <div class="card-grid">
        <section class="cfg-card">
          <h3>素材与截图</h3>
          <div class="cfg-row">
            <label>默认截图数量</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.screenshots.default_count"
                :min="1"
                :max="10"
                controls-position="right"
                style="width: 96px"
              />
              <span>张</span>
            </div>
          </div>
          <p class="hint">站点规范另有上下限时取交集；默认 5 张。</p>
          <div class="cfg-row">
            <label>自动剔除黑帧 / 纯色 / 过暗 / 重复帧</label>
            <el-switch v-model="form.screenshots.filter_black_frames" />
          </div>
          <div class="cfg-row">
            <label>HDR 色调映射</label>
            <el-select v-model="form.screenshots.hdr_tonemap" style="width: 220px">
              <el-option label="自动（zscale → libplacebo）" value="auto" />
              <el-option label="zscale" value="zscale" />
              <el-option label="libplacebo" value="libplacebo" />
              <el-option label="关闭" value="off" />
            </el-select>
          </div>
          <div class="cfg-row">
            <label>截图并发</label>
            <el-input-number
              v-model="form.screenshots.concurrency"
              :min="1"
              :max="8"
              style="width: 96px"
            />
          </div>
          <div class="cfg-row">
            <label>素材保留</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.screenshots.asset_retention_days"
                :min="1"
                :max="365"
                style="width: 96px"
              />
              <span>天</span>
            </div>
          </div>
        </section>

        <section class="cfg-card metadata-card">
          <h3>简介与元数据（PTGen）</h3>
          <p class="hint">
            按下列顺序依次请求，失败、空内容或本地限频时自动切换下一节点。未启用任何可用节点时，审核页只保留模板简介，可手填外链后点击「重新获取简介」。
          </p>
          <div class="ptgen-node-list">
            <div v-for="(item, index) in nodeEntries" :key="item.id" class="ptgen-node-row">
              <span class="node-order">{{ index + 1 }}</span>
              <div class="node-main">
                <div class="node-title">
                  <strong>{{ item.name }}</strong>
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
                <p class="node-desc">{{ item.description }}</p>
                <template v-if="item.custom">
                  <el-input
                    v-model="item.custom.token"
                    type="password"
                    show-password
                    size="small"
                    placeholder="Token（可选，模板中用 {token} 引用）"
                  />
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
                <el-button size="small" text :disabled="index === 0" @click="moveNode(index, -1)">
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
                <el-switch v-model="item.entry.enabled" />
              </div>
            </div>
          </div>

          <div class="custom-head">
            <strong>自定义节点</strong>
            <el-button size="small" @click="addCustomNode">添加自定义节点</el-button>
          </div>
          <p v-if="!form.metadata.custom_nodes.length" class="hint">
            暂无。可添加自建 PTGen
            服务地址模板，支持占位符：{url}（编码后的资源链接）、{douban_id}、{imdb_id}、{tmdb_id}、{token}。
          </p>
          <div v-for="custom in form.metadata.custom_nodes" :key="custom.id" class="custom-node">
            <div class="custom-grid">
              <el-input v-model="custom.name" size="small" placeholder="显示名称" />
              <el-input v-model="custom.id" size="small" disabled placeholder="节点 id" />
              <el-input
                v-model="custom.url_template"
                size="small"
                placeholder="https://ptgen.example.com/api?url={url}"
              />
              <el-select v-model="custom.method" size="small">
                <el-option label="GET" value="GET" />
                <el-option label="POST" value="POST" />
              </el-select>
              <el-button size="small" text type="danger" @click="removeCustomNode(custom.id)">
                移除
              </el-button>
            </div>
          </div>

          <div class="cfg-row">
            <label>请求超时</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.metadata.timeout_seconds"
                :min="3"
                :max="120"
                style="width: 96px"
              />
              <span>秒</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>重试次数</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.metadata.max_retries"
                :min="0"
                :max="5"
                style="width: 96px"
              />
              <span>次</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>旧版 PTGen 地址（兼容）</label>
            <el-input
              v-model="form.metadata.ptgen_url"
              placeholder="留空即不使用；新配置请用上方节点"
            />
          </div>

          <div class="ptgen-test">
            <div class="node-title">
              <strong>节点连通性检测</strong>
              <span class="hint">输入豆瓣 ID 或豆瓣链接，并发检测全部节点（含已停用）</span>
            </div>
            <div class="test-controls">
              <el-input
                v-model="ptgenTestInput"
                placeholder="35593344 或 https://movie.douban.com/subject/35593344/"
                clearable
              />
              <el-button :loading="testingPtgen" @click="runPtgenTest">测试节点</el-button>
            </div>
            <p v-if="ptgenTestSummary" class="hint">{{ ptgenTestSummary }}</p>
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
                      row.status === 'success' ? '成功' : row.status === 'failed' ? '失败' : '跳过'
                    }}
                  </el-tag>
                  <span class="hint">{{ row.elapsed_ms }}ms</span>
                  <el-tag v-if="row.method" size="small" effect="plain">{{ row.method }}</el-tag>
                  <el-tag v-if="!row.enabled" size="small" effect="plain" type="info"
                    >未启用</el-tag
                  >
                </div>
                <p v-if="row.douban || row.imdb || row.tmdb" class="node-desc">
                  豆瓣：{{ row.douban || '—' }} ｜ IMDb：{{ row.imdb || '—' }} ｜ TMDb：{{
                    row.tmdb || '—'
                  }}
                </p>
                <p v-if="row.intro_preview" class="node-desc">简介预览：{{ row.intro_preview }}</p>
                <p v-if="row.poster_url" class="node-desc">海报：{{ row.poster_url }}</p>
                <p v-if="row.error" class="node-error">{{ row.error }}</p>
              </div>
            </div>
          </div>
        </section>

        <section class="cfg-card">
          <h3>图床</h3>
          <div class="cfg-row">
            <label>Provider</label>
            <el-select v-model="form.image_host.provider" style="width: 200px">
              <el-option label="pixhost（默认）" value="pixhost" />
              <el-option label="chevereto（自建）" value="chevereto" />
              <el-option label="通用 HTTP API" value="generic_http" />
              <el-option label="none（仅预览）" value="none" />
            </el-select>
          </div>
          <div v-if="form.image_host.provider === 'pixhost'" class="cfg-row">
            <label>pixhost 域名</label>
            <el-input v-model="form.image_host.pixhost_domain" placeholder="img2.pixhost.cc" />
          </div>
          <template v-else-if="form.image_host.provider !== 'none'">
            <div class="cfg-row">
              <label>上传端点</label>
              <el-input
                v-model="form.image_host.endpoint"
                placeholder="https://your-image-host/upload"
              />
            </div>
            <div class="cfg-row">
              <label>文件字段名</label>
              <el-input v-model="form.image_host.field_name" placeholder="file" />
            </div>
            <div class="cfg-row">
              <label>响应路径（可选）</label>
              <el-input
                v-model="form.image_host.response_path"
                placeholder="data.links.url（留空自动识别 url 字段）"
              />
            </div>
            <div class="cfg-row">
              <label>鉴权头</label>
              <el-input v-model="form.image_host.auth_header" placeholder="Authorization" />
            </div>
            <div class="cfg-row">
              <label>鉴权 Token</label>
              <el-input
                v-model="form.image_host.auth_token"
                type="password"
                show-password
                placeholder="已保存时回显 ********"
              />
            </div>
            <div class="cfg-row">
              <label>超时 / 重试</label>
              <div class="inline-control">
                <el-input-number
                  v-model="form.image_host.timeout_seconds"
                  :min="5"
                  :max="180"
                  style="width: 96px"
                />
                <span>秒</span>
                <el-input-number
                  v-model="form.image_host.max_retries"
                  :min="0"
                  :max="3"
                  style="width: 86px"
                />
                <span>次</span>
              </div>
            </div>
          </template>
          <div class="cfg-row">
            <label>测试上传</label>
            <div class="inline-control">
              <el-button size="small" :loading="testingImageHost" @click="testImageHost"
                >测试上传</el-button
              >
              <span v-if="imageHostMessage" :class="imageHostOk ? 'ok-text' : 'warn-text'">{{
                imageHostMessage
              }}</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>图床失败时阻止发布</label>
            <el-switch v-model="form.image_host.block_publish_on_failure" />
          </div>
          <p class="hint">关闭后降级为仅预览并提示警告；鉴权凭证已保存，不回显。</p>
        </section>

        <section class="cfg-card">
          <h3>发布前预检</h3>
          <div class="cfg-row">
            <label>目标站查重（Dupe）</label>
            <el-switch v-model="form.prechecks.dupe_enabled" />
          </div>
          <div class="cfg-row">
            <label>查重体积容差</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.prechecks.dupe_size_tolerance_mb"
                :min="0"
                :max="102400"
                :step="256"
                style="width: 128px"
              />
              <span>MB</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>禁转 / 限转 / 分集检查</label>
            <el-switch v-model="form.prechecks.transfer_check_enabled" />
          </div>
          <p class="hint">
            查重在预检阶段请求目标站搜索并比对标题/体积；禁转检查读取来源站详情页声明标签。关闭后对应预检直接通过，请谨慎操作。
          </p>
        </section>

        <section class="cfg-card">
          <h3>AI 自动修正</h3>
          <div class="cfg-row">
            <label>启用 AI 自动修正</label>
            <el-switch v-model="form.ai.enabled" />
          </div>
          <p class="hint">
            审核前自动改写文本字段并标注，可逐项还原；复用现有 AI Provider 配置（含本地 Ollama /
            vLLM）。
          </p>
          <div class="cfg-row">
            <label>模型</label>
            <el-input v-model="form.ai.model" placeholder="留空使用现有 AI 配置中的默认模型" />
          </div>
          <div class="cfg-row">
            <label>超时</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.ai.timeout_seconds"
                :min="10"
                :max="300"
                style="width: 96px"
              />
              <span>秒</span>
            </div>
          </div>
          <p class="hint">失败策略：继续人工审核并警告；不阻塞发种。</p>
        </section>

        <section class="cfg-card">
          <h3>发布与队列</h3>
          <div class="cfg-row">
            <label>每波间隔</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.queue.wave_interval_minutes"
                :min="0"
                :max="1440"
                style="width: 96px"
              />
              <span>分钟（0=不分波）</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>每波最大站点数</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.queue.max_sites_per_wave"
                :min="0"
                :max="100"
                style="width: 96px"
              />
              <span>（0=不限）</span>
            </div>
          </div>
          <div class="cfg-row">
            <label>单站并发</label>
            <el-input-number
              v-model="form.queue.site_concurrency"
              :min="1"
              :max="4"
              style="width: 96px"
            />
          </div>
          <div class="cfg-row">
            <label>非幂等失败重试次数</label>
            <div class="inline-control">
              <el-input-number
                v-model="form.queue.max_submit_retries"
                :min="0"
                :max="5"
                style="width: 96px"
              />
              <span>（0=仅回查后人工确认）</span>
            </div>
          </div>
        </section>

        <section class="cfg-card">
          <h3>发布后加种</h3>
          <div class="cfg-row">
            <label>自动加种</label>
            <el-switch v-model="form.seeding.auto_seed" />
          </div>
          <div class="cfg-row">
            <label>默认下载器</label>
            <el-select
              v-model="form.seeding.default_downloader_id"
              clearable
              placeholder="发种时选择"
              style="width: 220px"
            >
              <el-option v-for="dl in downloaders" :key="dl.id" :label="dl.name" :value="dl.id" />
            </el-select>
          </div>
          <div class="cfg-row">
            <label>校验方式</label>
            <el-select v-model="form.seeding.verify_mode" style="width: 220px">
              <el-option label="qB 可用时跳过校验，其余强制校验" value="AUTO" />
              <el-option label="始终强制校验" value="ALWAYS" />
            </el-select>
          </div>
          <p class="hint">补偿重试：30 / 60 / 180 / 360 分钟，约 10.5 小时后放弃</p>
        </section>
      </div>

      <section class="cfg-card retention-card">
        <h3>数据保留</h3>
        <div class="retention-row">
          <span>发布记录与已发布种子缓存</span>
          <el-input-number
            v-model="form.retention.record_days"
            :min="7"
            :max="3650"
            style="width: 110px"
          />
          <span>天</span>
          <span class="retention-gap">journal / 日志</span>
          <el-input-number
            v-model="form.retention.journal_days"
            :min="7"
            :max="3650"
            style="width: 110px"
          />
          <span>天</span>
        </div>
      </section>

      <footer class="settings-foot">
        <el-button @click="resetDefaults">恢复默认</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
      </footer>
    </template>
  </section>
</template>

<style scoped>
.settings-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.page-head .crumb {
  margin: 0 0 2px;
  font-size: 12px;
  color: var(--muted);
}
.title {
  margin: 0;
  font-size: 22px;
  color: var(--ink);
}
.subtitle {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--muted);
}
.card-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  align-items: start;
}
.cfg-card {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.cfg-card h3 {
  margin: 0 0 2px;
  font-size: 14px;
  color: var(--ink);
  font-weight: 600;
}
.cfg-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.cfg-row label {
  font-size: 13px;
  color: var(--ink);
}
.inline-control {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--muted);
}
.hint {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}
.ok-text {
  color: #15803d;
}
.warn-text {
  color: #b45309;
}
.retention-card {
  gap: 8px;
}
.retention-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--ink);
}
.retention-gap {
  margin-left: 16px;
}
.settings-foot {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  position: sticky;
  bottom: 0;
  background: #f5f7fa;
  padding: 10px 0;
}
.metadata-card {
  grid-column: 1 / -1;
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
  border-radius: 8px;
  background: #fafbfd;
}
.node-order {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #e8effc;
  color: var(--blue);
  font-size: 12px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  margin-top: 1px;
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
.custom-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 4px;
  font-size: 13px;
  color: var(--ink);
}
.custom-node {
  border: 1px dashed var(--line);
  border-radius: 8px;
  padding: 8px 10px;
}
.custom-grid {
  display: grid;
  grid-template-columns: 1.2fr 0.9fr 2.4fr 0.7fr auto;
  gap: 8px;
  align-items: center;
}
.ptgen-test {
  margin-top: 4px;
  border-top: 1px solid var(--line);
  padding-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.test-controls {
  display: flex;
  gap: 8px;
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
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: #fff;
}
@media (max-width: 960px) {
  .custom-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 960px) {
  .card-grid {
    grid-template-columns: 1fr;
  }
  .cfg-row {
    flex-wrap: wrap;
  }
}
</style>
