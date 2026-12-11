# 跨站辅种 · 下一阶段设计方案（待确认）

- 日期：2026-12-03
- 范围：A. 停机多窗口补跑策略；B. IYUU / 站点侧 pieces-hash 批量接口
- 状态：**已实施（2026-12-03）**；A 部分全量落地，B 部分 M1/M2 落地、站点侧 provider 留接口
- 前置：QB 目标真实 ADD 已于本日验证通过（隔离库 + 去 tracker 源副本，pterclub 命中、journal `APPLIED`、测试数据已清理）

---

## A. 停机多窗口补跑策略

### A1. 现状与问题

当前调度是「单点下一次时间」：

- `cross_seed_task.next_run_at` 只保存一个时间点；
- driver 每 5s `list_due_task_ids()`，到点后 `enqueue_scheduled_task(now)`；
- 入队后 `next_run_at = next_schedule_at(after=now)`（`backend/app/application/cross_seeding.py:907`）。

因此进程停机跨过的窗口全部被折叠：

| 场景 | 现在 | 期望 |
|---|---|---|
| 每 30 分钟任务，停机 3 小时 | 重启后补 1 次 | 按策略补 N 次（有上限） |
| 每天 02:00 任务，停机 2 天 | 重启后补 1 次 | 至少补最近 1 次，并显示漏了几天 |
| 重启瞬间多个任务同时到点 | 同 tick 一起入队 | 有全局补跑上限，避免站点查询风暴 |

### A2. 目标与非目标

目标：

1. 停机后能识别「漏掉的窗口」，并按配置补跑；
2. 补跑严格幂等，重启/双 driver 不会重复；
3. 有上限（每任务、每 tick、回看时长），不产生站点查询风暴；
4. 可观测：任务与运行记录能看出「补了几个窗口、丢弃了几个」。

非目标：

- 不做跨任务优先级队列重排（沿用现有串行 driver）；
- 不补跑 `MANUAL` 任务；
- 不改变「一次运行只处理一个源种子」的现有执行模型。

### A3. 数据模型（迁移 0072）

`cross_seed_task` 新增：

| 列 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `catch_up_mode` | TEXT | `SINGLE` | `NONE` / `SINGLE` / `PER_WINDOW` |
| `catch_up_max_windows` | INT | 6 | 单次最多补几个窗口（1–72） |
| `catch_up_lookback_minutes` | INT | 1440 | 只回看最近多久（60–10080） |
| `last_window_at` | DATETIME NULL | NULL | 已消费到的窗口时间（UTC） |
| `last_catch_up` | JSON NULL | NULL | 最近一次补跑摘要：`{missed, enqueued, dropped, at}` |

`cross_seed_run` 新增：

| 列 | 类型 | 说明 |
|---|---|---|
| `trigger_kind` | TEXT | `MANUAL` / `SCHEDULE` / `CATCH_UP` / `RETRY` |
| `schedule_window_start` | DATETIME NULL | 本条运行代表的第一个窗口 |
| `schedule_window_end` | DATETIME NULL | 本条运行代表的最后一个窗口 |
| `catch_up_windows` | INT | 本条运行合并了几个窗口（1 表示正常触发） |

索引：

```sql
CREATE UNIQUE INDEX uq_cross_seed_run_window
  ON cross_seed_run (task_id, schedule_window_start)
  WHERE schedule_window_start IS NOT NULL;
```

迁移回填：`last_window_at = next_run_at`（避免升级后把升级前的停机当成漏跑回溯补）。

### A4. 算法

每个 tick 对每个到点任务：

```text
now = utc_now()
anchor = task.last_window_at or task.next_run_at or now
if anchor > now: return                      # 时钟回拨，忽略未来锚点

windows = []
cursor = anchor
while cursor <= now and len(windows) <= max_windows:
    if cursor < now - lookback: dropped += 1  # 太老，跳过但记账
    else: windows.append(cursor)
    cursor = next_schedule_at(mode, after=cursor, ...)

if not windows: return

if mode == SINGLE:
    enqueue 1 run(window_start=windows[0], window_end=windows[-1],
                  catch_up_windows=len(windows), trigger_kind=CATCH_UP)
elif mode == PER_WINDOW:
    for w in windows[:per_tick_remaining]:
        enqueue 1 run(window_start=w, window_end=w, catch_up_windows=1)

last_window_at = 最后一个「已入队或已丢弃」的窗口
next_run_at    = next_schedule_at(after=now)
last_catch_up  = {missed, enqueued, dropped, at: now}
```

