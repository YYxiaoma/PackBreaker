# 跨站辅种任务

本文件说明「任务中心 / 辅种任务」的语义、召回分层、内容验证门与外部写安全链。源码入口：

- `backend/app/domain/cross_seeding.py`
- `backend/app/domain/cross_seed_filter.py`（作用域过滤器，纯领域规则）
- `backend/app/application/cross_seeding.py`
- `backend/app/application/cross_seeding_sources.py`
- `backend/app/application/cross_seeding_matching.py`
- `backend/app/application/cross_seeding_execution.py`
- `backend/app/api/cross_seeding.py`
- `frontend/src/components/CrossSeedingPanel.vue`

## 1. 语义

一条辅种任务表达的是：**A 站已经在种 X，去 B 站找到内容相同的 X，复用本地同一份文件给 B 站做种。**

因此它与数据拆包的边界是固定的：

| | 数据拆包 | 跨站辅种 |
| --- | --- | --- |
| 起点 | 下载器任务 / 本地大包 | 下载器里已完成并做种中的种子 |
| 中间 | 影片发现、候选审核、物化 | 三层召回、内容指纹比对 |
| 物化 | Hardlink / COPY | **不做**，直接复用原路径 |
| 终点 | 物化产物加入下载器做种 | 原内容根加入下载器做种 |

辅种不复制、不硬链、不改动源 inode；源媒体始终只读。

### 1.1 计划任务 = 作用域（下载器 + 过滤条件）

计划任务**不绑定单个种子**，而是绑定「扫哪些下载器 + 哪些种子（过滤条件）+
目标站点 + 预算」，对齐 IYUUPlus 的辅种任务语义：「指定扫描下载器，对下载器中
所有种子/新增种子进行辅种」。每轮执行时动态枚举源种子，新加入下载器的种子自动纳入。

```
计划任务 (cross_seed_task)
  source_downloader_ids / source_filters / target_sites / 预算 / 调度
        │  到点或手动触发
        ▼
批次 (cross_seed_batch) ── 一个调度窗口一条，窗口唯一索引建在这里
  phase: SCAN → DISPATCH → EXECUTE → DONE
        │  扫描 → 过滤 → 按预算逐片派发
        ▼
逐源运行 (cross_seed_run, batch_id 归属批次) ── 仍然是一个源种子一次执行
  三层召回 → Piece 验证 → journal → ADD → 对账
```

- **批次**：持有窗口、进度、聚合统计（`stats`）与跳过原因（`skip_reasons`）、
  断点游标 `cursor`；失败/重试以批次为观测单位。
- **子运行**：完全复用原有的逐源召回、验证、journal 与对账链路，只多了
  `batch_id` 与 `allow_name_search` 两个字段。
- **单种子手动辅种**（`POST /preview` → `POST /execute`）保留为即时执行入口，
  用于临时补一个种子或调试，不建任务、不建批次。

窗口补跑、幂等键与 `SINGLE/PER_WINDOW/NONE` 策略全部保留，只是从「一条运行代表
一个窗口」变为「一条批次代表一个窗口」，幂等键仍为 `task-window:{task}:{window}`。

### 1.2 过滤器

`source_filters` 一个 JSON，前后端共用同一语义，**判定只在后端**：

```json
{
  "tags":        { "mode": "ANY|ALL|NONE", "values": ["保种"] },
  "categories":  { "mode": "INCLUDE|EXCLUDE", "values": ["电影"] },
  "paths":       { "include": ["/downloads/movie"], "exclude": ["/downloads/tmp"] },
  "sites":       { "mode": "INCLUDE|EXCLUDE", "values": ["hdtime"] },
  "names":       { "include": ["2160p"], "exclude": ["sample"] },
  "sizes":       { "min_bytes": 0, "max_bytes": null },
  "hashes":      []
}
```

- 字段缺省或空数组 = 不限；多字段之间是 **AND**；
- `categories` 就是**下载器分类**（qB category / TR 目录），不是影视类型识别；
- `paths` 前缀匹配：分隔符归一、尾斜杠去掉、大小写不改；命中按路径段边界
  （`/downloads/movie` 不会命中 `/downloads/movieX`），`exclude` 优先于 `include`；
