# 家居选品市场基准看板

这是一个不依赖第三方 Python 包的最小可运行版本，覆盖三层流程：

1. **采集层**：从浏览器复制的 XHR/Fetch cURL 生成配置，按页请求并随机等待，将原始字段追加到 CSV。
2. **计算层**：把原始 CSV 导入 SQLite，计算 P25/P50/P75，并按透明的供需规则划分蓝海、利基、红海和死海。
3. **展示层**：内置 HTTP 看板，先展示大类目整体统计，再按完整类目路径搜索细分市场并查看区域、命中条件和风险/机会标签。

## 环境准备

看板核心（采集、计算、看板）只用 Python 标准库，**不需要安装任何包**。以下功能依赖第三方包，用到再装：

| 功能 | 依赖包 | 说明 |
|---|---|---|
| 登录窗口、抓评论、抓商品页 | `playwright` | 首次需 `python -m playwright install chromium` |
| 消费场景 / AI Listing | `anthropic` | 也可走中转站（OpenAI 兼容接口） |

仓库**不包含** `_vendor/`（本地依赖副本）和 `data/`（登录态、缓存、数据库）。推荐用虚拟环境：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

下文的 `$py` 均指 `.\.venv\Scripts\python.exe`；只用看板时可以改成系统 `python`。

## 快速体验（演示数据）

在 PowerShell 中执行：

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py main.py demo
& $py main.py process --input data/demo_markets.csv --db data/markets.db
& $py main.py serve --db data/markets.db --port 8501
```

浏览器打开 <http://127.0.0.1:8501>。演示数据会覆盖 Pillow、Kitchen Storage、Bedding 等家居细分市场。

## 目录结构

```
家居选品/
  main.py               CLI 入口：demo / sync-categories / collect / process /
                        collect-products / process-products / serve（看板 + HTTP API）
  dashboard.html        看板前端（单文件）
  config.example.json   采集配置模板（复制为 config.json 再填 Cookie）
  curl_to_config.py     把浏览器复制的 cURL 转成采集配置
  make_config.py        用登录窗口的 Cookie 合成 cURL 再生成配置
  browser_capture.py    打开登录窗口抓会话 Cookie

  # ---- 核心模块：被 main.py 或看板按需加载 ----
  deepdive.py           选后深挖：竞品群落 / 变体家族 / 趋势 / 评论归因
  scenario_ai.py        AI 消费场景与人群分析、AI 写 Listing
  scenario_data.py      场景人群规模测算（Census 官方数据）
  region_data.py        按州拉 Census 数据      region_analysis.py  人群基数与地域分层
  review_summary.py     评论归纳                listing_fetch.py    抓亚马逊 listing
  keyword_reverse.py    ASIN 关键词反查         keyword_volume.py   关键词搜索量
  new_product_qty.py    新品采购量算法          similar_fetch.py    相似商品抓取
  ali1688.py            1688 官方网关：供给端扫描 / 以图搜货
  profit_proxy.py       利润测算代理（可选）
  translate_proxy.py    英译中代理（带缓存）
  ss_session.py         卖家精灵常驻 Chrome 会话（127.0.0.1:9333）
  ss_reviews.py         卖家精灵评论抓取        amazon_reviews.py   亚马逊官网评论抓取
  deepdive_browser.py   浏览器内深挖采集        xiyou_fetch.py / xy_cdp.py  西柚广告数据
  ad_history.py / ad_stages.py  广告打法时间线
  login_sellersprite.py 触发卖家精灵登录        sync_config_login.py 同步 Cookie 到配置
  show_lan_url.py       打印内网访问地址        collect_all_categories.py  批量采集
  run_collect.bat / 启动采集.bat / 深挖采集.bat   Windows 双击启动脚本

  scripts/              CDP 辅助脚本（Node）：导 Cookie、拉类目树、验证看板
  scripts/dev/          排查用诊断脚本（接口探测、页面状态、超界值检查）
  scripts/legacy/       早期版本的一次性脚本，保留作参考，日常流程用不到
  docs/                 方案与运营文档
  tests/                单元测试（python -m unittest discover -s tests -p "test_*.py"）
  data/                 运行期数据（不入库：登录态、缓存、SQLite、CSV）
