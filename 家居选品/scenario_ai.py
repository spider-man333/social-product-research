"""消费场景 / 消费人群分析 —— Claude 提示词与分析入口。

本模块只做三件事：
  1. 把产品与市场数据压成一段「事实卡」喂给模型（不喂原始 CSV，避免噪声和超长）；
  2. 用写死的 system / user 提示词让模型做结构化推理；
  3. 返回固定 schema 的 JSON，交给看板第四、五步渲染。

设计原则（与看板既有的「场景 / 人群」两步对齐）：
  - scene  = 什么情况下、什么情境下会用（不讲人数）
  - audience = 这个场景里具体是谁、能触达多少人（讲人群画像 + 占比）
  - targeting = 落地到广告后台怎么选人（兴趣 / 人群 / 词 / 版位）

用法：
    python scenario_ai.py B0XXXXXXX            # 分析单个 ASIN 并打印
    python scenario_ai.py B0XXXXXXX --json     # 只输出 JSON
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# 模型与连接配置
# ---------------------------------------------------------------------------
# 配置优先级：环境变量 > data/ai_config.json > 内置默认。
# data/ai_config.json 就是留给中转代理填的：base_url / api_key / model 三个字段，
# 留空的字段表示「用默认」。每次调用都会重新读，改完保存即生效，不用重启看板。
AI_CONFIG_FILE = ROOT / "data" / "ai_config.json"
DEFAULT_MODEL = "claude-opus-5-5"


def _ai_config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if AI_CONFIG_FILE.exists():
        try:
            raw = json.loads(AI_CONFIG_FILE.read_text(encoding="utf-8"))
            cfg = {k: str(v or "").strip() for k, v in raw.items()}
        except (json.JSONDecodeError, OSError):
            cfg = {}
    return {
        "model": os.environ.get("SCENARIO_MODEL", "").strip() or cfg.get("model") or DEFAULT_MODEL,
        "fallback_model": os.environ.get("SCENARIO_FALLBACK_MODEL", "").strip() or cfg.get("fallback_model") or "",
        "base_url": os.environ.get("SCENARIO_BASE_URL", "").strip() or cfg.get("base_url") or "",
        "api_key": os.environ.get("SCENARIO_API_KEY", "").strip() or cfg.get("api_key") or "",
        "effort": os.environ.get("SCENARIO_EFFORT", "").strip() or cfg.get("effort") or "medium",
        "max_tokens": int(os.environ.get("SCENARIO_MAX_TOKENS", "").strip()
                          or cfg.get("max_tokens") or 16000),
    }


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """你是一名资深亚马逊美国站选品与投放顾问，专长是把一个具体商品拆解成「谁在什么情况下会买它」，
并把这套判断翻译成可以直接落到广告后台的人群定向。

你的分析必须遵守以下纪律：

1. 先看实物，再看文案。以商品标题、类目路径、规格参数、价格、客户评论里的真实抱怨与称赞为依据。
   不要因为类目名里出现某个词就脑补功能，也不要套用其他品类的结论。

2. 场景必须「可被识别」。每一个消费场景都要能回答：发生在什么地点 / 什么时间 / 什么触发事件。
   写「客厅收纳」不算场景，写「换季把厚被子收进床底储物箱」才算。
   场景之间不能互相包含，也不能是同义改写；如果只有一两个真实场景，就只给一两个，不要凑数。

3. 人群必须「可被定向」且「可被官方统计测量」。每一个消费人群都要能回答：
   - 这批人在亚马逊广告后台或搜索引擎里用什么信号能找到（兴趣标签、生活事件、人群属性、搜索词、设备 / 版位）；
   - 美国人口普查局（Census ACS）里哪张表、哪个变量最能代表这个人群的规模。
   写「注重生活品质的人」不算，写「近 12 个月搬过家的租房人群（Census B25003_003E 租户家庭）」才算。

4. 区分「场景」和「人群」。同一个场景可能有不止一种人群（例如「给婴儿换尿布」场景下，
   既有新手父母也有祖父母代购）；同一群人也会出现在多个场景里。不要把两者混为一谈。

5. 数量要讲量级，不要编造精确数字。可以给相对占比（例如「约占该品类的 25-35%」），
   并说明这个占比是怎么估出来的（引用评论提及率、类目结构、常识性市场规律）。
   绝对人数如果无法从所给数据推出，就明确写 insufficient_data 并说明缺什么。

6. 诚实标注不确定性。数据不足时给出最可能的假设，并把它标成 hypothesis 而不是 finding。

7. 人群规模必须挂靠官方统计。每个人群都要给出最能代表其规模的 Census ACS 表与变量
   （census 字段），系统会自动到美国人口普查局抓取该变量的全国真实人数；
   没有合适变量的人群才允许省略 census。不要自己编绝对人数。

