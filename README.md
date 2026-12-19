# Trade Lead Hunter · 外贸猎客

> 装进 AI 助手就能用的**外贸获客技能包**：找海外买家 → 提取联系方式 → AI 打分分级 → 写个性化开发信 → 安全批量发送。
> **不需要任何大模型 API Key**：分析和写作由你正在用的 AI（Claude Code / Codex / Antigravity 等）完成，脚本只负责抓取、存储和发送。

An AI-agent skill for foreign-trade B2B lead generation. Find overseas importers/distributors, enrich
contacts from their websites, score them against your ideal customer profile, write personalized
cold emails and send them safely over SMTP. **No LLM API key required** — the host agent does the
thinking; bundled stdlib-only Python scripts do the crawling, storage and sending.

---

## ✨ 特点

| | |
|---|---|
| 🔎 **两种找客户方式** | AI 联网搜索（多语种关键词手册、展会名录、竞品经销商）+ 可选的 Google 地图采集 |
| 📇 **官网联系方式提取** | 首页 + 联系/关于/Impressum 页，支持 `mailto`、`name [at] domain` 混淆写法、Cloudflare 加密邮箱、电话、WhatsApp、LinkedIn/Facebook/Instagram 等 |
| 🎯 **证据化打分** | 产品匹配、买家类型、进口信号、规模活跃度、可触达性五维 100 分制，A/B/C/D 分级，每条都写明依据 |
| ✍️ **个性化开发信** | 以客户官网上的真实细节开头，60–120 词，一个明确的问题式 CTA |
| 📮 **安全发送** | 默认演练模式；退订名单、防重复发送、每日上限、随机间隔、退订脚注、发送日志 |
| 🖥️ **中文可视化面板** | 浏览器里看统计、搜索筛选客户、改分级和备注、审阅和修改开发信、管理退订名单、导出 CSV（只在本机运行） |
| 🚫 **不编造** | 不猜邮箱、不编客户，所有数据带来源链接，推断内容标注"待核实" |
| 🪶 **轻量** | 纯 Python 标准库（仅地图采集需 Playwright），数据都是本地 CSV，Excel 直接打开 |

整合并改进了这些开源项目的思路：superleads（来源标注、不猜邮箱）、foreign-trade-lead-agent（一句话找客户、批量开发信）、
b2b-buyer-discovery（买家发现 + 开发信）、OpenOutreach（ICP 匹配解释 + 邮箱直发）、google-maps-scraper 系列（地图采集与官网邮箱抓取）。

## 🚀 安装

需要 Python 3.9+。

```powershell
git clone https://github.com/knoblebeguelin-eng/trade-lead-hunter.git
cd trade-lead-hunter
.\install.ps1                 # Windows：装到 Claude Code、Codex、Antigravity
# ./install.sh                # macOS / Linux
```

| AI 应用 | 安装位置 |
|---|---|
| Claude Code | `~/.claude/skills/trade-lead-hunter` |
| OpenAI Codex | `~/.codex/skills/trade-lead-hunter` |
| Google Antigravity | `~/.gemini/config/skills/trade-lead-hunter` |
| 只给某个项目用 | `.\install.ps1 -Project D:\path\to\project`（写入 `.agents/skills` 和 `.claude/skills`） |

其他支持 Agent Skills（`SKILL.md`）标准的应用，把 `skills/trade-lead-hunter` 文件夹复制到它的技能目录即可。

可选，启用 Google 地图采集：
```
pip install -r requirements-maps.txt
python -m playwright install chromium
```

## 💬 使用

装好后直接对 AI 说：

- "帮我开一个获客项目：我们做 LED 面板灯，目标德国和波兰的灯具批发商和进口商"
- "用谷歌地图找迪拜的家具批发商，60 家"
- "把新找到的客户都抓一下联系方式，然后按匹配度打分"
- "给 A 级客户写开发信，先给我看 3 封"
- "先演练一遍，没问题就发前 20 封"

AI 会按五个阶段推进，每一步都会给你看结果：

```mermaid
flowchart LR
  A["0 建项目<br/>产品与客户画像"] --> B["1 找客户<br/>联网搜索 / 地图"]
  B --> C["2 补全联系方式<br/>enrich.py"]
  C --> D["3 打分分级<br/>AI 按评分表"]
  D --> E["4 写开发信<br/>AI 写草稿"]
  E --> F["5 发送<br/>send.py 演练→确认→发送"]
```

### 中文可视化面板

不想看表格的话，对 AI 说“打开客户面板”，或者自己运行：

```
python skills/trade-lead-hunter/scripts/dashboard.py --root trade-leads
```

浏览器会打开 http://127.0.0.1:8765 ，可以：
- 看概览：客户总数、找到邮箱数、各分级和各状态的数量、国家分布
- 客户列表：搜索、按分级/状态/国家筛选、排序；点开看详情和官网快照，直接改分级、状态、备注
- 开发信草稿：每封的检查结果一目了然，可直接修改
- 发送记录、退订名单、导出 CSV

面板只在你自己电脑上运行，别人访问不到；为了安全，**面板里不能发信**，发信仍走“演练 → 确认 → 发送”流程。

### 数据放在哪

每个项目一个文件夹（默认在当前目录的 `trade-leads/<项目名>/`）：

```
profile.md       产品与客户画像（开发信只能用这里写过的卖点）
leads.csv        全部客户（Excel 可直接打开）
pages/           官网文字快照（AI 打分用）
drafts/          开发信草稿；发出后移到 drafts/sent/
sent_log.csv     发送日志
suppression.txt  退订 / 退信名单，永不再发
smtp.json        邮箱 SMTP 配置（已在 .gitignore 中，不会提交）
```

### 脚本也可以手动用

```bash
S=skills/trade-lead-hunter/scripts
python $S/leads.py init trade-leads/led-de
python $S/leads.py add trade-leads/led-de --company "ACME GmbH" --website acme.de --country Germany --source web_search --source-url https://...
python $S/maps_scraper.py "lighting wholesaler in Munich" --max 40 --campaign trade-leads/led-de --country Germany
python $S/enrich.py trade-leads/led-de
python $S/leads.py list trade-leads/led-de --sort score
python $S/send.py trade-leads/led-de                 # 演练
python $S/send.py trade-leads/led-de --send --limit 20
python $S/leads.py export trade-leads/led-de --out output/leads.csv --grade A,B
```

## 📮 发送前必读

1. 尽量用**单独的发信域名或邮箱**，别用主域名发。
2. 配好 **SPF / DKIM / DMARC**。
3. **预热**：新邮箱第一周每天 10–20 封，之后逐周增加，每个邮箱每天不超过约 100 封。
4. SMTP 密码用**授权码 / 应用专用密码**，自己填进 `smtp.json`，不要贴到聊天里。
5. 遵守 CAN-SPAM / GDPR / CASL：签名写清公司和地址，提供退订方式，收到退订立即加入 `suppression.txt`。

详见 [`references/sending.md`](skills/trade-lead-hunter/references/sending.md)。

## ⚖️ 合规与免责

本项目只收集企业**公开发布**的商务联系方式，用于一对一的 B2B 商务沟通。使用 Google 地图等第三方服务时，请自行遵守其服务条款；
遇到验证码脚本会直接停止，不会绕过。请遵守目标国家的反垃圾邮件和数据保护法规。作者不对滥用负责。

## 📄 License

MIT