关键约束：

1. **幂等**：窗口级唯一索引 + `idempotency_key = task-window:{task_id}:{window_start_iso}`；重启后重复计算会撞唯一键，不重复建 run。
2. **背压**：新增全局配置 `cross_seed_catch_up_limit`（默认 4 条/tick）。`PER_WINDOW` 未入队的窗口**不推进** `last_window_at`，下个 tick 继续，避免一次爆发。
3. **手动执行**：`run_task_now` 仍吃掉当前窗口，同时把 `last_window_at` 推进到该窗口，防止紧接着又补一次。
4. **暂停/改期**：暂停清空 `next_run_at` 与 `last_window_at`；恢复时从 `now` 重新起算，不补暂停期间的窗口。
5. **时区/DST**：窗口统一转 UTC instant 比较并按 instant 去重；本地时间重复（DST 回拨）只保留一个。
6. **cron 永不命中**：沿用现有 `_pause_unschedulable`，补跑逻辑不再重复处理。

### A5. 行为矩阵

以「每 30 分钟、停机 2.5 小时（5 个窗口）、`catch_up_max_windows=3`」为例：

| 模式 | 结果 |
|---|---|
| `NONE` | 1 条 `SCHEDULE` run（现有行为） |
| `SINGLE` | 1 条 `CATCH_UP` run，`catch_up_windows=3`，`window_start/end` 覆盖 3 个窗口；`last_catch_up.dropped=2` |
| `PER_WINDOW` | 本 tick 入队 min(3, 全局余量) 条，剩余下个 tick 继续；每条 `catch_up_windows=1` |

### A6. 接口与前端

- `POST/PUT /api/v1/cross-seeding/tasks` 增加三个字段；OpenAPI → 生成类型 → 前端表单同步。
- 任务列表：有补跑时显示「补跑 N」徽标；任务详情显示 `last_catch_up`。
- 运行列表：`trigger_kind` 筛选；运行详情显示窗口范围（如「补跑 02:00–03:30，共 3 个窗口」）。
- 全局默认：设置页增加「默认补跑策略 / 每任务最多补几个窗口 / 回看时长」。

### A7. 配置

| 配置 | 默认 | 说明 |
|---|---|---|
| `cross_seed_catch_up_limit` | 4 | 每 tick 全局最多入队补跑条数 |
| `cross_seed_default_catch_up_mode` | `SINGLE` | 新任务默认策略 |

### A8. 测试计划

1. 30 分钟任务停机 5 窗口，`SINGLE` 只建 1 条且 `catch_up_windows=3`；
2. `PER_WINDOW` + 全局上限 2：本 tick 2 条，下 tick 继续，不丢窗口；
3. 重启两次：唯一索引保证不重复；
4. `NONE` 保持现状；
5. 手动执行后同窗口不再补；
6. 暂停→恢复不补暂停期；
7. 回看之外的窗口记 `dropped`，不无限回溯；
8. DST 回拨只产生一条；
9. 迁移回填不触发历史补跑。

### A9. 风险

- **补跑风暴**：全局每 tick 上限 + driver 串行 + 站点限速三重保护；默认 `SINGLE` 而不是 `PER_WINDOW`。
- **升级回溯**：迁移回填 `last_window_at`，避免升级瞬间补一堆历史窗口。
- **语义膨胀**：`PER_WINDOW` 会重复做站点召回，成本高；默认关闭，仅在需要「每个窗口都要有记录」时开启。

### A10. 工作量

后端 1.5d（模型/迁移/算法/接口）、前端 0.5d、测试 0.5d。

---

## B. IYUU / 站点侧 pieces-hash 批量接口

### B1. 现状

- 每个任务对每个目标站做**关键词搜索**：`build_preview` → `_search_site` → 按名称/体积筛 → 取前 N 个种子 → Piece 校验（`cross_seeding_matching.py`）。
- 源侧已有可靠指纹：`cross_seed_source.fingerprint.pieces_hash`（v1）/ `v2_merkle_root`。
- 问题：m-team 单次关键词搜索数十秒到数分钟；1000+ 源无法逐条搜索；名称召回命中率低（本次联调大量候选是不同压制版本）。

