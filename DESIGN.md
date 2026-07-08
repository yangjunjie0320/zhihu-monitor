# zhihu-monitor 设计文档

本文档是单点事实：先改文档再改代码。

## 定位

常驻服务，定期（默认 11 分钟）抓取若干知乎用户的回答/想法/文章，
发现新内容后向配置的飞书 webhook 推送 interactive 卡片。
功能对齐旧版（note/zhihu-monitor，Docker + supercronic），实现重写：
uv 管依赖、config.yaml 管配置、launchd 常驻（无 Docker）。

## 运行形态

- 服务模式：`python -u main.py --config config.yaml`，内部循环，每轮结束打
  `next fire`日志后 sleep。启动打 `zhihu-monitor started`。
  这两条日志措辞与 `maintain/verify.sh` 的 grep 断言是契约，两边同步改。
- `--once`：跑一轮就退出。
- `--dry-run`：真实抓取、做差异检测、组卡片，只打日志；
  不发 webhook、不写 history/state/archive/sent（避免污染正式运行的判重状态）。
- 单轮内任何异常只记 ERROR 不退出服务；配置/Cookie 文件缺失属启动失败，exit 1。

## 结构

```
main.py            # argparse 入口，服务循环
src/
├── config.py      # config.yaml -> frozen Settings；唯一配置读取点
├── models.py      # ContentType / MonitorTarget / Item（统一数据契约）
├── zhihu.py       # API v4 客户端 + 字段映射；raw dict 不出此文件
├── card.py        # 纯函数组飞书卡片 dict
├── sender.py      # 发送前存档 data/sent/，POST 重试 1s/3s/9s，校验响应 code
├── history.py     # data/history/{uid}/{item_id}.json 版本历史，差异检测
├── archive.py     # data/archive/{date}/{type}/ 归档 + 按龄清理
├── state.py       # data/state.json（原子写）：心跳/错误/防抖/提醒时间戳
├── pipeline.py    # 单轮流程：抓取→分级→判重→归档→通知
├── cookies.py     # Netscape cookie 解析 + mtime 推算过期
├── text.py        # strip_html / extract_summary
├── timeutil.py    # 北京时区转换
└── log.py         # console + TimedRotatingFileHandler（7 天）
```

## 数据契约

所有解析器返回 frozen `Item(id, content_type, title, url, summary,
created_time, has_images, content_hash)`。content_hash = md5(title|updated_ts)。
字段缺失留默认值，不占位编造。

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
| webhook 发送失败（重试耗尽） | critical | ERROR + 响应体，向上抛，由 pipeline 记日志 |

单个用户失败不阻塞其他用户。

## 通知类型

| 卡片 | 触发 | 限频 |
|---|---|---|
| [NEW] 新内容 | 首次见到的 item | 每次 |
| [OK] 心跳 | silence_hours 无新内容 | 触发后重置计时 |
| [ERROR] 错误报告 | 有 critical 错误积累 | error_report_interval_hours / 用户 |
| [COOKIE] 过期提醒 | mtime + cookie_lifetime_days 距今 < 阈值，或持续 401 | cookie_reminder_interval_days，全局 |
| [DEBUG] 调试 | debug_mode=true | 每轮 |

内容更新（updated）只归档，不发卡（沿旧版决定）。卡片一律无 emoji。

## 状态（data/state.json）

单 JSON 文件，写入走临时文件 + os.replace。errors 带时间戳，读取时过滤
24h TTL；auth_failures 计数超过 24h 未更新视为过期归零。
旧版 seen_ids 已废弃（判重职责在 history）。

## 配置（config.yaml，不入 git；模板 config.example.yaml）

targets（user_id/user_name/webhook_url 列表，同一 user 可对多个 webhook）、
cookie_file、data_dir、log_dir、interval_minutes、debug_mode、
archive_max_days、silence_hours、error_report_interval_hours、
cookie_reminder_interval_days、auth_failure_threshold、
cookie_lifetime_days、cookie_expiry_threshold_days。
相对路径相对 config.yaml 所在目录解析。未知键报错，防拼写错误静默失效。
（暂不做环境变量覆盖：服务只有一份部署配置，无此需求。）

## Cookie

Netscape 格式 `cookies/zhihu.com_cookies.txt`。启动缺失即 fatal。
过期判断用文件 mtime + cookie_lifetime_days（14 天，沿旧版经验值），
不信 cookie 文件内的 expires 字段。每轮重新读文件，rsync 新 cookie 后无需重启。

## 部署

远端 yangjunjie@yangjunjie-mac-mini，launchd gui 域常驻（KeepAlive），
脚本见 ../../maintain/。代码走 git（github.com:yangjunjie0320/zhihu-monitor），
config.yaml 与 cookies 走 rsync，data/ 以远端为准永不从本机覆盖。

## 已知脆弱点（沿旧版）

1. 知乎 API v4 无文档，可能静默变更 → 解析失败显式 ERROR。
2. Cookie 约 14~30 天寿命，失效表现为 401 或静默空数据。
3. 想法 block 类型可能扩充 → 未知类型跳过不崩。