```

`scripts/dev/` 和 `scripts/legacy/` 里的脚本多数把「脚本所在目录」当成项目根，现已改为向上两级推导；用 `python scripts/dev/xxx.py` 从任意位置运行都可以。少数 legacy 脚本里写死了 `D:\家居选品` 的绝对路径，那是为了对线上那份副本生效，本地用请自行改路径。

## 接入真实接口

### 1. 先抓类目结构

登录卖家精灵并打开“选择类目”弹窗，在 F12 Network 中找到返回完整嵌套类目 JSON 的 XHR/Fetch。右键该请求选择 **Copy -> Copy as cURL**，保存为 `category-curl.txt`，然后生成配置并同步类目树：

```powershell
& $py curl_to_config.py --input category-curl.txt --kind category-tree --base config.example.json --output config.json
& $py main.py sync-categories --config config.json --output data/categories.json
```

如果接口字段不是默认的 `data`、`id`、`name`、`children`，请按实际 JSON 修改 `category_tree.response`。同步结果会保留父子层级、完整路径和 Node ID；看板会优先读取这份缓存，不再依赖写死的类目列表。

也可以先启动看板，在配置好 `category_tree.request` 后点击“同步类目结构”：

```powershell
& $py main.py serve --db data/markets.db --config config.json --port 8501
```

### 2. 抓取市场列表请求

单月静态市场列表接口已经从卖家精灵前端代码中确认：

```text
POST https://www.sellersprite.com/v3/api/market-summary/monthly-list
```

示例配置已包含请求体、`nodeIdPaths` / `nodeIdPath` 类目参数、`data.items` / `data.total` 响应路径和当前字段映射。该接口需要登录鉴权：登录卖家精灵后，在“选市场”页面按 F12 打开 Network，选择类目并点击“开始筛选”，定位 `monthly-list` 请求。右键请求选择 **Copy -> Copy as cURL**，把结果保存为 `curl.txt`（不要把 Cookie 提交到代码仓库）。

### 3. 合并市场列表 cURL

```powershell
& $py curl_to_config.py --input curl.txt --kind market --base config.json --output config.json
```

脚本会保留 URL、请求方法、查询参数、请求体和 Cookie/Authorization 等头部。识别到卖家精灵 `monthly-list` 后，会自动使用每页 60 条、`data.items` / `data.total`、类目路径双参数及对应的指标字段映射；新品与集中度字段名（`l{M}NewCount` / `l{M}NewRatio` / `top{N}ProductCrn`）会按请求体中的 `newReleaseNum`（默认 6，即近几个月上架的新品）和 `topn`（默认 10）自动推导。看板只有在接口和鉴权都就绪时才会启用“开始抓取并分析”。

### 4. 选择类目、采集和计算

```powershell
& $py main.py collect --config config.json --categories-file data/categories.json --category-id 1055398 --output data/raw_markets.csv --max-pages 0 --overwrite
& $py main.py process --input data/raw_markets.csv --db data/markets.db --categories-file data/categories.json
& $py main.py serve --db data/markets.db --config config.json --port 8501
```

`--max-pages 0` 表示按接口返回的 `total` 自动翻页；如果接口不返回总数，会在某页少于 `size` 条时停止。默认请求间隔为 3-5 秒，遇到 429 会指数退避并重试。程序只读取你在浏览器中已经获得的会话凭据，不会绕过登录或验证码。

配置中有多个 `category_selector.categories` 时，可以在命令行用 `--category-id` 指定，也可以启动带 `--config` 的看板，从“抓取大类目”下拉菜单选择并点击“开始抓取并分析”。网页只会读取类目名称和 ID，不会返回 Cookie、Token 或签名参数。

## 配置说明

参见 [`config.example.json`](config.example.json)。重点字段：

- `request.url`、`request.method`、`request.headers`、`request.params`：复制请求并按实际接口修正。
- `pagination.page_param` / `size_param` / `start_page` / `page_size`：分页字段。
- `pagination.location`：分页参数位置，可选 `query`、`json_body` 或 `form_body`。
- `response.data_path`：列表在 JSON 中的点号路径；留空表示响应本身就是数组。
- `response.total_path`：总条数路径，可留空。
- `fields`：标准字段到接口字段的映射，支持点号路径、候选路径数组、`{"paths": [...], "multiply": 100}` 固定换算，或 `{"paths": [...], "auto_percent": true}` 自动把 `0-1` 比例转成百分数。
- `metrics`：指标方向，`positive` 表示越高越好，`negative` 表示越低越好。
- `category_tree.request`：选择类目弹窗对应的 XHR 请求，包含 URL、方法、参数和鉴权请求头。
- `category_tree.response`：嵌套类目 JSON 的根路径、ID、名称和子节点字段候选。
- `category_selector.param` / `location`：把所选 Node ID 注入市场列表请求的位置，支持 `query`、`json_body`、`form_body`。
- `category_selector.as_array` / `mirror_param`：卖家精灵市场列表需要把完整 Node 路径同时写入数组 `nodeIdPaths` 和标量 `nodeIdPath`。
- `category_selector.categories`：看板可选的大类目名称和卖家精灵实际使用的类目 ID。示例中的 Amazon Browse Node ID 必须用抓包结果核对后再用于正式采集。
- `avg_price`、`new_product_count`、`new_product_ratio`：平均价格、新品数量和新品占比；它们必须来自市场列表接口的真实响应，缺少时依赖它们的规则不会命中。

## 分区与标签

运行 `process` 后会按**一级类目**分成多个市场区，每个市场区各自独立算一套口径：

- **市场区**：卖家精灵的一级类目（Home & Kitchen、Electronics、Automotive……）。每个区单独算第一层筛选阈值、P25/P50/P75、CRITIC 权重和四象限坐标，互不影响。家居（`Home & Kitchen`）的口径与改造前完全一致。
- **基础统计**：每个有效指标的样本数、均值、最小值、P25、P50、P75 和最大值，分区计算。
- **区域判定**：四象限法。X = 月总销量 P 值（0-100），Y = 平均评分数、商品集中度、品牌集中度、商品总数四项门槛指标 P 值的 CRITIC 加权综合；原点为 P50：右上红海（高需高壁）、右下蓝海（高需低壁）、左上死海（低需高壁）、左下利基（低需低壁）。CRITIC 权重计算过程（σ、冲突性、信息量、相关矩阵）在看板展示。
- **独立标签**：退货率、集中度、新品表现和平均价格分别生成“退货黑洞”“售后极优”“寡头垄断”“流量分散”“新品友好”“低价内卷”“高客单高利润”等标签；退货率高于 P75 时一票否决，集中度高于 P75 时建议放弃。
- **完整类目身份**：新采集会直接保存 `nodeIdPath`、英文路径和中文路径；旧 CSV 会利用同步类目树和商品数做一对一回填，避免同名 `Accessories` 无法区分。

SQLite 中的 `market_percentiles` 保存单指标分位位置，`market_classifications` 保存区域、子类型、命中公式、标签及否决状态，`market_areas` 保存每个市场区的完整统计口径，`classification_summary` 保存整体摘要。

看板顶部有「市场区 · 按一级类目分区」切换条，切换后下方所有面板（指标统计、第一层筛选、四象限规则与分布图、CRITIC 权重、市场搜索、区域列表）都按该区自身分布重算。紧随其后的「市场区总览」表横向对比所有大类目的通过数、四象限构成、中位门槛和蓝海占比，点击行即可切换。

区域判定只依赖当前市场区、当前快照的相对分布。正式决策前仍应检查数据完整性、时间稳定性、利润结构和供应链能力。

## 采集全部一级类目

前提：先在本机 Chrome 里登录卖家精灵（带调试端口的常驻窗口，登录态存在 `data/login-profile`）。

```powershell
# 1. 从浏览器导出最新 Cookie，写回 config.json（Cookie 过期时重跑这一步）
node scripts\cdp_cookies.mjs
python sync_config_login.py

