# 跨站辅种 · 作用域化重构方案

> 状态：**已评审并实施**（2026-12-14，对应迁移 `0075_cross_seed_scope`）。
> 目标：把「计划辅种任务」从**单种子任务**改成**下载器作用域任务**，对齐 IYUUPlus 的辅种任务语义。

评审结论（对 §12 待拍板的回答）：

1. 「类型」= **下载器分类**（`categories`，qB category / TR 目录）；「单文件/多文件」维度不做；
2. 旧任务**不迁移**（功能未发布），迁移时直接清空 `cross_seed_task`；
3. **首次全量、后续只跑新增**（`only_new_since_last_run` 默认开，首次批次强制全量）；
4. 主辅分离（`master`）后面单独做，本期子运行仍 ADD 回源所在下载器；
5. 保留「单种子手动辅种」入口（`preview → execute`）；
6. 预算默认值（评估后定）：`max_adds_per_run=50`、`max_name_search_per_run=20`、
   `max_sources_per_run=2000`（0=不限，单批派发每 tick 100 个源）。

另：`auto_start` 字段未加入 —— 当前执行链本来就立即启动做种，没有「加种后暂停」的需求。

## 1. 现状与差距

当前实现（`cross_seeding.md` 描述、`cross_seed_task` 表结构）里，一条计划任务 = 一个源种子：

- 建任务必须先在「源种子」表里选一条，任务表因此固化了
  `source_key / source_downloader_id / source_torrent_hash / source_torrent_name /
  source_save_path / source_group / content_fingerprint`；
- 一次执行 = 一条 `cross_seed_run` = 该源种子的召回 + ADD，`uq_cross_seed_run_window`
  直接建在 `(task_id, schedule_window_start)` 上；
- 扫描器 `CrossSeedSourceScanner.scan()` **硬编码扫全部启用下载器**，没有下载器范围、
  没有标签/分类/目录过滤；
- `_store_sources()` 是**整表覆盖写**（消失的源直接删），因此两次不同范围的扫描会互相清空。

结果就是：想要「每天把所有下载器里符合条件的种子都去别的站辅一遍」，得手工建 N 条任务，
且新增种子永远不会被自动纳入。这与 IYUUPlus 的用法差得比较远。

参考项目 `ledccn/iyuuplus-dev` 的实际形态（`app/admin/services/reseed/ReseedServices.php`）：

| IYUU 参数 | 语义 |
| --- | --- |
| `clients[]` | 参与辅种的下载器（可多选），逐台拉取**全部做种 hash** |
| `sites[]` | 辅种站点白名单 |
| `path_filter` | 目录**排除**（`Folder.folder_value` 前缀匹配，`str_starts_with`） |
| `master` | 主辅分离：源在 A 机，种子 ADD 到 B 机 |
| `marker` / `auto_check` | 打标签/分类、加种后是否校验 |
| 每轮流程 | 拉 hash → 批量接口查 → 逐条判站点/查重 → 落 `Reseed` 待派发表 → 派发 ADD |

它的过滤器只有「目录排除」一项，标签/分类/类型是用户这次额外要的。我们的方案在它的基础上
把过滤器做全，同时保留本项目已有的强项：三层召回、Piece 级验证、journal + 对账。

## 2. 目标语义

一条计划任务表达的是：

> **在这些下载器里，把所有满足这些过滤条件的做种种子，去这些站点找同内容种子并辅种。**

- 任务不再绑定某个种子，而是绑定 **下载器集合 + 过滤条件 + 目标站点 + 预算 + 调度**；
- 每轮执行时**动态枚举**源种子（不是建任务时快照），自动包含新加入下载器的种子；
- 一次执行是一个**批次（batch）**，批次下挂 N 条**逐源运行（run）**，
  run 层完全复用现有召回/验证/ADD/journal 链路；
- 「单种子辅种」保留为**手动即时执行**入口（预览 → 执行），但不再是建任务的路径。

## 3. 数据模型

### 3.1 `cross_seed_task`（改造）

