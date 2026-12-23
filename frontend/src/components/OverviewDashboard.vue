<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import {
  Activity,
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  Cpu,
  FileCheck2,
  FileText,
  Globe,
  HardDrive,
  Link2,
  Play,
  RefreshCw,
  ShieldCheck,
  Zap,
} from '@lucide/vue';
import { getSystemHealth, type SystemHealth, type SystemHealthCheck } from '../api/system';
import { getPublishCapabilities, getPublishStats, type PublishCapabilities } from '../api/publish';
import { getCrossSeedSummary, type CrossSeedSummary } from '../api/crossSeeding';
import OnboardingChecklist from './OnboardingChecklist.vue';
import { useOnboardingStore } from '../stores/onboarding';

const emit = defineEmits<{ navigate: [page: string] }>();
const onboarding = useOnboardingStore();
const health = ref<SystemHealth | null>(null);
const publishCaps = ref<PublishCapabilities | null>(null);
const publishStats = ref<Awaited<ReturnType<typeof getPublishStats>> | null>(null);
const crossSeedSummary = ref<CrossSeedSummary | null>(null);
const busy = ref(false);
const loadError = ref('');
let disposed = false;
let requestId = 0;
const cpuHistory = computed<number[]>(() => {
  const rawCount = metric('resources', 'cpu_load_history_count');
  const count = rawCount === null ? 0 : Math.min(12, Math.max(0, Math.trunc(rawCount)));
  const samples: number[] = [];
  for (let index = 0; index < count; index += 1) {
    const sample = metric('resources', `cpu_load_history_${index}_percent`);
    if (sample !== null) samples.push(sample);
  }
  return samples;
});
const cpuBars = computed<(number | null)[]>(() => [
  ...Array<number | null>(Math.max(0, 12 - cpuHistory.value.length)).fill(null),
  ...cpuHistory.value,
]);
let timer: ReturnType<typeof setInterval> | undefined;

function check(name: string): SystemHealthCheck | undefined {
  return health.value?.checks.find((item) => item.name === name);
}
function metric(checkName: string, key: string): number | null {
  const value = check(checkName)?.metrics[key];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}
function count(checkName: string, key: string): string {
  return metric(checkName, key)?.toLocaleString('zh-CN') ?? '—';
}
function bytes(value: number | null): string {
  if (value === null) return '—';
  if (value >= 1024 ** 4) return `${(value / 1024 ** 4).toFixed(1)} TiB`;
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} GiB`;
  if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(0)} MiB`;
  return `${value.toLocaleString('zh-CN')} B`;
}
function ratio(numerator: number | null, denominator: number | null): number | null {
  if (numerator === null || denominator === null || denominator <= 0) return null;
  return Math.round((numerator / denominator) * 100);
}
function percent(value: number | null): string {
  return value === null ? '—' : `${value}%`;
}
function progress(value: number | null): string {
  return `${Math.min(100, Math.max(0, value ?? 0))}%`;
}
function status(checkName: string): string {
  const item = check(checkName);
  if (!item) return '暂无数据';
  return { ok: '正常', warning: '需关注', blocked: '异常' }[item.status];
}
function dotClass(checkName: string): string {
  return check(checkName)?.status ?? 'unavailable';
}

// 后端已聚合全部 check；首页直接采用，避免只看 4 项造成监控盲区。
const systemStatus = computed<'ok' | 'warning' | 'blocked' | 'unavailable'>(() => {
  if (!health.value || loadError.value) return 'unavailable';
  return health.value.status;
});
const systemStatusText = computed(() => {
  if (systemStatus.value === 'ok') return '运行正常';
  if (systemStatus.value === 'warning') return '需要关注';
  if (systemStatus.value === 'blocked') return '运行异常';
  return '暂无数据';
});

const statistic = (key: string): number | null => metric('statistics', key);
const statisticCount = (key: string): string => count('statistics', key);
const successRate = computed(() => {
  const success = statistic('unpack_success');
  const failed = statistic('unpack_failed');
  if (success === null || failed === null || success + failed === 0) return '—';
  return `${((success / (success + failed)) * 100).toFixed(1)}%`;
});
const dedupProgress = computed(() =>
  ratio(statistic('dedup_completed_targets'), statistic('dedup_verified_targets')),
);
const volumeLabel = computed(() => {
  const value = bytes(statistic('unpack_seeded_bytes'));
  return (statistic('unpack_volume_unknown') ?? 0) > 0 && value !== '—' ? `≥ ${value}` : value;
});