### B2. 外部接口事实（已核对官方文档）

**IYUU（token 方式，已按官方文档与真实接口校正）**

- `POST https://2025.iyuu.cn/reseed/index/index`
- Header：`Token: IYUU1...`
- Body（`application/x-www-form-urlencoded`）：`hash=["<info_hash>", ...]`、`sid_sha1`、`timestamp`、`version`
- **查询键是源种子 info hash，不是 pieces hash**；IYUU 内部按内容指纹匹配到其它站点。缺少 `sid_sha1` 时服务端返回 `code=400, msg="站点哈希值 require"`
- 返回：`data` 是**数组**，每项 `{"hash": "...", "torrent": [{sid, torrent_id, info_hash}]}`；`sid` 是数字站点 id
- `sid_sha1`：`POST /reseed/sites/reportExisting`，body `{"sid_list":[1,2,3]}`，返回的 `sid_sha1` **7 天有效**
- 站点映射：`GET /reseed/sites` 返回 `{id, site, nickname, base_url, ...}`，用 `site` 字段对齐本地站点 key；未映射的命中丢弃
- 限流：429 + `Retry-After` / `X-RateLimit-Reset`；连续请求很容易触发 `code=400, msg="访问频率过快"`，客户端需强制最小间隔（默认 3 秒）；批次 200/批
- 返回的是「站内 id + 站内 infohash」，**不返回种子文件**，仍需按 id 取种并校验
- `version` 需报客户端版本（当前 `8.3.24`），随意填会被拒

**站点侧（以 YemaPT 开放 API 为例）**

- `POST https://www.yemapt.org/openApi/torrent/fetchTorrentIdWithPiecesHash.json`
- Header：`Authorization: <AuthKey>`（**不加 Bearer**）
- Body：`{"piecesHashList": ["...", ...]}`，**单次 ≤ 100**
- 返回：`{"success": true, "data": {"<piecesHash>": <torrentId>}}`；无命中不出现
- 错误码：`400/402/403/1402/2401/500`，业务成功以 `success` 为准
- AuthKey：个人页创建、180 天有效、最多 3 个；Cookie 的 `auth` 不能用于开放 API

> 结论：两类接口都只解决「hash → (站点, 种子 id)」，**不能替代 Piece/文件校验**；它们是召回层，不是信任层。

### B3. 目标

1. 一次批量查询覆盖全部源种子，替代 N 次关键词搜索；
2. 命中后直接按 id 取种 + 校验 + ADD，未命中/不可用回退现有搜索；
3. 供应商可插拔（IYUU、站点 API），可开关、可限流、可观测；
4. 隐私边界清晰：只发 pieces hash，不发文件名/路径。

### B4. 架构

```text
scan ──> cross_seed_source.fingerprint
             │
             ▼
     HashIndexService.refresh()
        ├── IyuuProvider        (200/批, Token, sid_sha1, 429 冷却)
        ├── SitePiecesHashProvider (≤100/批, 站点 AuthKey)
        └── 落 cross_seed_hash_hit (TTL + 负缓存)
             │
task 规划 ──> lookup(pieces_hash, target_sites)
        ├── HIT  → 候选(INDEX) → 按 id 取种 → Piece/文件校验 → ADD
        └── MISS → 现有关键词搜索（预算内）→ 校验 → ADD
```

抽象：

```python
class PiecesHashProvider(Protocol):
    key: str
    batch_size: int

    async def lookup(self, hashes: Sequence[str]) -> list[HashHit]: ...
    async def health(self) -> ProviderHealth: ...


@dataclass(frozen=True)
class HashHit:
    pieces_hash: str
    site_key: str
    remote_torrent_id: str
    info_hash: str | None
    provider_key: str
```

### B5. 数据模型（迁移 0073）

`cross_seed_index_provider`：