# 2. 拉一级类目清单（25 个），并探测每个类目的市场总数
node scripts\fetch_root_categories.mjs
node scripts\probe_category_totals.mjs

# 3. 批量采集（自动跳过已完成、断点续抓，可重复运行）
python collect_all_categories.py

# 4. 一次性算全部分区
python main.py process --input data\raw_all_category.csv --db data\markets.db --categories-file data\categories.json
python main.py serve --db data\markets.db --config config.json --port 8501
```

采集写入 `data/raw_parts/raw_<类目ID>.csv`，合并后是 `data/raw_all_category.csv`（当前 25 个类目约 1.99 万行）。

- **断点续抓**：中断重跑时会丢弃最后未抓完的一页，从该页重新请求，不会产生重复也不会从头再来。合并时再按 `market_id` 去重。
- **跳过判断**：拿 `data/root_category_totals.json` 里的总数比对，只有抓满才跳过，避免半截数据被当成完成。
- **市场区口径**：`Home & Kitchen` 默认展示；其余大类目各自一套分位数，切换后所有面板重算。

单个类目想单独重抓：

```powershell
python collect_all_categories.py --only 165793011 --refresh
```

## 对外接口（供其他平台调用）

看板进程同时是 API 服务。供外部平台调用时用 `python main.py serve --host 0.0.0.0 --port 8501` 启动
（默认只绑 127.0.0.1，仅本机可访问）。所有接口返回 JSON，带 CORS 头（网页端可直接跨域调用）。
注意：没有鉴权，不要把端口暴露到公网。

### 1. 市场区查询：细分市场名称 → 市场区 + 四象限分区

```
GET /api/market_zone?name=<细分市场名称>&limit=10
```

- `name` 支持英文名精确/模糊、中文路径片段、market_id、路径片段
- 返回：`items[]`（每个含 `area_name` 所属市场区、`region_label` 四象限分区、坐标 x/y、命中公式、
  机会标签 tags、核心指标 metrics），`area_context`（涉及到的市场区概览与四象限分布）
- `match_type`：`exact`（名称精确命中，只返回精确结果）或 `fuzzy`（模糊匹配列表）

```bash
curl "http://127.0.0.1:8501/api/market_zone?name=Travel%20Pillows"
# → items[0]: { market_name: "Travel Pillows", area_name: "Home & Kitchen",
#               region_label: "红海区", region: "red_ocean", x: 92.89, y: 50.7, ... }
```

### 2. 运营计划：ASIN → 完整运营计划

```
GET /api/plan?asin=<ASIN>&collect=1&refresh_ai=0&with_listing=1
```

- `collect=1`（默认）：本地没有该商品数据时自动采集（卖家精灵种子商品、同节点竞品群落、评论，约 1-3 分钟）
- `refresh_ai=1`：强制重新跑场景 AI 分析（默认用缓存）
- `with_listing=1`（默认）：同时自动生成 AI Listing（标题候选 + 五点 + 后台搜索词），结果在 `listing` 字段；设为 0 跳过这一步（省一次模型调用）
- **竞品来源**：不再抓亚马逊「看过还看」页面，改为卖家精灵同节点竞品群落；按销量排序、价格带对齐、剔除自身家族，最多返回 20 个竞品
- **需要登录时**：如果关键词反查或卖家精灵接口返回登录失效，调用方应先调用下面的卖家精灵登录接口；也可以在看板横幅点击「打开登录窗口」完成登录
- **响应时间**：新 ASIN 首次采集+场景 AI+Listing AI 可能需要 3-10 分钟；调用方 HTTP 超时建议至少 15 分钟
- **并发**：采集任务同一时间只能运行一个；冲突时返回 HTTP 409，稍后重试
- 返回结构：

| 字段 | 内容 |
|---|---|
| `product` | 商品基础信息（标题/价格/销量/评分/毛利率，来源标记 local_db 或 deepdive_seed） |
| `market` | 所在节点、竞品群落规模、月销合计、本品份额、价格带、头部竞品 |
| `competitors` | 竞品列表（最多 20 个，按销量排序，含价格/销量/评论/上架天数/FBA 费） |
| `reviews` | 本品+同款竞品合并的评论归纳（差评主题/好评主题/星级分布/差评率） |
| `keywords` | 流量词反查汇总（总搜索量/核心词/分词 ACOS 数据；需要登录态，失败带 needs_login 提示） |
| `scenario` | AI 消费场景/人群（每人含 Census 官方人数）/投放定向/排除人群/关键词方向/判断风险 |
| `pricing` | 价格带分位与建议定价区间，`price_bands_weighted` 为按月销量加权的价格带分布（区间 / 商品数 / 销量 / 销量占比） |
| `listing` | AI 写的 Listing（可优化点、3 个标题候选、五点、后台搜索词、风险提示）；失败时为 `{"error": ...}` |
| `decision` | 四维需求验证（搜索量/市场规模/集中度/广告成本）、平台特征、渠道建议、首批量估算 |

- 首次查询一个新 ASIN（含采集+场景 AI+Listing AI）可能需要 3-10 分钟，请给足 HTTP 超时；之后的查询走缓存（秒级）
- 另一个采集任务进行中时返回 409（看板一次只跑一个采集），稍后重试即可

```bash
curl "http://127.0.0.1:8501/api/plan?asin=B0HGQH3L3L"
```

### 3. AI 写 Listing：ASIN → 标题候选 + 五点 + 后台搜索词

```
GET /api/listing_ai?asin=<ASIN>&refresh=0
```

读取卖家精灵竞品群落的标题和价格结构、评论中的痛点/爽点、关键词数据和本品现有 Listing，由模型直接写出可上架的文案。
返回：`optimizations`（可优化点及依据）、`titles`（3 个标题候选 + 布局思路）、
`bullets`（五点，含英文正文、覆盖标签、中文说明）、`backend_search_terms`、`risks`。
结果按 ASIN 缓存到 `data/listing_ai/<ASIN>.json`，`refresh=1` 强制重写。

- `listing_ai` 也会调用中转模型，模型配置读取 `data/ai_config.json`；外部调用方刷新时请给足 10 分钟超时
- 如果中转模型不支持 Anthropic 的结构化输出参数，服务会自动降级为普通 JSON 文本并做兼容解析

### 4. 卖家精灵登录：弹窗登录 + 同步 Cookie

```http
POST /api/sellersprite/login
GET  /api/sellersprite/login-status
```

调用 `POST` 会打开带 `data/login-profile` 的 Chrome 登录窗口；用户登录完成后调用 `GET`：

```json
{
  "cdp": true,
  "logged_in": true,
  "cookie_synced": true,
  "error": null
}
```

`logged_in=true` 后 Cookie 会自动写回 `config.json`，关键词反查、卖家精灵竞品抓取、评论抓取都可继续。
两条接口仅适合内网调用；服务目前没有鉴权。

### 5. 对外接口的通用约定

- 所有 JSON 接口都支持 CORS；网页端可直接跨域调用
- `OPTIONS` 预检返回 200，并允许 `GET, POST, OPTIONS`
- 服务启动：`python main.py serve --host 0.0.0.0 --port 8501`
- 生产环境请在反向代理层加 API Key / IP 白名单；不要把当前无鉴权端口直接暴露到公网

## 安全提醒

Cookie、Token、签名参数属于登录凭据。`config.json`、`curl.txt` 和 `data/` 已在 `.gitignore` 中忽略；分享项目或提交 Git 前请确认没有把真实凭据写进示例文件。

---

## 第三步 · 选后深挖

在商品区任意商品的 ASIN 旁点击「深挖▸」，或在页面底部「第三步 · 选后深挖」面板直接输入 ASIN。

产出内容：

- **种子概览**：月销量、销售额、价格、毛利率、评分数、星级、上架天数、BSR
- **竞品群落**：卖家精灵同节点竞品（按销量排序、价格带对齐），按父体合并（同父体多子体显示为「×N 变体」），附价格区间、月销、毛利、上架天数
- **变体家族解构**：同父体的全部子体、各自月销、家族占比、涨跌趋势与最近 12 个月柱状图
- **种子月度趋势**：最近 25 个月的销量与价格
- **评论归因**：差评痛点排行、好评驱动排行、差评率按半年趋势、近期差评样本
- **关键洞察与款式决策**：价格带定位、新品通路、痛点切入建议、入场价格区间

> 近版本变更：竞品来源从亚马逊「看过还看」页面改为**卖家精灵同节点竞品群落**；页面「第一步 · 竞品分析」同步调整，
> 并新增按月销量加权的价格带分布。

### 两种采集方式

| 方式 | 覆盖范围 | 是否需要登录 |
|---|---|---|
| 「开始深挖」（服务端采集） | 种子、群落、家族、趋势 | 否（优先本地商品库，趋势走公开接口） |
| 「浏览器采集（含评论）」 | 以上全部 + 评论归因 | 是，需在弹出的窗口登录一次 |

浏览器采集也可在命令行运行：

```powershell
深挖采集.bat B0CQMW86M5
```
### 评论语料来源（亚马逊官网）

评论从**亚马逊官网商品评论页**抓取：`https://www.amazon.com/product-reviews/<ASIN>`。

