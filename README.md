# Trade Lead Hunter · 外贸猎客

> **一站式中文可视化 AI 外贸获客工作台**（在一个网页界面内直接完成「开始寻找客户 → AI 分析客户 → 生成开发信 → 分析客户回复 → 生成今日跟进计划」，后台支持免额外 API 费调用本机已登录 AI 助手或自配任意大模型 API Key）。

### 🔍 三部分架构与零门槛体验
1. **面板内一键 AI 获客工作台（`v2.0` 核心升级）**：打开本地浏览器即可直接输入产品名称和目标国家，点击 **「开始寻找客户」「AI 分析客户」「生成开发信」「分析客户回复」「生成今日跟进计划」**，后台异步执行并实时展示进度条与日志，普通外贸人员无需接触任何命令行。
2. **双模式 AI 引擎自由切换**：
   - **免额外 API 费模式**：自动检测并后台安全调用本机已登录的 **Claude Code / OpenAI Codex / Google Gemini CLI**（也可在各 AI 助手中以 Agent Skill 方式直接对话调用）；
   - **独立 API Key 模式**：未安装编程工具的普通外贸电脑，可在面板右上角 **「⚙️ AI 引擎」** 中直接填入 **DeepSeek / OpenAI 兼容接口（通义千问、硅基流动、Ollama 等）/ Gemini / Claude** API Key 独立运行。
3. **实际收发邮件（人工确认 · 安全隔离）**：面板负责生成草稿与合规体检，绝不自动群发；批量限流发信（SMTP）与同步收件箱（IMAP）需在本地 `smtp.json` 配置自有企业邮箱，默认仅演练预览，确认后才发送。

![外贸猎客动态演示](images/demo.gif)

> 🎬 高清完整演示视频：[`videos/demo.mp4`](videos/demo.mp4) ｜ 📖 德国灯具查证与演练实录：[`examples/led-germany-case.md`](examples/led-germany-case.md)
> *（注：上方界面截图与演示视频中的询盘来信及“已回复 / 约谈中 / 已成交”跟进状态均为**虚构演示数据**，仅供展示软件流程，非真实商业成交结果。）*

---

## ✨ 核心能力

| 模块 | 说明 |
|---|---|
| 🚀 **面板内一键 AI 工作台（`v2.0`）** | 在同一界面内输入产品与目标国家，一键触发 **开始寻找客户、AI 分析客户、生成开发信、分析客户回复、生成今日跟进计划**，后台异步调度双模式 AI 引擎并实时回显进度日志 |
| 🖥️ **中文可视化客户管理（CRM + 看板）** | 与 AI 助手共享统一数据目录；支持新建/切换项目、一键加载**可随时清除的虚构示例项目**、新增/导入（支持中文表头、Excel 制表符粘贴、前 3 行预览与列匹配、逐行失败诊断）/批量编辑客户、**列表与跟进看板（Kanban）切换**、按完整筛选条件导出 CSV |
| 🔎 **双引擎海外找客户** | 配合 AI 助手多语种联网检索（内置 12 语种进口商/批发商关键词手册、展会名录、竞品经销商）+ 可选的 Google 地图城市商家采集 |
| 📇 **官网深度联系方式提取** | 自动巡检首页与 `/contact`、`/about`、德国 `/impressum` 页，解析 `mailto`、`name [at] domain` 混淆、Cloudflare 加密邮箱、电话、WhatsApp 与 LinkedIn/Facebook/Instagram |
| 🛡️ **域名收信配置与地址规则检测** | 独立校验 RFC 语法、常见域名拼写纠错（如 `gmial.com`）、100+ 一次性临时邮箱拦截、系统/隐私角色邮箱拦截，以及**域名 DNS MX / 空 MX（Null MX）/ 不存在域名检测**（兼容国内 `198.18.0.0/15` 代理环境） |
| 🎯 **五维证据化打分分级** | 产品匹配、买家类型、进口信号、规模活跃度、可触达性 100 分制 A/B/C/D 分级，筛除同行制造工厂，每条评分附官网依据 |
| ✍️ **开发信与人工询盘回复隔离** | 已回复客户自动暂停批量开发信；提供独立的**人工询盘回复草稿通道（`kind: reply` / `--replies`）**及一键复制去外部邮箱发送按钮，不会重新混入批量群发队列 |
| 📬 **收件箱同步与退订最高优先级** | IMAP 同步或 `.eml` 导入回信，自动剥离引用原文，多语种识别**🔥高意向询盘、❓询问细节、👉转交采购（提取新邮箱）、🏖️自动回复、🙅无意向、🚫退订与⚠️系统退信**；退订状态按时间序锁定且优先写入独立黑名单，任何草稿不可绕过 |
| 📦 **分级自检一键安装包** | Windows 双击 `一键安装.bat` 自动校验 Python 3.9+（跳过损坏的系统占位程序）、部署稳定的桌面启动入口，并分项报告“技能文件 / 客户面板 / 地图组件”实际可用状态 |