| 列 | 说明 |
|---|---|
| `id` / `kind` | `IYUU` / `SITE_API` |
| `site_key` | `SITE_API` 时必填 |
| `enabled` | 开关 |
| `secret_id` | Token / AuthKey，走 `SecretStore` 加密 |
| `settings` JSON | `batch_size`、`min_interval_seconds`、`daily_quota`、`base_url` |
| `cooldown_until` | 429 冷却持久化，重启不重置 |
| `requests_today` / `quota_day` | 日配额 |
| `status` / `last_error_code` / `last_success_at` | 健康状态 |

`cross_seed_hash_hit`：

| 列 | 说明 |
|---|---|
| `source_hash` / `provider_id` / `site_key` / `remote_torrent_id` | 联合唯一；`source_hash` 是**源种子 info hash**（IYUU 查询键） |
| `remote_torrent_id` / `info_hash` | 站点内定位；同一源在同一站可能有多个种子，逐条保留 |
| `state` | `VALID` / `MISS`（负缓存 1 天）/ `INVALID`（校验不符）/ `SITE_DELETED` |
| `discovered_at` / `expires_at` | TTL（默认 7 天，与 `sid_sha1` 对齐） |

`cross_seed_hash_query`：批次审计（provider、hash 数、耗时、命中数、错误码、时间），用于配额与限流观测。

### B6. 配置与接口

- 站点能力：`site.capabilities` 增加 `pieces_hash_batch` / `pieces_hash_batch_size`，由适配器声明，不靠站点名硬编码。
- 设置接口（收敛在现有 settings 下）：
  - `GET/PUT /api/v1/cross-seeding/settings` 增加 `index` 段；
  - `POST /api/v1/cross-seeding/index/providers/{id}/test`；
  - `POST /api/v1/cross-seeding/index/refresh`（202 + job）、`GET /index/status`。
- IYUU 还需一张 `sid → site_key` 映射（`/reseed/sites` 列表接口 + 手工覆盖），用于把 `sid` 落到本地站点；**该列表接口地址需联调确认**（预计 `/reseed/sites/index`）。

### B7. 信任模型（关键）

索引命中只是**线索**，不是证据：

- 候选 `strategy=PIECES_HASH`，`evidence.source=iyuu|site_api`，`confidence=MEDIUM`；
- 取种后必须 `exact_pieces`（v1 pieces / v2 merkle root）+ 文件签名一致，才升为 `HIGH` / `SAMPLED_VERIFIED`；
- 校验不符：候选 `REJECTED`，对应 hit 标 `INVALID`，7 天内不再使用；
- 站点已删除：标 `SITE_DELETED`，不再重试；
- 与现有名称候选按 `_candidate_id(site, torrent_id)` 去重。

### B8. 限流、配额、隐私

- 每 provider 串行分批，默认 `min_interval_seconds=3`；
- 日配额默认不限（IYUU 官方建议每天 1 次，可配 50 次/天）；
- 429：按 `Retry-After` 与 `X-RateLimit-Reset` 取较晚者冷却，持久化；冷却 >1 分钟则本轮停止，不重试；
- 出站仅 `pieces hash` + 凭证；不发送种子名、路径、文件列表；
- 凭证只经 `SecretStore`，接口只返回 `configured: true`；日志脱敏；
- 只允许 HTTPS + 固定主机（IYUU 域名 / 站点 `base_url`），**不跟随重定向**（避免 Token 被带到别处）。

### B9. 降级与错误码

新增错误码：

- `CROSS_SEED_INDEX_UNAVAILABLE`（provider 全不可用）
- `CROSS_SEED_INDEX_TOKEN_INVALID`（IYUU 401「token未注册，请先绑定推荐站点」）
- `CROSS_SEED_INDEX_RATE_LIMITED`（429 冷却中）
- `CROSS_SEED_INDEX_QUOTA_EXCEEDED`

降级原则：索引失败**不影响任务**，run 记 `index_skipped_reason` 后回退关键词搜索；单个 provider 失败不拖累其他 provider。

### B10. 测试计划

1. Provider 契约（MockTransport）：
   - IYUU：表单编码、`hash` 为 JSON 数组、`sid_sha1` 7 天缓存、429 冷却、重定向不跟随、Token 不出现在日志；
   - YemaPT：`Authorization` 原样（无 Bearer）、100 上限、`success=false` 的错误码分支；
