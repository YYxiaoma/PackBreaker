# 跨站辅种任务

本文件说明「任务中心 / 辅种任务」的语义、召回分层、内容验证门与外部写安全链。源码入口：

- `backend/app/domain/cross_seeding.py`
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
| POST | `/api/v1/cross-seeding/sources/scan` | 扫描源种子（入队，202 + `scan_id`） |
| GET | `/api/v1/cross-seeding/sources/scan/{id}` | 扫描进度（前端轮询用） |
| GET/POST | `/api/v1/cross-seeding/tasks` | 计划任务列表 / 新建 |
| PUT | `/api/v1/cross-seeding/tasks/{id}` | 编辑（`If-Match` 版本） |
| DELETE | `/api/v1/cross-seeding/tasks/{id}` | 删除任务定义（`If-Match`；历史记录保留） |
| POST | `/api/v1/cross-seeding/tasks/{id}/run` | 立即执行（入队，202 + `run_id`） |
| POST | `/api/v1/cross-seeding/preview` | 生成候选与 `plan_digest` |
| POST | `/api/v1/cross-seeding/execute` | 按 `plan_digest` 执行 / 试运行（执行类 202 入队） |
| GET | `/api/v1/cross-seeding/runs` | 执行记录（可按 `task_id` 过滤） |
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

迁移 `0068_cross_seeding`（计划任务、执行记录、候选）与
`0069_cross_seed_journal`（外部写 journal）、
`0070_cross_seed_source_queue`（源种子落库 + 执行队列字段）、
`0071_cross_seed_scan_job`（扫描任务队列）。

`cross_seed_source` 让扫描结果跨进程可见：此前源列表只在内存，重启后列表、
预览与「重试」全部失效。整表以内容键为主键覆盖写，人工标注的
`IGNORED` / `SELECTED` 状态在重扫后保留，已从下载器移除的源会被删除。

`cross_seed_operation_journal` 与拆包的 `operation_journal` 分表：后者 `task_id`
有 `unpack_task` 外键，辅种没有拆包任务，不能复用。

## 8. 当前边界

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