---

## 📸 界面展示（演示样本数据）

### 1. 项目概览与多维统计（`概览`）
展示客户总数、域名具备收信配置（MX）的客户数、A/B 级匹配客户、草稿箱、发送进度及回信统计：

![项目概览面板](images/dashboard-overview.png)

### 2. 可视化客户管理、Excel 导入与筛选导出（`客户管理 - 列表视图`）
支持中文表头 CSV 与 Excel 直接复制导入（带 3 行预览与失败行号提示），支持全文搜索、多维筛选及导出与当前界面完全一致的筛选结果：

![可视化客户管理列表](images/dashboard-crm-table.png)

### 3. 销售漏斗跟进看板（`客户管理 - 跟进看板 Kanban`）
按 `新线索 → 已补全 → 已打分 → 已写信 → 已发送 → 已回复 → 约谈中 → 已成交` 可视化推进；已退订客户自动隔离出优先联系队列：

![销售跟进看板](images/dashboard-kanban.png)

### 4. 收件箱同步、意向识别与人工询盘回复（`收件箱与意向`）
自动剥离历史邮件引用，区分询价、同事转交（自动提取新采购邮箱）、休假自动回复与退订，并支持一键生成独立的人工回复草稿：

![收件箱与回信意向识别](images/dashboard-inbox.png)

### 5. 开发信与人工回复草稿合规体检（`开发信与回复草稿`）
发信前自动拦截退订黑名单、一次性邮箱、域名拼写错误、无收信配置死域名、隐私/招聘邮箱与未替换占位符：

![开发信草稿检查](images/dashboard-drafts.png)

### 📊 德国 LED 面板灯查证与演练实录
明确区分【真实公开查证的企业与域名资料】、【未实际发出的本地演练草稿】与【虚构回信闭环演示】，详见：
👉 **[`examples/led-germany-case.md`](examples/led-germany-case.md)**

---

## 🚀 零门槛一键安装

需要 **Python 3.9+**（Windows 一键向导可在缺失时调用 `winget` 引导安装）。