2. 索引服务：分片、去重、TTL、负缓存、并发合并、单 provider 故障隔离；
3. 规划：HIT 优先、无效 HIT 回退、站点过滤、与名称候选去重；
4. 迁移：0073 up/down、回填、唯一约束；
5. 实测：1247 源 → IYUU 7 批（200/批），对比关键词搜索的请求数与耗时。

### B11. 里程碑

| 阶段 | 内容 | 预估 |
|---|---|---|
| M1 | provider 抽象 + 两张表 + IYUU provider + 单测（默认关闭） | 1.5d |
| M2 | 规划接入（HIT 优先 + 回退）+ 设置 API/前端 | 1d |
| M3 | 站点侧 provider（YemaPT 优先）+ 能力探测 | 1d |
| M4 | 观测、文档、1247 源实测 | 0.5d |

### B12. 已确认结论（2026-12-03）

1. 补跑默认 `SINGLE`：一条运行覆盖多个窗口，其余窗口记入 `last_catch_up.dropped`；
2. 上限/回看接受默认值 **6 个窗口 / 24 小时 / 每 tick 4 条**（`cross_seed_catch_up_limit` 可调）；
3. IYUU token 已提供并实测有效：`/reseed/sites` 返回 105 站、`reportExisting` 正常返回 `sid_sha1`；
4. 站点侧除 YemaPT 外不确定，M1 只做 provider 接口与 IYUU，站点侧留扩展点，不硬编码站点名；
5. 接受上报 `sid_list` 换 `sid_sha1`；出站只发源种子 info hash，不发文件名/路径；
6. 索引命中允许跳过对应站点的关键词搜索（`skip_keyword_on_hit=True`），未命中的站点照常回退。


---

## C. 实施记录（2026-12-03）

### C1. 实际落地的差异

| 设计假设 | 实施事实 | 处理 |
|---|---|---|
| IYUU 查询键是 pieces hash | 官方接口的 `hash` 参数是**源种子 info hash**，内部再按内容指纹匹配 | 表字段改为 `source_hash`；召回用 `source.torrent_hash` 查询 |
| 返回 `data[hash].torrent[]`（对象） | 实际返回 `data` **数组**，每项含 `hash` 与 `torrent` | 解析器以数组为主，同时兼容旧的对象格式 |
| 不传 `sid_sha1` 也能查 | 缺失时返回 `code=400, msg="站点哈希值 require"` | provider 先 `list_sites` + `reportExisting` 换 `sid_sha1`，再查询 |
| 同站同 hash 只有一条对应种子 | 真实数据里一个源在同一站可能有多个（不同压制），曾触发唯一约束冲突 | 唯一键改为 `(source_hash, provider_id, site_key, remote_torrent_id)`，逐条保留交 Piece 门裁决 |
| `capture_mode` 每秒都能查 | 连续请求会返回 `code=400, msg="访问频率过快"` | provider 内强制最小间隔（默认 3 秒），批次之间串行 |

### C2. 已实现

- 迁移 `0072_cross_seed_catch_up`：任务补跑字段、运行触发来源与窗口、窗口级部分唯一索引；
- 迁移 `0073_cross_seed_hash_index`：`cross_seed_index_provider` / `cross_seed_hash_hit` / `cross_seed_hash_query`；
- 调度：`scan_schedule_windows` 纯函数 + `enqueue_scheduled_tasks`（SINGLE 合并、PER_WINDOW 背压续跑、窗口幂等、暂停不补）；
- 索引：`IyuuProvider`（sid 解析、`sid_sha1`、429 冷却字段、不跟随重定向）、`HashIndexService`（分批、TTL、负缓存、失效标记、故障隔离）；
- 召回：`build_preview` 先查索引，命中站点跳过关键词搜索（`index_skipped_sites` 可见）；
- 执行：Piece 门判定不足时把对应命中标 `INVALID`，7 天内不再取种；
- 接口：`GET /index/status`、`POST /index/refresh`、`/settings` 增加索引状态；
- 前端：任务表单补跑配置、任务表「补跑 N」徽标、运行详情窗口范围。

### C3. 实测数据

