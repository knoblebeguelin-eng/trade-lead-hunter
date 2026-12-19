# 实战案例：德国 LED 面板灯进口商与批发商开发全记录

> 本案例基于 **Trade Lead Hunter（外贸猎客）** 在真实网络环境下的完整实测记录整理（个人邮箱已脱敏，仅展示企业公开角色邮箱）。

---

## 1. 项目背景与客户画像（Stage 0）

- **出口产品**：商用防眩光 LED 面板灯（`UGR < 19`，600×600 / 620×620 / 1200×300 mm，支持 DALI 调光）
- **核心卖点**：CE / ENEC / RoHS 认证齐全，支持贴牌（Private Label）及非标尺寸定制，起订量 300 片，交期 25 天
- **目标市场**：德国（Germany）、波兰（Poland）
- **目标买家**：灯具进口商（Importeur）、B2B 照明批发商（Großhandel）、工程渠道商
- **明确排除**：自有工厂型照明制造商（同行竞争对手）、纯 C 端小零售店

---

## 2. 多语种线索发现与地图采集（Stage 1）

AI 自动组合德语与英语关键词检索，并结合 Google 地图按城市补充本地照明批发商：

- 德语联网检索词示例：`LED Panel Großhandel Deutschland`、`LED Lichtplatten Importeur`、`site:.de LED Großhandel Impressum`
- Google 地图采集实测（慕尼黑）：
  ```bash
  python skills/trade-lead-hunter/scripts/maps_scraper.py "LED lighting wholesaler in Munich" --max 20 --campaign trade-leads/LED面板-德国 --country Germany
  ```
  自动提取到 `LICHTZENTRALE Lichtgroßhandel GmbH`、`Davies GmbH`、`LIGHTSTOCK GmbH`、`Pro Lighting E. K.` 等本地商家官网、电话与慕尼黑街道地址，并按官网域名自动合并分店重复项。

---

## 3. 官网深挖与独立邮箱有效性验证（Stage 2）

运行 `enrich.py` 自动深入每家企业的 `/kontakt`、`/impressum`（德国法定公司信息页）与 `/ueber-uns`，随后运行 `verify_emails.py` 校验域名 DNS MX 记录：

```text
$ python skills/trade-lead-hunter/scripts/verify_emails.py trade-leads/LED面板-德国
Verified 10 leads in 2.4s: valid=9 risky=0 invalid=1
```

| 企业名称 | 官网域名 | 官网提取邮箱（节选） | DNS MX 验证结果 | 备注 |
|---|---|---|---|---|
| LED-Grosshandel (LIANG-Deutschland UG) | `led-grosshandel.com` | `info@led-grosshandel.com` | `✓ MX有效` (`kasserver.com`) | 德国本地 B2B 批发兼进口商 |
| LICHTZENTRALE Lichtgroßhandel GmbH | `lichtzentrale.de` | `info@lichtzentrale.de` | `✓ MX有效` | 慕尼黑照明专业批发商 |
| LED-Centrum | `led-centrum.de` | `info@led-centrum.de` | `✓ MX有效` | 面向电工与工程商的 B2B 渠道 |
| Ledgrosshandel.de | `ledgrosshandel.de` | `info@ledgrosshandel.de` | `✓ MX有效` | 德国照明经销商批发平台 |
| Litegear GmbH | `litegear.de` | `verkauf@litegear.de` | `✓ MX有效` | 自2009年自主研发生产（待打分筛除） |
| Cologne LED | `cologne-led.de` | - | - | 网站开启 Cloudflare 人机验证，脚本合规停止并提示人工查看 |

---

## 4. AI 证据化五维打分与同行排除（Stage 3）

AI 阅读 `pages/<域名>.txt` 官网快照，按 100 分制五维评分表逐家给出带证据的评级：

| 企业 | 分数 | 分级 | 状态 | AI 证据化打分依据（摘自官网快照） |
|---|---|---|---|---|
| **LED-Grosshandel** | **88** | **A** | 已写信 | 主营 B2B LED 批发与进口，专门提供定制尺寸 LED 面板灯及线性灯带，产品线与我方非标定制能力高度契合；官网有本域名企业邮箱 |
| **LICHTZENTRALE GmbH** | **84** | **A** | 已写信 | 慕尼黑本地电子与照明批发商（Google 评分 5.0），服务工程安装商与商业照明项目 |
| **LED-Centrum** | **78** | **B** | 已打分 | 设有专门的 B2B 经销商与电工批发账户体系，主营商用面板灯（62×62cm 德国标准尺寸） |
| **Ledgrosshandel.de** | **74** | **B** | 已打分 | 面向贸易商的在线照明批发平台，强调快速发货与经销商折扣 |
| **BeleuchtungDirekt** | **56** | **C** | 已打分 | 大型线上灯具商城，但主推 Philips / Ledvance 等一线大牌，新供应商切入门槛较高，暂缓首轮开发 |
| **Litegear GmbH** | **30** | **D** | **不合适 (skip)** | **自动排除竞争对手**：官网明确写明“自 2009 年起自主研发制造 LED 灯具”，属同行制造商而非纯进口采购商 |

---

## 5. 个性化开发信撰写与发信前校验（Stage 4）

针对 88 分 A 级客户 `LED-Grosshandel`，AI 抓住其官网**“提供按尺寸定制的 LED 面板灯（LED-Panels nach Maß）”**这一真实业务细节作为开信切入点，而非千篇一律的模板信：

```markdown
---
to: info@led-grosshandel.com
lead_id: led-grosshandel.com
subject: Custom-size UGR<19 LED panels (620x620 & bespoke) for LED-Grosshandel
followup: 0
---
Hi LED-Grosshandel team,

I noticed on your site that you supply made-to-measure LED panels alongside standard commercial fixtures — a segment many European wholesalers struggle to source with short lead times.

We are Shenzhen Bright Optoelectronics, manufacturing UGR<19 flicker-free LED panels (CE, ENEC, RoHS) including German 620x620mm grid sizes and custom dimensions at a 300-piece MOQ with 25-day production.

Since 2014 we have supplied private-label panels to lighting distributors across 14 EU countries.

Would our custom-size panel price list and IES photometric files be useful for your purchasing team?

Best regards,
Lily Chen
Export Manager | Shenzhen Bright Optoelectronics
```

运行 `send.py` 默认演练模式（Dry Run），确认收件邮箱非一次性邮箱、非 `privacy@`/`noreply@`、域名 MX 有效、无占位符遗漏、字数 98 词（符合 60–120 词黄金区间），自动附上合规退订脚注。

---

## 6. 收件箱回信拉取与意向识别闭环（Stage 5 & Follow-up）

发信后通过 `inbox.py fetch`（或可视化面板“收件箱与意向”页）同步回信，系统自动剥离历史引用文本并分类：

- **🔥 高意向询盘（`interested`）**：客户回复询问 `620x620mm DALI price list and MOQ` → 自动将客户状态推进至 `已回复`，提示业务员发送报价单并转入 `约谈中`。
- **👉 转交采购（`referral`）**：前台回复 `Please contact our purchasing manager ...@....de` → 自动提取新采购邮箱并置顶写入该客户档案，一键创建跟进草稿。
- **🏖️ 自动回复（`out_of_office`）**：识别德语 `Abwesenheitsnotiz` 休假通知 → 保持 `已发送` 状态不误标为已回复，方便节后跟进。
- **🚫 退订 / ⚠️ 系统退信**：自动标记状态并写入 `suppression.txt` 永久黑名单，后续批次绝不重发。
