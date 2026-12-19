# Trade Lead Hunter · 外贸猎客

> 零 API Key、带**中文可视化客户管理与销售看板**的**外贸获客全流程 AI 技能包**：
> 找海外买家 → 官网深挖联系方式 → **独立邮箱有效性验证（DNS MX）** → AI 证据化打分分级 → 个性化英文开发信 → 安全限流群发 → **收件箱回信拉取与意向识别**。

An AI-agent skill & local visual CRM for foreign-trade B2B lead generation. Find overseas importers
and distributors, extract contacts, verify email deliverability via DNS MX, score leads against your
ideal customer profile, draft & safely send cold emails over SMTP, and automatically classify buyer
replies via IMAP. **No external LLM API key required** — your AI assistant (Claude Code / Codex /
Antigravity) does the reasoning; stdlib-only Python scripts handle crawling, verification, CRM,
sending and inbox sync.

![外贸猎客动态演示](images/demo.gif)

> 🎬 高清完整演示视频：[`videos/demo.mp4`](videos/demo.mp4) ｜ 📖 真实实战案例：[`examples/led-germany-case.md`](examples/led-germany-case.md)

---

## ✨ 核心能力

| 模块 | 说明 |
|---|---|
| 🖥️ **中文可视化客户管理（CRM + 看板）** | 本地浏览器中文面板：界面内新建项目、新增/导入/批量编辑客户、**列表视图与销售跟进看板（Kanban）切换**、在线编辑产品画像、审阅草稿、管理退订黑名单与导出 Excel CSV |
| 🔎 **双引擎海外找客户** | AI 多语种联网检索（内置 12 语种进口商/批发商关键词手册、展会名录、竞品经销商）+ Google 地图城市商家批量采集 |
| 📇 **官网深度联系方式提取** | 自动巡检首页与 `/contact`、`/about`、德国 `/impressum` 页，解析 `mailto`、`name [at] domain` 混淆、Cloudflare 加密邮箱、电话、WhatsApp 与 LinkedIn/Facebook/Instagram |
| 🛡️ **独立邮箱有效性验证** | 独立校验 RFC 语法、常见域名拼写纠错（如 `gmial.com`）、100+ 一次性临时邮箱拦截、系统/隐私角色邮箱拦截、**真实域名 DNS MX / 空 MX（Null MX）/ NXDOMAIN 检测**（免疫国内 `198.18.0.0/15` Fake-IP 代理污染） |
| 🎯 **五维证据化打分分级** | 产品匹配、买家类型、进口信号、规模活跃度、可触达性 100 分制 A/B/C/D 分级，自动筛除同行制造工厂，每条评分附官网依据 |
| ✍️ **千人千面开发信与安全发送** | 以客户官网真实业务切入，60–120 词；默认演练预览，强制校验参数边界、退订黑名单、防重复发送、每日上限、随机间隔与合规退订脚注 |
| 📬 **收件箱同步与回信意向识别** | 通过 IMAP（自动复用 `smtp.json` 凭据）或导入 `.eml` 拉取回信，自动剥离历史引用文本，多语种识别**🔥高意向询盘、❓询问细节、👉转交采购（自动提取新邮箱）、🏖️自动回复、🙅无意向、🚫退订与⚠️系统退信** |
| 📦 **零门槛一键安装包** | Windows 双击 `一键安装.bat` 自动检测/安装 Python、部署 AI 技能并生成桌面快捷方式；双击 `启动客户面板.bat` 直开可视化系统 |

---

## 📸 界面与实战效果展示

### 1. 项目概览与多维统计（`概览`）
直观展示客户总数、MX 验证有效邮箱数、A/B 级优质客户、待发草稿、发送进度及高意向回信统计：

![项目概览面板](images/dashboard-overview.png)

### 2. 可视化客户管理与邮箱验证徽章（`客户管理 - 列表视图`）
支持全文搜索、按分级/状态/邮箱验证结果/回信意向多维筛选，支持批量修改状态/分级、一键验证域名 MX 记录、新增客户与导入 CSV/JSON：

![可视化客户管理列表](images/dashboard-crm-table.png)

### 3. 销售漏斗跟进看板（`客户管理 - 跟进看板 Kanban`）
告别纯 CSV 表格管理，按外贸开发全周期（`新线索 → 已补全 → 已打分 → 已写信 → 已发送 → 已回复 → 约谈中 → 已成交`）可视化推进：

![销售跟进看板](images/dashboard-kanban.png)

### 4. 收件箱自动同步与买方意向识别（`收件箱与意向`）
自动剥离我方历史邮件引用，精准区分客户询价、同事转交（自动提取采购负责人新邮箱）、休假自动回复、退订与退信：

![收件箱与回信意向识别](images/dashboard-inbox.png)

### 5. 开发信草稿全中文合规体检（`开发信草稿`）
发信前自动拦截一次性邮箱、域名拼写错误、无 MX 记录死域名、隐私/招聘邮箱、未替换占位符与垃圾邮件高危词：

![开发信草稿检查](images/dashboard-drafts.png)

### 📊 真实案例：德国 LED 面板灯进口商开发全流程
从一句话建项、慕尼黑 Google 地图与德语搜索获客、Impressum 页邮箱提取与 MX 验证，到自动排除同行工厂（`Litegear GmbH` 评 30 分 D 级跳过）、锁定定制面板灯进口商（`LED-Grosshandel` 评 88 分 A 级）并撰写针对性开发信与处理回信，完整实录见：
👉 **[`examples/led-germany-case.md`](examples/led-germany-case.md)**

---

## 🚀 零门槛一键安装