- `sites` 是源种子归属站点；`sites` 为 INCLUDE 且站点识别不出时判不匹配；
- `tags` 大小写不敏感；`names` 大小写不敏感子串，include 任一命中、exclude 命中即排除；
- `hashes` 非空表示只允许这些 infohash（调试或「只辅种这几个」）。

**过滤器作用在成员上**：同一内容可能同时存在于多台下载器，只有一台打了目标标签。
扫描器因此先对每个种子成员做匹配、再在命中成员里按内容键分组选代表；否则代表
恰好是另一台时会把整组误判掉。源表用 `member_downloaders` / `torrent_hashes`
记录整组分布。

**两级过滤时机**：L0 全部来自下载器列表字段，在导出 `.torrent` **之前**筛掉，
把导出预算从「全库」压到「命中集」；解析后不再有额外过滤（`file_count` 维度已去掉）。

### 1.3 增量与预算

- **首次全量、后续只跑新增**（`only_new_since_last_run` 默认开）：任务从未有成功
  批次时全量；之后只派发 `first_seen_at` 晚于上一次成功批次 `finished_at` 的源。
  其余命中源在批次明细里记 `NOT_NEW`。试运行批次不推进这个基线 —— 否则先试运行
  再关掉试运行，第一批正式执行会全部被判 `NOT_NEW` 而空转；被预算挤掉的源走上面
  的补跑标记重新纳入。
- **已辅种账本** `cross_seed_source_state`（source_key × target_site）：执行收尾时
  按候选终态 upsert（ADDED / EXISTS / FAILED）。`skip_seeded_sites` 开启时，该源在
  所有目标站都 ADDED/EXISTS 就跳过（记 `ALREADY_SEEDED`）；任务新增站点后，该源在
  新站没有记录，自动重新进入候选。
- **批次级预算**（跨 tick 累计）：
  - `max_sources_per_run`（默认 2000，0=不限）：单批最多派发多少源，超出记 `SOURCE_BUDGET`；
  - `max_adds_per_run`（默认 50）：单批 ADD 名额，已派发未收尾的源也占名额，
    超出记 `ADD_BUDGET`；
  - `max_name_search_per_run`（默认 20）：批次内允许走名称召回层的源数，预算用尽
    的子运行 `allow_name_search=False`，只走已知映射 + pieces-hash 索引，不搜站。
- **索引优先**：索引层（IYUU 批量接口）一批 200 hash，7000 个做种约 36 次请求即可
  覆盖全库；绝大多数源只走一次批量查询，不触发关键词搜索。
- **没真正评估掉的源会补跑**：以下两类运行收尾时会在 `cross_seed_source.deferred_at`
  打标，下一批即使开着「只跑新增」也会把它重新纳入（不受 `NOT_NEW` 限制），拿到名称
  召回名额即清除标记：
  - 名称召回被批次预算拒掉且无候选（`allow_name_search=False` + `CROSS_SEED_NO_CANDIDATE`，
    且任务 `max_name_search_per_run > 0`；预算本来就是 0 的任务不登记，避免每批都把这些
    源按「仅索引」重派一遍）；
  - 运行因站点不可用失败（`CROSS_SEED_SITE_UNAVAILABLE`）：取种超时、索引命中指向的
    种子已被站点删除等，属于环境问题而非源本身的问题；
  - 本批因 `max_adds_per_run` / `max_sources_per_run` 预算被跳过（`ADD_BUDGET` /
    `SOURCE_BUDGET`）：这些源根本没被评估过，不登记补跑的话，下一批按
    `first_seen_at <= 上次成功批次 finished_at` 会被判 `NOT_NEW` 永久跳过。
- **索引陈旧命中会失效并回退关键词搜索**：执行前取种时站点若返回 `SITE_NOT_FOUND` /
  `SITE_INVALID_RESPONSE`（详情页无下载链接、响应不是 bencode），把
  `cross_seed_hash_hit` 里这条命中标成 `SITE_DELETED`（沿用已有 TTL）。下一批该站不再被
  索引「覆盖」，`_skip_keyword_on_hit` 不再跳过它，自动回退到关键词召回。取种超时
  （`SITE_TIMEOUT`）不标失效，只靠上面的补跑标记重试。
