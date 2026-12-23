<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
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

const TYPE_LABEL: Record<PublishTaskType, string> = {
  ONE_SEED_MULTI_SITE: '一种多站',
  MULTI_SEED_ONE_SITE: '一站多种',
  LOCAL_MEDIA_MULTI_SITE: '自制发种',
};

const taskType = computed(() => props.defaultType);
const dialogTitle = computed(() => `发种 · ${TYPE_LABEL[props.defaultType]}`);
const dialogWidth = computed(() =>
  props.defaultType === 'LOCAL_MEDIA_MULTI_SITE' ? 'min(900px, 95vw)' : 'min(1400px, 97vw)',
);
const submitLabel = computed(() =>
  props.defaultType === 'ONE_SEED_MULTI_SITE' ? '创建并开始分析' : '创建任务',
);
const submitting = ref(false);

const editingSites = computed(() =>
  props.sites.filter((site) => site.enabled && site.adapter_ready),
);

// ---- 候选种子（统一列表：本机做种 + 已发布种子） ----
const candidates = reactive<{ seeding: PublishCandidate[]; published: PublishCandidate[] }>({
  seeding: [],
  published: [],
});
const candidateLoading = ref(false);
let candidateLoadSeq = 0;
const selectedSource = ref<PublishCandidate | null>(null);

// 一种多站过滤与分页
const keyword = ref('');
const downloaderId = ref('');
const sourceKindFilter = ref<'' | 'SEEDING_TORRENT' | 'PUBLISHED_SEED' | 'SITE_TORRENT'>('');
const localStatusFilter = ref<'' | 'ready' | 'pending'>('');
const page = ref(1);
const pageSize = ref(10);

// 来源站种子手动导入 / 来源站搜索
const siteInfohash = ref('');
const siteTorrentBase64 = ref('');
const siteTorrentName = ref('');
const sourceSiteId = ref('');
const siteSearchKeyword = ref('');
const siteSearchLoading = ref(false);
const siteSearchResults = ref<PublishCandidate[]>([]);
const siteSearchSearched = ref(false);
const siteSearchPage = ref(1);
const siteSearchPageSize = ref(10);
const siteLinkInput = ref('');
const siteParsingLink = ref(false);

// 一站多种
const multiSelected = ref<string[]>([]);
const manyToOneSiteId = ref('');
const multiKeyword = ref('');
const multiDownloaderId = ref('');
const multiSourceKindFilter = ref<'' | 'SEEDING_TORRENT' | 'PUBLISHED_SEED'>('');
const multiLocalStatusFilter = ref<'' | 'ready' | 'pending'>('');
const multiPage = ref(1);
const multiPageSize = ref(10);

type CandidateSortKey =
  | 'name'
  | 'site'
  | 'tags'
  | 'size'
  | 'downloader'
  | 'published'
  | 'kind'
  | 'state';
type CandidateSortOrder = 'asc' | 'desc';
interface CandidateSortState {
  key: CandidateSortKey | null;
  order: CandidateSortOrder;
}
const candidateSort = reactive<CandidateSortState>({ key: null, order: 'asc' });
const multiSort = reactive<CandidateSortState>({ key: null, order: 'asc' });

// 自制发种
const localPath = ref('');
const inspecting = ref(false);
const inspectResult = ref<LocalInspectResult | null>(null);
const LARGE_FILE_HINT_BYTES = 20 * 1024 ** 3;
const LARGE_FILE_CONFIRM_BYTES = 100 * 1024 ** 3;
const localFormat = ref<'v1' | 'v2' | 'hybrid'>('v1');
const localSourceTag = ref('');
const localTitle = ref('');

// 目标站（一种多站 / 自制发种）
const targetSiteIds = ref<string[]>([]);

const allCandidates = computed<PublishCandidate[]>(() => [
  ...candidates.seeding,
  ...candidates.published,
]);

function collectDownloaderOptions(
  items: PublishCandidate[],
): Array<{ value: string; label: string }> {
  const map = new Map<string, string>();
  for (const item of items) {
    if (item.downloader_id) {
      map.set(item.downloader_id, item.downloader_name || item.downloader_id);
    }
  }
  return Array.from(map, ([value, label]) => ({ value, label }));
}

const downloaderOptions = computed(() => collectDownloaderOptions(allCandidates.value));

function candidateKey(item: PublishCandidate): string {
  return `${item.kind}:${item.infohash}`;
}

function candidateReadyState(item: PublishCandidate): 'ready' | 'pending' {
  return item.local_ready === false ? 'pending' : 'ready';
}

function candidateStateLabel(item: PublishCandidate): string {
  if (item.kind === 'SEEDING_TORRENT') return '做种中';
  return candidateReadyState(item) === 'ready' ? '本地就绪' : '待确认';
}

function candidateSiteLabel(item: PublishCandidate): string {
  if (item.site_name) return item.site_name;
  if (item.site_key) return item.site_key.toUpperCase();
  if (item.kind === 'PUBLISHED_SEED') return candidatePublishedSitesLabel(item);
  return '—';
}

function candidatePublishedSitesLabel(item: PublishCandidate): string {
  const names = item.published_site_names?.length
    ? item.published_site_names
    : item.published_sites;
  return names.length ? names.join('、') : '未发布';
}