### 方式一：Windows 一键安装包（推荐，无需命令行基础）
1. 在 GitHub 页面右上角点击 **[Releases](https://github.com/knoblebeguelin-eng/trade-lead-hunter/releases)** 下载最新 **`trade-lead-hunter-oneclick.zip`**（或点击绿色 `Code -> Download ZIP`），解压到任意文件夹。
2. 双击运行 **`一键安装.bat`**：
   - 若电脑未安装 Python，向导可一键调用系统 `winget` 自动安装 Python 3.12；
   - 自动将技能部署到 Claude Code、OpenAI Codex、Google Antigravity 及通用 `~/.agents/skills`；
   - 可按提示选择是否一键安装 Google 地图采集组件与**桌面快捷方式**。
3. 日常使用：直接双击 **`启动客户面板.bat`**（或桌面“外贸猎客-客户管理面板”图标），浏览器即自动打开中文可视化客户管理系统！

### 方式二：命令行安装（Windows / macOS / Linux）

```powershell
git clone https://github.com/knoblebeguelin-eng/trade-lead-hunter.git
cd trade-lead-hunter
.\install.ps1                 # Windows（加 -WithMaps 可同时安装地图采集组件）
# ./install.sh                # macOS / Linux（加 --with-maps 可同时安装地图采集组件）
```

| AI 应用 | 自动部署路径 |
|---|---|
| Claude Code | `~/.claude/skills/trade-lead-hunter` |
| OpenAI Codex | `~/.codex/skills/trade-lead-hunter` |
| Google Antigravity | `~/.gemini/config/skills/trade-lead-hunter` |
| 通用 Agent Skills 标准 | `~/.agents/skills/trade-lead-hunter` |
| 仅当前项目生效 | `.\install.ps1 -Project D:\path\to\project` |

---

## 💬 怎么用

装好后在 AI 助手里直接用中文对话，或配合中文可视化面板使用：

- **建项与找客户**：“帮我开一个获客项目：我们做商用 LED 面板灯，找德国和波兰的灯具进口商和批发商”
- **地图采集**：“用谷歌地图找迪拜的家具批发商，60 家”
- **提取与验邮箱**：“把新找到的客户都抓一下官网联系方式，跑一遍邮箱有效性验证，然后按匹配度打分”
- **写信与发送**：“给 A 级且邮箱有效的客户写开发信，先给我看 3 封” → “先演练一遍，没问题就发前 20 封”
- **查收件箱回信**：“帮我同步一下收件箱回信，看看有哪些高意向客户，给询价的客户起草回复”
- **打开可视化面板**：“打开客户面板”（或双击 `启动客户面板.bat`）

```mermaid
flowchart LR
  A["0 建项目<br/>产品与客户画像"] --> B["1 找客户<br/>多语种搜索 / 地图"]
  B --> C["2 提取与验邮箱<br/>enrich + verify_emails"]
  C --> D["3 证据化打分<br/>AI 五维评级"]
  D --> E["4 写开发信<br/>AI 个性化草稿"]
  E --> F["5 安全发送<br/>演练 → 确认 → SMTP"]
  F --> G["6 收件箱闭环<br/>IMAP 回信与意向识别"]
```

### 命令行工具速查（均可独立运行）

```bash
S=skills/trade-lead-hunter/scripts
python $S/leads.py init trade-leads/led-de
python $S/maps_scraper.py "lighting wholesaler in Munich" --max 40 --campaign trade-leads/led-de --country Germany
python $S/enrich.py trade-leads/led-de --workers 8
python $S/verify_emails.py trade-leads/led-de --prune-invalid   # 独立校验邮箱语法/一次性邮箱/DNS MX
python $S/send.py trade-leads/led-de                            # 默认演练预览（不发信）
python $S/send.py trade-leads/led-de --send --limit 20          # 确认后正式限流发送（严格校验正整数边界）
python $S/inbox.py fetch trade-leads/led-de --days 30           # 同步 IMAP 收件箱并识别客户回信意向
python $S/dashboard.py --root trade-leads                       # 启动本地中文可视化 CRM 与看板
```

---

## 📮 发信送达率、数据核实与客观说明

1. **发信域名与预热**：建议使用单独的外贸发信域名并配齐 **SPF / DKIM / DMARC**；新邮箱首周每天 10–20 封逐步预热，单邮箱日发不超过 100 封。`smtp.json` 请填写邮箱**授权码 / 应用专用密码**（详见 [`references/sending.md`](skills/trade-lead-hunter/references/sending.md)）。
2. **关于数据核实与转化率的客观说明**：
   - 本工具能显著缩短“海外找买家、筛同行、找邮箱、验域名 MX、写个性化开发信与分类回信”的重复人工时间，并坚持**不猜邮箱、不编客户、强制标注来源与待核实项**。
   - 但 AI 联网检索结果、企业官网公开信息的时效性以及规则/AI 对采购意向的判定仍可能存在偏差，**重要大客户在正式报价与签约前仍建议人工核实背调**。
   - 外贸最终成交率取决于产品竞争力、定价、认证、样品跟进与市场周期，任何获客工具都无法承诺固定成交转化比例。

## ⚖️ 合规与免责

本项目仅处理企业**公开发布**的商务联系信息，用于一对一相关性 B2B 商务沟通。遇到搜索引擎或目标网站验证码时脚本会立即合规停止，绝不绕过。使用时请遵守第三方平台条款及目标国家反垃圾邮件与数据保护法规（CAN-SPAM / GDPR / PECR / CASL），收到退订请求须立即停止联系。

## 📄 License

MIT
