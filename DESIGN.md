# zhihu-monitor 设计文档

本文档是单点事实：先改文档再改代码。

## 定位

常驻服务，定期（默认 11 分钟）抓取若干知乎用户的回答/想法/文章，
以及动态（monitor_activities 开启时，v3 moments 接口；只取赞同等
非创建类动作，创建类动作与回答/想法/文章监控重复，跳过防双发），
发现新内容后通过飞书自建应用（lark-oapi，app_id/app_secret）向配置的
群 chat_id 推送 interactive 卡片。功能对齐旧版（note/zhihu-monitor，
Docker + supercronic + webhook），实现重写：uv 管依赖、config.yaml 管配置、
launchd 常驻（无 Docker）、Cookie 从本机 Chrome 自动刷新。

## 运行形态

- 服务模式：`python -u main.py --config config.yaml`，内部循环，每轮结束打
  `next fire`日志后 sleep。启动打 `zhihu-monitor started`。
  启动时和每轮结束写 `data/health.json`，部署门禁和 `svc status` 只读它。
- `--self-check`：离线自检后退出（0 通过）：配置可解析、权限 600、凭证和
  chat_ids 齐全、cookie 文件可用、状态文件可解析、`security` 命令存在。
- `--once`：跑一轮就退出。
- `--dry-run`：真实抓取、做差异检测、组卡片，只打日志；
  不发消息、不写 history/state/archive/sent/cookie 文件（避免污染正式运行状态）。
  无需 app_id/app_secret 即可运行。
- `--backfill-since "YYYY-MM-DD[ HH:MM]"`（北京时间）：补抓模式，跑一次就退出。
  用于 Cookie 失效等中断之后补回漏掉的内容。每类内容按页往前翻（每页 20 条，
  每类最多 30 页；动态接口每页只有 10 条，10 页不够覆盖一周多），只保留创建时间不早于 since 的条目，再与 history 比对去重，
  所以 since 往前多给一些也不会重复推送。新条目照常写 history、归档，按创建时间
  从早到晚、每 10 条一张 `[补发]` 卡片推送。任一类内容抓取失败（含 401）就整体
  中止，不推送也不写入。不改 state.json（避免和运行中的服务争写），
  可与 `--dry-run` 组合先预览。
- `--list-chats`：列出机器人所在的群（`chat_id\t群名`）后退出，用于配置 chat_ids。
- 单轮内任何异常只记 ERROR 不退出服务；配置/Cookie 文件缺失属启动失败，exit 1。

## 结构

```
main.py            # argparse 入口，服务循环
src/
├── config.py      # config.yaml -> frozen Settings；唯一配置读取点
├── models.py      # ContentType / MonitorTarget / Item（统一数据契约）
├── zhihu.py       # API v4 + v3 moments 客户端 + 字段映射；raw dict 不出此文件
├── card.py        # 纯函数组飞书卡片 dict（内层 card 对象，无 msg_type 包装）
├── sender.py      # 发送前存档 data/sent/，im.v1.message.create，重试 1s/3s/9s
├── chats.py       # --list-chats：分页列出机器人所在的群
├── history.py     # data/history/{uid}/{item_id}.json 版本历史，差异检测
├── archive.py     # data/archive/{date}/{type}/ 归档 + 按龄清理
├── state.py       # data/state.json（原子写）：心跳/错误/防抖/提醒时间戳
├── health.py      # data/health.json 健康档案（remote-service skill 模板，勿单独改）
├── atomic_json.py # 原子写 JSON（同上）
├── selfcheck.py   # --self-check 的离线检查项
├── pipeline.py    # 单轮流程：刷新 cookie→抓取→分级→判重→归档→通知
├── cookie_refresh.py  # 子进程里从本机 Chrome 提取 zhihu cookie，原子写回 Netscape 文件
├── cookies.py     # Netscape cookie 解析 + z_c0 真实过期检查
├── text.py        # strip_html / extract_summary
├── timeutil.py    # 北京时区转换
└── log.py         # console + TimedRotatingFileHandler（7 天）
```

## 数据契约

所有解析器返回 frozen `Item(id, content_type, title, url, summary,
created_time, has_images, content_hash)`。content_hash = md5(title|updated_ts)。
字段缺失留默认值，不占位编造。