const diskTotal = computed(() => metric('storage', 'data_total_bytes'));
const diskFree = computed(() => metric('storage', 'data_free_bytes'));
const diskUsed = computed(() =>
  diskTotal.value !== null && diskFree.value !== null
    ? Math.max(0, diskTotal.value - diskFree.value)
    : null,
);
const diskPercent = computed(() => ratio(diskUsed.value, diskTotal.value));
const memoryTotal = computed(() => metric('resources', 'memory_total_bytes'));
const memoryFree = computed(() => metric('resources', 'memory_available_bytes'));
const memoryUsed = computed(() =>
  memoryTotal.value !== null && memoryFree.value !== null
    ? Math.max(0, memoryTotal.value - memoryFree.value)
    : null,
);
const memoryPercent = computed(() => ratio(memoryUsed.value, memoryTotal.value));
const cpuLoad = computed(() => metric('resources', 'cpu_load_percent'));
const downloaderTotal = computed(() => metric('downloaders', 'configured'));
const downloaderConnected = computed(() => metric('downloaders', 'connection_ok'));
const siteTotal = computed(() => metric('sites', 'configured'));
const siteConnected = computed(() => metric('sites', 'connection_ok'));
const downloaderPercent = computed(() => ratio(downloaderConnected.value, downloaderTotal.value));
const sitePercent = computed(() => ratio(siteConnected.value, siteTotal.value));

const publishCapabilityRows = computed<
  Array<{ key: string; label: string; value: string; state: 'ok' | 'warning' | 'unavailable' }>
>(() => {
  const caps = publishCaps.value;
  if (!caps) return [];
  const media = caps.media;
  const missing = [
    !media.ffmpeg ? 'ffmpeg' : null,
    !media.ffprobe ? 'ffprobe' : null,
    !media.mediainfo ? 'mediainfo' : null,
  ].filter((item): item is string => Boolean(item));
  const decode = [media.zscale ? 'zscale' : null, media.libplacebo ? 'libplacebo' : null].filter(
    (item): item is string => Boolean(item),
  );
  const imageHost = caps.image_host;
  const imageConfigured =
    imageHost.provider === 'pixhost'
      ? Boolean(imageHost.pixhost_domain) || Boolean(imageHost.endpoint_configured)
      : Boolean(imageHost.endpoint_configured) && Boolean(imageHost.auth_configured);
  const ptgenNodes = caps.ptgen.enabled_nodes ?? [];
  const ptgenReady = ptgenNodes.filter((node) => node.ready).length;
  const ptgenValue = caps.ptgen.configured
    ? ptgenNodes.length
      ? `${ptgenReady}/${ptgenNodes.length} 节点可用`
      : '已配置'
    : '未配置';
  return [
    {
      key: 'media',
      label: '媒体工具',
      value: media.ready
        ? `就绪${decode.length ? ` · ${decode.join('/')}` : ''}`
        : `缺少 ${missing.join('/') || '依赖'}`,
      state: media.ready ? 'ok' : 'warning',
    },
    {
      key: 'image-host',
      label: '图床',
      value: imageConfigured ? `${imageHost.provider} · 已配置` : `${imageHost.provider} · 未配置`,
      state: imageConfigured ? 'ok' : 'warning',
    },
    {
      key: 'ptgen',
      label: 'PTGen',
      value: ptgenValue,
      state: caps.ptgen.configured
        ? ptgenReady > 0 || !ptgenNodes.length
          ? 'ok'
          : 'warning'
        : 'warning',
    },
    {
      key: 'ai',
      label: 'AI 自动修正',
      value: !caps.ai.configured ? '未配置' : caps.ai.revise_enabled ? '已启用' : '已配置未启用',
      state: caps.ai.configured && caps.ai.revise_enabled ? 'ok' : 'warning',
    },
  ];
});

const publishCapabilityReadyCount = computed(
  () => publishCapabilityRows.value.filter((row) => row.state === 'ok').length,
);
const publishCapabilitySummary = computed(() => {
  if (!publishCaps.value) return '暂无数据';
  const rows = publishCapabilityRows.value;
  if (!rows.length) return '—';
  return `${publishCapabilityReadyCount.value} / ${rows.length} 项就绪`;
});
const publishTodoTotal = computed<number | null>(() => {
  const todo = publishStats.value?.todo;
  if (!todo) return null;
  return todo.pending_review + todo.needs_manual + todo.publishing;
});
const crossSeedFailedSkipped = computed<number | null>(() => {
  const summary = crossSeedSummary.value;
  return summary ? summary.failed_today + summary.skipped_today : null;
});

async function refresh(): Promise<void> {
  if (busy.value || disposed) return;
  const currentId = ++requestId;
  busy.value = true;
  try {
    const [healthResult, statsResult, capsResult, crossSeedResult] = await Promise.allSettled([
      getSystemHealth(),
      getPublishStats(),
      getPublishCapabilities(),
      getCrossSeedSummary(),
    ]);
    if (disposed || currentId !== requestId) return;
    publishStats.value = statsResult.status === 'fulfilled' ? statsResult.value : null;
    publishCaps.value = capsResult.status === 'fulfilled' ? capsResult.value : null;
    crossSeedSummary.value = crossSeedResult.status === 'fulfilled' ? crossSeedResult.value : null;
    if (healthResult.status === 'rejected') {
      loadError.value = health.value
        ? '本次刷新失败，以下为上次成功获取的数据'
        : '系统状态暂不可用，请检查网络或稍后重试';
      return;
    }
    health.value = healthResult.value;
    loadError.value = '';
    // 随总览轮询/手动刷新一起刷新上手清单，也让首次拉取失败后能自愈。
    if (!onboarding.loading) void onboarding.load();
  } finally {
    if (!disposed && currentId === requestId) busy.value = false;
  }
}
onMounted(() => {
  void refresh();
  timer = setInterval(() => void refresh(), 30_000);
});
onUnmounted(() => {
  disposed = true;
  if (timer) clearInterval(timer);
});
</script>