新增：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `source_downloader_ids` | JSON `list[str]` | 参与扫描的下载器，至少 1 个 |
| `source_filters` | JSON `object` | 过滤器，见 §4 |
| `max_adds_per_run` | int | 单批次最多 ADD 数，默认 50，1–500 |
| `max_name_search_per_run` | int | 单批次名称召回预算（索引未命中的源才消耗），默认 20，0–500 |
| `skip_seeded_sites` | bool | 该源已在目标站辅种成功则跳过，默认 true |
| `only_new_since_last_run` | bool | 只处理上次成功批次之后新出现的源，默认 false |
| `auto_start` | bool | 加种后是否立即开始（对齐 IYUU `auto_check`），默认 true |

移除（迁移时先回填再 drop）：`source_key`、`source_downloader_id`、`source_torrent_hash`、
`source_torrent_name`、`source_save_path`、`source_group`、`content_fingerprint`。
`target_sites`、`recall_strategy`、`schedule_*`、`catch_up_*`、`dry_run`、`notify` 保持不变。

### 3.2 `cross_seed_batch`（新表）

批次 = 一个调度窗口的一次完整作用域执行。

| 字段 | 说明 |
| --- | --- |
| `id`, `task_id`(FK SET NULL), `trigger_kind`, `trigger_label` | 与 run 同构 |
| `schedule_window_start/end`, `catch_up_windows` | 窗口归属从 run 移到 batch |
| `status` | `RUNNING` / `COMPLETED` / `FAILED` / `CANCELLED` |
| `phase` | `SCAN` → `DISPATCH` → `EXECUTE` → `DONE` |
| `stats` | JSON：`scanned / matched / filtered / skipped_existing / dispatched / added / existed / failed / pending` |
| `skip_reasons` | JSON：`{"no_filter_match": 6800, "already_seeded": 120, "add_budget": 30}` |
| `cursor` | 上次派发到的源键（断点续派，进程重启不重复） |
| `idempotency_key` | unique；`task-run:{task_id}:{window_iso}` |
| `claimed_at`, `started_at`, `finished_at` | driver 认领与收尾 |

索引：`uq_cross_seed_batch_window(task_id, schedule_window_start)`（唯一，仅非空）、
`ix_cross_seed_batch_queue(status, finished_at, claimed_at)`、`ix_cross_seed_batch_task(task_id, started_at)`。

### 3.3 `cross_seed_batch_item`（新表）

批次内每个候选源的处置留痕，批次详情可解释「为什么这 6800 个没辅」。

| 字段 | 说明 |
| --- | --- |
| `batch_id`, `source_key` | PK 联合 |
| `state` | `PENDING` / `DISPATCHED` / `DONE` / `SKIPPED` |
| `skip_reason` | `no_filter_match` / `already_seeded` / `name_budget` / `add_budget` / `source_missing` |
| `run_id` | 派发后对应的子运行 |

保留策略：每个任务只保留最近 N 个批次（默认 10）的 item，其余批次只留 `stats`。

### 3.4 `cross_seed_run`（增量改造）

- 新增 `batch_id`（nullable，FK SET NULL）、`allow_name_search`（bool，批次预算扣减结果）；
- **删除** `uq_cross_seed_run_window` 唯一索引（窗口去重上移到 batch），
  子运行的 `schedule_window_start/end` 一律为空；
- 其余字段与语义不变（retry / reconcile / journal 全部复用）。

### 3.5 `cross_seed_source`（增量改造）

- 新增 `first_seen_at`（首次入库，重扫保留）——`only_new_since_last_run` 的基线；
- 新增 `member_downloaders: JSON list[str]`——同内容组涉及哪些下载器（过滤器要作用在成员上，见 §5.3）；
- `torrent_hashes: JSON list[str]`——同内容组成员的 infohash 集合，供索引批量查询时复用。

### 3.6 `cross_seed_source_state`（新表）

「这个源在这个站辅过了」的轻量账本，避免每轮重复召回。

`PK(source_key, target_site_key)`，字段 `status`(`ADDED`/`EXISTS`/`FAILED`)、`attempts`、
`first_added_at`、`last_attempt_at`、`last_error_code`。
执行层在候选进入终态时 upsert；派发阶段据此跳过、任务详情据此展示「已辅种站点」。

### 3.7 迁移 `0075_cross_seed_scope`

1. `cross_seed_task`：加新列 → 回填（`source_downloader_ids=[source_downloader_id]`、
   `source_filters={"hashes":[source_torrent_hash]}`）→ `batch_alter_table` drop 旧列；