动态（ContentType.ACTIVITY）的 Item：id = `{verb 小写}_{target_id}`
（同一目标被赞同一次只推一次）；title = `{action_text}：{目标标题}`；
summary 带目标作者名；created_time 取动作发生时间；卡片标签 [动态]。
创建类 verb（MEMBER_ANSWER_QUESTION / MEMBER_CREATE_*）解析时返回 None 跳过。

## 差异检测

以 history 文件为准（非 seen_ids）：首次见到 → new；content_hash 变化 →
updated（只归档不推卡片）；不变 → 跳过。history 永不删除。

## 错误分级（失败必须可解释）

| 场景 | 级别 | 动作 |
|---|---|---|
| 配置 / Cookie 文件缺失或不可解析 | fatal | CRITICAL，exit 1 |
| API 401/403/400（单轮） | transient | WARNING，计数，不发卡 |
| 401/403/400 连续 >= auth_failure_threshold 轮 | critical | 记入 state，发 Cookie 失效卡（限频） |
| API 5xx / 网络错误 | non-critical | WARNING，仅日志 |
| 响应结构变化（解析失败） | non-critical | ERROR + raw 片段，仅日志，跳过该条 |
| 连续 >= fetch_failure_threshold 轮所有请求都失败 | critical | 发抓取中断卡（限频）；纯 401 由 Cookie 失效卡负责，不重复发 |
| Cookie 刷新失败（Chrome 未登录/Keychain 拒绝等） | non-critical | WARNING，继续用旧 cookie 文件 |
| Cookie 刷新连续失败 >= cookie_refresh_failure_threshold 次 | critical | 发刷新失败卡，写明原因和处理办法（限频） |
| 消息发送失败（单 chat 重试耗尽） | critical | ERROR + 响应码，不阻塞其他 chat |

单个用户失败不阻塞其他用户。

## 通知类型

| 卡片 | 触发 | 限频 |
|---|---|---|
| [NEW] 新内容 | 首次见到的 item | 每次 |
| [补发] 补抓内容 | `--backfill-since` 找到的新条目，每卡最多 10 条 | 手动触发 |
| [OK] 心跳 | silence_hours 无新内容，且本轮该用户抓取无错误 | 触发后重置计时 |
| [ERROR] 抓取中断 | 连续多轮所有请求都失败 | error_report_interval_hours，全局 |
| [COOKIE] 自动刷新失败 | Cookie 刷新连续失败 | error_report_interval_hours，全局 |
| [ERROR] 错误报告 | 有 critical 错误积累 | error_report_interval_hours / 用户 |
| [COOKIE] 过期提醒 | z_c0 距过期 < 阈值 / z_c0 缺失，或持续 401 | cookie_reminder_interval_days，全局 |
| [DEBUG] 调试 | debug_mode=true | 每轮 |

内容更新（updated）只归档，不发卡（沿旧版决定）。卡片一律无 emoji。

[NEW] 卡片排版（2026-08-08，避免类型信息重复）：标题为
`[NEW] {用户名} {类型}`（单一类型；多条加 `(N条)`），混合类型为
`[NEW] {用户名} 新内容 (N条)`。单一类型时正文省略类型统计行和
`**[类型]**` 前缀（标题已说明）；占位标题（想法「想法」、无标题）
的条目不显示标题行，直接摘要，时间文字作为原文链接；摘要以标题
开头时去掉重复前缀。

## 状态（data/state.json）

单 JSON 文件，写入走临时文件 + os.replace。errors 带时间戳，读取时过滤
24h TTL；auth_failures 计数超过 24h 未更新视为过期归零。
旧版 seen_ids 已废弃（判重职责在 history）。
全局另记抓取、Cookie 刷新两个连续失败计数（failures），成功即清零；对应告警的
限频时间（last_alert）只在至少一个群送达后才更新，断网时发不出去的告警下轮重试。

## 健康档案（data/health.json）

结构见 remote-service skill 的 contracts.md，只有常驻模式写。每轮结束的 status：
- `failed`：本轮出现未预期异常（代码或本地环境问题，部署门禁会回滚）；
- `degraded`：有请求失败，或 Cookie 刷新连续失败达到阈值（上游或授权问题，不回滚）；
- `healthy`：其余情况。