- 真实库 50 个源 infohash → IYUU 1 批 → 50 条命中，覆盖 `ourbits` 15 条、`hdtime` 35 条；
- 命中候选 `strategy=PIECES_HASH`、`confidence=MEDIUM`、`evidence.matched_by=HASH_INDEX`；
- 迁移在真实库升级通过，`/health/ready` 报 `0073_cross_seed_hash_index`。

### C4. 未完成（后续）

- 设置页写 token（当前用 `PACKBREAKER_CROSS_SEED_IYUU_TOKEN` 环境变量，接口只回显是否启用）；
- 全量 1247 源刷新（7 批，受 IYUU 限流约束，建议按天分批）；
- 站点侧 `SITE_API` provider（YemaPT 等），当前只有协议与表结构；
- 索引命中的真实 ADD 端到端验证（需要选定一个源与目标站，走 Piece 门）。

---

## D. 后续实施记录（2026-12-10）

### D1. IYUU 配置中心页面

- 一级菜单「配置中心」下新增二级菜单「IYUU配置」，路由 `配置中心/IYUU配置`，别名 `IYUU` / `索引配置` / `跨站索引`。
- 新增单例表 `cross_seed_index_setting` + 迁移 `0074_cross_seed_index_setting`：
  Token 只存 `secret.id` 引用（`kind=cross_seed_iyuu_token`），接口只回 `token_configured`；
  首次启动用环境变量播种，之后以库为准，避免「界面改了、重启被环境变量覆盖」。
- 应用层 `CrossSeedIndexSettingService`：读写、Token 轮换/清除、草稿探测（不落库）、版本冲突 409、
  配置变更热替换 provider（`HashIndexService.set_providers`），无需重启。
- 接口：`GET/PUT /cross-seeding/index/settings`、`POST /cross-seeding/index/settings/probe`。
- 前端 `IyuuSettingManagement.vue`：连接状态/命中数/刷新进度、Token 密码框、sid 映射文本、
  自动刷新配置、测试连接与「立即推进一批」；Token 明文不出现在响应或页面回显中。

### D2. 分批全量刷新（遗留项 2）

- `refresh_slice(batch_size)` 以 `source_key` 为游标，进度 `refresh_cursor/processed/total/round_started_at`
  全部落库，重启后接着跑；扫到队尾自动开启新一轮并重置计数。
- `POST /index/refresh` 现在推进一片并返回进度；新增 `CrossSeedIndexRefreshDriver` 按
  `refresh_interval_minutes` 周期调用，默认关闭，避免未经配置就访问外站。

### D3. 站点侧 `SITE_API` provider（遗留项 3）

初版按自拟的 `{"hashes": [...]}` 契约实现；2026-12-10 实测后确认这是错的，已改为按站点真实契约区分：

| `api_style` | 真实请求 | 真实响应 | 实测状态 |
|---|---|---|---|
| `NEXUSPHP`（1.8.5+） | `POST {api_path}?passkey=<32位>`，body `{"pieces_hash": [hash,...]}`，Cookie 维持网页会话，批 ≤100 | `{"ret":0,"data":{"<hash>":<torrent_id>}}`，未命中不返回 | **HDTime 实测成功** |
| `YEMAPT` | `POST {api_path}`，Header `Authorization: <API AuthKey>`（无 Bearer），body `{"piecesHashList":[...]}`，批 ≤100 | `{"success":true,"data":{"<hash>":<torrent_id>}}` | 文档已确认；当前无该站点账号，未实测 |

- `passkey` 与网页 Cookie 必须分开存：provider 行的 `secret_id` 存 passkey（`SITE_API_KEY`），
  站点的 `secret_id` 存 Cookie；`api_style=YEMAPT` 时 provider 的 `secret_id` 直接作为 AuthKey。
- `load_site_api_providers()` 从 `cross_seed_index_provider`（kind=`SITE_API`、enabled）读取
  `settings.api_path` / `settings.api_style`；配置不完整或站点停用的行直接跳过。

**站点支持实测（2026-12-10）**：