function candidateTags(name: string): string[] {
  const tags: string[] = [];
  const text = name || '';
  const add = (tag: string): void => {
    if (!tag) return;
    if (tags.some((item) => item.toLowerCase() === tag.toLowerCase())) return;
    tags.push(tag);
  };

  const resolution = text.match(
    /(?<![A-Za-z0-9])(2160p|1440p|1080p|1080i|720p|576p|480p)(?![A-Za-z0-9])/i,
  );
  if (resolution) add(resolution[1].toLowerCase());
  else if (/(?<![A-Za-z0-9])4k(?![A-Za-z0-9])/i.test(text)) add('4K');

  const fps = text.match(/(?<![A-Za-z0-9])\d{2,3}\s?fps(?![A-Za-z0-9])/i);
  if (fps) add(fps[0].replace(/\s+/g, '').toLowerCase());

  const mediumRules: Array<[RegExp, string]> = [
    [/(?<![A-Za-z0-9])WEB-DL(?![A-Za-z0-9])/i, 'WEB-DL'],
    [/(?<![A-Za-z0-9])WEBRip(?![A-Za-z0-9])/i, 'WEBRip'],
    [/(?<![A-Za-z0-9])Blu-?Ray(?![A-Za-z0-9])/i, 'BluRay'],
    [/(?<![A-Za-z0-9])REMUX(?![A-Za-z0-9])/i, 'REMUX'],
    [/(?<![A-Za-z0-9])HDTV(?![A-Za-z0-9])/i, 'HDTV'],
  ];
  for (const [pattern, label] of mediumRules) {
    if (pattern.test(text)) add(label);
  }

  if (/(?<![A-Za-z0-9])(?:H\.?265|HEVC|x265)(?![A-Za-z0-9])/i.test(text)) add('H.265');
  else if (/(?<![A-Za-z0-9])(?:H\.?264|AVC|x264)(?![A-Za-z0-9])/i.test(text)) add('H.264');
  else if (/(?<![A-Za-z0-9])AV1(?![A-Za-z0-9])/i.test(text)) add('AV1');

  const bitDepth = text.match(/(?<![A-Za-z0-9])(8|10|12)bit(?![A-Za-z0-9])/i);
  if (bitDepth) add(`${bitDepth[1]}bit`);

  if (/杜比视界|DoVi|(?<![A-Za-z])DV(?![A-Za-z])/i.test(text)) add('DoVi');
  else if (/HDR10\+/i.test(text)) add('HDR10+');
  else if (/HDR10/i.test(text)) add('HDR10');
  else if (/(?<![A-Za-z0-9])HDR(?![A-Za-z0-9])/i.test(text)) add('HDR');
  else if (/(?<![A-Za-z0-9])HLG(?![A-Za-z0-9])/i.test(text)) add('HLG');

  if (/Atmos/i.test(text)) add('Atmos');
  if (/TrueHD/i.test(text)) add('TrueHD');
  const dtsHd = text.match(/DTS-HD(?:\s?MA)?/i);
  if (dtsHd) add(dtsHd[0].replace(/\s+/g, ' ').toUpperCase());
  else {
    const dts = text.match(/DTS[ .]?(\d(?:\.\d)?)/i);
    if (dts) add(`DTS ${dts[1]}`);
    else if (/(?<![A-Za-z0-9])DTS(?![A-Za-z0-9])/i.test(text)) add('DTS');
  }
  const ddp = text.match(/DDP[ .]?(\d(?:\.\d)?)/i);
  if (ddp) add(`DDP ${ddp[1]}`);
  else if (/(?<![A-Za-z0-9])DDP(?![A-Za-z0-9])/i.test(text)) add('DDP');
  const aac = text.match(/AAC[ .]?(\d(?:\.\d)?)/i);
  if (aac) add(`AAC ${aac[1]}`);
  if (/(?<![A-Za-z0-9])FLAC(?![A-Za-z0-9])/i.test(text)) add('FLAC');
  if (/(?<![A-Za-z0-9])Atmos(?![A-Za-z0-9])/i.test(text)) add('Atmos');

  if (tags.length) {
    const group = text.match(/-([A-Za-z][A-Za-z0-9._]{1,24})$/);
    if (group && !/^\d+$/.test(group[1])) add(group[1]);
  }
  return tags.slice(0, 8);
}

function candidateVisibleTags(item: PublishCandidate): string[] {
  return candidateTags(item.name).slice(0, 3);
}

function candidateHiddenTagCount(item: PublishCandidate): number {
  return Math.max(0, candidateTags(item.name).length - 3);
}

function compareText(left: string, right: string): number {
  return left.localeCompare(right, 'zh-CN', { numeric: true, sensitivity: 'base' });
}

function candidateSortValue(item: PublishCandidate, key: CandidateSortKey): string | number {
  switch (key) {
    case 'name':
      return item.name;
    case 'site':
      return candidateSiteLabel(item);
    case 'tags':
      return candidateTags(item.name).join(' ');
    case 'size':
      return item.size_bytes;
    case 'downloader':
      return item.downloader_name || '';
    case 'published':
      return candidatePublishedSitesLabel(item);
    case 'kind':
      return sourceKindLabel(item.kind);
    case 'state':
      return candidateStateLabel(item);
  }
}

function sortCandidates(items: PublishCandidate[], state: CandidateSortState): PublishCandidate[] {
  if (!state.key) return items;
  const direction = state.order === 'asc' ? 1 : -1;
  const key = state.key;
  return [...items].sort((left, right) => {
    const leftValue = candidateSortValue(left, key);
    const rightValue = candidateSortValue(right, key);
    let result =
      typeof leftValue === 'number' && typeof rightValue === 'number'
        ? leftValue - rightValue
        : compareText(String(leftValue), String(rightValue));
    if (result === 0) result = compareText(left.name, right.name);
    return result * direction;
  });
}

function toggleSort(state: CandidateSortState, key: CandidateSortKey): void {
  if (state.key === key) {
    state.order = state.order === 'asc' ? 'desc' : 'asc';
  } else {
    state.key = key;
    state.order = 'asc';
  }
}

function toggleCandidateSort(key: CandidateSortKey): void {
  toggleSort(candidateSort, key);
  page.value = 1;
}

function toggleMultiSort(key: CandidateSortKey): void {
  toggleSort(multiSort, key);
  multiPage.value = 1;
}

function sortIcon(state: CandidateSortState, key: CandidateSortKey): string {
  if (state.key !== key) return '↕';
  return state.order === 'asc' ? '↑' : '↓';
}

const filteredCandidates = computed(() => {
  if (sourceKindFilter.value === 'SITE_TORRENT') return [];
  const text = keyword.value.trim().toLowerCase();
  return allCandidates.value.filter((item) => {
    if (text && !item.name.toLowerCase().includes(text)) return false;
    if (downloaderId.value && item.downloader_id !== downloaderId.value) return false;
    if (sourceKindFilter.value && item.kind !== sourceKindFilter.value) return false;
    if (localStatusFilter.value && candidateReadyState(item) !== localStatusFilter.value) {
      return false;
    }
    return true;
  });
});

const sortedCandidates = computed(() => sortCandidates(filteredCandidates.value, candidateSort));

const pagedCandidates = computed(() => {
  const start = (page.value - 1) * pageSize.value;
  return sortedCandidates.value.slice(start, start + pageSize.value);
});