2. 建 `cross_seed_batch` / `cross_seed_batch_item` / `cross_seed_source_state`；
3. `cross_seed_run` 加 `batch_id`、`allow_name_search`，drop `uq_cross_seed_run_window`；
4. `cross_seed_source` 加 `first_seen_at` / `member_downloaders` / `torrent_hashes`，
   `first_seen_at` 用 `created_at` 回填。

旧任务迁移后语义等价：只扫原来那台下载器、且只剩那一个 hash 会被派发，
用户可在 UI 里删掉 `hashes` 白名单恢复全库。**不丢历史 run / journal / 候选记录。**

## 4. 过滤器规范

`source_filters` 一个 JSON，前后端共用同一份语义，**判定只在后端**（避免双份规则漂移）：

```json
{
  "tags":        { "mode": "ANY|ALL|NONE", "values": ["保种", "free"] },
  "categories":  { "mode": "INCLUDE|EXCLUDE", "values": ["电影", "剧集"] },
  "paths":       { "include": ["/downloads/movie"], "exclude": ["/downloads/tmp", "/downloads/movie/试看"] },
  "sites":       { "mode": "INCLUDE|EXCLUDE", "values": ["hdtime"] },
  "names":       { "include": ["2160p"], "exclude": ["sample", "trailer"] },
  "sizes":       { "min_bytes": 1073741824, "max_bytes": null },
  "torrent_types": ["SINGLE_FILE|MULTI_FILE"],
  "hashes":      []
}
```

语义约定（写进 `docs/design/cross-seeding.md`）：

- 所有字段缺省 / 空数组 = 不限；多个字段之间是 **AND**；
- `paths` 是**前缀匹配**（归一斜杠、去尾斜杠、大小写敏感按下载器原样），
  `exclude` 优先于 `include`；父子路径天然生效（`/downloads/movie` 命中 `/downloads/movie/a`）；
- `sizes` 闭区间，`min/max` 任一为空即单边不限；
- `torrent_types` 需要解析后的 `file_count`，属「L1 过滤」（见 §5.2）；
- `hashes` 非空时只允许这些 infohash——旧任务迁移与「只辅种我挑的这几个」用；
- 过滤器命中/不命中都要给出 `reason`，批次详情与试算接口共用同一枚举。

领域实现：`backend/app/domain/cross_seed_filter.py`

```python
@dataclass(frozen=True, slots=True)
class SourceFilter:            # 全部字段有默认值
    ...

    @classmethod
    def from_payload(cls, payload: dict) -> "SourceFilter": ...   # 归一 + 校验，非法抛领域错误

def match_l0(f: SourceFilter, torrent: DownloaderTorrent) -> FilterVerdict: ...  # 解析前
def match_l1(f: SourceFilter, source: dict) -> FilterVerdict: ...                # 解析后（file_count）
```

`FilterVerdict` = `(matched: bool, reason: str, field: str)`，纯函数、零 IO、好测。

## 5. 扫描器改造

### 5.1 范围化

```python
class CrossSeedSourceScanner:
    async def scan(
        self,
        *,
        downloader_ids: Sequence[str] | None = None,   # None = 全部启用
        source_filter: SourceFilter | None = None,
        max_export: int | None = None,
    ) -> ScanResult:   # {items: [...], filtered: Counter[str], scanned_downloaders: [...]}
```

- 只遍历 `downloader_ids`；单个下载器不可用只跳过并记 `filtered["downloader_unavailable"]`；
- **L0 过滤在导出 `.torrent` 之前**：标签/分类/路径/体积/站点全部来自
  `DownloaderTorrent` 的列表字段，先筛掉不匹配的，只对通过的种子花导出预算。
  这是全库辅种能跑起来的性能前提（7000 种 → 命中 500，导出从 7000 降到 500）。

### 5.2 两级过滤

| 级别 | 数据来源 | 字段 | 时机 |
| --- | --- | --- | --- |
| L0 廉价 | 下载器列表 | progress/status、tags、category、save_path、size_bytes、tracker 站点 | 导出前 |
| L1 解析后 | 解析 `.torrent` | `file_count`（单/多文件）、pieces hash 分组 | 导出后 |

### 5.3 过滤器作用在**成员**上，代表从命中成员里选

现有扫描先按 `content_key` 分组成 `source`，代表取 `added_at` 最早的成员。
加上过滤器后必须改成：**先对每个成员做匹配，再在命中成员里分组、选代表**。
否则「只扫 A 下载器 + 标签 `保种`」会因为代表恰好是 B 下载器那个没打标签的种子而被误判。

