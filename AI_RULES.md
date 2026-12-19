# AI_RULES.md

项目：`ai-digest`（极简、零数据库的 AI 每日早报聚合推送）
部署环境：国内阿里云服务器 + Cloudflare Worker 免费中转层

## 核心约束

1. **零数据库**
   - 禁止引入 SQLite/MySQL/Redis 等数据库。
   - 仅使用本地 `data/seen_urls.json` 记录已推送 URL 及时间戳，每次运行自动清理 7 天前记录。

2. **极低 Token 架构**
   - 抓取后必须在代码端完成：单源截断、URL 去重、正则关键词粗筛、单源入池上限防霸屏、≤220 字纯文本截断。
   - 每天最多仅取前 **40 条** 高价值候选项（每源 ≤4 条、福利源 ≤6 条），每个启用的订阅者 Profile 每天仅发起 **1 次** DeepSeek API 调用完成精选、翻译与早报排版。
   - 主资讯与福利区分离：主资讯宁缺毋滥（默认上限 20 条，支持设为 `null` 不限），福利区独立最多 2 条且不占主资讯名额。

3. **网络适配**
   - 阿里云服务器无法直连海外 RSS 与 Telegram API。
   - 凡 `use_proxy: true` 的信源与 Telegram 推送，必须通过 Cloudflare Worker 中转层请求，并携带 `X-Proxy-Key` 请求头鉴权。
   - 国内可直连信源（`use_proxy: false`）直接请求，不消耗 Worker 额度。

4. **模块解耦**
   - 信源清单、筛选关键词、多人订阅偏好（含自定义提示词）外置在 `config/feeds.json`、`config/keywords.json` 和 `config/profiles.json`，严禁硬编码到逻辑层。
   - 推送层抽象在 `src/notifiers/`（统一继承基类接口），本期实现 `telegram.py`，预留 `wecom.py` 占位。
