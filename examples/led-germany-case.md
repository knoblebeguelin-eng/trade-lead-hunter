# 实战案例与演练记录：德国 LED 面板灯进口商开发流程

> **真实性与数据边界声明（阅读前必看）**
> 为严格区分客观查证资料与软件功能演示，本记录按以下三类明确标注：
> 1. **【真实公开查证】**：德国企业名称、官网业务定位、德国法定 Impressum 页面公开角色邮箱（个人姓名邮箱已脱敏）及域名 DNS MX 收信配置检测结果，均来自真实公开网络查询。
> 2. **【本地演练草稿（未实际发送）】**：下方的英文开发信仅在本地运行 `send.py` 预演检查（Dry Run），**并未向上述真实企业实际投递邮件**。
> 3. **【虚构回信与状态示例】**：第 6 节的收件箱来信、意向分类及面板截图中的“已回复 / 约谈中 / 已成交”卡片均为**用于演示软件闭环逻辑的虚构样本**，不代表任何真实商业询盘或成交结果。

---

## 1. 项目背景与客户画像（Stage 0 · 设定场景）

- **出口产品**：商用防眩光 LED 面板灯（`UGR < 19`，600×600 / 620×620 / 1200×300 mm，支持 DALI 调光）
- **核心卖点**：CE / ENEC / RoHS 认证齐全，支持贴牌（Private Label）及非标尺寸定制，起订量 300 片，交期 25 天
- **目标市场**：德国（Germany）、波兰（Poland）
- **目标买家**：灯具进口商（Importeur）、B2B 照明批发商（Großhandel）、工程渠道商
- **明确排除**：自有工厂型照明制造商（同行竞争对手）、纯 C 端小零售店

---

## 2. 多语种线索发现与地图采集（Stage 1 · 【真实公开查证】）

配合支持技能的 AI 助手组合德语与英语关键词检索，并结合 Google 地图按城市采集本地照明批发商：

- 德语联网检索词：`LED Panel Großhandel Deutschland`、`LED Lichtplatten Importeur`、`site:.de LED Großhandel Impressum`
- Google 地图采集实测（慕尼黑）：
  ```bash
  python skills/trade-lead-hunter/scripts/maps_scraper.py "LED lighting wholesaler in Munich" --max 20 --campaign LED面板-德国 --country Germany
  ```
  实际提取到 `LICHTZENTRALE Lichtgroßhandel GmbH`、`Davies GmbH`、`LIGHTSTOCK GmbH`、`Pro Lighting E. K.` 等本地商家公开官网、电话与慕尼黑街道地址，并按官网域名自动合并分店重复项。

---

## 3. 官网提取与域名收信配置检测（Stage 2 · 【真实公开查证】）

运行 `enrich.py` 访问每家企业的 `/kontakt`、`/impressum` 与 `/ueber-uns`，随后运行 `verify_emails.py` 检查语法、一次性邮箱规则与**域名 DNS MX 收信配置**：

> **检测边界说明**：“域名具备收信配置（MX）”仅表明该企业域名已配置邮件接收服务器且地址符合语法与角色规范，**不能据此 100% 确认具体邮箱账号在对方服务器内部一定存在或邮件必然进入收件箱**。

| 企业名称（公开资料） | 官网域名 | 官网公开角色邮箱（节选） | 域名收信配置检测 | 查证说明 |
|---|---|---|---|---|
| LED-Grosshandel (LIANG-Deutschland UG) | `led-grosshandel.com` | `info@led-grosshandel.com` | `✓ 域名可收信(MX)` (`kasserver.com`) | 德国本地 B2B 批发兼进口商 |
| LICHTZENTRALE Lichtgroßhandel GmbH | `lichtzentrale.de` | `info@lichtzentrale.de` | `✓ 域名可收信(MX)` | 慕尼黑照明专业批发商 |
| LED-Centrum | `led-centrum.de` | `info@led-centrum.de` | `✓ 域名可收信(MX)` | 面向电工与工程商的 B2B 渠道 |
| Ledgrosshandel.de | `ledgrosshandel.de` | `info@ledgrosshandel.de` | `✓ 域名可收信(MX)` | 德国照明经销商批发平台 |
| Litegear GmbH | `litegear.de` | `verkauf@litegear.de` | `✓ 域名可收信(MX)` | 官网写明自 2009 年自主研发生产（待打分筛除） |
| Cologne LED | `cologne-led.de` | - | - | 网站开启 Cloudflare 人机验证，脚本合规停止并提示人工查看 |