`cross_seed_source.member_downloaders / torrent_hashes` 就为这件事服务：
分组结果要能回答「这组里有哪几台下载器、哪几个 infohash」，
用于后续派发（多 hash 批量索引）与执行（选可读路径的那个成员）。

### 5.4 落库改为按范围覆盖

`_store_sources(scanned, scope_downloader_ids)`：

- 只删除 **本次扫描范围内**、且本轮没出现的源；范围外的源保持不动（修掉互清的问题）；
- 源的 `downloader_id` 若因代表变化而改变，`status` 保留人工标注；
- 新增源写 `first_seen_at = now`，已有源保留原值。

### 5.5 facets（给前端选标签/分类/目录）

`GET /sources/facets?downloader_ids=a,b` 从扫描结果里聚合：
`tags[]`、`categories[]`、`save_paths[]`（按前缀折叠到二级目录）、`total`。
纯只读、走内存聚合，不碰下载器。

## 6. 批次调度

### 6.1 driver tick 顺序

```
到点计划入队（建 batch） → 推进批次（scan/dispatch/finalize） → 执行子运行 → 手动扫描任务
```

批次阶段放在「执行子运行」之前，保证上轮派发的子运行不会饿死新批次；
`run_limit` / `batch_limit` 各自独立，避免一个 7000 源的批次把队列占满。

### 6.2 批次状态机

```
PENDING ──claim──> SCAN ──> DISPATCH ──(派发完/预算用尽)──> EXECUTE ──(子运行全终态)──> DONE(COMPLETED)
                     │            │                                                    │
                     └─ 扫描失败 ─┴─ 无可匹配源 ─────────────────────────────> FAILED / COMPLETED(SKIPPED)
```

每个 tick 只推进一个阶段的一小步（`batch_dispatch_limit`，默认 50 源/次），
批次可跨多个 tick，但同一个 `idempotency_key` 只会有一个批次。

- `SCAN`：调 `scanner.scan(downloader_ids=task.source_downloader_ids, source_filter=...)`
  → `_store_sources` → 把全部源按过滤器算出 `match/skip(reason)` 写入 `cross_seed_batch_item`
  的 `PENDING` / `SKIPPED`（`no_filter_match`）→ `phase=DISPATCH`；
- `DISPATCH`：按 `cursor` 顺序取 PENDING 的前 50 条 →
  逐条判 `skip_seeded_sites`（`already_seeded`）、`max_adds_per_run` 余量（`add_budget`）、
  `max_name_search_per_run` 余量（`name_budget`，只对索引未命中的源扣）→
  建子 run（`needs_plan=True`, `batch_id`, `allow_name_search`）→ item `DISPATCHED`；
  取完则 `phase=EXECUTE`；
- `EXECUTE`：只看子 run 是否全部终态；还有 PENDING 就回到 `DISPATCH` 继续；
- `DONE`：聚合 `stats`，批次 `COMPLETED`（全 SKIPPED 时 `result=SKIPPED`），
  回写 `task.last_result` / `task_updated`。**不再由单条 run 回写任务结果**。

### 6.3 子运行复用现有链路

`execute_claimed_run(run_id)` 保持不变，只多两件事：

- `_prepare_plan` 里把 `allow_name_search=False` 传给 `build_preview`（跳过名称层，
  只走已知映射 + pieces-hash 索引）；
- 候选终态时 upsert `cross_seed_source_state`。

幂等：批次 `task-run:{task}:{window}`；子运行 `run:{batch_id}:{source_key}`；
ADD 层本来就有 infohash 查重 + journal，重跑安全。

## 7. 增量与预算

### 7.1 增量判定（三层，逐层收敛）

1. **过滤**：不匹配的源不派发（`no_filter_match`）；
2. **已辅种**：`skip_seeded_sites=true` 且 `cross_seed_source_state` 里该源在所有目标站
   都是 `ADDED`/`EXISTS` → 跳过（`already_seeded`）。新增站点时这类源会自动重新进入候选；
3. **新增**：`only_new_since_last_run=true` 时只派发 `first_seen_at > last_batch_finished_at` 的源。

默认 `only_new_since_last_run=false`（IYUU 风格：每轮全量评估，靠 2 收敛），
因为「新加了一个站，历史种子也要补辅」是常规需求；大库想要快就打开它。