const pagedSiteSearchResults = computed(() => {
  const start = (siteSearchPage.value - 1) * siteSearchPageSize.value;
  return siteSearchResults.value.slice(start, start + siteSearchPageSize.value);
});

function siteTorrentDisplayName(item: PublishCandidate): string {
  return item.name || (item.torrent_id ? `来源站种子 #${item.torrent_id}` : '来源站种子');
}

function selectedSiteSourceLabel(): string {
  const picked = selectedSource.value;
  if (!picked || picked.kind !== 'SITE_TORRENT') return '来源站种子';
  const siteName =
    editingSites.value.find((site) => site.site_id === (picked.site_id || sourceSiteId.value))
      ?.name ||
    picked.site_name ||
    '';
  const name = siteTorrentDisplayName(picked);
  return siteName ? `${siteName} · ${name}` : name;
}

const hasCandidateFilters = computed(() =>
  Boolean(keyword.value || downloaderId.value || sourceKindFilter.value || localStatusFilter.value),
);

const filteredMultiCandidates = computed(() => {
  const text = multiKeyword.value.trim().toLowerCase();
  return allCandidates.value.filter((item) => {
    if (text && !item.name.toLowerCase().includes(text)) return false;
    if (multiDownloaderId.value && item.downloader_id !== multiDownloaderId.value) return false;
    if (multiSourceKindFilter.value && item.kind !== multiSourceKindFilter.value) return false;
    if (
      multiLocalStatusFilter.value &&
      candidateReadyState(item) !== multiLocalStatusFilter.value
    ) {
      return false;
    }
    return true;
  });
});

const sortedMultiCandidates = computed(() =>
  sortCandidates(filteredMultiCandidates.value, multiSort),
);

const pagedMultiCandidates = computed(() => {
  const start = (multiPage.value - 1) * multiPageSize.value;
  return sortedMultiCandidates.value.slice(start, start + multiPageSize.value);
});

const hasMultiFilters = computed(() =>
  Boolean(
    multiKeyword.value ||
      multiDownloaderId.value ||
      multiSourceKindFilter.value ||
      multiLocalStatusFilter.value,
  ),
);

function sourceKindLabel(kind: string): string {
  if (kind === 'SEEDING_TORRENT') return '本机做种';
  if (kind === 'PUBLISHED_SEED') return '已发布种子';
  if (kind === 'SITE_TORRENT') return '来源站种子';
  return kind;
}

function alreadyPublishedToTarget(item: PublishCandidate): boolean {
  return Boolean(manyToOneSiteId.value && item.published_sites.includes(manyToOneSiteId.value));
}

function resetCandidateFilters(): void {
  keyword.value = '';
  downloaderId.value = '';
  sourceKindFilter.value = '';
  localStatusFilter.value = '';
  page.value = 1;
}

function resetMultiFilters(): void {
  multiKeyword.value = '';
  multiDownloaderId.value = '';
  multiSourceKindFilter.value = '';
  multiLocalStatusFilter.value = '';
  multiPage.value = 1;
}

function onCandidatePageSizeChange(): void {
  page.value = 1;
}

function onMultiPageSizeChange(): void {
  multiPage.value = 1;
}

function reset(): void {
  selectedSource.value = null;
  candidateSort.key = null;
  candidateSort.order = 'asc';
  multiSort.key = null;
  multiSort.order = 'asc';
  resetCandidateFilters();
  pageSize.value = 10;
  siteInfohash.value = '';
  siteTorrentBase64.value = '';
  siteTorrentName.value = '';
  sourceSiteId.value = '';
  siteSearchKeyword.value = '';
  siteSearchResults.value = [];
  siteSearchSearched.value = false;
  siteSearchPage.value = 1;
  siteSearchPageSize.value = 10;
  siteLinkInput.value = '';
  multiSelected.value = [];
  manyToOneSiteId.value = '';
  resetMultiFilters();
  multiPageSize.value = 10;
  localPath.value = '';
  inspectResult.value = null;
  localFormat.value = 'v1';
  localSourceTag.value = '';
  localTitle.value = '';
  targetSiteIds.value = [];
  void loadCandidates();
}