| 站点 | 探测结果 | 结论 |
|---|---|---|
| HDTime | `GET /api/pieces-hash` → 405；带 Cookie+passkey 的 `POST` → 200，`ret=0` | **支持且可用**；真实查询 3 个源 hash 全部命中（91902 / 148485 / 130154） |
| KeepFrds | `/api/pieces-hash` 与 `/api/torrents/pieces-hash` 均 404 | 不支持（PTDog 文档里的路径已失效） |
| PTerClub | 404 | 不支持 |
| Rousi Pro | 404 | 不支持 |
| MTEAM | 403（带 API_KEY 仍 403） | 不可用/被 WAF 拒绝，无法确认 |
| OurBits | 未登录 403、带 Cookie 200 但随后连接超时 | 疑似有接口，站点响应不稳定；为避免风控停止重试，暂不启用 |

### D4. 真实 ADD 验证（QB + TR）

同一内容（萤火之森，1.0 GB，hdtime 源 → PTerClub 488165）：

| 客户端 | 准备 | 运行结果 | 客户端核对 | journal |
|---|---|---|---|---|
| QB | 从 hdtime 取种，暂停加入 QB 并强制 recheck 到 1.0，恢复做种 | `SUCCESS`，488165 `ADDED`，另两条低置信候选因证据不足被拒 | QB 两条种子均 progress=1.0、做种中 | `APPLIED`，`observed=true, started=true` |
| TR | 临时移除 TR 中已有的 61527b（保留数据文件） | `SUCCESS`，488165 `PIECES_HASH/HIGH` `ADDED`，另两条被拒 | 61527b 重新出现、progress=1.0，副本数恢复到 10 | `APPLIED`，`observed=true, started=true` |

- 验证后清理：QB 两条测试种子（源 + ADD）已移除，QB 回到 0 条；TR 的 61527b 保留，
  因为它在测试前就存在，移除再 ADD 只是恢复原状；
  测试任务、运行记录、候选、journal、临时管理员会话与隔离配置副本全部删除。

### D5. 门禁与测试

- `scripts/check.py`：仓库扫描、验收证据、release baseline、ruff format/check、mypy、
  前端 prettier/vue-tsc、OpenAPI 快照一致。
- `scripts/test.py`：pytest + vitest + 前端构建；新增
  `test_cross_seeding_index_settings.py`（配置/Token/探测/游标刷新）、
  `test_cross_seeding_site_api_provider.py`（站点 provider 契约）、
  `test_cross_seeding_api.py` 中索引配置接口用例。

### D6. 启用 HDTime 站点索引（2026-12-10 下午）

- 关键语义差异：IYUU 以 **info hash** 为查询键，而 NexusPHP / YemaPT 以 **pieces hash** 为查询键；
  索引层统一用 info hash 存 `source_hash`，所以站点 provider 必须持有双向映射：
  - 出站：`CrossSeedSource.torrent_hash` → `fingerprint.pieces_hash`；
  - 回写：响应里的 pieces hash → info hash，作为 `HashHit.source_hash`；映射不到的响应直接丢弃，绝不误挂源。
- provider 的 `key` 取站点键（`site.type.lower()`，如 `hdtime`），而不是站点 UUID，
  否则召回层按 `site_key` 匹配不到；provider 行的 `site_key` 仍用站点 UUID 以便解析站点配置。
- HDTime 已启用：
  - 32 位 passkey 存入独立加密凭据（`SITE_API_KEY`），provider 行
    `settings={"api_path":"/api/pieces-hash","api_style":"NEXUSPHP","batch_size":100}`；
  - 索引总开关已打开（`cross_seed_index_setting.enabled=true`），自动刷新仍关闭；
  - `/index/status` 返回 `providers: ["hdtime"]`。
- 真实刷新结果：100 个源 → hdtime 一批 → **53 条命中**（47 条 MISS），
  落库 `provider_key=hdtime, site_key=hdtime, state=VALID`，source_hash 为源种子 info hash。
- 召回实测：源「幻想曲.Fantasia.1940」（keepfrds）预览 hdtime 时
  `layers=['PIECES_HASH','NAME']`，候选 `hdtime:15301` 为
  `PIECES_HASH / MEDIUM / evidence.matched_by=HASH_INDEX`，确认索引命中可跳过关键词搜索。

### D7. IYUU 接入与自动分批刷新（2026-12-10 傍晚）

- IYUU Token 已通过配置接口写入加密凭据（`cross_seed_index_setting.token_secret_id`），
  接口与页面只回显 `token_configured=true`，不返回明文；文档与日志不记录 Token。