## 配置（config.yaml，不入 git；模板 config.example.yaml）

app_id、app_secret（自建应用凭证）、
targets（user_id/user_name/chat_ids 列表，一个用户一条，chat_ids 为群列表）、
cookie_file、data_dir、log_dir、interval_minutes、debug_mode、
archive_max_days、silence_hours、error_report_interval_hours、
cookie_reminder_interval_days、auth_failure_threshold、
fetch_failure_threshold、cookie_refresh_failure_threshold（默认都是 3）、
monitor_activities（默认 false；开启后所有 target 的动态并入监控，
首次开启前需预热 history，否则最近一页旧动态会全量推送）、
cookie_expiry_threshold_days、cookie_refresh_enabled、
cookie_refresh_chrome_profile、cookie_refresh_min_interval_minutes。
相对路径相对 config.yaml 所在目录解析。未知键报错，防拼写错误静默失效。
（暂不做环境变量覆盖：服务只有一份部署配置，无此需求。）

## Cookie

Netscape 格式 `cookies/zhihu.com_cookies.txt`。启动缺失即 fatal。每轮重新读文件。

**自动刷新**（cookie_refresh_enabled，默认开）：每轮开头从本机 Chrome
提取 zhihu.com 域 cookie（yt-dlp 的 extract_cookies_from_browser，
经 macOS Keychain 解密），校验登录态锚点 `z_c0` 在场后原子写回 cookie 文件
（同目录临时文件 + os.replace）。节流 cookie_refresh_min_interval_minutes
（默认 60）。任何失败 WARNING 并继续用旧文件。dry-run 只提取校验不写。

**提取必须在独立子进程里跑**（`python -m src.cookie_refresh`，自成进程组），
超时 60 秒就 SIGKILL 整组。yt-dlp 会调用 `security` 读 Keychain，没有授权时
它会无限等弹窗。2026-12-22 的故障：提取跑在 asyncio 默认线程池里，超时只是
不再等待，线程没有释放；14 次后线程池占满，DNS 解析和飞书发送也用这个池，
全部请求超时，且没有告警。子进程自带定时器，父进程中途退出也不会留下孤儿。

失败原因分类：`keychain_timeout`（弹窗没人点）、`keychain_denied`（被拒绝，
或在 SSH 会话里运行：SSH 会话无权访问登录钥匙串，所以手动经 SSH 跑
`--once` / `--backfill-since` 时出现它是正常的）、`not_logged_in`、`no_chrome`、`error`。

**过期判断**：读 cookie 文件里 `z_c0` 的 expires 字段（真实过期时间），
距过期 < cookie_expiry_threshold_days 或 `z_c0` 缺失即提醒。
沿 feishu-link 的生产结论：Playwright 定期访问网站无法给 session cookie
续期，唯一可靠来源是真实浏览器登录态。部署机的 Chrome 无人日常使用，
cookie 真过期时需在部署机 Chrome 里重新登录知乎一次，服务自动拾取。

## 部署

远端 yangjunjie@yangjunjie-mac-mini，launchd gui 域常驻（KeepAlive），
用 remote-service skill 的 `svc` 部署，声明在 ../../maintain/service.conf。
cookie 文件只作首次种子，远端自刷新；
data/ 以远端为准永不从本机覆盖。
远端前置：装 Chrome 并登录知乎一次；首次运行 Keychain
「Chrome Safe Storage」授权选「始终允许」。

## 已知脆弱点（沿旧版）

1. 知乎 API v4 / v3 moments 无文档，可能静默变更 → 解析失败显式 ERROR；
   moments 的 verb 类型可能扩充 → 未知非创建类 verb 按 action_text 推送。
2. Cookie 失效表现为 401 或静默空数据；z_c0 过期需人工在部署机 Chrome 重登。
3. 想法 block 类型可能扩充 → 未知类型跳过不崩。
4. Chrome 大版本升级可能改 cookie 加密格式 → 升级 yt-dlp；
   uv sync 重建 venv 后 Keychain ACL 可能需重新授权。