亚马逊现在默认要求登录才能查看评论列表，所以首次需要登录一次：

- 看板上点「**抓亚马逊评论**」，会弹出一个独立 Chrome 窗口，在里面登录亚马逊
- 登录态保存在 `data/amazon-profile`，之后无需重复登录
- 抓到的评论存到 `data/amazon-reviews/<ASIN>.json`，深挖时自动读取并归因

命令行等价用法：`python amazon_reviews.py B07SXK15XQ`

### 亚马逊评论的三类数据

抓取器同时抓三类数据，按可靠性从高到低：

**1. 全量星级分布（最权威）**——来自详情页 `#histogramTable` 的 `aria-label`，
统计该 ASIN 全部评分。3 星及以下算差评，得到真实的差评率和差评条数。
例：6,223 条评分，5★81% / 4★13% / 3★4% / 2★0% / 1★2% → 差评率 6%，约 373 条。

**2. 评论洞察**——`Customers say` 摘要 + `Customers liked` 维度计数
（Quality(424)、Fit(346)…），同样基于全部评分统计。看板以「维度热度」独立展示。

**3. 评论原文**——只能拿到约 8 条。亚马逊已关闭评论页分页（无分页栏、无 `pageNumber`
链接、无星级筛选），`filterByStar` / `filterByKeyword` / `sortBy` 参数全部被忽略，
换子体 ASIN 拿到的也是同一批。仅用于定性看用户怎么表达。