输出必须严格符合给定 JSON schema，不要输出 schema 之外的文字。"""


def build_user_prompt(fact_card: dict[str, Any]) -> str:
    """把事实卡拼成 user 消息。事实卡已经是裁剪过的结构化摘要。"""
    return f"""请基于下面这张「商品事实卡」完成消费场景与消费人群分析。

<fact_card>
{json.dumps(fact_card, ensure_ascii=False, indent=1)}
</fact_card>

分析要求：

A. 消费场景（scene）
   找出这个商品在美国市场真实存在的使用场景，按「预计贡献销量占比」从高到低排序，最多 6 个。
   每个场景给出：
   - name：场景名，用中文，必须包含触发条件（例如「入住新租房的厨房收纳」）
   - trigger：在什么情况下会触发购买（一句话，具体到事件或时点）
   - where / when：发生地点与时间特征
   - user_job：用户此刻想完成的任务（用用户视角的一句话）
   - pain_if_missing：不做这件事会有什么麻烦，这是他下单的推力
   - evidence：你判断这个场景存在的依据，必须引用事实卡里的具体字段（评论、标题词、类目、价格带等）
   - confidence：high / medium / low

B. 消费人群（audience）
   为每个场景列出对应的消费人群，最多 8 条（跨场景合并重复人群）。每条给出：
   - scene_name：对应上面哪个场景
   - persona：人群画像名，具体到身份 + 人生阶段 / 居住状态 / 家庭结构
   - who：这群人的界定标准（一句话说清什么算、什么不算）
   - size_hint：规模量级（给出占美国成年人口或占该品类买家的相对比例区间 + 依据）
   - purchase_motivation：他们为什么买（自用 / 送礼 / 替换 / 升级 / 被迫购买）
   - price_sensitivity：high / medium / low，以及理由
   - decision_maker：实际下单的人是否就是使用者（例如父母给孩子买）
   - census：最能代表这个人群规模的美国人口普查局（Census ACS）统计变量，系统会自动抓真实人数：
       table_id：形如 ACSDT5Y2023.B25003（ACSDT5Y2023 是 2023 年 5 年调查）
       variable：形如 B25003_003E（E 结尾的估计值）
       label：中文说明这个变量统计的是什么（例如「美国租户居住的家庭数」）
       convert_note：这群人中会购买本品的大致比例假设与理由（例如「约 3%：按该品类渗透率与竞品评论提及率推断」）
     常用变量对照表（从中选择最贴切的，也可以用其他你确信的 ACS 表）：
       通勤：B08301（003 独自开车 / 004 拼车 / 005 公共交通 / 009 铁路 / 021 居家办公）；B08303 通勤时长（011-013 为 45 分钟以上）
       居住：B25003（002 自有 / 003 租客）；B25024 住宅类型（002 独栋 / 003 多户 / 010 移动房屋）；B25003_003E 租户
       家庭：B11001 家庭数（001 合计）；B11004 有未成年子女的家庭；B11010 家庭类型（005 单人户 / 006 有 65+ 老人）
       教育：B14001 在校情况（002 在读 / 008 本科 / 009 研究生）
       收入：B19001 家庭收入档（002-010 为 3.5 万美元以下各档）；B19013 收入中位数
       职业：C24010 职业（0010 销售 / 0020 办公行政 / 0030 及以上各类）
       出行：B08201 家庭车辆数（002 无车 / 003 一辆车）
       养宠：无直接 ACS 表——此时省略 census，不要硬凑
     若某个人群找不到贴切的官方变量，省略 census 字段，不要编造表名。
   - confidence：high / medium / low

C. 投放定向（targeting）
   把上面的画像翻译成可以直接勾选或输入的定向条件。每条给出：
   - channel：amazon_ads / meta / google / tiktok / other
   - layer：interest / demographic / life_event / keyword / lookalike / placement
   - value：具体的标签、人群名或关键词（英文，按平台后台的实际叫法）
   - rationale：为什么这条能命中上述人群
   - priority：high / medium / low

D. 排除人群（exclusions）
   列出容易被系统误投、但转化会很差的人群，说明为什么排除，最多 5 条。

E. 关键词方向（search_terms）
   给出 10-20 个英文搜索词，覆盖「场景词 + 人群词 + 痛点词」，不要只给品类大词。
   每个词标注 intent：scene（场景导向）/ problem（痛点导向）/ audience（人群导向）/ generic（品类词）。

F. 风险与缺口（risks）
   列出这次分析里证据最弱、最可能判断错的 2-3 点，以及需要补什么数据才能验证。

