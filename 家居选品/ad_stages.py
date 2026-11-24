"""广告打法三阶段模型。

新品期、中期、后期不是按时间划分，是按「产品的运营状态」划分：
新品期 = 还没排名、没评论、没自然流量
中期   = 有排名、有评论，但份额还没稳住
后期   = 排名稳定、自然流量占比高、开始防守

所以每个阶段的判断用的是本品自己的数据，不是硬套「前 30 天」。

每个阶段给出：
  - 进入条件（用本品实测值判断）
  - 投放重心（哪个层级的关键词占多少预算）
  - 出价策略
  - 否定策略
  - 退出条件（什么时候进入下一阶段）
"""

from __future__ import annotations


# 阶段定义。threshold 是进入该阶段需要满足的条件描述，
# 这里只写判断函数要用的字段名，实际值由调用方传入。
STAGES = {
    "launch": {
        "label": "新品期",
        "goal": "拿到第一批真实转化数据，把排名从 0 推起来",
        "keyword_focus": "长尾词为主",
        "budget_hint": "低预算，日 $20-30",
        "bid_strategy": "长尾词按建议价 80% 起，腰部词按建议价 50% 低开",
        "negative": "暂不否定，先积累数据；但要把「明显无关」的词加否定",
        "exit": "出现 5 个以上稳定出单的关键词，且自然排名进入前 3 页",
    },
    "growth": {
        "label": "中期",
        "goal": "把腰部词打上去，扩大销量基数",
        "keyword_focus": "腰部词为主 + 长尾词覆盖",
        "budget_hint": "中等预算，日 $50-80",
        "bid_strategy": "腰部词按建议价 100% 出价抢位，长尾词维持低价",
        "negative": "每周否定「点击 >20 且 0 转化」的词",
        "exit": "腰部词自然排名进入首页，自然流量占比超过 50%",
    },
    "defend": {
        "label": "后期",
        "goal": "防守排名，压缩广告占比，提升净利",
        "keyword_focus": "品牌词防御 + 竞品定投 + 核心词小预算卡位",
        "budget_hint": "降预算，广告占销售额比例降到 10% 以内",
        "bid_strategy": "核心词精准小预算卡位，其余词按 ACOS 动态调价",
        "negative": "持续否定低效词，把预算集中在高 ROI 词",
        "exit": "产品进入衰退期或被替代品打败时，清库存退场",
    },
}

STAGE_ORDER = ["launch", "growth", "defend"]


def detect_stage(*, review_count: int = 0, available_days: int = 0,
                 natural_rank_best: int | None = None,
                 kw_count: int = 0) -> str:
    """根据本品状态判断当前处于哪个阶段。

    三个信号：
      review_count      评论数——信任基础
      available_days    上架天数——时间基础
      natural_rank_best 最好的自然排名——流量基础

    规则（保守）：
      评论 < 30 或 上架 < 90 天        → 新品期
      评论 30-300 且最好排名 > 30      → 中期
      评论 > 300 或 最好排名 <= 30     → 后期
    """
    if review_count < 30 or available_days < 90:
        return "launch"
    if review_count > 300 or (natural_rank_best and natural_rank_best <= 30):
        return "defend"
    return "growth"


def allocate(keyword_tiers: list[dict], stage: str) -> dict:
    """按阶段给三层关键词分配预算权重。

    keyword_tiers 是 [{key:'head'|'mid'|'tail', ok:词数, ok_search:可投搜索量}, ...]

    分配原则：
      新品期：长尾 60% / 腰部 35% / 核心 5%
      中期：  长尾 25% / 腰部 60% / 核心 15%
      后期：  长尾 20% / 腰部 45% / 核心 35%
    核心词在早期只是卡位，不指望它出单。
    """
    weights = {
        "launch": {"head": 5, "mid": 35, "tail": 60},
        "growth": {"head": 15, "mid": 60, "tail": 25},
        "defend": {"head": 35, "mid": 45, "tail": 20},
    }
    w = weights[stage]
    total = sum(w.values())
    out = {}
    for t in keyword_tiers:
        k = t["key"]
        share = w[k] / total
        out[k] = {
            "weight_pct": round(share * 100),
            # 如果这一层没有可投词，权重自动为 0，其它层按比例吃掉
            "ok": t.get("ok", 0),
            "usable": t.get("ok", 0) > 0,
        }
    # 剔除无词层后重新归一
    usable_total = sum(w[k] for t in keyword_tiers if t.get("ok", 0) > 0
                       for k in [t["key"]]) or 0
    if usable_total:
        for t in keyword_tiers:
            k = t["key"]
            out[k]["weight_pct"] = round(w[k] * 100 / usable_total) if t.get("ok", 0) > 0 else 0
    return out


def build_plan(*, stage: str, keyword_tiers: list[dict],
               margin: float, daily_budget: float = 40) -> dict:
    """生成完整的三阶段打法方案。"""
    cur = STAGES[stage]
    alloc = allocate(keyword_tiers, stage)
    return {
        "current_stage": stage,
        "current": cur,
        "allocation": alloc,
        "daily_budget": daily_budget,
        "all_stages": [
            {"key": k, **STAGES[k],
             "allocation": allocate(keyword_tiers, k),
             "is_current": k == stage}
            for k in STAGE_ORDER
        ],
    }