### 为什么「3 星有差评」却抓不到差评原文

亚马逊的公开策略是**只展示好评侧的代表性评论**，差评原文不公开列表。
即使站点显示 3★4%、1★2% 确实存在差评，评论页也只返回那 8 条高分评论。

所以看板的做法是：

- 差评率用**全量星级分布**计算，不依赖原文样本
- 差评痛点从**可见的差评原文**提取；若全量有差评但原文没有，会明确提示
  「全量有约 N 条差评，但亚马逊未公开展示这些差评原文」
- 差评维度优先用 `Customers dislike`（亚马逊自己聚类的差评主题）
- 勾选「含竞品」可抓取同市场 2-4 个竞品的评论洞察，用竞品的差评维度侧面推断品类问题

### 竞品评论

点「抓亚马逊评论」时默认勾选「含竞品」，会额外抓取同市场、同品类、销量靠前的最多 3 个竞品。
每个竞品都取全量星级分布 + 维度计数 + 8 条原文，在看板「竞品评论对照」表中横向比较差评率。
### 风控规避

抓取节奏刻意保持不规律：

- 打开页面后随机等待 2.5-4.5 秒
- 随机滚动 4-7 次（每次 500-1100 像素）触发懒加载，每次滚动间隔 0.5-1.3 秒
- 切换下一个 ASIN 前再等 20-40 秒
- 一旦检测到登录墙或验证码立即停止，不会硬刷