<template>
  <div class="overview-dashboard" :aria-busy="busy">
    <header class="overview-heading">
      <div>
        <h1>PackBreaker 总览</h1>
        <p>统一管理任务、审核、执行与校验</p>
      </div>
      <div class="overview-mountain" aria-hidden="true">让获取更简单</div>
    </header>

    <OnboardingChecklist @navigate="emit('navigate', $event)" />

    <div v-if="busy && !health" class="overview-loading" role="status">
      <RefreshCw :size="18" class="spin" /> 正在读取系统状态…
    </div>
    <div v-if="loadError" class="overview-alert" role="alert">
      <CircleAlert :size="16" />{{ loadError }}
      <button type="button" :disabled="busy" @click="refresh">重试</button>
    </div>
    <div v-if="health && !loadError" class="overview-timestamp">
      数据更新于 {{ new Date(health.generated_at).toLocaleString('zh-CN') }}
      <button type="button" aria-label="刷新总览" :disabled="busy" @click="refresh">
        <RefreshCw :size="15" />
      </button>
    </div>

    <section class="overview-kpi-grid" aria-label="拆包与去重累计成果">
      <button class="overview-card kpi-card" type="button" @click="emit('navigate', '任务中心')">
        <span class="metric-icon green"><FileCheck2 :size="25" /></span>
        <span class="kpi-content"
          ><span>辅种成功</span>
          <strong>{{ statisticCount('unpack_success') }} <em>项</em></strong>
          <small>已结束项成功率 {{ successRate }}</small></span
        >
        <ArrowRight :size="16" class="card-arrow" />
      </button>
      <article class="overview-card kpi-card">
        <span class="metric-icon blue"><HardDrive :size="25" /></span>
        <span class="kpi-content"
          ><span>累计辅种体积</span><strong>{{ volumeLabel }}</strong>
          <small
            >{{ statisticCount('unpack_seeded_torrents') }} 个已记录种子 · 相同目标不重复累计</small
          >
          <small v-if="(statistic('unpack_volume_unknown') ?? 0) > 0">
            {{ statisticCount('unpack_volume_unknown') }} 个成功项缺少体积证据
          </small></span
        >
      </article>
      <article class="overview-card kpi-card">
        <span class="metric-icon purple"><HardDrive :size="25" /></span>
        <span class="kpi-content"
          ><span>去重回收估算</span>
          <strong>{{ bytes(statistic('dedup_reclaimed_estimate_bytes')) }}</strong>
          <small>基于已完成操作 · 非实时物理释放</small></span
        >
      </article>
      <article class="overview-card kpi-card">
        <span class="metric-icon green"><CheckCircle2 :size="25" /></span>
        <span class="kpi-content"
          ><span>完成去重</span>
          <strong>{{ statisticCount('dedup_completed_targets') }} <em>文件</em></strong>
          <small>同一目标快照不重复计数</small></span
        >
      </article>
    </section>

    <section class="overview-business-grid" aria-label="拆包与去重统计">
      <article class="overview-card business-card">
        <div class="business-heading">
          <h2>拆包辅种</h2>
          <span>累计 {{ statisticCount('unpack_total') }} 个影片执行项</span>
        </div>
        <dl class="business-numbers">
          <div>
            <dt>成功</dt>
            <dd class="business-success">{{ statisticCount('unpack_success') }}</dd>
          </div>
          <div>
            <dt>失败 / 异常</dt>
            <dd class="business-failure">{{ statisticCount('unpack_failed') }}</dd>
          </div>
          <div>
            <dt>处理中</dt>
            <dd>{{ statisticCount('unpack_running') }}</dd>
          </div>
          <div>
            <dt>待审核</dt>
            <dd>{{ statisticCount('unpack_review') }}</dd>
          </div>
        </dl>
        <div class="business-footer">
          <span
            >未匹配 {{ statisticCount('unpack_no_match') }} · 已取消
            {{ statisticCount('unpack_cancelled') }}</span
          >
          <span>重试不重复计数</span>
        </div>
        <details class="business-definition">
          <summary>统计口径</summary>
          <p>
            统计当前保留记录。成功率 = 成功 ÷（成功 +
            失败/异常）；失败/异常包含匹配超时、匹配错误、内容不符和执行错误，恢复成功后不再计为异常。处理中、待审核、未匹配及取消不进入成功率分母。
          </p>
          <p>
            体积来自完成项的有效冻结计划，按种子元信息、下载器与保存路径去重；跨站或不同下载位置可分别累计，表示内容体积而非上传流量。缺少有效计划的历史成功项只计数量。
          </p>
        </details>
      </article>
      <article class="overview-card business-card">
        <div class="business-heading">
          <h2>数据去重</h2>
          <span>累计 {{ statisticCount('dedup_jobs') }} 个任务</span>
        </div>
        <dl class="business-numbers">
          <div>
            <dt>扫描记录</dt>
            <dd>{{ statisticCount('dedup_scan_records') }}</dd>
          </div>
          <div>
            <dt>确认重复</dt>
            <dd>{{ statisticCount('dedup_verified_targets') }}</dd>
          </div>
          <div>
            <dt>已去重</dt>
            <dd class="business-success">{{ statisticCount('dedup_completed_targets') }}</dd>
          </div>
          <div>
            <dt>处理进度</dt>
            <dd>{{ percent(dedupProgress) }}</dd>
          </div>
        </dl>
        <div class="business-footer">
          <span>待执行回收估算 {{ bytes(statistic('dedup_pending_estimate_bytes')) }}</span>
          <span>失败目标 {{ statisticCount('dedup_failed_targets') }}</span>
        </div>
        <details class="business-definition">
          <summary>空间与任务口径</summary>
          <p>
            回收估算按已完成去重目标的原分配字节统计，同一目标 device/inode/ctime
            快照跨候选和重复扫描只计一次；待执行估算排除已完成目标与取消、失败任务。扫描记录包含历次任务记录，不代表独立文件总数。
          </p>
          <p>
            实际物理释放暂无独立证据，快照、回收站及其他硬链接可能影响释放。完成
            {{ statisticCount('dedup_jobs_completed') }} · 运行
            {{ statisticCount('dedup_jobs_running') }} · 待处理
            {{ statisticCount('dedup_jobs_pending') }} · 失败/部分失败
            {{ statisticCount('dedup_jobs_failed') }} · 取消
            {{ statisticCount('dedup_jobs_cancelled') }} 个任务。
          </p>
        </details>
      </article>
      <article class="overview-card business-card">
        <div class="business-heading">
          <h2>辅种任务</h2>
          <span>累计 {{ crossSeedSummary?.run_count ?? '—' }} 次执行</span>
        </div>
        <dl class="business-numbers">
          <div>
            <dt>可辅种源种子</dt>
            <dd>{{ crossSeedSummary?.source_count ?? '—' }}</dd>
          </div>
          <div>
            <dt>今日成功</dt>
            <dd class="business-success">{{ crossSeedSummary?.success_today ?? '—' }}</dd>
          </div>
          <div>
            <dt>失败 / 跳过</dt>
            <dd class="business-failure">{{ crossSeedFailedSkipped ?? '—' }}</dd>
          </div>
          <div>
            <dt>目标站点覆盖</dt>
            <dd>{{ crossSeedSummary?.site_count ?? '—' }}</dd>
          </div>
        </dl>
        <div class="business-footer">
          <span
            >今日命中候选 {{ crossSeedSummary?.candidate_count ?? '—' }} · 自动批准
            {{ crossSeedSummary ? (crossSeedSummary.auto_approved ? '开启' : '关闭') : '—' }}</span
          >
          <button
            type="button"
            class="business-link"
            @click="emit('navigate', '任务中心/辅种任务')"
          >
            查看辅种任务 <ArrowRight :size="14" />
          </button>
        </div>
        <details class="business-definition">
          <summary>统计口径</summary>
          <p>
            可辅种源种子为当前已入库的下载器扫描结果；今日成功、失败/跳过与命中候选按当天记录统计；目标站点覆盖为全部辅种计划任务所选站点的并集。
          </p>
        </details>
      </article>
      <article class="overview-card business-card">
        <div class="business-heading">
          <h2>发种任务</h2>
          <span>当前待处理 {{ publishTodoTotal ?? '—' }} 项</span>
        </div>
        <dl class="business-numbers">
          <div>
            <dt>待审核</dt>
            <dd>{{ publishStats?.todo?.pending_review ?? '—' }}</dd>
          </div>
          <div>
            <dt>待人工</dt>
            <dd class="business-attention">{{ publishStats?.todo?.needs_manual ?? '—' }}</dd>
          </div>
          <div>
            <dt>发布中</dt>
            <dd>{{ publishStats?.todo?.publishing ?? '—' }}</dd>
          </div>
          <div>
            <dt>今日失败</dt>
            <dd class="business-failure">{{ publishStats?.todo?.failed_today ?? '—' }}</dd>
          </div>
        </dl>
        <div class="business-footer">
          <span
            >累计成功 {{ publishStats?.total_success ?? '—' }} · 已有
            {{ publishStats?.total_existing ?? '—' }} · 累计失败
            {{ publishStats?.total_failed ?? '—' }}</span
          >
          <button
            type="button"
            class="business-link"
            @click="emit('navigate', '任务中心/发种任务')"
          >
            查看发种任务 <ArrowRight :size="14" />
          </button>
        </div>
        <details class="business-definition">
          <summary>统计口径</summary>
          <p>
            按目标站点条目聚合；待审核、待人工、发布中为当前状态，今日失败按最近更新时间落在当天统计；成功包含已提交与已进入做种，已有种子不计入成功或失败。
          </p>
        </details>
      </article>
    </section>

    <section class="overview-monitor-grid" aria-label="系统资源与连接状态">
      <article class="overview-card monitor-card">
        <div class="monitor-heading">
          <span class="metric-icon green"><CheckCircle2 :size="24" /></span>
          <div>
            <h2>系统状态</h2>
            <strong :class="systemStatus === 'ok' ? 'healthy' : 'attention'">
              {{ systemStatusText }}
            </strong>
          </div>
        </div>
        <div class="service-list">
          <div :class="loadError || !health ? 'unavailable' : 'ok'">
            <span>Web 服务</span
            ><b :class="loadError ? 'unavailable' : health ? 'ok' : 'unavailable'">{{
              loadError ? '状态未更新' : health ? '正常' : '未知'
            }}</b>
          </div>
          <div :class="dotClass('workers')">
            <span>调度服务</span><b :class="dotClass('workers')">{{ status('workers') }}</b>
          </div>
          <div :class="dotClass('storage')">
            <span>存储服务</span><b :class="dotClass('storage')">{{ status('storage') }}</b>
          </div>
          <div :class="dotClass('runtime')">
            <span>数据库</span><b :class="dotClass('runtime')">{{ status('runtime') }}</b>
          </div>
        </div>
        <small class="footnote">基于后台最近一次健康检查结果 · 每 30 秒刷新</small>
      </article>

      <article class="overview-card monitor-card">
        <div class="monitor-heading">
          <span class="metric-icon blue"><ShieldCheck :size="24" /></span>
          <div>
            <h2>发种能力</h2>
            <strong
              :class="
                publishCapabilityRows.length &&
                publishCapabilityReadyCount === publishCapabilityRows.length
                  ? 'healthy'
                  : 'attention'
              "
              >{{ publishCapabilitySummary }}</strong
            >
          </div>
        </div>
        <div class="service-list capability-list" aria-label="发种能力明细">
          <div v-if="!publishCapabilityRows.length" class="unavailable">
            <span>能力数据</span><b class="unavailable">暂无数据</b>
          </div>
          <div
            v-for="capability in publishCapabilityRows"
            :key="capability.key"
            :class="capability.state"
          >
            <span>{{ capability.label }}</span>
            <b :class="capability.state">{{ capability.value }}</b>
          </div>
        </div>
        <small class="footnote">按当前配置评估 · 不替代站点真实提交校验</small>
      </article>

      <article class="overview-card monitor-card">
        <div class="monitor-heading">
          <span class="metric-icon blue"><HardDrive :size="24" /></span>
          <div>
            <h2>磁盘空间</h2>
            <strong
              >{{ bytes(diskUsed) }} <small>/ {{ bytes(diskTotal) }}</small></strong
            >
          </div>
        </div>
        <div class="bar-row">
          <div class="progress">
            <span class="fill blue-fill" :style="{ width: progress(diskPercent) }"></span>
          </div>
          <b>{{ percent(diskPercent) }}</b>
        </div>
        <dl>
          <dt>已使用</dt>
          <dd>{{ bytes(diskUsed) }}</dd>
          <dt>可用空间</dt>
          <dd>{{ bytes(diskFree) }}</dd>
          <dt>总容量</dt>
          <dd>{{ bytes(diskTotal) }}</dd>
        </dl>
        <small class="footnote">数据目录所在磁盘</small>
      </article>

      <article class="overview-card monitor-card">
        <div class="monitor-heading">
          <span class="metric-icon purple"><Cpu :size="24" /></span>
          <div>
            <h2>内存占用</h2>
            <strong
              >{{ bytes(memoryUsed) }} <small>/ {{ bytes(memoryTotal) }}</small></strong
            >
          </div>
        </div>
        <div class="bar-row">
          <div class="progress">
            <span class="fill purple-fill" :style="{ width: progress(memoryPercent) }"></span>
          </div>
          <b>{{ percent(memoryPercent) }}</b>
        </div>
        <dl>
          <dt>已使用</dt>
          <dd>{{ bytes(memoryUsed) }}</dd>
          <dt>可用内存</dt>
          <dd>{{ bytes(memoryFree) }}</dd>
          <dt>总内存</dt>
          <dd>{{ bytes(memoryTotal) }}</dd>
        </dl>
        <small class="footnote">优先显示容器内存限额</small>
      </article>

      <article class="overview-card monitor-card compact-card">
        <div class="monitor-heading">
          <span class="metric-icon green"><Activity :size="24" /></span>
          <div>
            <h2>CPU 负载</h2>
            <strong>{{ cpuLoad === null ? '—' : `${cpuLoad.toFixed(1)}%` }}</strong>
          </div>
        </div>
        <div class="cpu-bars" aria-hidden="true">
          <span
            v-for="(sample, index) in cpuBars"
            :key="index"
            :class="{ 'is-pending': sample === null }"
            :style="{ height: sample === null ? '5px' : `${Math.max(5, Math.min(100, sample))}%` }"
          ></span>
        </div>
        <small class="footnote">近 1 分钟系统负载 / 逻辑 CPU 数 · 每 30 秒采样</small>
      </article>

      <article class="overview-card monitor-card compact-card">
        <div class="monitor-heading">
          <span class="metric-icon blue"><Link2 :size="24" /></span>
          <div>
            <h2>下载器连接</h2>
            <strong
              >{{ count('downloaders', 'connection_ok') }} /
              {{ count('downloaders', 'configured') }}</strong
            >
          </div>
        </div>
        <div class="bar-row">
          <div class="progress">
            <span class="fill green-fill" :style="{ width: progress(downloaderPercent) }"></span>
          </div>
          <b>{{ percent(downloaderPercent) }}</b>
        </div>
        <small class="footnote">已启用且最近连接验证成功 · 非实时探测</small>
      </article>

      <article class="overview-card monitor-card compact-card">
        <div class="monitor-heading">
          <span class="metric-icon blue"><Globe :size="24" /></span>
          <div>
            <h2>站点在线情况</h2>
            <strong
              >{{ count('sites', 'connection_ok') }} / {{ count('sites', 'configured') }}</strong
            >
          </div>
        </div>
        <div class="bar-row">
          <div class="progress">
            <span class="fill blue-fill" :style="{ width: progress(sitePercent) }"></span>
          </div>
          <b>{{ percent(sitePercent) }}</b>
        </div>
        <small class="footnote">已启用且最近连接验证成功 · 非实时探测</small>
      </article>
    </section>

    <section class="overview-card lifecycle" aria-label="统一的任务生命周期">
      <div class="lifecycle-heading">
        <h2><Zap :size="22" />统一的任务生命周期</h2>
        <small>从任务定义到校验完成，简单、可控、更可靠。</small>
      </div>
      <div class="lifecycle-steps">
        <div class="life-step">
          <span class="metric-icon blue"><FileText :size="24" /></span><b>任务定义</b>
        </div>
        <ArrowRight :size="21" class="life-arrow" />
        <div class="life-step">
          <span class="metric-icon purple"><ShieldCheck :size="24" /></span><b>风险检查</b>
        </div>
        <ArrowRight :size="21" class="life-arrow" />
        <div class="life-step">
          <span class="metric-icon green"><CheckCircle2 :size="24" /></span><b>人工审核</b>
        </div>
        <ArrowRight :size="21" class="life-arrow" />
        <div class="life-step">
          <span class="metric-icon blue"><Play :size="24" /></span><b>执行 / 重试</b>
        </div>
        <ArrowRight :size="21" class="life-arrow" />
        <div class="life-step">
          <span class="metric-icon blue"><FileCheck2 :size="24" /></span><b>校验 / 对账</b>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.overview-dashboard {
  display: grid;
  gap: 16px;
  min-width: 0;
  color: var(--ink);
}
.overview-heading {
  min-height: 82px;
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  overflow: hidden;
  padding: 8px 12px;
}
.overview-heading h1 {
  font-size: clamp(25px, 2.4vw, 35px);
  line-height: 1.2;
  margin: 0 0 10px;
  font-weight: 750;
  letter-spacing: -0.7px;
}
.overview-heading p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}
.overview-mountain {
  align-self: end;
  min-width: 270px;
  height: 76px;
  display: grid;
  place-items: center;
  color: #6894ce;
  font-style: italic;
  background:
    linear-gradient(150deg, transparent 35%, rgba(170, 201, 249, 0.18) 35% 60%, transparent 61%),
    linear-gradient(170deg, transparent 20%, rgba(149, 190, 246, 0.19) 20% 69%, transparent 70%);
  border-radius: 80% 40% 0 0;
  opacity: 0.84;
}
.overview-alert,
.overview-timestamp {
  display: flex;
  align-items: center;
  gap: 9px;
  font-size: 12px;
  color: var(--muted);
}
.overview-alert {
  color: #b65b20;
}
.overview-alert button,
.overview-timestamp button {
  border: 0;
  background: transparent;
  color: var(--blue);
  cursor: pointer;
}
.overview-timestamp {
  justify-content: flex-end;
  min-height: 16px;
  margin-top: -9px;
}
.overview-kpi-grid,
.overview-monitor-grid {
  display: grid;
  gap: 14px;
  min-width: 0;
}
.overview-kpi-grid {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.overview-monitor-grid {
  grid-template-columns: repeat(7, minmax(0, 1fr));
}
.overview-card {
  border: 1px solid var(--line);
  background: var(--surface);
  border-radius: 14px;
  box-shadow: 0 6px 22px rgba(33, 83, 158, 0.055);
  min-width: 0;
}
.kpi-card {
  display: flex;
  align-items: center;
  text-align: left;
  gap: 14px;
  padding: 22px 17px;
  min-height: 145px;
  color: inherit;
  cursor: pointer;
  transition:
    border-color 0.2s,
    transform 0.2s;
}
article.kpi-card {
  cursor: default;
}
button.kpi-card:hover {
  border-color: #91b6f3;
  transform: translateY(-1px);
}
.metric-icon {
  display: grid;
  place-items: center;
  flex: 0 0 auto;
  width: 52px;
  height: 52px;
  border-radius: 50%;
}
.metric-icon.orange {
  color: #e88926;
  background: #fff3e5;
}
.metric-icon.blue {
  color: #2872df;
  background: #eaf3ff;
}
.metric-icon.green {
  color: #0da66b;
  background: #e8f9ef;
}
.metric-icon.purple {
  color: #7954ed;
  background: #f0ebff;
}
.kpi-content {
  display: grid;
  gap: 4px;
  min-width: 0;
}
.kpi-content > span {
  font-weight: 700;
  font-size: 13px;
}
.kpi-content strong {
  font-size: 28px;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}
.kpi-content small {
  font-size: 11px;
  color: var(--muted);
  line-height: 1.4;
}
.card-arrow {
  margin-left: auto;
  color: #9eafc9;
  flex: 0 0 auto;
}
.monitor-card {
  padding: 18px 20px;
  min-height: 210px;
  display: flex;
  flex-direction: column;
  gap: 13px;
}
.monitor-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}
.monitor-heading > div {
  min-width: 0;
}
.monitor-heading h2 {
  margin: 0 0 7px;
  font-size: 14px;
  font-weight: 700;
}
.monitor-heading strong {
  font-size: 22px;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}