- **通知**：任务 `notify` 打开且批次非试运行、结果为 `SUCCESS` / `EXISTS` / `FAILED`
  时，投递产品事件 `CROSS_SEED_BATCH_RESULT`（标题「跨站辅种批次结束」，正文带任务名）；
  `SKIPPED` 与试运行不打扰。
- **作用域校验**：创建/更新任务与试算时校验 `source_downloader_ids` 指向存在的下载器、
  `target_sites` 属于已启用站点；拼错或已删除直接 422（`CROSS_SEED_PLAN_INVALID`），
  避免任务建好却扫出 0 个源的静默失败。

## 2. 三层召回

召回只负责找候选，不负责批准加种。

1. **已知映射**：读 `UnpackTemplateMatchAcceptance` 中人工确认过的「内容 → 站点种子」关系，命中即直接进入验证，省掉站点搜索。
2. **pieces-hash**：解析候选 `.torrent`，比较 `sha1(info.pieces)`（v2 比较 Merkle root）。相等只作强预筛，仍要过 Piece 验证。
3. **名称召回**：复用拆包的 `parse_media_name` + `build_unpack_search_queries`，按站点能力搜索、取种，产出候选与证据。

三层的产出落在同一张候选表，`strategy` 字段记录命中方式，`confidence` 只用于排序。

`recall_strategy` 决定实际走过的层，顺序由领域函数 `recall_order()` 唯一定义：

| 策略 | 召回层顺序 | 是否下载候选种子 |
| --- | --- | --- |
| `AUTO`（默认） | 已知映射 → pieces-hash → 名称 | 是 |
| `PIECES_FIRST` | pieces-hash → 名称（不复用历史映射） | 是 |
| `NAME_ONLY` | 名称 | 否，只保留名称证据 |

预览响应返回 `layers`，即本次实际使用的召回层，便于核对策略是否生效。

为控制站点请求量：单站内多个查询命中的同一候选只打分一次；打分用
`assess_unpack_candidate()` 排除硬冲突后按分数排序，**只给排名靠前的少数候选取种**
（默认每站最多 2 个），其余保留名称证据。已知映射不再用完整种子名去搜
`json.dumps(snapshot)`，改为比对 acceptance 自身的归一化名称与源文件大小：
两者都命中为 `HIGH`，仅大小命中为 `MEDIUM`，仅名称命中为 `LOW`。

分组去重规则：源种子先按内容键（pieces hash / Merkle root / 总体积 / 文件签名）归并，同一内容只保留一个代表种子，避免同一份文件在多个站点重复搜站。

执行前取种失败（候选没有 info_hash、需要现场取种验证）时，拒绝原因带站点适配器的
稳定错误码与脱敏消息，例如 `取种失败：SITE_AUTH_FAILED：NexusPHP Cookie 无效或会话已失效`，
而不是只剩异常类名；非 `SiteAdapterError` 的异常仍只暴露类型名，避免把第三方响应原文带进 UI。
M-Team 的下载地址偶发返回 JSON 错误页（限流/登录失效），适配器校验响应必须以 bencode
字典开头，否则判 `SITE_INVALID_RESPONSE` 并把 JSON 里的 `message` 摘要带出（限长 80 字）。

## 3. 统一验证门

所有候选在执行前都要经过同一条只读验证链：

1. 取候选 `.torrent` 并解析；解析失败直接拒绝，不做名称放行。
2. 在源内容根上做文件映射（`auto_map_files`），随后按种子类型执行
   `verify_v1_pieces` / `verify_v2_files` / `verify_hybrid`。
3. 结论等级必须属于 `EVIDENCE_VERIFIED_LEVELS`（逐片全量或确定性抽样），
   `CLIENT_CHECK_REQUIRED` / `BLOCKED` 一律拒绝。

验证只能读源文件，任何映射失败、读取失败、快照变化都视为不可验证并拒绝该候选。

## 4. 外部写安全链

验证通过后按固定顺序写入：