### 首次登录

亚马逊要求登录才能查看评论，所以第一次需要登录一次：

- 看板点「**抓亚马逊评论**」，弹出专用 Chrome 窗口（标题为 `Sign in`）
- 在这个窗口里登录亚马逊，登录态存进 `data/amazon-profile`
- 之后无需重复登录，直接抓即可

命令行等价用法：`python amazon_reviews.py B07SXK15XQ`

### 归因算法

- **通用痛点词典**：12 类跨品类问题（质量差、尺寸不符、缺件、破损、异味、安装困难等）
- **品类自适应痛点**：当通用词典覆盖不到一半差评时，自动从差评里抽高频实词（做了词形归并，
  print/prints 视为同一个），补上这个品类特有的问题。例如爪印套装会自动识别出
  print 41.6%、clay 27.3%、frame 19.5%
- **好评驱动**：7 类正向词（质量好、颜值高、超值、易安装等）
- **差评率按半年趋势**、**痛点按年提及率**、**品牌差评率对照**（判断痛点是品类级还是某家自己的问题）

### 消费场景与人群 · AI 分析（运营计划第三步）

**运营计划全自动**：在「查商品运营计划」输入任何 ASIN，需要抓取的数据（商品信息、竞品群落、评论、
关键词、Listing）全部自动采集，直接生成完整计划。关键词等需要卖家精灵登录态的数据没抓到时，
计划顶部会亮横幅——点「打开登录窗口」弹出浏览器登录，再点「我已登录 · 同步并重新加载」，
Cookie 自动写回配置并重跑（不用手动改任何文件）。

