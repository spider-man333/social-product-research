"""翻译代理：英文 → 中文，带磁盘缓存。

优先用 Google 的 gtx 接口（免费、无需 key），失败时回退 MyMemory。
结果按文本哈希缓存到 data/translate_cache.json，避免重复请求。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\家居选品")
CACHE_FILE = ROOT / "data" / "translate_cache.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")

_lock = threading.Lock()
_cache: dict[str, str] | None = None


def _load_cache() -> dict[str, str]:
    global _cache
    if _cache is not None:
        return _cache
    try:
        if CACHE_FILE.exists():
            _cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        else:
            _cache = {}
    except (json.JSONDecodeError, OSError):
        _cache = {}
    return _cache


def _save_cache() -> None:
    if _cache is None:
        return
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _google(text: str) -> str | None:
    url = ("https://translate.googleapis.com/translate_a/single"
           "?client=gtx&sl=en&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        # 结构：[[["译文","原文",...], ...], ...]
        parts = []
        for seg in (data[0] if data and isinstance(data[0], list) else []):
            if isinstance(seg, list) and seg and isinstance(seg[0], str):
                parts.append(seg[0])
        result = "".join(parts).strip()
        return result or None
    except Exception:
        return None


def _mymemory(text: str) -> str | None:
    url = ("https://api.mymemory.translated.net/get?q=" + urllib.parse.quote(text)
           + "&langpair=en|zh-CN")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        t = (data.get("responseData") or {}).get("translatedText")
        return t.strip() if t else None
    except Exception:
        return None


# 机翻常见误译的术语修正（空调罩品类）。机器翻译把 unit 译成「单位」、cover 译成「封面」，
# 在这个品类里都要纠正，否则读起来很怪。
TERM_FIXES = [
    ("我的单位", "我的外机"),
    ("这个单位", "这台外机"),
    ("该单位", "该外机"),
    ("单位保护", "外机保护"),
    ("空调装置", "空调外机"),
    ("空调机组", "空调外机"),
    ("封面", "罩子"),
    ("盖子", "罩子"),
    ("肩带", "绑带"),
    ("弹力绳", "松紧绳"),
    ("防水布", "防雨罩布"),
    ("干腐", "晒脆开裂"),
    ("方式，太大了", "太大了"),
    ("裙子", "罩子"),
]


def _fix_terms(text: str) -> str:
    for wrong, right in TERM_FIXES:
        text = text.replace(wrong, right)
    return text


def translate(text: str) -> str:
    """翻译单段文本。空文本直接返回。"""
    text = (text or "").strip()
    if not text:
        return ""
    cache = _load_cache()
    k = _key(text)
    with _lock:
        if k in cache:
            return cache[k]

    result = _google(text) or _mymemory(text) or ""
    if result:
        result = _fix_terms(result)
        with _lock:
            cache[k] = result
            _save_cache()
    return result


def translate_batch(texts: list[str], delay: float = 0.3) -> list[str]:
    """批量翻译，带节流避免触发限流。"""
    out: list[str] = []
    for i, t in enumerate(texts):
        out.append(translate(t))
        if i < len(texts) - 1 and delay:
            time.sleep(delay)
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sample = "PREMIUM QUALITY - High quality 600D polyester oxford water-resistant top fabric."
    print("原文:", sample)
    print("译文:", translate(sample))