---

## 4. AI 证据化五维打分与同行排除（Stage 3 · 基于公开官网快照）

AI 阅读 `pages/<域名>.txt` 官网快照，按 100 分制五维评分表逐家给出带官网依据的评级：

| 企业 | 分数 | 分级 | 建议动作 | AI 证据化打分依据（摘自官网公开快照） |
|---|---|---|---|---|
| **LED-Grosshandel** | **88** | **A** | 优先撰写开发信 | 官网明确主营 B2B LED 批发与进口，专门提供按尺寸定制的 LED 面板灯（LED-Panels nach Maß），与非标定制能力契合 |
| **LICHTZENTRALE GmbH** | **84** | **A** | 优先撰写开发信 | 慕尼黑本地电子与照明批发商，服务工程安装商与商业照明项目 |
| **LED-Centrum** | **78** | **B** | 次轮跟进 | 设有专门的 B2B 经销商与电工批发账户体系，主营德国 62×62cm 标准商用面板灯 |
| **Ledgrosshandel.de** | **74** | **B** | 次轮跟进 | 面向贸易商的在线照明批发平台，提供经销商批量折扣 |
| **BeleuchtungDirekt** | **56** | **C** | 暂缓开发 | 线上大型商城，主推 Philips / Ledvance 等一线品牌，新供应商切入周期较长 |
| **Litegear GmbH** | **30** | **D** | **不合适 (skip)** | **自动排除同行**：官网明确说明自 2009 年起自主研发制造 LED 灯具，属同行生产商而非纯采购商 |

---

## 5. 个性化开发信演练草稿（Stage 4 · 【本地演练草稿，未实际发出】）

针对 `LED-Grosshandel`，以官网公开的“提供定制尺寸面板灯”作为开信切入点生成草稿，并通过 `send.py` 演练模式（Dry Run）做合规检查：

```markdown
---
to: info@led-grosshandel.com
lead_id: led-grosshandel.com
subject: Custom-size UGR<19 LED panels (620x620 & bespoke) for LED-Grosshandel
followup: 0
---
Hi LED-Grosshandel team,

I noticed on your site that you supply made-to-measure LED panels alongside standard commercial fixtures — a segment many European wholesalers struggle to source with short lead times.

We are Bright Optoelectronics (Demo), manufacturing UGR<19 flicker-free LED panels (CE, ENEC, RoHS) including German 620x620mm grid sizes and custom dimensions at a 300-piece MOQ with 25-day production.

Would our custom-size panel price list and IES photometric files be useful for your purchasing team?

Best regards,
Export Team (Dry-Run Example)
```

---

## 6. 收件箱意向识别与人工回复队列隔离（Stage 5 & 6 · 【虚构回信与状态示例】）

以下使用虚构 `.eml` 样本验证收件箱闭环与退订保护机制：

- **🔥 高意向询盘（`interested`）**：模拟买家来信询问 `620x620mm DALI price list and MOQ` → 系统自动将状态改为 `已回复`，**立即暂停向其继续发送批量开发信**；业务员可在面板点击“生成人工询盘回复草稿”（`kind: reply` 独立队列）单独确认回复，或一键复制内容到企业邮箱发送。
- **👉 转交采购（`referral`）**：模拟前台回复 `Please contact our purchasing lead ...` → 自动提取新联系人邮箱并置顶入库。
- **🏖️ 自动回复（`out_of_office`）**：模拟德语 `Abwesenheitsnotiz` 休假自动回复 → 保持 `已发送` 状态不误判为人工回复。
- **🚫 退订最高优先级（`unsubscribe`）**：无论邮件同步顺序如何，一旦存在退订记录，邮箱立即写入 `suppression.txt` 独立黑名单且状态锁定为 `已退订`，普通来信、跟进草稿或人工回复草稿均无法绕过拦截。