运营计划的第三步就是「消费场景与人群（AI 分析）」：把商品标题、类目路径、价格带、市场分布和真实评论
（差评 + 好评）打包成一张「事实卡」喂给模型，让它推断——

- **消费场景**：什么地点 / 什么触发事件下会用到，用户此刻要完成什么任务，不做会有什么后果，
  每个场景附「依据」（引用事实卡里的具体评论与字段）和置信度
- **消费人群**：每个场景对应谁（身份 + 人生阶段 + 居住状态），谁是真正下单的人，价格敏感度
- **官方人数**：模型为每个人群指定最贴切的 Census ACS 统计变量，系统自动到美国人口普查局
  （data.census.gov）抓取该变量的全国真实人数并展示（本地缓存复用，抓取失败会标注「官方数据未取到」）
- **投放定向**：把画像翻译成广告后台能直接勾选的条件（亚马逊关键词 / 商品定向 / 兴趣、
  Google 搜索词、Meta 人生事件与兴趣），附优先级
- **建议排除**：容易被系统误投但转化差的人群
- **关键词方向**：场景词 / 痛点词 / 人群词 / 品类词，带意图标注
- **判断风险**：模型自己列出证据最弱的 2-3 处，以及需要补什么数据验证

打开计划时会**自动开始分析**（结果按 ASIN 缓存到 `data/scenario_ai/<ASIN>.json`，重复打开不再花钱）；
点「开始分析」可强制刷新。原来的静态「消费场景」「消费人群」两个步骤已并入本步，不再单独展示。

**AI 写 Listing**（第五步「新品打法」里）：点「AI 写 Listing ▸」，读取竞品标题布局、评论里反复抱怨的痛点、
关键词数据与本品现有 Listing，直接产出 3 个标题候选、5 条五点、后台搜索词，并逐条标注依据
（哪条评论 / 哪个竞品缺失点）与上架前风险提示。每个标题和五点旁都有「复制」按钮。
结果缓存在 `data/listing_ai/<ASIN>.json`，可反复重写。

命令行等价用法：

```powershell
python scenario_ai.py B07SXK15XQ        # 分析并打印
python scenario_ai.py B07SXK15XQ --json # 只输出 JSON
```

**中转代理配置**：运营计划里「消费场景与人群 · 模型分析」面板右上角点「模型设置」，直接填中转地址和
API Key，保存即生效；配置存在 `data/ai_config.json`（留空的字段用默认值），也可以直接编辑该文件：

```json
{
 "base_url": "https://你的中转地址",
 "api_key": "sk-...",
 "model": "",
 "fallback_model": "glm-5.3-flash",
 "effort": "",
 "max_tokens": ""
}
```

`model` 留空 = `claude-opus-5-5`，`effort` 留空 = `medium`，`max_tokens` 留空 = `8000`。
**模型切换**：`fallback_model` 配置备用模型后，主模型请求失败（额度不够/配额耗尽/服务错误等）
会自动切换到备用模型重试一次；两轮 AI（场景分析、Listing 写作）都生效，结果 `_meta.model`
会标注实际使用的模型。也可以用环境变量 `SCENARIO_BASE_URL` / `SCENARIO_API_KEY` /
`SCENARIO_MODEL` / `SCENARIO_FALLBACK_MODEL` 覆盖（优先级更高）。
都不填时走 Anthropic SDK 默认链路（`ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY`）。