- 连接探测：`POST /index/settings/probe` → `status=OK`、`site_count=105`、`error_code=null`。
- provider 装配：`/index/status` 返回 `providers: ["iyuu", "hdtime"]`，IYUU 与站点索引并行召回。
- 自动刷新已开启：`auto_refresh_enabled=true`、`refresh_interval_minutes=30`、
  `refresh_batch_size=200`；driver 每 60 秒检查一次，到点推进一批，扫到队尾自动开新一轮。
- 驱动实测（清空 `refresh_last_at` 触发首轮）：
  - 第 1 批 200 源 → 95 命中，`processed=300/1247`；
  - 第 2 批 200 源 → 6741 命中（iyuu 6638 + hdtime 103），`processed=500/1247`；
  - 之后两个 tick 进度保持 500，确认 30 分钟节流生效，没有高频打站。
- 容量提示：IYUU 单批 200 源可返回数千条命中（多站多版本），`cross_seed_hash_hit`
  行数会明显增长；命中 TTL 7 天，负缓存 24 小时，按现有清理策略滚动。
- 全量覆盖预计 1247 ÷ 200 ≈ 7 批，约 3.5 小时一轮；期间可随时在配置页关闭自动刷新。

### D8. HASH_INDEX 端到端 ADD 与 IYUU 站点别名（2026-12-11）

#### D8.1 发现的集成缺口：IYUU 站点标识 ≠ 本地站点键

IYUU 返回的站点标识是 `pter`、`m-team`，本地站点键是 `pterclub`、`mteam`。
召回层按 `site_key` 精确匹配，导致这两类命中全部无法使用（占 IYUU 命中的大多数）。

修复：

- `IyuuProvider` 增加 `site_aliases`，默认映射 `pter → pterclub`、`m-team → mteam`；
  别名在 `allowed_sites` 过滤前生效，映射不到的仍按原样保留。
- 存量命中直接迁移：`pter` 1035 行、`m-team` 871 行（`UPDATE OR IGNORE`，无冲突）。
- 单元测试 `test_iyuu_provider_maps_site_aliases_to_local_keys` 锁定该行为。

#### D8.2 为什么改用 QB 做 ADD 目标

- TR 已收录 7212 个种子，按体积/最新 ID 扫描 60 个 HDTime 候选，几乎全部 `IN_TR`，
  其余是 `SITE_INVALID_RESPONSE` / `SITE_TIMEOUT` / `SITE_CIRCUIT_OPEN`；
  OurBits 同样不稳定，继续打只会触发熔断。
- 改用 QB：QB 库为空，任何命中都不会 SKIP，且任务路径可显式指定
  `source_downloader_id=QB`，仍走完整的 HASH_INDEX 召回。

#### D8.3 实测结果

- QB 源：hdtime `122555`（萤火之森，1 GB）暂停加入、强制 recheck 到 1.0、恢复做种；
- 任务 `HASH_INDEX ADD 验证`：source=QB，target=`pterclub`，`dry_run=false`；
- 召回：`pterclub:488165`，`strategy=PIECES_HASH`、`confidence=HIGH`、
  `evidence.matched_by=HASH_INDEX`；
- 执行：`ADDED`，`result=SUCCESS`；journal `APPLIED`，
  `verification_level=SAMPLED_VERIFIED`，`observed=true, started=true`；
- 客户端：QB 两条种子（源 + ADD）progress=1.0、做种中。

清理：QB 两条测试种子已移除（保留文件），QB 回到 0 条；任务、run、candidate、journal、
临时管理员会话与脚本全部删除。

### D9. 降低自动刷新频率（2026-12-11）

- 实测命中结果每轮几乎完全一致（39,697～39,699 条/轮），30 分钟一轮的边际收益很低，
  却持续对 IYUU 与 HDTime 发起请求；手工筛查候选时多次触发站点熔断。
- `refresh_interval_minutes` 由 30 调整为 **60**（`auto_refresh_enabled` 保持开启，
  `refresh_batch_size` 保持 200），配置版本 3 → 4。
- 确认近几轮 driver 批次无新增熔断；日志中的 `SITE_CIRCUIT_OPEN` 均为 11-27 的历史记录。