### 7.2 站点预算

- **索引优先**：派发切片时先用 `hash_index.lookup(slice_hashes, sites)` 批量命中
  （一批 200 hash，一次 HTTP），命中直接产候选；
- **名称召回限量**：索引未命中的源，只有 `max_name_search_per_run > 0` 才允许走关键词层，
  用完即标 `name_budget`；
- **ADD 限量**：`max_adds_per_run` 到顶后剩余 PENDING 标 `add_budget`，本轮不 ADD；
- 上述预算都是**批次级**，跨 tick 累计，重启后从 `stats` 恢复。

真机量级参考：7169 个做种 → 36 批索引请求（每批 200）≈ 一轮可覆盖全库；
名称召回压到 20 个/轮，一个站按 6 秒/请求算也不会打爆。

## 8. API 契约变更

| 接口 | 变化 |
| --- | --- |
| `POST /tasks` | 请求体换成 scope 字段（`source_downloader_ids` + `source_filters` + 预算）；不再要 `source_*` |
| `PUT /tasks/{id}` | 同上，可改下载器/过滤器（下一批次生效） |
| `GET /tasks` | 响应加 scope 摘要 + `last_batch`（id/result/stats） |
| `POST /tasks/scope-preview` | **新增**：试算过滤器。入参同任务 scope，返回 `total / matched / filtered{reason:n} / samples[20] / scanned_at`；不写下载器、不建 run |
| `POST /tasks/{id}/run` | 返回 `{batch_id, accepted}`（原来返回 `run_id`） |
| `GET /batches` | **新增**：批次列表（`task_id` / `result` / 时间过滤，分页） |
| `GET /batches/{id}` | **新增**：批次详情（stats、skip_reasons、子 run 列表、item 分页） |
| `GET /runs?batch_id=` | 加参数，子运行按批次过滤 |
| `GET /sources/facets` | **新增**：标签/分类/目录候选值 |
| `POST /sources/scan` | body 支持 `downloader_ids`、`source_filter`（可选），仍 202 入队 |
| `POST /preview` / `POST /execute` | 保留（单种子手动辅种 / 临时试辅种），文档标注为「手动入口」 |

破坏性变更集中在 `POST/PUT /tasks` 与 `POST /tasks/{id}/run` 的返回。
需同步：`frontend/openapi.json`（`scripts/export_openapi.py` 生成）、
`frontend/src/api/generated/schema.ts`（`openapi-typescript`）、调用处、契约测试。

新增稳定错误码（`domain/errors.py`）：

- `CROSS_SEED_BATCH_NOT_FOUND`
- `CROSS_SEED_FILTER_INVALID`（过滤器解析/校验失败，400）
- `CROSS_SEED_SCOPE_EMPTY`（下载器或过滤器解析后空集，422）
- `CROSS_SEED_BATCH_BUDGET_EXHAUSTED`（仅用于手动执行时的显式提示，不是失败）

## 9. 前端改造

- **新建/编辑任务弹窗**（`CreatePlanTaskModal.vue` 重写）：
  1. 基本信息：任务名；
  2. 作用域：下载器多选（`/api/v1/downloaders`）→ 选完拉 facets → 过滤器区块
     （标签多选、分类多选、目录 include/exclude 输入、体积区间、站点范围、名称关键词、单/多文件、固定 hash）；
  3. 目标站点多选 + 召回策略；
  4. 预算：单轮最多 ADD、名称召回预算、跳过已辅种、只处理新增；
  5. 调度：手动/cron/间隔 + 补跑策略 + 试运行 + 通知；
  6. **「试算」按钮**：显示 `命中 N / 扫描 M`、被过滤原因 Top5、前 20 条样例（名称/站点/目录/大小）。
- **任务表**（`PlanTaskTable.vue`）：列改为 `任务名 / 下载器 / 过滤摘要(chips) / 目标站 / 周期 / 上次批次结果 / 下次执行`；
  「上次批次结果」显示 `扫描 7169 · 命中 320 · 新增 12`，点击进批次详情。
- **批次视图**（新增 `BatchListDrawer.vue` / `BatchDetailDrawer.vue`）：
  批次列表 → 批次详情（统计卡 + 跳过原因 + 子运行表）→ 复用现有 `RunDetailDrawer`。