### 方式一：Windows 一键安装包（推荐）
1. 在 GitHub 页面右上角点击 **[Releases](https://github.com/knoblebeguelin-eng/trade-lead-hunter/releases)** 下载最新 **`trade-lead-hunter-oneclick.zip`**，解压到任意目录。
2. 双击运行 **`一键安装.bat`**：
   - 自动检测可用的 Python 3.9+ 解释器（自动跳过无效的 Microsoft Store 占位程序）；
   - 将技能部署到 Claude Code、OpenAI Codex、Google Antigravity 及 `~/.agents/skills`，并在 `~/.trade-lead-hunter/` 生成稳定的面板启动程序（后续移动或删除下载解压包也不影响桌面快捷方式与已有客户数据）；
   - 安装结束时分项显示 **“技能文件已复制 / 客户面板可启动 / 地图组件可用”** 真实状态。
3. 打开面板：双击桌面 **“外贸猎客-客户管理面板”** 快捷方式（或目录内 `启动客户面板.bat`）。首次打开可一键加载**可随时清除的虚构示例项目**，或一键复制**中文搜客指令**粘贴给 AI 助手！

### 方式二：命令行安装（Windows / macOS / Linux）

```powershell
git clone https://github.com/knoblebeguelin-eng/trade-lead-hunter.git
cd trade-lead-hunter
.\install.ps1                 # Windows（加 -WithMaps 可同时安装地图采集组件）
# bash install.sh             # macOS / Linux（加 --with-maps 可同时安装地图采集组件；启动面板运行 bash start-dashboard.sh）
```

---

## 💬 典型工作流

AI 助手与桌面面板默认共用同一数据目录（`~/.trade-lead-hunter/config.json`，可通过 `leads.py root` 或面板顶部“📁 数据目录”查看和切换）：

```mermaid
flowchart LR
  A["0 建项目<br/>产品与客户画像"] --> B["1 找客户<br/>AI 多语种搜索 / 地图"]
  B --> C["2 提取与检测<br/>enrich + 域名MX检测"]
  C --> D["3 证据化打分<br/>AI 五维评级"]
  D --> E["4 写开发信<br/>AI 个性化草稿"]
  E --> F["5 安全发送<br/>演练 → 确认 → SMTP"]
  F --> G["6 收件箱闭环<br/>意向识别 + 独立人工回复"]
```

### 命令行工具速查

```bash
S=skills/trade-lead-hunter/scripts
python $S/leads.py root                                         # 查看统一数据目录（AI 与面板共用）
python $S/leads.py init LED面板-德国                             # 在统一数据目录创建项目
python $S/maps_scraper.py "lighting wholesaler in Munich" --max 40 --campaign LED面板-德国 --country Germany
python $S/enrich.py LED面板-德国 --workers 8
python $S/verify_emails.py LED面板-德国 --prune-invalid          # 检测语法、一次性邮箱与域名 DNS MX 配置
python $S/send.py LED面板-德国                                   # 批量开发信演练预览（自动跳过人工回复草稿）
python $S/send.py LED面板-德国 --send --limit 20                 # 确认后发送批量开发信
python $S/inbox.py fetch LED面板-德国 --days 30                  # 同步收件箱回信并按时间序与退订优先规则更新
python $S/send.py LED面板-德国 --replies                         # 单独预演人工询盘回复草稿（不混入批量开发信）
python $S/dashboard.py                                          # 启动中文可视化客户管理面板
```

---

## 📮 边界说明与发信必读

1. **关于“域名具备收信配置（MX）”的准确含义**：`verify_emails.py` 与面板按每位客户的最佳地址检查语法、角色邮箱、一次性邮箱及域名 DNS MX / 空 MX 记录。通过检测代表**该企业域名具备接收邮件的服务器配置**，但不能据此 100% 确认某一具体邮箱账号在对方服务器内一定存在，也不能保证邮件必然进入收件箱。
2. **关于数据核实与转化率**：AI 搜索结果、官网公开信息的时效性及回信意向分类仍需业务员在报价签约前核实；外贸成交率受产品竞争力、价格、认证与跟进质量影响，任何工具均无法承诺固定成交率。
3. **发信安全**：建议使用独立发信域名并配齐 **SPF / DKIM / DMARC**，新邮箱从每天 10–20 封逐步预热；`smtp.json` 请填写**邮箱授权码 / 应用专用密码**（详见 [`references/sending.md`](skills/trade-lead-hunter/references/sending.md)）。

## ⚖️ 合规与免责

本项目仅处理企业**公开发布**的商务联系信息，用于一对一相关性 B2B 商务沟通。遇到搜索引擎或网站验证码时脚本会立即停止，绝不绕过。使用时请遵守第三方平台条款及目标国家法规（CAN-SPAM / GDPR / PECR / CASL），收到退订请求须立即停止联系。

## 📄 License

MIT