.monitor-heading strong small {
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}
.monitor-heading strong.healthy {
  color: #07965e;
}
.monitor-heading strong.attention {
  color: #d18a32;
}
.service-list {
  display: grid;
  gap: 6px;
  padding: 10px 14px;
  border-radius: 9px;
  background: rgba(52, 194, 119, 0.065);
}
.service-list > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
}
.service-list > div span::before {
  content: '';
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #23b579;
  margin-right: 9px;
}
.service-list > div.warning span::before,
.service-list > div.unavailable span::before {
  background: #d7a25e;
}
.service-list > div.blocked span::before {
  background: #d95761;
}
.service-list b {
  font-size: 11px;
  color: #07965e;
}
.service-list b.warning,
.service-list b.unavailable {
  color: #b98333;
}
.service-list b.blocked {
  color: #d24b52;
}
.capability-list {
  background: rgba(51, 132, 240, 0.06);
}
.capability-list > div span::before {
  background: #3384f0;
}
.capability-list > div.warning span::before,
.capability-list > div.unavailable span::before {
  background: #d7a25e;
}
.capability-list b {
  text-align: right;
}
.business-heading,
.business-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.business-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--blue);
  cursor: pointer;
  font-size: 12px;
}
.business-link:hover {
  text-decoration: underline;
}
.business-attention {
  color: #c47a20;
}
.bar-row {
  display: flex;
  align-items: center;
  gap: 11px;
}
.bar-row > b {
  min-width: 35px;
  text-align: right;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.progress {
  height: 10px;
  flex: 1;
  background: #e5edfa;
  border-radius: 99px;
  overflow: hidden;
}
.fill {
  display: block;
  height: 100%;
  border-radius: 99px;
  transition: width 0.3s;
}
.blue-fill {
  background: #3384f0;
}
.purple-fill {
  background: #8c5cf2;
}
.green-fill {
  background: #13b67b;
}
.monitor-card dl {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 7px;
  margin: 0;
  color: var(--muted);
  font-size: 11px;
}
.monitor-card dt::before {
  content: '•';
  color: #6b9df1;
  margin-right: 7px;
}
.monitor-card dd {
  margin: 0;
  font-variant-numeric: tabular-nums;
}
.footnote {
  margin-top: auto;
  font-size: 10px;
  line-height: 1.5;
  color: var(--muted);
}
.compact-card {
  min-height: 151px;
}
.compact-card .bar-row {
  margin-top: auto;
}
.cpu-bars {
  display: flex;
  align-items: end;
  gap: 7px;
  height: 42px;
  padding: 2px 0;
}
.cpu-bars span {
  flex: 1;
  max-width: 20px;
  min-width: 5px;
  border-radius: 3px 3px 0 0;
  background: linear-gradient(#0dba79, #91dfba);
}
.cpu-bars span.is-pending {
  background: var(--line);
}
.lifecycle {
  padding: 18px 24px 20px;
}
.lifecycle-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-bottom: 20px;
}
.lifecycle-heading h2 {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  font-size: 15px;
}
.lifecycle-heading h2 svg {
  color: #287be8;
  fill: #287be8;
}
.lifecycle-heading > small {
  color: var(--muted);
  font-size: 11px;
}
.lifecycle-steps {
  display: flex;
  align-items: center;
  justify-content: space-around;
  gap: 10px;
}
.life-step {
  display: grid;
  justify-items: center;
  gap: 9px;
  text-align: center;
  min-width: 0;
}
.life-step b {
  font-size: 12px;
  white-space: nowrap;
}
.life-arrow {
  color: #99afcd;
  flex: 0 0 auto;
}
:global(.dark) .overview-heading h1,
:global(.dark) .overview-dashboard {
  color: #e5edf9;
}
:global(.dark) .overview-card {
  box-shadow: none;
}
:global(.dark) .service-list {
  background: rgba(52, 194, 119, 0.08);
}
:global(.dark) .capability-list {
  background: rgba(51, 132, 240, 0.1);
}
:global(.dark) .progress {
  background: #334055;
}
.overview-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
  color: var(--muted);
  font-size: 13px;
}
.spin {
  animation: overview-spin 1s linear infinite;
}
@keyframes overview-spin {
  to {
    transform: rotate(360deg);
  }
}
:global(.dark) .metric-icon.orange {
  color: #f0a35c;
  background: rgba(240, 163, 92, 0.14);
}
:global(.dark) .metric-icon.blue {
  color: #7dabf7;
  background: rgba(125, 171, 247, 0.14);
}
:global(.dark) .metric-icon.green {
  color: #4fd1a1;
  background: rgba(79, 209, 161, 0.14);
}
:global(.dark) .metric-icon.purple {
  color: #a68bf7;
  background: rgba(166, 139, 247, 0.14);
}
:global(.dark) .overview-alert {
  color: #f0a35c;
}
:global(.dark) .healthy {
  color: #4fd1a1;
}
:global(.dark) .attention {
  color: #f0a35c;
}
@media (max-width: 1180px) {
  .overview-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .overview-monitor-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 460px) {
  .overview-kpi-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .kpi-card strong {
    overflow-wrap: anywhere;
  }
}
@media (max-width: 720px) {
  .overview-heading {
    min-height: 90px;
  }
  .overview-mountain {
    display: none;
  }
  .overview-monitor-grid {
    grid-template-columns: 1fr;
  }
  .lifecycle-steps {
    flex-wrap: wrap;
    justify-content: center;
    gap: 18px;
  }
  .life-arrow {
    display: none;
  }
  .lifecycle-heading {
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
  }
  .life-step {
    width: 28%;
  }
}
@media (max-width: 460px) {
  .overview-kpi-grid {
    gap: 9px;
  }
  .kpi-card {
    min-height: 120px;
    padding: 12px;
    gap: 8px;
    align-items: flex-start;
  }
  .kpi-card .metric-icon {
    width: 34px;
    height: 34px;
  }
  .kpi-card .metric-icon svg {
    width: 19px;
  }
  .kpi-content strong {
    font-size: 23px;
  }
  .kpi-content > span {
    font-size: 11px;
  }
  .kpi-content small {
    font-size: 10px;
  }
  .card-arrow {
    display: none;
  }
  .monitor-card {
    padding: 16px;
  }
  .life-step {
    width: 42%;
  }
}