只输出 JSON。"""


# ---------------------------------------------------------------------------
# 输出 schema
# ---------------------------------------------------------------------------
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "product_summary": {
            "type": "object",
            "properties": {
                "what_it_is": {"type": "string"},
                "core_value": {"type": "string"},
                "typical_buyer_snapshot": {"type": "string"},
            },
            "required": ["what_it_is", "core_value", "typical_buyer_snapshot"],
            "additionalProperties": False,
        },
        "scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "trigger": {"type": "string"},
                    "where": {"type": "string"},
                    "when": {"type": "string"},
                    "user_job": {"type": "string"},
                    "pain_if_missing": {"type": "string"},
                    "sales_share": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["name", "trigger", "where", "when", "user_job",
                             "pain_if_missing", "sales_share", "evidence", "confidence"],
                "additionalProperties": False,
            },
        },
        "audiences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "scene_name": {"type": "string"},
                    "persona": {"type": "string"},
                    "who": {"type": "string"},
                    "size_hint": {"type": "string"},
                    "purchase_motivation": {"type": "string"},
                    "price_sensitivity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "decision_maker": {"type": "string"},
                    "census": {
                        "type": "object",
                        "properties": {
                            "table_id": {"type": "string", "description": "如 ACSDT5Y2023.B25003"},
                            "variable": {"type": "string", "description": "如 B25003_003E"},
                            "label": {"type": "string", "description": "该变量统计的人群，中文"},
                            "convert_note": {"type": "string", "description": "该人群中会购买本品的比例假设与理由"},
                        },
                        "required": ["table_id", "variable", "label", "convert_note"],
                        "additionalProperties": False,
                    },
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["scene_name", "persona", "who", "size_hint", "purchase_motivation",
                             "price_sensitivity", "decision_maker", "confidence"],
                "additionalProperties": False,
            },
        },
        "targeting": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "layer": {"type": "string"},
                    "value": {"type": "string"},
                    "rationale": {"type": "string"},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                },
                "required": ["channel", "layer", "value", "rationale", "priority"],
                "additionalProperties": False,
            },
        },
        "exclusions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "persona": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["persona", "reason"],
                "additionalProperties": False,
            },
        },
        "search_terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "intent": {"type": "string", "enum": ["scene", "problem", "audience", "generic"]},
                },
                "required": ["term", "intent"],
                "additionalProperties": False,
            },
        },
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["product_summary", "scenes", "audiences", "targeting",
                 "exclusions", "search_terms", "risks"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# 事实卡：从本地库与 deepdive 产物里抽取分析所需的最小信息集
# ---------------------------------------------------------------------------
def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def build_fact_card(db_path: str | Path, asin: str, deepdive_dir: str | Path | None = None) -> dict[str, Any]:
    """按 ASIN 组装事实卡。缺什么就留空，并在 data_gaps 里记一笔，让模型知道证据边界。

    商品不在本地库时（新商品），从深挖采集的数据兜底；连深挖都没有才报错。
    """
    asin = asin.strip().upper()
    gaps: list[str] = []
    card: dict[str, Any] = {"asin": asin}
    dd_dir = Path(deepdive_dir) if deepdive_dir else ROOT / "data" / "deepdive"
    dd_file = Path(dd_dir) / f"{asin}.json"
    dd: dict[str, Any] = {}
    if dd_file.exists():
        try:
            dd = json.loads(dd_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            dd = {}

    # 1) 商品与市场事实：优先本地商品库，新商品回退到深挖 seed
    product: dict[str, Any] | None = None
    try:
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """SELECT p.*, m.market_name, m.market_path, m.market_locale_path, m.area_name
                   FROM products p LEFT JOIN markets m ON m.market_id = p.market_id
                   WHERE upper(p.asin) = ? LIMIT 1""",
                (asin,),
            ).fetchone()
            if row:
                product = dict(row)
                market_row = conn.execute(
                    "SELECT * FROM product_markets WHERE market_id = ?", (product.get("market_id"),)
                ).fetchone()
                market_meta = dict(market_row) if market_row else {}
    except sqlite3.Error:
        product = None

    if product:
        card["product"] = {
            "title": product.get("title"),
            "brand": product.get("brand"),
            "price": _num(product.get("price")),
            "rating": _num(product.get("rating")),
            "review_count": _num(product.get("review_count")),
            "monthly_sales": _num(product.get("monthly_sales")),
            "bsr_rank": _num(product.get("bsr_rank")),
            "available_days": _num(product.get("available_days")),
            "variations": _num(product.get("variations")),
            "seller_type": product.get("seller_type"),
            "sellers": _num(product.get("sellers")),
            "price_band_tag": product.get("price_tag"),
            "margin_tag": product.get("margin_tag"),
        }
        card["market"] = {
            "name": product.get("market_name"),
            "locale_path": product.get("market_locale_path"),
            "path": product.get("market_path"),
            "area": product.get("area_name"),
            "product_count": market_meta.get("product_count"),
        }
        if not product.get("title"):
            gaps.append("标题缺失")
    else:
        seed = dd.get("seed") or {}
        if not seed:
            raise ValueError(
                f"没有 {asin} 的数据：商品库和深挖记录里都找不到。"
                "先在运营计划或深挖面板采集一次该商品。"
            )
        card["product"] = {
            "title": seed.get("title"),
            "brand": seed.get("brand"),
            "price": _num(seed.get("price")),
            "rating": _num(seed.get("rating")),
            "review_count": _num(seed.get("reviews")),
            "monthly_sales": _num(seed.get("sales")),
            "bsr_rank": _num(seed.get("bsr")),
            "available_days": _num(seed.get("available_days")),
            "variations": _num(seed.get("variations")),
            "seller_type": seed.get("seller_type"),
            "sellers": _num(seed.get("sellers")),
        }
        # 深挖竞品群落里能看出它所在的节点生态
        community = dd.get("community") or []
        card["market"] = {
            "name": None,
            "locale_path": None,
            "path": None,
            "area": None,
            "product_count": None,
            "competitor_titles": [str(c.get("title") or "")[:80] for c in community[:8] if c.get("title")],
        }
        gaps.append("新商品：不在本地商品库，市场路径与分布缺失，用竞品群落代替")

    # 2) 评论语料：差评 + 好评各取几条，只留标题与正文前 240 字，控制长度
    reviews: list[dict[str, Any]] = []
    insights = [str(x) for x in (dd.get("insights") or [])][:6]
    raw_reviews = dd.get("reviews") or []
    for review in raw_reviews[:40]:
        star = _num(review.get("star"))
        if star is None:
            continue
        reviews.append({
            "star": star,
            "title": str(review.get("title") or "")[:120],
            "content": str(review.get("content") or "")[:240],
            "variant": str(review.get("variant") or "")[:80],
        })
    if not raw_reviews:
        gaps.append("没有评论原文（尚未抓到该商品评论）")

    # 按星级排序后取头尾：低星代表痛点，高星代表用户认可的价值点
    reviews.sort(key=lambda r: r["star"])
    negative = [r for r in reviews if r["star"] <= 3][:6]
    positive = [r for r in reversed(reviews) if r["star"] >= 4][:6]
    card["reviews"] = {
        "total_available": len(reviews),
        "low_star": negative,
        "high_star": positive,
    }
    card["review_insights"] = insights

    # 3) 市场层面分布：价格带与销量分位，用来判断人群的价格敏感度（新商品没有这一层）
    if product:
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            stats_rows = conn.execute(
                "SELECT metric, p25, p50, p75 FROM product_stats WHERE market_id = ?",
                (product.get("market_id"),),
            ).fetchall()
        card["market_distribution"] = {
            r["metric"]: {"p25": r["p25"], "p50": r["p50"], "p75": r["p75"]}
            for r in stats_rows
            if r["metric"] in ("price", "monthly_sales", "review_count")
        }
        if not card["market_distribution"]:
            gaps.append("该市场尚未做商品分位统计")

    card["data_gaps"] = gaps
    return card


# ---------------------------------------------------------------------------
# 调用 Claude
# ---------------------------------------------------------------------------
def make_client(cfg: dict[str, str] | None = None):
    import anthropic

    cfg = cfg or _ai_config()
    kwargs: dict[str, Any] = {}
    if cfg["base_url"]:
        base = cfg["base_url"].rstrip("/")
        # SDK 会自动在 base_url 后拼 /v1/messages；用户常直接复制带 /v1 的中转地址，去掉避免 /v1/v1
        if base.endswith("/v1"):
            base = base[:-3]
        kwargs["base_url"] = base
    if cfg["api_key"]:
        kwargs["api_key"] = cfg["api_key"]
    # 场景分析偶发长输出，给足超时；SDK 自带 429/5xx 指数退避重试
    kwargs.setdefault("timeout", 300.0)
    kwargs.setdefault("max_retries", 3)
    return anthropic.Anthropic(**kwargs)


def _extract_json(text: str) -> dict[str, Any]:
    """从中转/模型返回里抠出 JSON。

    官方 API 在 output_config.format 下保证返回纯 JSON；但很多中转站只把 schema
    当提示用，仍会包 ```json 围栏或加前后说明，这里统一兜住。
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        # 去掉首行围栏与结尾围栏
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
        cleaned = cleaned.strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].lstrip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        return json.loads(cleaned[start:end + 1])
    raise ValueError(f"模型返回的不是 JSON：{text[:200]}")


def _clean_item(item: Any, keys: tuple[str, ...], defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """只保留 schema 里声明的字段，缺的补默认值，多出来的丢掉。"""
    defaults = defaults or {}
    source = item if isinstance(item, dict) else {}
    return {key: source.get(key, defaults.get(key)) for key in keys}


def _first(source: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = source.get(key)
        if value not in (None, "", []):
            return value
    return None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "；".join(_as_text(x) for x in value if x)
    if isinstance(value, dict):
        return "；".join(f"{k}：{_as_text(v)}" for k, v in value.items() if v)
    return str(value)


def _as_object(payload: dict[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _as_list(payload: dict[str, Any], *keys: str) -> list[Any]:
    """取数组字段。中转站可能把 schema 名改成单数（scenes→scene），两种都认。"""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    return []


def _normalize(payload: dict[str, Any]) -> dict[str, Any]:
    """把模型输出对齐到看板读取的形状。

    官方 API 的 strict schema 下字段名固定；中转站不强制 schema，模型常把
    evidence 写成字符串、把 exclusions/risks 换一套键名，这里统一收敛。
    """
    scenes: list[dict[str, Any]] = []
    for x in _as_list(payload, "scenes", "scene"):
        if not isinstance(x, dict):
            continue
        evidence = _first(x, "evidence", "basis", "why")
        scenes.append({
            "name": _as_text(_first(x, "name", "scene", "title")),
            "trigger": _as_text(_first(x, "trigger", "when_triggered")),
            "where": _as_text(x.get("where")),
            "when": _as_text(x.get("when")),
            "user_job": _as_text(_first(x, "user_job", "job", "task")),
            "pain_if_missing": _as_text(_first(x, "pain_if_missing", "pain", "consequence")),
            "sales_share": _as_text(_first(x, "sales_share", "share", "weight")),
            "evidence": [_as_text(e) for e in evidence] if isinstance(evidence, list) else
                        ([_as_text(evidence)] if evidence else []),
            "confidence": _as_text(x.get("confidence")) or "medium",
        })

    audiences: list[dict[str, Any]] = []
    for x in _as_list(payload, "audiences", "audience"):
        if not isinstance(x, dict):
            continue
        census_hint = x.get("census")
        audiences.append({
            "scene_name": _as_text(_first(x, "scene_name", "scene")),
            "persona": _as_text(_first(x, "persona", "name", "audience")),
            "who": _as_text(_first(x, "who", "definition")),
            "size_hint": _as_text(_first(x, "size_hint", "size", "scale")),
            "purchase_motivation": _as_text(_first(x, "purchase_motivation", "motivation", "reason")),
            "price_sensitivity": _as_text(x.get("price_sensitivity")) or "medium",
            "decision_maker": _as_text(_first(x, "decision_maker", "buyer")),
            "census": census_hint if isinstance(census_hint, dict) else None,
            "confidence": _as_text(x.get("confidence")) or "medium",
        })

    targeting: list[dict[str, Any]] = []
    for x in _as_list(payload, "targeting", "targets", "target"):
        if not isinstance(x, dict):
            continue
        targeting.append({
            "channel": _as_text(_first(x, "channel", "platform")),
            "layer": _as_text(_first(x, "layer", "type")),
            "value": _as_text(_first(x, "value", "target", "label")),
            "rationale": _as_text(_first(x, "rationale", "why", "reason")),
            "priority": _as_text(x.get("priority")) or "medium",
        })

    exclusions: list[dict[str, Any]] = []
    for x in _as_list(payload, "exclusions", "exclusion"):
        if isinstance(x, str):
            exclusions.append({"persona": x, "reason": ""})
        elif isinstance(x, dict):
            exclusions.append({
                "persona": _as_text(_first(x, "persona", "value", "name", "target")),
                "reason": _as_text(_first(x, "reason", "why", "rationale")),
            })

    search_terms: list[dict[str, Any]] = []
    for x in _as_list(payload, "search_terms", "search_term", "keywords"):
        if isinstance(x, str):
            search_terms.append({"term": x, "intent": "generic"})
        elif isinstance(x, dict):
            term = _first(x, "term", "keyword", "value")
            if term:
                search_terms.append({"term": _as_text(term),
                                     "intent": _as_text(x.get("intent")) or "generic"})

    risks: list[str] = []
    for x in _as_list(payload, "risks", "risk"):
        if isinstance(x, dict):
            text = _as_text(_first(x, "detail", "risk", "point", "description") or x)
            point = _as_text(x.get("point"))
            need = _as_text(_first(x, "need", "what_to_verify"))
            parts = [p for p in (point, text if text != point else "", need) if p]
            if parts:
                risks.append("：".join(parts[:2]) + (f"（需补：{need}）" if need and need not in parts[-1] else ""))
        elif x:
            risks.append(_as_text(x))

    summary = _clean_item(
        _as_object(payload, "product_summary", "summary", "product"),
        ("what_it_is", "core_value", "typical_buyer_snapshot"),
    )
    # 中转站偶尔会漏掉 product_summary，用场景信息兜一句话，别让整块变空白
    if not any(summary.values()) and scenes:
        summary["what_it_is"] = scenes[0]["name"]
        summary["core_value"] = scenes[0]["pain_if_missing"]

    return {
        "product_summary": summary,
        "scenes": scenes,
        "audiences": audiences,
        "targeting": targeting,
        "exclusions": exclusions,
        "search_terms": search_terms,
        "risks": risks,
    }


def _fetch_census(audiences: list[dict[str, Any]]) -> None:
    """按 AI 给出的 Census 变量，到美国人口普查局抓每个群体的真实人数。

    复用 scenario_data 的 ACS 抓取与缓存（data/census_cache）；
    抓不到不报错，标 unavailable，前端显示「官方数据未取到」。
    """
    import re as _re
    try:
        import scenario_data
    except Exception:  # noqa: BLE001
        for aud in audiences:
            if aud.get("census"):
                aud["census_source"] = "unavailable"
        return
    for aud in audiences:
        hint = aud.get("census")
        if not isinstance(hint, dict):
            continue
        table_id = str(hint.get("table_id") or "").strip()
        variable = str(hint.get("variable") or "").strip().upper()
        value = None
        note = ""
        if _re.match(r"^ACSDT5Y\d{4}\.[A-Z0-9]+$", table_id) and _re.match(r"^[A-Z0-9]+_\d{3}[EM]$", variable):
            try:
                rec = scenario_data.acs_national(table_id, f"ACS_{table_id.split('.')[-1]}_us.json")
                value = rec.get(variable)
                if not value:
                    note = f"表 {table_id} 里没有变量 {variable}"
            except Exception as exc:  # noqa: BLE001
                note = f"Census 抓取失败：{str(exc)[:80]}"
        else:
            note = "变量格式不合法"
        aud["census_label"] = str(hint.get("label") or "")
        aud["census_convert_note"] = str(hint.get("convert_note") or "")
        aud["census_value"] = value
        aud["census_source"] = ("US Census Bureau · ACS 2023 5 年调查" if value else "unavailable")
        if note:
            aud["census_error"] = note


def _invoke(client, cfg: dict[str, str], request: dict[str, Any]) -> Any:
    """通用调用：非 Claude 模型去掉 output_config；截断自动加倍 max_tokens；
    主模型请求失败（额度不够/配额耗尽/服务错误等）时自动切换备用模型重试一次。"""
    request = dict(request)
    request.setdefault("max_tokens", cfg.get("max_tokens") or 16000)
    if not cfg["model"].lower().startswith("claude"):
        # effort / JSON schema 是 Anthropic 专属参数；其他模型走中转时，
        # effort 常被映射成巨大的思考预算把输出吃光，直接不发送
        request.pop("output_config", None)
    fallback_model = (cfg.get("fallback_model") or "").strip()
    main_model = request.get("model")
    last_error: Exception | None = None
    tried_fallback = False
    while True:
        try:
            if request.get("stream"):
                with client.messages.stream(**request) as handle:
                    return handle.get_final_message()
            message = client.messages.create(**request)
            if message.stop_reason == "max_tokens" and request.get("max_tokens", 0) < 64000:
                request["max_tokens"] = min(request["max_tokens"] * 2, 64000)
                continue
            return message
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            text_err = str(exc)
            # 部分中转/模型不支持 output_config（effort 或 JSON schema），
            # 参数名出现在报错里时降级重发一次纯消息请求
            if ("output_config" in text_err or "effort" in text_err
                    or "thinking" in text_err or "format" in text_err) and "output_config" in request:
                request = {k: v for k, v in request.items() if k != "output_config"}
                continue
            # 主模型失败（额度不够/配额耗尽/余额不足/服务错误/限流未恢复等）→ 切备用模型重试一次
            if fallback_model and not tried_fallback and request.get("model") != fallback_model:
                tried_fallback = True
                request = {**request, "model": fallback_model}
                request["max_tokens"] = cfg.get("max_tokens") or 16000
                continue
            raise


def analyze(fact_card: dict[str, Any], stream: bool = False) -> dict[str, Any]:
    """对事实卡跑一次结构化分析，返回 JSON dict。"""
    cfg = _ai_config()
    client = make_client(cfg)
    request: dict[str, Any] = {
        "model": cfg["model"],
        "max_tokens": cfg["max_tokens"],
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": build_user_prompt(fact_card)}],
        "output_config": {
            "effort": cfg["effort"],
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
    }
    if stream:
        # 长输出用流式，避免 HTTP 超时；这里只要最终结果
        request["stream"] = True
    message = _invoke(client, cfg, request)

    if message.stop_reason == "refusal":
        detail = getattr(message, "stop_details", None)
        reason = getattr(detail, "category", None) or "unknown"
        raise RuntimeError(f"模型拒绝了本次请求（{reason}）")
    if message.stop_reason == "max_tokens":
        raise RuntimeError(f"输出被 max_tokens 截断（已自动重试到 {request['max_tokens']} 仍不够），请在模型设置里提高 max_tokens 或换更简洁的模型")

    text = next((b.text for b in message.content if b.type == "text"), None)
    if not text:
        raise RuntimeError("模型没有返回文本内容")
    result = _normalize(_extract_json(text))
    # 每个人群到美国人口普查局抓官方人数
    _fetch_census(result.get("audiences") or [])
    used_model = getattr(message, "model", None) or cfg["model"]
    result["_meta"] = {
        "model": used_model,
        "fallback_used": used_model != cfg["model"] and bool(cfg["fallback_model"]),
        "effort": cfg["effort"],
        "input_tokens": message.usage.input_tokens,
        "output_tokens": message.usage.output_tokens,
        "stop_reason": message.stop_reason,
    }
    return result


# ---------------------------------------------------------------------------
# AI 写 Listing（标题 + 五点 + 后台搜索词）
# ---------------------------------------------------------------------------
LISTING_SYSTEM_PROMPT = """你是一名资深亚马逊美国站 Listing 文案专家。你根据竞品标题的关键词布局、
买家评论里反复出现的痛点与爽点、以及关键词搜索数据，为一个商品直接写出可上架使用的 Listing。

写作纪律：

1. 每一条文案必须有依据：标题里的词要能在竞品标题或关键词数据里找到出处；
   五点里的卖点要能对应到好评主题或正面回应差评主题。不要写没有依据的空话（premium quality 之类）。

2. 可优化点是核心：先指出竞品普遍没做好的、评论反复抱怨的，然后你的标题和五点必须正面解决它们。
   「别人做不好 + 评论反复要」= 你的卖点。

3. 五点格式（亚马逊主流写法）：每点以全大写短语开头 + 冒号 + 1-2 句正文（整点不超过 240 字符）。
   五点分工要明确：场景/人群、核心功能、差异化（回应差评）、规格兼容、售后保障。

4. 英文文案要地道、具体、有数字和场景；不要堆砌关键词，不要全大写整句，不要承诺做不到的事。

5. 中文说明部分（structure_note / covers / why）是给中国卖家看的，解释每条为什么这么写。

输出严格符合 JSON schema，不要输出额外文字。"""


LISTING_USER_TEMPLATE = """请为下面这个商品写出可上架的 Listing（标题候选 + 五点 + 后台搜索词）。

<product_brief>
{payload}
</product_brief>

要求：

A. 可优化点（optimizations）
   5-8 条，每条：{point: 竞品/现状的问题, source: 依据（竞品标题普遍缺 X / N 条差评抱怨 Y / 关键词 Z 无竞品覆盖）, how: 你的 Listing 怎么解决}。
   这是整个 Listing 的依据清单，标题和五点必须逐条落实这些点。

B. 标题候选（titles）
   3 个，每个 ≤200 字符，格式建议：品牌(可留空占位) + 核心词 + 关键属性（尺寸/材质/数量）+ 场景或人群词 + 差异化词。
   每个候选附 structure_note（中文，说明这个词布局的思路：核心词位置、覆盖了哪些可优化点）。
   候选之间要有定位差异（例如一个贴主流搜索、一个打差异化卖点、一个面向特定人群）。

C. 五点（bullets）
   5 条，每条：{lead: 全大写开头短语, text: 英文正文（≤240 字符，含换行前的完整句子）,
   covers: 这一点覆盖的内容标签（如 回应差评-尺寸不符 / 场景-冬季收纳 / 关键词-waterproof）,
   why: 中文说明为什么写这条}。
   五点分工：①核心场景+人群 ②核心功能+材质规格 ③差异化（正面回应最集中的差评）④使用兼容/安装/多场景 ⑤售后与保障。

D. 后台搜索词（backend_search_terms）
   一串 ≤250 字节的英文搜索词（空格分隔，不重复标题已有词的完整组合，补充拼写变体与场景词）。

E. 风险提示（risks）
   2-3 条：这些文案里哪些声明需要注意（如尺寸兼容要和实物核对、避免侵权词）。

只输出 JSON。"""


LISTING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "optimizations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "point": {"type": "string"},
                    "source": {"type": "string"},
                    "how": {"type": "string"},
                },
                "required": ["point", "source", "how"],
                "additionalProperties": False,
            },
        },
        "titles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "structure_note": {"type": "string"},
                },
                "required": ["title", "structure_note"],
                "additionalProperties": False,
            },
        },
        "bullets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "lead": {"type": "string"},
                    "text": {"type": "string"},
                    "covers": {"type": "array", "items": {"type": "string"}},
                    "why": {"type": "string"},
                },
                "required": ["lead", "text", "covers", "why"],
                "additionalProperties": False,
            },
        },
        "backend_search_terms": {"type": "string"},
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["optimizations", "titles", "bullets", "backend_search_terms", "risks"],
    "additionalProperties": False,
}


def build_listing_brief(payload: dict[str, Any]) -> str:
    # 用 replace 而不是 format：模板里的 JSON 示例带字面花括号（{point: ...}）
    return LISTING_USER_TEMPLATE.replace("{payload}", json.dumps(payload, ensure_ascii=False, indent=1))


def write_listing(brief: dict[str, Any]) -> dict[str, Any]:
    """根据竞品标题 / 评论主题 / 关键词数据，直接写出 Listing 标题与五点。"""
    cfg = _ai_config()
    client = make_client(cfg)
    request: dict[str, Any] = {
        "model": cfg["model"],
        "max_tokens": cfg.get("max_tokens") or 16000,
        "system": LISTING_SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": build_listing_brief(brief)}],
        "output_config": {
            "effort": cfg["effort"],
            "format": {"type": "json_schema", "schema": LISTING_SCHEMA},
        },
    }
    message = _invoke(client, cfg, request)
    if message.stop_reason == "refusal":
        raise RuntimeError("模型拒绝了本次请求")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("输出被 max_tokens 截断，请在模型设置里提高 max_tokens")
    text = next((b.text for b in message.content if b.type == "text"), None)
    if not text:
        raise RuntimeError("模型没有返回文本内容")
    result = _extract_json(text)
    # 宽容归一化：中转不强制 schema，字段可能改名。
    # 模型常见的花式出口：{"5": {...}}、"bullets_1" 之类，所以 dict 也要能展开成列表
    def _lst(key: str, *aliases: str) -> list:
        for k in (key, *aliases):
            v = result.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, (dict, str))]
            if isinstance(v, dict):
                # {"1": {...}, "2": {...}} 或 {"bullet_points": [...]}
                inner = [x for x in v.values() if isinstance(x, dict)]
                if inner:
                    return inner
                for x in v.values():
                    if isinstance(x, list):
                        return [y for y in x if isinstance(y, (dict, str))]
        return []
    optimizations = [_clean_item(x, ("point", "source", "how"), {"how": ""})
                     for x in _lst("optimizations", "optimization", "points", "issues") if isinstance(x, dict)]
    titles = [{"title": _as_text(_first(x, "title", "text", "candidate")),
               "structure_note": _as_text(_first(x, "structure_note", "note", "why"))}
              for x in _lst("titles", "title_candidates", "titles_candidates", "title_options")
              if isinstance(x, dict)]
    bullets = []
    for x in _lst("bullets", "bullet_points", "five_points", "features"):
        if isinstance(x, dict):
            covers = x.get("covers")
            bullets.append({
                "lead": _as_text(_first(x, "lead", "headline", "title")),
                "text": _as_text(_first(x, "text", "content", "body", "description")),
                "covers": [_as_text(c) for c in covers] if isinstance(covers, list) else
                          ([_as_text(covers)] if covers else []),
                "why": _as_text(_first(x, "why", "reason", "note")),
            })
    if not titles and not bullets:
        raise RuntimeError("模型返回里没有标题和五点（可能被截断或格式不符），请重试")
    search_terms = _as_text(_first(result, "backend_search_terms", "search_terms", "backend_keywords"))
    risks = [_as_text(x.get("detail") or x) if isinstance(x, dict) else _as_text(x)
             for x in _lst("risks", "risk")]
    out = {
        "optimizations": optimizations,
        "titles": titles,
        "bullets": bullets,
        "backend_search_terms": search_terms,
        "risks": risks,
        "_meta": {
            "model": getattr(message, "model", None) or cfg["model"],
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
        },
    }
    return out


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("用法: python scenario_ai.py <ASIN> [--json]")
    asin = sys.argv[1].upper()
    db_path = ROOT / "data" / "markets.db"
    card = build_fact_card(db_path, asin)
    result = analyze(card)
    if "--json" in sys.argv:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return
    print(f"=== {asin} · {card['product'].get('title')}")
    if card["data_gaps"]:
        print(f"数据缺口：{'、'.join(card['data_gaps'])}")
    summary = result.get("product_summary") or {}
    print(f"\n【是什么】{summary.get('what_it_is')}")
    print(f"【核心价值】{summary.get('core_value')}")
    print(f"【典型买家】{summary.get('typical_buyer_snapshot')}")
    print("\n=== 消费场景 ===")
    for scene in result.get("scenes") or []:
        print(f"- {scene['name']}（占比 {scene.get('sales_share')} · {scene['confidence']}）")
        print(f"    触发：{scene['trigger']}")
        print(f"    任务：{scene['user_job']}")
    print("\n=== 消费人群 ===")
    for aud in result.get("audiences") or []:
        print(f"- {aud['persona']}（{aud['scene_name']}）")
        print(f"    界定：{aud['who']}")
        print(f"    规模：{aud['size_hint']}")
    print("\n=== 投放定向 ===")
    for t in result.get("targeting") or []:
        print(f"- [{t['channel']}/{t['layer']}] {t['value']}  ({t['priority']})")
    print(f"\n=== 已用 token === {result['_meta']['input_tokens']} in / {result['_meta']['output_tokens']} out")


if __name__ == "__main__":
    main()
