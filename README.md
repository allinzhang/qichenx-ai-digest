# ai-digest

极简、零数据库的 AI 每日早报聚合推送工具，专为 **国内阿里云服务器 + Cloudflare Worker 免费中转层** 设计。

## 核心特性

- **零数据库**：仅通过本地 `data/seen_urls.json` 去重，自动清理 7 天前历史记录。
- **极低 Token 消耗**：代码端先完成单源截断、去重、正则粗筛与单源防霸屏（每源最多入池 4 条），每个启用的订阅者 Profile 每天仅发起 **1 次** DeepSeek API 调用。
- **主资讯 + 独立福利区**：主资讯宁缺毋滥（默认上限 20 条，可设 `null` 不限），福利区独立分栏且严格 ≤2 条，不挤占正文额度。
- **多人定制与自定义提示词**：通过 `config/profiles.json` 为不同订阅者配置独立偏好分类、自定义 `custom_prompt` 与独立 `TG_CHAT_ID` 环境变量。
- **国内外分流**：海外 RSS 与 Telegram API 经 Cloudflare Worker 中转（`X-Proxy-Key` 鉴权）；国内源直连。
- **配置与推送解耦**：信源与关键词外置在 `config/`，推送层抽象在 `src/notifiers/`（内置 Telegram HTML 推送，预留企业微信接口）。

## 目录结构

```text
ai-digest/
├── AI_RULES.md                 # 项目核心架构约束
├── config/
│   ├── feeds.json              # RSS/Atom 信源清单（含 use_proxy / max_entries 标记）
│   ├── keywords.json           # 粗筛正则关键词、权重与防霸屏上限
│   └── profiles.json           # 多人订阅偏好与自定义提示词配置
├── data/                       # 运行时自动生成 seen_urls.json（已 gitignore）
├── src/
│   ├── main.py                 # 主入口
│   ├── fetcher.py              # 抓取、去重、正则粗筛
│   ├── summarizer.py           # 单次 DeepSeek 摘要精选
│   └── notifiers/
│       ├── __init__.py         # BaseNotifier 抽象基类
│       ├── telegram.py         # Telegram HTML 推送（2 行一条）
│       └── wecom.py            # 企业微信推送占位（TODO）
├── worker/
│   └── index.js                # Cloudflare Worker 中转脚本
├── requirements.txt
├── env.example
└── README.md
```

---

## 一、部署 Cloudflare Worker 中转层

1. 登录 Cloudflare Dashboard -> **Workers & Pages** -> 创建一个新 Worker。
2. 将 `worker/index.js` 内容粘贴部署。
3. 在 Worker 的 **Settings -> Variables and Secrets** 中添加：
   - `PROXY_KEY`：自定义强随机密钥（如 `openssl rand -hex 24`）
   - `TG_BOT_TOKEN`：你的 Telegram Bot Token（从 `@BotFather` 获取）
4. （强烈建议）在 Worker 绑定一个自己的自定义域名（因国内部分地区 `*.workers.dev` 可能被阻断）。
5. 验证中转层是否可用：
   ```bash
   curl -H "X-Proxy-Key: YOUR_PROXY_KEY" "https://your-worker-domain/health"
   ```

---

## 二、本地测试

```bash
# 1. 创建虚拟环境并安装依赖
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 配置环境变量
cp env.example .env
# 编辑 .env 填入 DEEPSEEK_API_KEY、CF_WORKER_URL、PROXY_KEY、TG_CHAT_ID 等

# 3. 仅测试抓取与粗筛（不消耗 DeepSeek Token）
python -m src.main --skip-llm --verbose

# 4. 完整试运行（调用 1 次 DeepSeek 并预览 Telegram HTML，不实际推送、不写 seen_urls.json）
python -m src.main --dry-run

# 5. 正式运行并推送
python -m src.main
```

> 提示：若在阿里云环境下发现 V2EX 直连超时，可将 `config/feeds.json` 中 V2EX 条目的 `use_proxy` 改为 `true`。

---

## 三、阿里云服务器部署与 Crontab

### 首次部署

```bash
# 登录阿里云服务器
cd /opt
git clone <你的仓库地址> ai-digest
cd ai-digest

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

cp env.example .env
vim .env   # 填入真实配置
mkdir -p logs
```

### 日常更新（`git pull`）

```bash
cd /opt/ai-digest
git pull origin main
.venv/bin/pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

### 配置 Crontab 定时推送

执行 `crontab -e`，添加以下定时任务（例如每天北京时间早上 08:30 运行）：

```cron
CRON_TZ=Asia/Shanghai
30 8 * * * cd /opt/ai-digest && /opt/ai-digest/.venv/bin/python -m src.main >> /opt/ai-digest/logs/digest.log 2>&1
```
