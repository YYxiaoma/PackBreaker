<script setup lang="ts">
import { computed, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { RefreshCw, Search } from '@lucide/vue';
import type { CrossSeedSource } from '../../api/crossSeeding';
import SiteChips from './SiteChips.vue';

const props = defineProps<{
  sources: CrossSeedSource[];
  loading: boolean;
  keyword: string;
}>();

const emit = defineEmits<{
  filter: [keyword: string];
  seed: [source: CrossSeedSource];
  refresh: [];
}>();

const downloader = ref('');
const siteFilter = ref('');
const statusFilter = ref('');
const localKeyword = ref(props.keyword);
const ignored = ref<Set<string>>(new Set());
const detailVisible = ref(false);
const detailSource = ref<CrossSeedSource | null>(null);

const strategyLabels: Record<string, { text: string; tone: string }> = {
  KNOWN_MAPPING: { text: '已知映射', tone: 'known' },
  PIECES_HASH: { text: 'pieces-hash', tone: 'pieces' },
  NAME: { text: '名称召回', tone: 'name' },
};
const statusLabels: Record<string, string> = {
  SCANNED: '可辅种',
  SELECTED: '已选择',
  IGNORED: '已忽略',
  UNAVAILABLE: '不可用',
};

const downloaderOptions = computed(() =>
  Array.from(new Set(props.sources.map((item) => item.downloader_name || item.downloader_id))),
);
const siteOptions = computed(() =>
  Array.from(
    new Set(
      props.sources.map((item) => item.site_key).filter((item): item is string => Boolean(item)),
    ),
  ),
);

const rows = computed(() =>
  props.sources.filter((item) => {
    if (ignored.value.has(item.source_key)) return false;
    if (downloader.value && (item.downloader_name || item.downloader_id) !== downloader.value)
      return false;
    if (siteFilter.value && item.site_key !== siteFilter.value) return false;
    if (statusFilter.value && item.status !== statusFilter.value) return false;
    const needle = localKeyword.value.trim().toLowerCase();
    if (!needle) return true;
    return (
      item.name.toLowerCase().includes(needle) ||
      item.save_path.toLowerCase().includes(needle) ||
      (item.site_key ?? '').toLowerCase().includes(needle)
    );
  }),
);

function formatSize(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(unit >= 3 ? 2 : 1)} ${units[unit]}`;
}

function applyKeyword(): void {
  if (localKeyword.value === props.keyword) return;
  emit('filter', localKeyword.value);
}

function ignore(source: CrossSeedSource): void {
  const next = new Set(ignored.value);
  next.add(source.source_key);
  ignored.value = next;
  ElMessage.info(`本次会话内已忽略 ${source.name}`);
}

function openDetail(source: CrossSeedSource): void {
  detailSource.value = source;
  detailVisible.value = true;
}

function fingerprintText(source: CrossSeedSource): string {
  const fingerprint = (source.fingerprint ?? {}) as Record<string, unknown>;
  const pieces = String(fingerprint.pieces_hash ?? '');
  if (pieces) return `pieces:${pieces.slice(0, 10)}`;
  const merkle = String(fingerprint.v2_merkle_root ?? '');
  if (merkle) return `merkle:${merkle.slice(0, 10)}`;
  return '仅名称';
}
</script>

<template>
  <section class="card">
    <div class="card-title">
      <h2>源种子（下载器已完成任务）</h2>
      <div class="title-actions">
        <el-button size="small" :loading="loading" @click="emit('refresh')">
          <RefreshCw :size="14" /> 刷新
        </el-button>
      </div>
    </div>

    <div class="filter-bar">
      <el-select v-model="downloader" placeholder="下载器" clearable size="small" class="narrow">
        <el-option v-for="item in downloaderOptions" :key="item" :label="item" :value="item" />
      </el-select>
      <el-select v-model="siteFilter" placeholder="A 站" clearable size="small" class="narrow">
        <el-option v-for="item in siteOptions" :key="item" :label="item" :value="item" />
      </el-select>
      <el-select v-model="statusFilter" placeholder="状态" clearable size="small" class="narrow">
        <el-option label="可辅种" value="SCANNED" />
        <el-option label="已选择" value="SELECTED" />
        <el-option label="已忽略" value="IGNORED" />
      </el-select>
      <el-input
        v-model="localKeyword"
        placeholder="搜索种子名称、保存路径..."
        clearable
        size="small"
        class="search"
        @input="applyKeyword"
        @keyup.enter="applyKeyword"
        @clear="applyKeyword"
      >
        <template #prefix><Search :size="14" /></template>
      </el-input>
    </div>

    <el-table
      v-loading="loading"
      :data="rows"
      max-height="640"
      empty-text="还没有扫描到源种子，点击上方「扫描源种子」"
    >
      <el-table-column prop="site_key" label="A 站" width="88">
        <template #default="{ row }">{{ row.site_key || '未知' }}</template>
      </el-table-column>
      <el-table-column prop="name" label="种子名称" min-width="180" show-overflow-tooltip />
      <el-table-column label="大小" width="96">
        <template #default="{ row }">{{ formatSize(row.size_bytes) }}</template>
      </el-table-column>
      <el-table-column prop="save_path" label="保存路径" min-width="140" show-overflow-tooltip />
      <el-table-column label="可用召回策略" width="130">
        <template #default="{ row }">
          <span
            v-for="item in row.strategies"
            :key="item"
            class="badge"
            :class="strategyLabels[item]?.tone ?? 'name'"
          >
            {{ strategyLabels[item]?.text ?? item }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="已辅种站点" width="160">
        <template #default="{ row }">
          <SiteChips :sites="row.seeded_sites || []" :max="2" />
        </template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag
            :type="
              row.status === 'SCANNED' ? 'success' : row.status === 'IGNORED' ? 'info' : 'warning'
            "
            effect="light"
          >
            {{ statusLabels[row.status] ?? row.status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="168" fixed="right">
        <template #default="{ row }">
          <div class="table-row-actions">
            <el-button link type="primary" size="small" @click="emit('seed', row)">辅种</el-button>
            <el-button link size="small" @click="openDetail(row)">查看文件</el-button>
            <el-button link size="small" @click="ignore(row)">忽略</el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>
    <el-dialog v-model="detailVisible" title="源种子详情" width="620px">
      <template v-if="detailSource">
        <el-descriptions :column="1" border size="small">
          <el-descriptions-item label="种子名称">{{ detailSource.name }}</el-descriptions-item>
          <el-descriptions-item label="站点 / 下载器">
            {{ detailSource.site_key || '未知' }} ·
            {{ detailSource.downloader_name || detailSource.downloader_id }}
          </el-descriptions-item>
          <el-descriptions-item label="保存路径">{{ detailSource.save_path }}</el-descriptions-item>
          <el-descriptions-item label="内容指纹">{{
            fingerprintText(detailSource)
          }}</el-descriptions-item>
          <el-descriptions-item label="归并成员"
            >{{ detailSource.member_count }} 个同内容种子</el-descriptions-item
          >
          <el-descriptions-item label="已辅种站点">
            {{ detailSource.seeded_sites.length ? detailSource.seeded_sites.join('、') : '—' }}
          </el-descriptions-item>
        </el-descriptions>
        <p class="hint">内容指纹只用于召回与分组，执行前仍会做完整 Piece 验证。</p>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
:deep(.el-tag) {
  font-size: 10px;
  height: 24px;
}
.card {
  border: 1px solid var(--border, #d8dde6);
  border-radius: 8px;
  padding: 14px 16px 12px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.card-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.card-title h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
}
.filter-bar {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.filter-bar :deep(.narrow),
.filter-bar :deep(.search) {
  width: 160px;
  flex: 0 0 160px;
}
.filter-bar :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  box-sizing: border-box;
}
.badge {
  display: inline-block;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 3px;
  margin-right: 4px;
  border: 1px solid transparent;
}
.badge.known {
  color: #2f6fdd;
  border-color: rgba(47, 111, 221, 0.4);
}
.badge.pieces {
  color: #0f9b9b;
  border-color: rgba(15, 155, 155, 0.4);
}
.badge.name {
  color: var(--muted);
  border-color: var(--border, #d8dde6);
}
.muted {
  color: var(--muted);
}
.hint {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--muted);
}
</style>
