"""把同一款产品（多个 ASIN）的评论合并，按好评/差评归纳成要点。

不是逐条罗列，而是用主题分类 + 关键词命中，归纳出「用户到底在夸什么、骂什么」。
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(r"D:\家居选品")
SRC = ROOT / "data" / "ss_reviews"

# ============ 主题词典 ============
# 按品类选库。以前只有空调罩一套词，换成旅行枕头后会归出
# 「防护有效」「阻碍通风」这种完全不相关的主题。

COVER_THEMES = {
    # ---- 好评主题 ----
    "材质厚实/做工好": {
        "pos": r"(heavy|thick|sturdy|well.?made|quality|durable|solid|strong|600d|oxford|polyester|fabric|material)",
    },
    "尺寸贴合": {
        "pos": r"(fit(s)? (perfect|great|well|good)|perfect fit|exact(ly)? fit|right size|true to size|fits my|fits the)",
    },
    "防护有效": {
        "pos": r"(protect|keeps? (it|my|the) (dry|clean)|water.?proof|weather|snow|rain|sun|uv|no more|prevents?)",
    },
    "安装方便": {
        "pos": r"(easy to (install|put|use|fit)|install(ed)? in|took (me )?(a few|seconds|minutes)|simple|quick|easy on)",
    },
    "透气设计": {
        "pos": r"(vent(s|ed|ilation)?|breath|air ?flow|airflow|moisture)",
    },
    "性价比": {
        "pos": r"(worth (the|it)|great value|good price|cheap(er)?|affordable|price is right|money)",
    },
    "外观好看": {
        "pos": r"(looks? (great|good|nice)|appearance|blends?|color|black|attractive|sharp)",
    },

    # ---- 差评主题 ----
    "尺寸虚标/太大太小": {
        "neg": r"(too (big|large|small)|bigger than|smaller than|not the size|wrong size|doesn.?t fit|didn.?t fit|oversized|way too)",
    },
    "阻碍通风/散热": {
        "neg": r"(air ?flow|airflow|vent|overheat|hot air|restrict|block(ing)?|blow(ing)? (hot|warm)|not.*running)",
    },
    "材质差/易破损": {
        "neg": r"(flimsy|thin|cheap|plastic|shred|tear|rip|deteriorat|poor quality|not.*oxford|wore out)",
    },
    "不防水/名不副实": {
        "neg": r"(not water.?proof|water.?resistant|leak|wet|soaked|not.*waterproof)",
    },
    "固定不牢/绑带难用": {
        "neg": r"(loose|not adjustable|strap|buckle|hook|tie|secure|blow off|wind)",
    },
    "描述不符/货不对板": {
        "neg": r"(not as (pictured|described|shown)|different than|misleading|description|advertis)",
    },
    "耐久性差/一年就坏": {
        "neg": r"(year|months?|fell apart|broke|lasted|already|wore)",
    },
}

# 旅行枕头 / 颈枕类（从 2389 条真实评论里提炼的高频表达）
COMFORT_THEMES = {
    "舒适/好入睡": {
        "pos": r"(comfortab|comfy|so soft|soft(ness)?|relax|cushion|cozy|cosy|sleep (great|well)|slept (great|well)|best sleep)",
    },
    "支撑到位/不酸脖": {
        "pos": r"(support(s|ed|ive)?|neck pain (is )?(gone|relieved)|no (more )?(neck|sore)|reliev|keep(s)? (my )?head (up|steady)|no sore)",
    },
    "长短途飞行适用": {
        "pos": r"(long (haul|flight|trip)|flight(s)?|plane|airplane|airport|travel(ing|led)?|trip)",
    },
    "便携/好收纳": {
        "pos": r"(compact|portable|lightweight|carry|pack(s|ed)?|stow|fold|small enough|bag)",
    },
    "材质/记忆棉好": {
        "pos": r"(memory foam|foam|material|fabric|cover|washable|removable|breathable)",
    },
    "性价比": {
        "pos": r"(worth (the|it)|great value|good price|cheap(er)?|affordable|price is right|money)",
    },
    "外观/颜色好看": {
        "pos": r"(looks? (great|good|nice|cute)|appearance|color|colour|stylish|design)",
    },

    "不够舒适/硌脖子": {
        "neg": r"(uncomfortab|not comfortab|hurt(s|ing)?|painful|sore|stiff|hard as|too (hard|firm|stiff)|awkward)",
    },
    "支撑不足/头往下掉": {
        "neg": r"(no support|not enough support|doesn.?t support|head (fall|drop|slouch|tip)|no neck support|slip(s|ped)? (down|off))",
    },
    "尺寸不合适/太厚太高": {
        "neg": r"(too (big|large|small|thick|bulky|tall|high)|bulky|takes? up (too much )?space|doesn.?t fit|too much room)",
    },
    "固定不牢/容易滑": {
        "neg": r"(slip(s|ped)?|slide|won.?t stay|keeps? (moving|falling)|strap|velcro|adjustable|doesn.?t stay)",
    },
    "气味/材质差": {
        "neg": r"(smell|odor|chemical|cheap(ly)? made|flimsy|poor quality|material|cover (tore|ripped)|fell apart)",
    },
    "描述不符/货不对板": {
        "neg": r"(not as (pictured|described|shown)|different than|misleading|description|advertis|expected)",
    },
    "耐久性差/用几次就坏": {
        "neg": r"(fell apart|broke|ripped|tore|wore out|already (broke|ripped)|few (uses|times))",
    },
}

THEME_SETS = {"cover": COVER_THEMES, "comfort": COMFORT_THEMES}

# 兼容旧代码里直接引用 THEMES 的地方
THEMES = COVER_THEMES


def pick_themes(text: str) -> dict:
    """按标题/关键词判断品类，选对应主题库。"""
    t = (text or "").lower()
    if re.search(r"(pillow|neck|cushion|枕|memory foam|sleep|travel pillow)", t):
        return COMFORT_THEMES
    if re.search(r"cover|罩|protect|tarp|canopy", t):
        return COVER_THEMES
    return COVER_THEMES


def load_all(asins: list[str] | None = None) -> tuple[list[dict], dict[str, int]]:
    """载入同款产品的所有评论。"""
    files = sorted(SRC.glob("*.json"))
    reviews: list[dict] = []
    per_asin: dict[str, int] = {}
    seen: set[str] = set()
    for f in files:
        if f.stem.endswith("_list") or f.stem.endswith("_star"):
            continue
        asin = f.stem.upper()
        if asins and asin not in asins:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        rs = d.get("reviews") or []
        if not rs:
            continue
        per_asin[asin] = len(rs)
        for r in rs:
            key = f"{(r.get('title') or '')[:60]}|{(r.get('content') or '')[:80]}"
            if key in seen:
                continue
            seen.add(key)
            r["asin"] = asin
            reviews.append(r)
    return reviews, per_asin


def classify(reviews: list[dict], themes: dict | None = None) -> dict:
    """按主题分类，统计每个主题的命中数和代表样本。

    themes 为空时按评论文本自动选库（枕头类走 COMFORT_THEMES）。
    显式传入则由调用方决定，保证同一次汇总用同一套主题。
    """
    if themes is None:
        sample = " ".join(
            f"{(r.get('title') or '')} {(r.get('content') or '')[:120]}"
            for r in reviews[:20])
        themes = pick_themes(sample)
    negs = [r for r in reviews if (r.get("star") or 5) <= 3]
    poss = [r for r in reviews if (r.get("star") or 5) >= 4]
    neg_base = len(negs) or 1
    pos_base = len(poss) or 1

    pains = []
    for label, pats in themes.items():
        if "neg" not in pats:
            continue
        hits = []
        for r in negs:
            text = f"{r.get('title','')} {r.get('content','')}".lower()
            if re.search(pats["neg"], text):
                hits.append(r)
        if not hits:
            continue
        # 代表样本：优先挑内容完整的
        hits.sort(key=lambda x: -len(x.get("content") or ""))
        pains.append({
            "theme": label,
            "count": len(hits),
            "rate": round(len(hits) * 100 / neg_base, 1),
            "samples": [{
                "star": h.get("star"),
                "title": (h.get("title") or "")[:90],
                "content": (h.get("content") or "")[:260],
                "asin": h.get("asin"),
            } for h in hits[:3]],
        })
    pains.sort(key=lambda x: -x["count"])

    gains = []
    for label, pats in themes.items():
        if "pos" not in pats:
            continue
        hits = []
        for r in poss:
            text = f"{r.get('title','')} {r.get('content','')}".lower()
            if re.search(pats["pos"], text):
                hits.append(r)
        if not hits:
            continue
        hits.sort(key=lambda x: -len(x.get("content") or ""))
        gains.append({
            "theme": label,
            "count": len(hits),
            "rate": round(len(hits) * 100 / pos_base, 1),
            "samples": [{
                "star": h.get("star"),
                "title": (h.get("title") or "")[:90],
                "content": (h.get("content") or "")[:260],
                "asin": h.get("asin"),
            } for h in hits[:2]],
        })
    gains.sort(key=lambda x: -x["count"])

    return {"pains": pains, "gains": gains, "neg_count": len(negs), "pos_count": len(poss)}


def translate_samples(result: dict) -> int:
    """给典型样本补中文译文。返回翻译条数。"""
    try:
        sys.path.insert(0, str(ROOT))
        import translate_proxy
    except ImportError:
        return 0
    n = 0
    for section in ("pains", "gains"):
        for item in result.get(section) or []:
            for s in item.get("samples") or []:
                if not s.get("title_zh") and s.get("title"):
                    s["title_zh"] = translate_proxy.translate(s["title"])
                    n += 1
                if not s.get("content_zh") and s.get("content"):
                    s["content_zh"] = translate_proxy.translate(s["content"])
                    n += 1
    return n


def build(review_list: list[dict], per_asin: dict[str, int],
          themes: dict | None = None) -> dict:
    """把一组评论汇总成痛点/爽点结构。"""
    if not review_list:
        return {}
    dist = Counter(int(r.get("star") or 0) for r in review_list)
    neg = sum(v for k, v in dist.items() if 0 < k <= 3)
    result = classify(review_list, themes)
    translate_samples(result)
    return {
        "total": len(review_list),
        "asin_count": len(per_asin),
        "per_asin": per_asin,
        "star_dist": {str(k): dist.get(k, 0) for k in [5, 4, 3, 2, 1]},
        "neg_rate": round(neg * 100 / len(review_list), 1),
        "neg_count": neg,
        "pains": result["pains"],
        "gains": result["gains"],
        "theme_set": "comfort" if themes is COMFORT_THEMES else "cover",
    }


def build_for_asins(asins: list[str], extra: list[str] | None = None,
                    title_hint: str = "") -> dict:
    """按 ASIN 集合汇总：本品 + 指定的同款竞品。

    以前的汇总把 ss_reviews 目录下所有 ASIN 混在一起，
    换成旅行枕头后仍会拿空调罩的评论当本品结论。
    现在按键分组，每组独立汇总。
    """
    asins = [a.upper() for a in asins if a]
    reviews, per_asin = load_all(asins)
    if not reviews:
        return {}
    # 用标题（而不是前几条评论）选主题库，更稳
    sample = title_hint or " ".join(
        f"{(r.get('title') or '')} {(r.get('content') or '')[:150]}" for r in reviews[:15])
    out = build(reviews, per_asin, pick_themes(sample))
    out["scope"] = "asins"
    out["asins"] = asins
    return out


def main() -> None:
    reviews, per_asin = load_all()
    if not reviews:
        print("没有找到评论数据。先运行 ss_reviews.py 抓取。")
        return

    print(f"同款产品评论合并：{len(reviews)} 条，来自 {len(per_asin)} 个 ASIN")
    for a, n in per_asin.items():
        print(f"  {a}: {n} 条")

    dist = Counter(int(r.get("star") or 0) for r in reviews)
    neg = sum(v for k, v in dist.items() if 0 < k <= 3)
    print(f"\n星级分布: " + " ".join(f"{k}★={dist.get(k,0)}" for k in [5, 4, 3, 2, 1]))
    print(f"差评率: {neg*100/len(reviews):.1f}% ({neg}/{len(reviews)})")

    result = classify(reviews)

    print("\n正在翻译典型评论…", flush=True)
    tr_count = translate_samples(result)
    print(f"  翻译 {tr_count} 段", flush=True)

    print("\n" + "=" * 70)
    print("差评归纳（同款产品汇总）")
    print("=" * 70)
    for p in result["pains"]:
        print(f"\n【{p['theme']}】{p['count']} 条，占差评 {p['rate']}%")
        for s in p["samples"]:
            print(f"  · {s['star']}★ {s['title']}")
            print(f"    {s['content'][:150]}")

    print("\n" + "=" * 70)
    print("好评归纳（同款产品汇总）")
    print("=" * 70)
    for g in result["gains"]:
        print(f"\n【{g['theme']}】{g['count']} 条，占好评 {g['rate']}%")
        for s in g["samples"][:1]:
            print(f"  · {s['star']}★ {s['title']}")
            print(f"    {s['content'][:150]}")

    out = {
        "total": len(reviews),
        "asin_count": len(per_asin),
        "per_asin": per_asin,
        "star_dist": {str(k): dist.get(k, 0) for k in [5, 4, 3, 2, 1]},
        "neg_rate": round(neg * 100 / len(reviews), 1),
        "neg_count": neg,
        "pains": result["pains"],
        "gains": result["gains"],
    }
    (ROOT / "data" / "product_review_summary.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n\n已存 data/product_review_summary.json")


if __name__ == "__main__":
    main()