1. **查重**：用候选 infohash 查询目标下载器，已存在只记 `EXISTS`，不重复 ADD。
2. **journal intent**：写 `cross_seed_operation_journal`，状态 `INTENT_RECORDED`，
   记录目标下载器、保存路径、infohash、文件签名、验证等级与 `skip_checking=False`。
3. **暂停 ADD**：qB / TR 都以暂停状态创建任务，打 `packbreaker-crossseed` 标签。
4. **回读观测**：读下载器任务状态；观测到任务则记 `APPLIED`，否则记 `RECONCILE_REQUIRED`。
   回读按 0.2/0.4/0.8/1.6/3.2/3.2 秒指数退避（合计约 9 秒），接口抖动会继续重试，
   不再用 1 秒窗口把慢下载器误判成「回读不到」。

源种子路径必须存在：只有 `save_path` 本身已指向内容目录/文件时才直接使用它，
否则拼上种子名；两者都不存在直接以 `CROSS_SEED_SOURCE_MISSING` 拒绝，
绝不退回扫描整个下载目录。
5. **启动做种**：qB 直接启动；Transmission 先 `verify_torrent` 再启动。
6. **对账**：`POST /runs/{id}/reconcile` 只回读状态来收敛 journal，不重发 ADD；
   收敛后重算运行结果，避免记录永久停在「待对账」。

默认 `skip_checking=False`：即使本地已完成 Piece 验证，也不默认跳过客户端校验。

## 5. 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/v1/cross-seeding/summary` | 统计卡片 |
| GET | `/api/v1/cross-seeding/sources` | 源种子列表 |
| POST | `/api/v1/cross-seeding/sources/scan` | 扫描源种子（入队，202 + `scan_id`；body 可带 `downloader_ids`） |
| GET | `/api/v1/cross-seeding/sources/scan/{id}` | 扫描进度（前端轮询用） |
| GET/POST | `/api/v1/cross-seeding/tasks` | 计划任务列表 / 新建（作用域字段：下载器集合、过滤器、预算） |
| PUT | `/api/v1/cross-seeding/tasks/{id}` | 编辑（`If-Match` 版本） |
| DELETE | `/api/v1/cross-seeding/tasks/{id}` | 删除任务定义（`If-Match`；批次与历史记录保留） |
| POST | `/api/v1/cross-seeding/tasks/scope-preview` | 按作用域**试算**：命中数 / 过滤原因 / 前 20 条样例（只读） |
| POST | `/api/v1/cross-seeding/tasks/{id}/run` | 立即执行（入队一条批次，202 + `batch_id`） |
| GET | `/api/v1/cross-seeding/batches` | 批次列表（可按 `task_id` / `result` 过滤） |
| GET | `/api/v1/cross-seeding/batches/{id}` | 批次详情（统计、跳过原因、子运行、源处置明细） |
| GET | `/api/v1/cross-seeding/sources/facets` | 过滤条件候选值：标签 / 分类 / 目录（读下载器列表，只读） |
| POST | `/api/v1/cross-seeding/preview` | 单种子手动辅种：生成候选与 `plan_digest` |
| POST | `/api/v1/cross-seeding/execute` | 按 `plan_digest` 执行 / 试运行（执行类 202 入队） |
| GET | `/api/v1/cross-seeding/runs` | 执行记录（可按 `task_id` / `batch_id` 过滤） |
| GET | `/api/v1/cross-seeding/runs/{id}` | 单条执行记录详情（前端轮询用） |
| POST | `/api/v1/cross-seeding/runs/{id}/retry` | 重试失败候选（202 入队） |
| POST | `/api/v1/cross-seeding/runs/{id}/reconcile` | 对账 |

稳定错误码见 `backend/app/domain/errors.py` 的 `CROSS_SEED_*`。

## 6. 执行模型：入队 + 后台 driver

执行类接口（手动执行、计划任务立即执行、失败重试）**不同步跑执行链**，只做两件事：

1. 落一条 `cross_seed_run`（`status=RUNNING`、`finished_at=NULL`、`claimed_at=NULL`），
   候选此时可能还没生成（`needs_plan=True`）；
2. 立即返回 `202 {run_id, status: "RUNNING"}`。

`CrossSeedDriver` 每隔 `cross_seed_driver_interval_seconds` 扫一次队列：