.overview-business-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  grid-auto-rows: 1fr;
  gap: 16px;
}
.business-card {
  padding: 22px;
  display: flex;
  flex-direction: column;
}
.business-heading,
.business-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.business-heading h2 {
  margin: 0;
  font-size: 17px;
}
.business-heading > span,
.business-footer,
.business-definition {
  color: var(--muted);
  font-size: 12px;
}
.business-numbers {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin: 22px 0;
}
.business-numbers > div {
  min-width: 0;
  display: flex;
  flex-direction: column-reverse;
  gap: 5px;
}
.business-numbers dt {
  color: var(--muted);
  font-size: 12px;
}
.business-numbers dd {
  margin: 0;
  font-size: clamp(22px, 1.7vw, 32px);
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.business-success {
  color: var(--green, #15946f);
}
.business-failure {
  color: var(--danger, #d4505b);
}
.business-footer {
  border-top: 1px solid var(--line);
  padding-top: 12px;
  margin-top: auto;
}
.business-definition {
  margin-top: 12px;
}
.business-definition summary {
  cursor: pointer;
  width: fit-content;
}
.business-definition p {
  line-height: 1.7;
  margin: 8px 0 0;
}
.kpi-content strong em {
  font-size: 13px;
  font-style: normal;
  font-weight: 400;
}
@media (min-width: 2000px) {
  .monitor-card {
    padding: 20px;
  }
  .monitor-heading {
    gap: 10px;
  }
  .monitor-heading strong {
    font-size: 22px;
  }
  .metric-icon {
    width: 44px;
    height: 44px;
  }
  .kpi-card {
    min-height: 132px;
  }
}
@media (max-width: 1000px) {
  .overview-business-grid {
    grid-template-columns: 1fr;
  }
}
@media (max-width: 480px) {
  .business-card {
    padding: 16px;
  }
  .business-numbers {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
  }
}
</style>