async function loadCandidates(): Promise<void> {
  const seq = ++candidateLoadSeq;
  candidateLoading.value = true;
  try {
    const [seeding, published] = await Promise.all([
      listPublishCandidates('seeding'),
      listPublishCandidates('published'),
    ]);
    if (seq !== candidateLoadSeq) return;
    candidates.seeding = seeding;
    candidates.published = published;
  } catch {
    if (seq !== candidateLoadSeq) return;
    candidates.seeding = [];
    candidates.published = [];
  } finally {
    if (seq === candidateLoadSeq) candidateLoading.value = false;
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

async function searchSourceSite(): Promise<void> {
  if (!sourceSiteId.value) {
    ElMessage.warning('请先选择来源站');
    return;
  }
  const keyword = siteSearchKeyword.value.trim();
  if (!keyword) {
    ElMessage.warning('请输入种子名称关键词');
    return;
  }
  siteSearchLoading.value = true;
  siteSearchSearched.value = true;
  siteSearchPage.value = 1;
  try {
    siteSearchResults.value = await listPublishCandidates('site', keyword, sourceSiteId.value);
    if (!siteSearchResults.value.length) {
      ElMessage.info('来源站未检索到匹配种子');
    }
  } catch (caught) {
    siteSearchResults.value = [];
    ElMessage.error(toApiProblem(caught).message);
  } finally {
    siteSearchLoading.value = false;
  }
}

function inferSiteIdFromLink(link: string): string {
  try {
    const host = new URL(link).hostname.toLowerCase();
    const matched = editingSites.value.find((site) => {
      try {
        const siteHost = new URL(site.base_url).hostname.toLowerCase();
        return host === siteHost || host.endsWith(`.${siteHost}`) || siteHost.endsWith(`.${host}`);
      } catch {
        return false;
      }
    });
    return matched?.site_id ?? '';
  } catch {
    return '';
  }
}

function parseSiteTorrentLink(): void {
  const raw = siteLinkInput.value.trim();
  if (!raw) {
    ElMessage.warning('请粘贴来源站种子链接');
    return;
  }
  const match =
    raw.match(/details(?:game)?\.php\?[^#]*\bid=(\d+)/i) ??
    raw.match(/[?&](?:id|torrent_id)=(\d+)/i) ??
    (/^\d+$/.test(raw) ? ([raw, raw] as RegExpMatchArray) : null);
  if (!match) {
    ElMessage.warning('无法从链接中识别种子 ID（支持 details.php?id=123）');
    return;
  }
  const siteId = sourceSiteId.value || inferSiteIdFromLink(raw);
  if (!siteId) {
    ElMessage.warning('无法识别链接所属来源站，请先选择来源站');
    return;
  }
  siteParsingLink.value = true;
  try {
    sourceSiteId.value = siteId;
    const siteName = editingSites.value.find((site) => site.site_id === siteId)?.name || '';
    selectedSource.value = {
      kind: 'SITE_TORRENT',
      infohash: '',
      name: '',
      size_bytes: 0,
      site_id: siteId,
      site_name: siteName,
      torrent_id: match[1],
      url: raw,
      published_sites: [],
      local_ready: null,
    };
    ElMessage.success(`已识别链接中的种子 #${match[1]}`);
  } finally {
    siteParsingLink.value = false;
  }
}

function toggleTarget(siteId: string): void {
  const index = targetSiteIds.value.indexOf(siteId);
  if (index >= 0) targetSiteIds.value.splice(index, 1);
  else targetSiteIds.value.push(siteId);
}

function targetSiteName(siteId: string): string {
  return editingSites.value.find((site) => site.site_id === siteId)?.name || '未选择';
}

async function submit(): Promise<void> {
  if (!editingSites.value.length) {
    ElMessage.warning('没有可用目标站：请先在「配置中心 → 站点配置」启用站点');
    return;
  }
  let payload: Parameters<typeof createPublishTask>[0];
  if (taskType.value === 'ONE_SEED_MULTI_SITE') {
    if (!targetSiteIds.value.length) return void ElMessage.warning('请至少选择一个目标站点');
    let source: Record<string, unknown>;
    if (sourceKindFilter.value === 'SITE_TORRENT') {
      const picked = selectedSource.value;
      if (picked && picked.kind === 'SITE_TORRENT' && picked.torrent_id) {
        source = {
          kind: 'SITE_TORRENT',
          site_id: picked.site_id || sourceSiteId.value || undefined,
          torrent_id: picked.torrent_id,
          name: picked.name || undefined,
        };
      } else if (picked && picked.kind === 'SITE_TORRENT' && picked.infohash) {
        source = {
          kind: 'SITE_TORRENT',
          site_id: picked.site_id || sourceSiteId.value || undefined,
          torrent_id: picked.torrent_id || undefined,
          infohash: picked.infohash,
          name: picked.name || undefined,
        };
      } else {
        if (!siteInfohash.value.trim() && !siteTorrentBase64.value) {
          return void ElMessage.warning(
            '请搜索/粘贴来源站种子，或填写 infohash / 上传 .torrent 文件',
          );
        }
        source = {
          kind: 'SITE_TORRENT',
          site_id: sourceSiteId.value || undefined,
          infohash: siteInfohash.value.trim() || undefined,
          torrent_bytes: siteTorrentBase64.value || undefined,
          name: siteTorrentName.value.replace(/\.torrent$/i, '') || undefined,
        };
      }
    } else {
      const picked = selectedSource.value;
      if (!picked) return void ElMessage.warning('请选择一个来源种子');
      source = {
        kind: picked.kind,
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
  } else if (taskType.value === 'LOCAL_MEDIA_MULTI_SITE') {
    if (!localPath.value.trim()) return void ElMessage.warning('请选择本地影片');
    if (!targetSiteIds.value.length) return void ElMessage.warning('请至少选择一个目标站点');
    const localTotalBytes = inspectResult.value?.total_bytes || 0;
    if (localTotalBytes >= LARGE_FILE_CONFIRM_BYTES) {
      const estimatedMinutes = Math.max(1, Math.round(localTotalBytes / (120 * 1024 * 1024) / 60));
      const formatTip =
        localFormat.value === 'v1'
          ? '当前已选择 v1。'
          : `当前选择 ${localFormat.value}，计算量更大；如无特殊需求建议改用 v1。`;
      try {
        await ElMessageBox.confirm(
          `该影片约 ${formatSize(localTotalBytes)}，预计制种耗时约 ${estimatedMinutes} 分钟（取决于磁盘与 CPU，期间会后台运行并通知）。${formatTip}`,
          '确认制种大文件',
          { confirmButtonText: '继续制种', cancelButtonText: '取消', type: 'warning' },
        );
      } catch {
        return;
      }
    }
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
    const selectedMultiItems = multiSelected.value
      .map((key) => allCandidates.value.find((item) => candidateKey(item) === key))
      .filter((item): item is PublishCandidate => Boolean(item))
      .filter((item) => !alreadyPublishedToTarget(item));
    const uniqueByHash = new Map<string, PublishCandidate>();
    for (const item of selectedMultiItems) {
      if (!uniqueByHash.has(item.infohash)) uniqueByHash.set(item.infohash, item);
    }
    if (!uniqueByHash.size) {
      return void ElMessage.warning('所选种子均已发布到目标站，请重新选择');
    }
    const sources = Array.from(uniqueByHash.values()).map((item) => ({
      kind: item.kind,
      infohash: item.infohash,
      name: item.name,
      downloader_id: item.downloader_id ?? undefined,
    }));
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

watch([keyword, downloaderId, sourceKindFilter, localStatusFilter], () => {
  page.value = 1;
});
watch([multiKeyword, multiDownloaderId, multiSourceKindFilter, multiLocalStatusFilter], () => {
  multiPage.value = 1;
});
watch(sourceKindFilter, (kind) => {
  if (kind === 'SITE_TORRENT') {
    if (selectedSource.value && selectedSource.value.kind !== 'SITE_TORRENT') {
      selectedSource.value = null;
    }
  } else if (selectedSource.value && kind && selectedSource.value.kind !== kind) {
    selectedSource.value = null;
  }
});
watch(sourceSiteId, () => {
  siteSearchResults.value = [];
  siteSearchSearched.value = false;
  siteSearchPage.value = 1;
  if (selectedSource.value?.kind === 'SITE_TORRENT') selectedSource.value = null;
});
watch(manyToOneSiteId, () => {
  multiSelected.value = multiSelected.value.filter((key) => {
    const picked = allCandidates.value.find((item) => candidateKey(item) === key);
    return picked ? !alreadyPublishedToTarget(picked) : true;
  });
});
watch(
  () => props.modelValue,
  (visible) => {
    if (visible) reset();
  },
);
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    :width="dialogWidth"
    top="4vh"
    class="publish-create-dialog"
    :close-on-click-modal="false"
    destroy-on-close
    @update:model-value="(value: boolean) => emit('update:modelValue', value)"
  >
    <!-- 一种多站 -->
    <template v-if="taskType === 'ONE_SEED_MULTI_SITE'">
      <div class="split-layout">
        <div class="seed-pane">
          <div class="filter-bar">
            <el-input
              v-model="keyword"
              placeholder="搜索种子名称"
              clearable
              class="filter-keyword"
            />
            <el-select
              v-model="downloaderId"
              placeholder="来源下载器"
              clearable
              class="filter-select"
            >
              <el-option
                v-for="option in downloaderOptions"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
            <el-select v-model="sourceKindFilter" class="filter-select">
              <el-option label="全部来源" value="" />
              <el-option label="本机做种" value="SEEDING_TORRENT" />
              <el-option label="已发布种子" value="PUBLISHED_SEED" />
              <el-option label="来源站种子" value="SITE_TORRENT" />
            </el-select>
            <el-select v-model="localStatusFilter" class="filter-select">
              <el-option label="全部状态" value="" />
              <el-option label="本地数据就绪" value="ready" />
              <el-option label="本地数据待确认" value="pending" />
            </el-select>
            <el-button
              v-if="hasCandidateFilters"
              link
              type="primary"
              @click="resetCandidateFilters"
            >
              重置
            </el-button>
          </div>

          <div v-if="sourceKindFilter === 'SITE_TORRENT'" class="site-import-panel">
            <section class="site-import-section">
              <label class="field-label">来源站</label>
              <el-select
                v-model="sourceSiteId"
                placeholder="选择要搜索的来源站"
                clearable
                class="site-select-full"
              >
                <el-option
                  v-for="site in editingSites"
                  :key="site.site_id"
                  :label="site.name"
                  :value="site.site_id"
                />
              </el-select>
              <div class="site-search-row">
                <el-input
                  v-model="siteSearchKeyword"
                  placeholder="输入种子名称关键词"
                  clearable
                  @keyup.enter="searchSourceSite"
                />
                <el-button type="primary" :loading="siteSearchLoading" @click="searchSourceSite">
                  搜索
                </el-button>
              </div>
              <div
                v-if="siteSearchSearched || siteSearchLoading"
                v-loading="siteSearchLoading"
                class="seed-list site-search-list"
              >
                <div v-if="siteSearchLoading" class="empty-hint">正在搜索来源站…</div>
                <div v-else-if="!siteSearchResults.length" class="empty-hint">
                  来源站未检索到匹配种子，可调整关键词或改用下方粘贴链接/手动导入。
                </div>
                <label
                  v-for="item in pagedSiteSearchResults"
                  :key="`${item.site_id}:${item.torrent_id}`"
                  class="pick-row"
                  :class="{
                    selected:
                      selectedSource?.kind === 'SITE_TORRENT' &&
                      selectedSource?.torrent_id === item.torrent_id &&
                      selectedSource?.site_id === item.site_id,
                  }"
                >
                  <input
                    type="radio"
                    name="publish-source-site"
                    :checked="
                      selectedSource?.kind === 'SITE_TORRENT' &&
                      selectedSource?.torrent_id === item.torrent_id &&
                      selectedSource?.site_id === item.site_id
                    "
                    @change="selectedSource = item"
                  />
                  <div class="pick-main">
                    <div class="pick-name" :title="item.name">{{ item.name }}</div>
                    <div class="pick-meta">
                      <span class="kind-badge">{{ item.site_name || '来源站' }}</span>
                      <span>{{ formatSize(item.size_bytes) }}</span>
                      <span>#{{ item.torrent_id }}</span>
                    </div>
                  </div>
                </label>
              </div>
              <div v-if="siteSearchResults.length" class="seed-pager">
                <el-pagination
                  v-model:current-page="siteSearchPage"
                  v-model:page-size="siteSearchPageSize"
                  :page-sizes="[10, 20, 50]"
                  :total="siteSearchResults.length"
                  layout="total, sizes, prev, pager, next, jumper"
                  size="small"
                />
              </div>
            </section>

            <section class="site-import-section">
              <label class="field-label">粘贴来源站种子链接</label>
              <div class="site-search-row">
                <el-input
                  v-model="siteLinkInput"
                  placeholder="https://站点/details.php?id=123456"
                  clearable
                  @keyup.enter="parseSiteTorrentLink"
                />
                <el-button :loading="siteParsingLink" @click="parseSiteTorrentLink"
                  >解析链接</el-button
                >
              </div>
            </section>

            <section class="site-import-section">
              <label class="field-label">手动导入 .torrent</label>
              <el-input
                v-model="siteInfohash"
                placeholder="种子 infohash（可选，上传 .torrent 时自动解析）"
              />
              <div class="file-row">
                <input type="file" accept=".torrent" @change="onTorrentFile" />
                <span class="muted-line">{{
                  siteTorrentName ? `已选择：${siteTorrentName}` : '选择来源站 .torrent 文件'
                }}</span>
              </div>
            </section>

            <div v-if="selectedSource?.kind === 'SITE_TORRENT'" class="site-picked-tip">
              已选择：{{ selectedSiteSourceLabel() }}
            </div>
          </div>

          <template v-else>
            <div v-loading="candidateLoading" class="seed-table">
              <div class="cand-head cand-grid">
                <span class="cand-check" />
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'name' }"
                  @click="toggleCandidateSort('name')"
                >
                  种子<span class="sort-icon">{{ sortIcon(candidateSort, 'name') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'site' }"
                  @click="toggleCandidateSort('site')"
                >
                  站点<span class="sort-icon">{{ sortIcon(candidateSort, 'site') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'tags' }"
                  @click="toggleCandidateSort('tags')"
                >
                  标签<span class="sort-icon">{{ sortIcon(candidateSort, 'tags') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head num"
                  :class="{ active: candidateSort.key === 'size' }"
                  @click="toggleCandidateSort('size')"
                >
                  大小<span class="sort-icon">{{ sortIcon(candidateSort, 'size') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'downloader' }"
                  @click="toggleCandidateSort('downloader')"
                >
                  下载器<span class="sort-icon">{{ sortIcon(candidateSort, 'downloader') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'published' }"
                  @click="toggleCandidateSort('published')"
                >
                  已发布到<span class="sort-icon">{{ sortIcon(candidateSort, 'published') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'kind' }"
                  @click="toggleCandidateSort('kind')"
                >
                  类型<span class="sort-icon">{{ sortIcon(candidateSort, 'kind') }}</span>
                </button>
                <button
                  type="button"
                  class="sort-head"
                  :class="{ active: candidateSort.key === 'state' }"
                  @click="toggleCandidateSort('state')"
                >
                  状态<span class="sort-icon">{{ sortIcon(candidateSort, 'state') }}</span>
                </button>
              </div>
              <div class="cand-body">
                <div v-if="candidateLoading && !allCandidates.length" class="empty-hint">
                  正在读取种子列表…
                </div>
                <div v-else-if="!filteredCandidates.length" class="empty-hint">
                  没有符合条件的种子。可调整过滤条件，或切换来源为「来源站种子」手动导入。
                </div>
                <label
                  v-for="item in pagedCandidates"
                  :key="`${item.kind}:${item.infohash}`"
                  class="cand-row cand-grid"
                  :class="{
                    selected:
                      selectedSource?.kind === item.kind &&
                      selectedSource?.infohash === item.infohash,
                  }"
                >
                  <input
                    class="cand-check"
                    type="radio"
                    name="publish-source"
                    :checked="
                      selectedSource?.kind === item.kind &&
                      selectedSource?.infohash === item.infohash
                    "
                    @change="selectedSource = item"
                  />
                  <el-tooltip
                    :content="item.name"
                    placement="top-start"
                    :show-after="250"
                    :popper-style="{
                      maxWidth: '640px',
                      whiteSpace: 'normal',
                      wordBreak: 'break-all',
                    }"
                  >
                    <div class="cand-name">{{ item.name }}</div>
                  </el-tooltip>
                  <span class="cand-cell" :title="candidateSiteLabel(item)">
                    {{ candidateSiteLabel(item) }}
                  </span>
                  <div class="release-tags" :title="candidateTags(item.name).join('、')">
                    <template v-if="candidateTags(item.name).length">
                      <span
                        v-for="tag in candidateVisibleTags(item)"
                        :key="tag"
                        class="release-tag"
                        >{{ tag }}</span
                      >
                      <span v-if="candidateHiddenTagCount(item)" class="release-tag more"
                        >+{{ candidateHiddenTagCount(item) }}</span
                      >
                    </template>
                    <span v-else class="cand-empty">—</span>
                  </div>
                  <span class="cand-cell num">{{ formatSize(item.size_bytes) }}</span>
                  <span class="cand-cell" :title="item.downloader_name || '未关联下载器'">{{
                    item.downloader_name || '—'
                  }}</span>
                  <span class="cand-cell" :title="candidatePublishedSitesLabel(item)">{{
                    candidatePublishedSitesLabel(item)
                  }}</span>
                  <span class="kind-badge">{{ sourceKindLabel(item.kind) }}</span>
                  <span
                    class="pick-tag"
                    :class="candidateReadyState(item) === 'ready' ? 'ok' : 'warn'"
                  >
                    {{ candidateStateLabel(item) }}
                  </span>
                </label>
              </div>
            </div>
            <div class="seed-pager">
              <el-pagination
                v-model:current-page="page"
                v-model:page-size="pageSize"
                :page-sizes="[10, 20, 50]"
                :total="filteredCandidates.length"
                layout="total, sizes, prev, pager, next, jumper"
                size="small"
                @size-change="onCandidatePageSizeChange"
              />
            </div>
          </template>
        </div>

        <aside class="target-pane">
          <h3>
            目标站点
            <span class="hint">可多选 · 已选 {{ targetSiteIds.length }}</span>
          </h3>
          <div v-if="!editingSites.length" class="empty-hint">
            还没有已启用且支持发种的站点，请先到「站点配置」启用站点。
          </div>
          <div v-else class="target-list">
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
        </aside>
      </div>
    </template>

    <!-- 一站多种 -->
    <template v-else-if="taskType === 'MULTI_SEED_ONE_SITE'">
      <div class="split-layout">
        <div class="seed-pane">
          <div class="filter-bar">
            <el-input
              v-model="multiKeyword"
              placeholder="搜索种子名称"
              clearable
              class="filter-keyword"
            />
            <el-select
              v-model="multiDownloaderId"
              placeholder="来源下载器"
              clearable
              class="filter-select"
            >
              <el-option
                v-for="option in downloaderOptions"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
            <el-select
              v-model="multiSourceKindFilter"
              placeholder="种子来源"
              clearable
              class="filter-select"
            >
              <el-option label="本机做种" value="SEEDING_TORRENT" />
              <el-option label="已发布种子" value="PUBLISHED_SEED" />
            </el-select>
            <el-select
              v-model="multiLocalStatusFilter"
              placeholder="本地数据"
              clearable
              class="filter-select"
            >
              <el-option label="本地就绪" value="ready" />
              <el-option label="本地数据待确认" value="pending" />
            </el-select>
            <el-button v-if="hasMultiFilters" link type="primary" @click="resetMultiFilters">
              重置
            </el-button>
            <span class="hint">已选 {{ multiSelected.length }} 个种子</span>
          </div>

          <div v-loading="candidateLoading" class="seed-table">
            <div class="cand-head cand-grid">
              <span class="cand-check" />
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'name' }"
                @click="toggleMultiSort('name')"
              >
                种子<span class="sort-icon">{{ sortIcon(multiSort, 'name') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'site' }"
                @click="toggleMultiSort('site')"
              >
                站点<span class="sort-icon">{{ sortIcon(multiSort, 'site') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'tags' }"
                @click="toggleMultiSort('tags')"
              >
                标签<span class="sort-icon">{{ sortIcon(multiSort, 'tags') }}</span>
              </button>
              <button
                type="button"
                class="sort-head num"
                :class="{ active: multiSort.key === 'size' }"
                @click="toggleMultiSort('size')"
              >
                大小<span class="sort-icon">{{ sortIcon(multiSort, 'size') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'downloader' }"
                @click="toggleMultiSort('downloader')"
              >
                下载器<span class="sort-icon">{{ sortIcon(multiSort, 'downloader') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'published' }"
                @click="toggleMultiSort('published')"
              >
                已发布到<span class="sort-icon">{{ sortIcon(multiSort, 'published') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'kind' }"
                @click="toggleMultiSort('kind')"
              >
                类型<span class="sort-icon">{{ sortIcon(multiSort, 'kind') }}</span>
              </button>
              <button
                type="button"
                class="sort-head"
                :class="{ active: multiSort.key === 'state' }"
                @click="toggleMultiSort('state')"
              >
                状态<span class="sort-icon">{{ sortIcon(multiSort, 'state') }}</span>
              </button>
            </div>
            <div class="cand-body">
              <div v-if="!filteredMultiCandidates.length" class="empty-hint">
                {{
                  allCandidates.length
                    ? '没有符合条件的种子，请调整过滤条件。'
                    : '还没有可用的做种或已发布种子记录；请先在下载器中做种，或先完成一次发种。'
                }}
              </div>
              <label
                v-for="item in pagedMultiCandidates"
                :key="candidateKey(item)"
                class="cand-row cand-grid"
                :class="{
                  selected: multiSelected.includes(candidateKey(item)),
                  disabled: alreadyPublishedToTarget(item),
                }"
              >
                <input
                  v-model="multiSelected"
                  class="cand-check"
                  type="checkbox"
                  :value="candidateKey(item)"
                  :disabled="alreadyPublishedToTarget(item)"
                />
                <el-tooltip
                  :content="item.name"
                  placement="top-start"
                  :show-after="250"
                  :popper-style="{
                    maxWidth: '640px',
                    whiteSpace: 'normal',
                    wordBreak: 'break-all',
                  }"
                >
                  <div class="cand-name">{{ item.name }}</div>
                </el-tooltip>
                <span class="cand-cell" :title="candidateSiteLabel(item)">
                  {{ candidateSiteLabel(item) }}
                </span>
                <div class="release-tags" :title="candidateTags(item.name).join('、')">
                  <template v-if="candidateTags(item.name).length">
                    <span
                      v-for="tag in candidateVisibleTags(item)"
                      :key="tag"
                      class="release-tag"
                      >{{ tag }}</span
                    >
                    <span v-if="candidateHiddenTagCount(item)" class="release-tag more"
                      >+{{ candidateHiddenTagCount(item) }}</span
                    >
                  </template>
                  <span v-else class="cand-empty">—</span>
                </div>
                <span class="cand-cell num">{{ formatSize(item.size_bytes) }}</span>
                <span class="cand-cell" :title="item.downloader_name || '未关联下载器'">{{
                  item.downloader_name || '—'
                }}</span>
                <span class="cand-cell" :title="candidatePublishedSitesLabel(item)">{{
                  candidatePublishedSitesLabel(item)
                }}</span>
                <span class="kind-badge">{{ sourceKindLabel(item.kind) }}</span>
                <span v-if="alreadyPublishedToTarget(item)" class="pick-tag warn">
                  已发到该站
                </span>
                <span
                  v-else
                  class="pick-tag"
                  :class="candidateReadyState(item) === 'ready' ? 'ok' : 'warn'"
                >
                  {{ candidateStateLabel(item) }}
                </span>
              </label>
            </div>
          </div>
          <div class="seed-pager">
            <el-pagination
              v-model:current-page="multiPage"
              v-model:page-size="multiPageSize"
              :page-sizes="[10, 20, 50]"
              :total="filteredMultiCandidates.length"
              layout="total, sizes, prev, pager, next, jumper"
              size="small"
              @size-change="onMultiPageSizeChange"
            />
          </div>
        </div>

        <aside class="target-pane">
          <h3>
            目标站点
            <span class="hint">单选</span>
          </h3>
          <div v-if="!editingSites.length" class="empty-hint">
            还没有已启用且支持发种的站点，请先到「站点配置」启用站点。
          </div>
          <div v-else class="target-list">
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
        </aside>
      </div>
    </template>

    <!-- 自制发种 -->
    <template v-else>
      <div class="local-layout">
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
              <p v-if="(inspectResult.total_bytes || 0) >= LARGE_FILE_HINT_BYTES" class="reuse-tip">
                检测到大文件（≥
                20GB）：将自动进入大文件制种模式，后台运行并显示进度与预计耗时，完成后发送站内通知。
                <template v-if="(inspectResult.total_bytes || 0) >= LARGE_FILE_CONFIRM_BYTES">
                  超过 100GB，提交前会再次确认并建议使用 v1 格式。
                </template>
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
            3. 目标站点
            <span class="hint">可多选 · 已选 {{ targetSiteIds.length }}</span>
          </h3>
          <div v-if="!editingSites.length" class="empty-hint">
            还没有已启用且支持发种的站点，请先到「站点配置」启用站点。
          </div>
          <div v-else class="site-grid">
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
      </div>
    </template>

    <template #footer>
      <div class="dialog-foot">
        <div class="foot-summary">
          <template v-if="taskType === 'ONE_SEED_MULTI_SITE'">
            <template v-if="sourceKindFilter === 'SITE_TORRENT'">
              来源：{{
                selectedSource?.kind === 'SITE_TORRENT'
                  ? selectedSiteSourceLabel()
                  : '来源站种子（搜索 / 链接 / 手动导入）'
              }}
            </template>
            <template v-else-if="selectedSource">
              已选：{{ sourceKindLabel(selectedSource.kind) }} · {{ selectedSource.name }}
            </template>
            <span v-else class="muted-line">请从列表选择一个种子</span>
          </template>
          <template v-else-if="taskType === 'MULTI_SEED_ONE_SITE'">
            已选 {{ multiSelected.length }} 个种子 · 目标站：{{ targetSiteName(manyToOneSiteId) }}
          </template>
          <template v-else> 已选 {{ targetSiteIds.length }} 个目标站点 </template>
        </div>
        <div class="foot-actions">
          <el-button @click="emit('update:modelValue', false)">取消</el-button>
          <el-button type="primary" :loading="submitting" @click="submit">
            {{ submitLabel }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.split-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 16px;
  height: min(66vh, 580px);
}
.seed-pane {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  min-height: 0;
}
.filter-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.filter-keyword {
  width: 170px;
}
.filter-select {
  width: 122px;
}
.seed-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 6px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.seed-table {
  flex: 1;
  min-height: 0;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.cand-grid {
  display: grid;
  grid-template-columns:
    34px minmax(150px, 2fr) minmax(82px, 0.75fr) minmax(120px, 1.25fr) 76px
    minmax(70px, 0.65fr) minmax(90px, 0.8fr) 70px 70px;
  gap: 8px;
  align-items: center;
}
.cand-grid > * {
  min-width: 0;
}
.cand-head {
  flex-shrink: 0;
  padding: 8px 10px;
  background: #f7f9fc;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
}
.sort-head {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  white-space: nowrap;
  text-align: left;
  min-width: 0;
}
.sort-head:hover {
  color: var(--blue);
}
.sort-head.active {
  color: var(--blue);
  font-weight: 600;
}
.sort-head.num {
  justify-content: flex-end;
}
.sort-icon {
  font-size: 10px;
  line-height: 1;
  color: #94a3b8;
}
.sort-head.active .sort-icon {
  color: var(--blue);
}
.cand-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 6px;
}
.cand-row {
  padding: 8px 4px;
  font-size: 12px;
  border-bottom: 1px solid var(--line);
  cursor: pointer;
}
.cand-row:last-child {
  border-bottom: none;
}
.cand-row:hover {
  background: #f8fafc;
}
.cand-row.selected {
  background: var(--blue-soft);
}
.cand-row.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.cand-check {
  margin: 0;
  justify-self: center;
}
.cand-name {
  width: 100%;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink);
  font-size: 13px;
  line-height: 1.4;
}
.cand-cell {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.cand-cell.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.release-tags {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}
.release-tag {
  flex-shrink: 0;
  padding: 1px 5px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #475569;
  font-size: 10px;
  line-height: 1.6;
  white-space: nowrap;
}
.release-tag.more {
  background: #eef2ff;
  color: #3730a3;
}
.cand-empty {
  color: var(--muted);
}
.cand-row .kind-badge,
.cand-row .pick-tag {
  justify-self: center;
  white-space: nowrap;
}
.pick-row {
  flex-shrink: 0;
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  cursor: pointer;
  background: #fff;
}
.pick-row:hover {
  border-color: var(--line);
}
.pick-row.selected {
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
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pick-meta {
  margin-top: 2px;
  font-size: 11px;
  color: var(--muted);
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
.kind-badge {
  padding: 1px 5px;
  border-radius: 4px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 10px;
}
.pick-tag {
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 4px;
  white-space: nowrap;
  flex-shrink: 0;
}
.pick-tag.ok {
  background: #e9f9ef;
  color: #15803d;
}
.pick-tag.warn {
  background: #fff7e6;
  color: #b45309;
}
.seed-pager {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  min-height: 28px;
}
.muted-line {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.empty-hint {
  padding: 14px;
  border: 1px dashed var(--line);
  border-radius: 8px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}
.target-pane {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  min-height: 0;
  border-left: 1px solid var(--line);
  padding-left: 16px;
}
.target-pane h3 {
  margin: 0;
  font-size: 14px;
  color: var(--ink);
}
.hint {
  margin-left: 6px;
  color: var(--muted);
  font-weight: 400;
  font-size: 12px;
}
.target-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 2px;
}
.site-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.site-card {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  text-align: left;
  padding: 9px 10px;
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
  margin-top: 2px;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.4;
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
.site-import-panel {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: #f8fafc;
}
.site-import-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-bottom: 10px;
  border-bottom: 1px dashed var(--line);
}
.site-import-section:last-of-type {
  border-bottom: 0;
  padding-bottom: 0;
}
.site-import-section .field-label {
  margin-bottom: 0;
}
.site-select-full {
  width: 100%;
}
.site-search-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.site-search-list {
  height: 180px;
  flex: none;
  background: #fff;
}
.site-picked-tip {
  padding: 7px 10px;
  border-radius: 6px;
  background: var(--blue-soft);
  color: var(--blue);
  font-size: 12px;
  line-height: 1.5;
  word-break: break-all;
}
.file-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.field-label {
  display: block;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 4px;
}
.multi-table {
  padding: 0;
  gap: 0;
  background: #fff;
  overflow: hidden;
}
.multi-head {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  font-size: 12px;
  background: #f7f9fc;
  color: var(--muted);
  border-bottom: 1px solid var(--line);
}
.multi-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 6px;
}
.multi-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 4px;
  font-size: 12px;
  border-bottom: 1px solid var(--line);
  cursor: pointer;
}
.multi-row:last-child {
  border-bottom: none;
}
.multi-row.selected {
  background: var(--blue-soft);
}
.multi-row.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.multi-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.multi-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 11px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.multi-name {
  min-width: 0;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.local-layout {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: calc(86vh - 140px);
  overflow-y: auto;
}
.block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.block h3 {
  margin: 0;
  font-size: 14px;
  color: var(--ink);
}
.path-row {
  display: flex;
  gap: 8px;
}
.scan-card {
  padding: 10px 12px;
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
.form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
}
.dialog-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.foot-summary {
  min-width: 0;
  color: var(--muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.foot-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
:global(.publish-create-dialog .el-dialog__body) {
  padding: 14px 20px 10px;
}
:global(.publish-create-dialog .el-dialog__header) {
  padding-bottom: 10px;
}
@media (max-width: 860px) {
  .split-layout {
    grid-template-columns: 1fr;
    height: auto;
    max-height: calc(86vh - 150px);
    overflow-y: auto;
  }
  .target-pane {
    border-left: none;
    border-top: 1px solid var(--line);
    padding-left: 0;
    padding-top: 10px;
  }
  .target-list {
    max-height: 180px;
  }
  .seed-list {
    height: 260px;
    flex: none;
  }
  .site-grid {
    grid-template-columns: 1fr;
  }
  .scan-cols {
    grid-template-columns: 1fr;
  }
}
</style>