- 取 `status=RUNNING AND finished_at IS NULL AND (claimed_at IS NULL OR claimed_at < now - stale)`；
- `claim_run` 在 `BEGIN IMMEDIATE` 里读判并写 `claimed_at`，保证只有一个 worker 认领；
- `needs_plan` 为真时先按任务配置跑一次三层召回，把候选写进本次运行，再走统一执行链；
- 单条运行异常只记录并跳过，运行保持未收尾，认领超时后重新推进
  （候选级 journal 与 infohash 查重保证重跑不会重复 ADD）。

每轮 tick 的顺序固定为 **计划入队 → 执行运行记录 → 扫描源种子**：用户手点的
立即执行不会被一次慢扫描挡在后面。

这样 202 的语义名副其实：前端不会再因为几十 GB 的 Piece 校验超时，
也就不会出现「前端报失败、后端已 ADD 成功」的重复点击。前端用
`waitForCrossSeedRun` 轮询 `GET /runs/{id}` 到终态，超时只提示「仍在后台执行」。

幂等键：手动执行 `execute:{plan_digest}`；计划任务 `task-run:{task_id}:{YYYYMMDDHHmm}`；
重试 `retry:{run_id}:{YYYYMMDDHHmm}`。同一分钟内重复点击会合并到同一条记录。

`plan_digest` 覆盖整份预览语义：源键、目标站点集合、召回策略、试运行标记与候选身份
（站点 / 远程 id / infohash），执行阶段不允许翻转 `dry_run`，否则返回
`CROSS_SEED_PLAN_INVALID`。预览候选 id 是 `site:torrent_id`，执行记录用数据库 uuid，
后者同时暴露 `preview_id` 供前端把两者对上。

删除计划任务需要 `If-Match`：只删任务定义，历史执行记录保留且 `task_id` 置空；
已入队的执行带着自己的上下文继续收敛，不会在 ADD 中途被删除操作掐断。

### 定时触发

计划任务的 `next_run_at` 在写库时就固化（`POST`/`PUT` 时按 `schedule_mode` 计算，
时区取 `PACKBREAKER_TIMEZONE`），driver 每轮取 `status=ENABLED AND next_run_at <= now`：

- 入队后立即把 `next_run_at` 推到下一个窗口，并更新 `last_run_at`；
- 入队用的幂等键与「立即执行」相同（分钟桶），手动点一次之后同一分钟的定时触发会合并；
- 手动执行也会吃掉当前窗口，避免刚点完又被 cron 触发一次；
- 改名字等与调度无关的字段不会重排；暂停时 `next_run_at` 置空，重新启用时按当前时间重排；
- 单条计划失败（例如站点服务不可用）只记录并跳过，不影响同轮其它任务。

### 扫描任务

`POST /sources/scan` 只落一条 `cross_seed_scan_job`（`PENDING`）并返回 202，
driver 认领后执行扫描，把 `scanned / added / removed`、成功或失败写回同一行。
已有排队或执行中的扫描时复用同一条记录，避免连点；扫描失败会收敛为 `FAILED`
并带上 `error_code`，不会永远停在 `RUNNING`。

## 7. 数据库

迁移 `0075_cross_seed_scope`（计划任务换作用域字段、删旧单源列，新增
`cross_seed_batch` / `cross_seed_batch_item` / `cross_seed_source_state`，窗口唯一
索引从 run 移到 batch，`cross_seed_source` 加 `first_seen_at` / `member_downloaders`
/ `torrent_hashes`）。该功能此前未发布，升级时直接清空旧任务、不做回填。

早期迁移：`0068_cross_seeding`（计划任务、执行记录、候选）与
`0069_cross_seed_journal`（外部写 journal）、
`0070_cross_seed_source_queue`（源种子落库 + 执行队列字段）、
`0071_cross_seed_scan_job`（扫描任务队列）。

`cross_seed_source` 让扫描结果跨进程可见：此前源列表只在内存，重启后列表、
预览与「重试」全部失效。整表以内容键为主键覆盖写，人工标注的
`IGNORED` / `SELECTED` 状态在重扫后保留，已从下载器移除的源会被删除。