- **执行记录**（`ExecutionRecordModal.vue`）：加「批次」列与 `batch_id` 过滤，其余不变。
- **源种子页**（`SourceSeedTable.vue`）：加「来源下载器」「已辅种站点」两列；
  「用此种子创建任务」按钮改为「仅辅种此种子」（直接走 `preview → execute`，不再建任务）。

## 10. 兼容、风险与取舍

| 风险 | 处理 |
| --- | --- |
| SQLite 改表（drop 列 + 加表） | 全部走 `op.batch_alter_table`；迁移前后各跑一次 `scripts/check.py` + 备份 `runtime/dev/config/backups` |
| 全库扫描变慢 | L0 预筛把导出量从「全库」降到「命中集」；`max_export` 预算仍在，按下载器独立计 |
| 一次建几千条 run | 批次按 `batch_dispatch_limit` 切片派发，run 表不膨胀；`cross_seed_batch_item` 按任务保留最近 10 批 |
| 站点被关小黑屋 | 名称召回批次级预算 + 现有 `cross_seed_index` 限流；索引优先意味着绝大多数源只走一次批量接口 |
| 多下载器路径不一致 | 子运行仍 ADD 回**该源所在下载器**，路径映射用其自身 binding，不做跨机转换（主辅分离见 §12） |
| 任务不再有「单一结果」 | `task.last_result` 改为批次聚合结果；`_sync_task_result` 从 run 级改为 batch 级 |
| 旧任务语义变化 | 迁移把旧任务转成「该下载器 + 单 hash 白名单」，行为等价，可一键清空白名单恢复全库 |

## 11. 分阶段实施与验收

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| **P0 领域+数据** | `cross_seed_filter.py` 纯函数、模型改造、`0075` 迁移、错误码 | 过滤器单测（路径前缀/排除优先/标签 ANY-NONE/体积边界/类型）+ 迁移在 dev 库跑通且旧任务可读 |
| **P1 扫描范围化** | `scan(downloader_ids, filter)`、L0 预筛、按范围覆盖写、`member_downloaders`、facets 接口 | 单测：范围外源不被清空、L0 过滤后导出次数下降、member 级过滤选代表正确；API：facets |
| **P2 批次调度** | batch / batch_item 表、入队改造、driver 阶段、聚合与 `last_result` | 单测：单窗口仅一个批次、断点续派、预算耗尽收敛、无可匹配源=SKIPPED；集成：一次任务产出 N 条 run |
| **P3 API+前端** | 契约变更、openapi/类型重生成、新建弹窗重写、批次视图 | `scripts/check.py` 全绿（含 OpenAPI 快照一致性）、前端门禁脚本、真实浏览器点一遍新建→试算→立即执行→批次详情 |
| **P4 增量+预算** | `source_state` 账本、`already_seeded`/`name_budget` 收敛、`only_new` | 单测：二次运行不重复 ADD、新站自动回补、预算跨 tick 累计 |
| **P5 文档** | 重写 `cross-seeding.md`、补「作用域任务」章节、RELEASE_NOTES | 文档与实现一致（含稳定错误码表） |

P4 可与 P2 并行（账本表在 P0 一起建，P4 只接逻辑）。

## 12. 待拍板

1. **过滤器里的「类型」指什么？** 我的方案里拆成两个：`categories`（下载器分类，qB category / TR 目录）
   与 `torrent_types`（单文件/多文件）。如果你指的是「影视/音乐/软件」这类，需要另加一层内容类型识别（依赖文件名解析）。
2. **旧任务迁移**：按 §3.7 转成「单 hash 白名单」，还是直接置为 `PAUSED` 让用户重建？（我倾向前者，不丢数据）
3. **默认行为**：`only_new_since_last_run` 默认关（每轮全量评估、靠账本去重，IYUU 风格）还是默认开（只跑新增，省站点请求）？
4. **主辅分离**（IYUU 的 `master`）是否要一起做：扫描 A/B 机的种子，统一 ADD 到 C 保种机。
   当前实现是「ADD 回源所在下载器」，做这个要额外解决跨机路径映射（`path_mappings` 反查），建议放 P6 单独一期。
5. **单种子手动辅种**入口是否保留（预览 → 执行）。保留成本很低，我建议留作调试与应急。
6. **预算默认值**：`max_adds_per_run=50`、`max_name_search_per_run=20` 是否合适（按你现在 7169 个做种的量级）。