提示词在 [scenario_ai.py](scenario_ai.py) 的 `SYSTEM_PROMPT` 与 `build_user_prompt()` 里，输出 schema
在同文件的 `OUTPUT_SCHEMA`，想调整分析口径直接改这三处。

---

## 供给端扫描 · 1688 官方 Skill Gateway

在商品区下方「供给端扫描 · 1688」面板里，输入关键词就能看到这个需求在供应链端有多拥挤。
数据走 1688 官方 Skill Hub 的网关（`https://skills-gateway.1688.com`，接口 `/api/find_product/1.0.0`），
不是爬页面，所以不会触发 1688 的风控。

### 配置 AK

网关要求 AK，而且 AK 是绑定你自己 1688 账号的凭据——技能包里没有、也不可能有，必须自己获取一次。
三种方式，任选其一：

1. **看板一键授权（推荐）**：供给端扫描面板点「去配置」→「浏览器登录自动获取」。
   本地会起一个 `127.0.0.1:10000-10009` 的回调服务，同时弹出 1688 授权页；
   在里面登录并确认后，网关把 AK 回传到本地端口，自动落盘，看板两秒内自己变成「AK 已保存」。
   没自动弹出就点面板上那条「点这里打开授权页」的链接。
2. **手动粘贴**：同一个面板下方粘贴 AK 整串，存到 `data/.1688-AK/.ak_store.json`
3. **环境变量**：`$env:ALI_1688_AK = "你的AK整串"`（优先级最高，适合临时切换账号）

AK 格式是 base64url 编码的一串，解码后前 32 位是 Secret、剩下的是 AccessKeyID。
保存前会校验字符集和长度。AK 只存在本地，接口不回传密钥本体，看板只显示 ID 尾号。

授权流程的协议（授权页地址、回调参数、state 校验）和 Skill Hub 官方一致，但代码是这里自己实现的，
不依赖也不执行下载来的脚本。

### 产出指标

| 指标 | 口径 | 怎么用 |
|---|---|---|
| 供给条数 | 本次拉回的商品数 | 拉满一页没到底 = 供给过剩；几条就到底 = 供给薄 |
| 出厂价分位 | 最低 / P25 / 中位 / P75 / 最高，折美元 | 中位价占亚马逊售价的比例决定毛利天花板 |
| 起订量 | 中位数 + P90 | 首批压货的资金门槛 |
| 独立供应商 | 去重后的公司数、平均每家几条 | 铺货型卖家会压住整条价格带 |
| 销量集中度 | 基尼系数（0 平均 / 1 垄断） | 高集中 = 头部议价强，谈不到价就要换规格 |
| 功能卖点穿透 | 结构化标签占比 | 高占比是大路货，低占比 + 亚马逊评论高频提及 = 差异化切口 |

勾选亚 ASIN 时会自动从商品库带出售价和月销，算出「出厂价占售价」的比例条。
注意：1688 的「成交」是商品累计件数，不是月度销量，只用来比量级。

### 命令行

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -c "import ali1688;print(ali1688.scan('travel pillow', amazon_price=39.99))"
```

结果按 `关键词+参数` 缓存 24 小时到 `data/ali1688_cache/`，重复查询不消耗配额。

### 以图搜货（免费）

同一个网关接口，把 `query` 换成图片就能按图找同款，不额外收费。

- **看板**：供给端扫描面板下方「或者以图搜货」，贴公网图片 URL 即可
- **本地图**：`ali1688.image_search(r"D:\path\to\pic.png")`，非 JPEG 会自动转格式并压到 1200px
- **公网图 URL**：直接传给 `img` 参数，原样透传，不下载不转码

```powershell
& $py -c "import ali1688;print(ali1688.scan('', image=r'https://img.alicdn.com/xxx.jpg', amazon_price=29.99))"
```

亚马逊商品主图可以直接从 `img.alicdn.com` 或商品页取，不需要先下载到本地。