`cross_seed_operation_journal` 与拆包的 `operation_journal` 分表：后者 `task_id`
有 `unpack_task` 外键，辅种没有拆包任务，不能复用。

## 8. 当前边界

- **批次会跨多个 tick 推进**：driver 每轮把批次往前推一步（扫描 / 派发一片 /
  检查收尾），派发每片默认 100 个源（`CrossSeedService.dispatch_limit`）；批次推进
  结束即释放认领，下一轮继续。
- **执行链抛异常会把运行收敛为 `CROSS_SEED_EXECUTION_FAILED`**：批次在等子运行
  收尾，留一条永远 RUNNING 的记录会把整个批次卡死；失败运行仍可手动重试。
- **主辅分离**（IYUU 的 `master`：扫 A/B 机、统一 ADD 到 C 保种机）尚未实现，
  当前子运行仍 ADD 回源所在下载器，跨机路径映射留待单独一期。
- **删除任务会终止其未完成批次**：批次的作用域（下载器、过滤器、预算）存在任务上，
  任务被删后批次以 `CROSS_SEED_TASK_NOT_FOUND` 收敛；已完成批次与运行记录保留，
  `task_id` 由外键置空。已派发出去的子运行仍会跑完（它们带着自己的源与候选上下文）。
- 过滤器里的「类型」= 下载器分类（`categories`）；「单文件/多文件」维度未纳入。
- 名称召回预算用尽的源不会被记成失败：它们照常派发，只是不带名称层，结果可能是
  `SKIPPED`（无候选）；下一次「全量」批次仍会重新评估它们。
- 没有全局「一键自动批准」开关：是否自动写下载器由每个任务的 `dry_run` 决定。
  统计卡与设置里的 `auto_approved` 是**派生值** —— 存在「启用中 + 定时 + 非试运行」
  的任务时为 `true`，避免页面显示「关闭」而实际到点会 ADD。
- 定时触发只按 `next_run_at` 补当前窗口，不做「停机期间错过的全部补跑」；
  停机跨越多个窗口时只补最近一次。
- 站点 `pieces-hash` 接口目前通过候选 `.torrent` 本地比对实现；站点侧批量接口仍是后续能力。
- **Transmission 4.1 的导出限制与回读方案**：RPC 字段改为 `torrent_file`，但返回的是守护进程
  容器内的 `.torrent` **路径**（旧字段 `torrentFile` 不再返回内容）。配置
  `PACKBREAKER_TRANSMISSION_TORRENT_DIR=<宿主侧可读的 TR config/torrents>`（挂载或镜像）后，
  适配器按「容器路径的文件名」在本地目录里回读种子，`pieces-hash` 层随之恢复；该目录未配置或
  文件缺失时仍以 `DOWNLOADER_EXPORT_UNSUPPORTED` 收敛，扫描器停止本轮后续导出并降级为名称召回。
  本地读盘不消耗网络导出预算（`_DEFAULT_MAX_EXPORT = 200`），改由 `_MAX_LOCAL_EXPORT = 20000`
  兜底，且预算按下载器独立计算，避免一个几千种的下载器把预算吃光。
- 扫描器同时认 qB 的文本做种状态与 Transmission RPC 数字码 `5`/`6`；最初只认文本状态，
  真机联调时 TR 上 7169 个已完成种子被整批漏扫，已修。
- **pieces-first 召回的取种预算**：站点搜索按热度排序，同款种子常常排在 3 条之外，所以整页
  （50–100 条）参与打分，但只对「体积与源一致」的候选花取种预算（每站 2 个）。体积容差留 1%
  （不少于 1 KiB），因为部分站点返回的是 GB 取整值（例如 4.2 GiB）。真机验证中《回魂夜》
  正是靠这条规则在 Pt 站命中 `exact_pieces=true` 的同款，完成一次真实 ADD：journal `APPLIED`、
  下载器标签 `packbreaker-crossseed`、回读确认已启动做种。
- IYUU 等外部辅种服务不在本期范围；若接入须作为显式 opt-in 的可选召回源，并内建限流与凭证隔离。
- 试运行（dry-run）只写执行记录与候选证据，不产生任何下载器写操作。
