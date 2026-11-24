#!/usr/bin/env python3
"""1688 官方 Skill Gateway 接入：供给端扫描。

用 1688 开放网关的 /api/find_product/1.0.0 抓某个关键词在 1688 上的供给情况，
再和亚马逊端的售价、销量做交叉，回答「这个需求在供应链端是不是已经烂了」。

网关需要 AK（AccessKeyID/Secret）。AK 是 base64url 编码的一串，解码后
前 32 位是 Secret，剩下的是 ID。配置写在下面 AK_STORE 里，也可以用环境变量
ALI_1688_AK 直接给。

对外入口：
    search(query, ...)       -> 原始商品列表
    scan(query, amazon_price=...) -> 供给结构分析（给看板用）
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import statistics
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
AK_STORE = DATA_DIR / ".1688-AK" / ".ak_store.json"
CACHE_DIR = DATA_DIR / "ali1688_cache"

BASE_URL = "https://skills-gateway.1688.com"
FIND_PRODUCT_API = "/api/find_product/1.0.0"
SKILL_VERSION = "1.7.0"

# AK 授权页：打开它登录 1688 后，网关把 AK 回传到本地回调端口
AUTHORIZE_ENDPOINT = "https://air.1688.com/app/tai/oauth_page/index.html"

# 网关 acknowledged 的瞬态错误
RETRIABLE_STATUS = {500, 502, 503, 504}
MAX_RETRIES = 3

# 默认汇率，用于把 1688 出厂价折成美元
DEFAULT_FX = 7.15
# 默认品池标签（1688 智能选品默认标签）
DEFAULT_TAGS = "4306497"

CACHE_TTL_HOURS = 24


# ── AK 读取 ────────────────────────────────────────────────────────────────


def load_raw_ak() -> Optional[str]:
    """环境变量优先，其次本地配置文件。"""
    raw = (os.environ.get("ALI_1688_AK") or "").strip()
    if raw:
        return raw
    try:
        data = json.loads(AK_STORE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    ak = data.get("ak") if isinstance(data, dict) else None
    return ak.strip() if isinstance(ak, str) and ak.strip() else None


def save_ak(raw_ak: str) -> Path:
    """写入 AK。base64url 解码后前 32 位是 secret，其余是 id。"""
    raw_ak = (raw_ak or "").strip()
    if not raw_ak:
        raise ValueError("AK 不能为空")
    if not split_ak(raw_ak)[0]:
        raise ValueError("AK 格式不对：解码后没有 AccessKeyID")
    AK_STORE.parent.mkdir(parents=True, exist_ok=True)
    AK_STORE.write_text(json.dumps({"ak": raw_ak}, ensure_ascii=False), encoding="utf-8")
    return AK_STORE


def split_ak(raw_ak: str) -> tuple[Optional[str], Optional[str]]:
    """返回 (ak_id, ak_secret)。"""
    if not raw_ak:
        return None, None
    try:
        padded = raw_ak + "=" * (-len(raw_ak) % 4)
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
        secret, ak_id = decoded[:32], decoded[32:]
        if ak_id:
            return ak_id, secret
    except (ValueError, UnicodeDecodeError):
        pass
    # 兜底：没编码过的串，按「前 32 位是 secret」硬切
    if len(raw_ak) > 32:
        return raw_ak[32:], raw_ak[:32]
    return None, None


def ak_status() -> dict[str, Any]:
    """给看板用：AK 配没配、配的是哪个 ID 的尾号。不返回密钥本体。"""
    raw = load_raw_ak()
    if not raw:
        return {"configured": False, "source": None, "ak_tail": None}
    ak_id, _secret = split_ak(raw)
    if not ak_id:
        return {"configured": False, "source": "invalid", "ak_tail": None}
    return {
        "configured": True,
        "source": "env" if os.environ.get("ALI_1688_AK") else "file",
        "ak_tail": ak_id[-4:],
        "store": str(AK_STORE),
    }


def validate_ak(raw_ak: str) -> tuple[bool, str]:
    """网关只收 base64url 字符集、至少 32 位、且解码后能切出 ID。"""
    if not raw_ak:
        return False, "AK 不能为空"
    if len(raw_ak) < 32:
        return False, f"AK 长度不足（当前 {len(raw_ak)} 位，至少要 32 位）"
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-=")
    bad = sorted(set(raw_ak) - allowed)
    if bad:
        return False, f"AK 含非法字符：{''.join(bad[:5])}"
    if not split_ak(raw_ak)[0]:
        return False, "AK 格式不对：解码后没有 AccessKeyID，确认复制的是完整一串"
    return True, ""


# ── 浏览器授权自动获取 AK ─────────────────────────────────────────────────
#
# 流程与 Skill Hub 官方一致：本地起回调服务器 → 打开 1688 授权页 → 用户登录
# → 网关带 code 回调 → 页面把 AK POST 到本地 /api/save-ak → 落盘。
# 授权页和回调格式是 1688 的协议，这里按协议自己实现，不依赖下载来的脚本。

_oauth_lock = threading.Lock()
_oauth_state: dict[str, Any] = {"running": False, "started_at": None, "error": None,
                                "url": None, "port": None}


def _oauth_snapshot() -> dict[str, Any]:
    with _oauth_lock:
        return dict(_oauth_state)


def oauth_status() -> dict[str, Any]:
    """看板轮询用：授权流程跑没跑、成功没有。"""
    snap = _oauth_snapshot()
    return {
        "running": snap["running"],
        "url": snap["url"],
        "error": snap["error"],
        "configured": ak_status()["configured"],
        "started_at": snap["started_at"],
    }


_AK_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>1688 AK 授权</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;display:flex;
justify-content:center;align-items:center;min-height:100vh;background:#f8f9fa}
.card{background:#fff;border-radius:12px;padding:38px 30px;box-shadow:0 4px 24px #0000000f;
max-width:520px;width:92%;text-align:center}
.spin{width:44px;height:44px;border:4px solid #e5e7eb;border-top-color:#ff6a00;
border-radius:50%;animation:s .8s linear infinite;margin:0 auto 16px}
@keyframes s{to{transform:rotate(360deg)}}
.t{font-size:19px;font-weight:600;color:#222}.m{color:#666;margin-top:12px;font-size:13px}
</style></head><body><div class="card">
<div class="spin"></div><div class="t">正在保存 AK…</div></div>
<script>
(function(){
  var ak=__AK__;
  fetch("http://127.0.0.1:__PORT__/api/save-ak",{method:"POST",
    headers:{"Content-Type":"application/json"},body:JSON.stringify({ak:ak})})
  .then(function(r){return r.json()}).then(function(d){
    var c=document.querySelector(".card");
    if(d.success){
      c.innerHTML='<div style="font-size:44px;color:#16a34a">&#10004;</div>'+
        '<div class="t" style="color:#16a34a">AK 已保存</div>'+
        '<div class="m">可以关闭这个页面，回到看板点「扫描供给」。</div>';
    } else {
      c.innerHTML='<div style="font-size:44px;color:#dc2626">&#10008;</div>'+
        '<div class="t" style="color:#dc2626">保存失败</div>'+
        '<div class="m">'+(d.error||d.error_description||"未知错误")+'</div>';
    }
    fetch("http://127.0.0.1:__PORT__/api/done",{method:"POST"}).catch(function(){});
  }).catch(function(e){
    document.querySelector(".card").innerHTML='<div class="t" style="color:#dc2626">连接本地服务失败</div>'+
      '<div class="m">'+e.message+'</div>';
  });
})();
</script></body></html>"""


class _OAuthServer(ThreadingHTTPServer):
    """把这次授权的状态挂在服务器实例上，避免并发/重入时互相踩。"""

    daemon_threads = True
    st: dict[str, Any]


class _OAuthHandler(BaseHTTPRequestHandler):

    def _json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404); return
        params = urllib.parse.parse_qs(parsed.query)
        st = self.server.st
        if (params.get("state") or [""])[0] != st["state"]:
            self._html("<h1>安全校验失败</h1><p>state 不匹配，请回看板重新发起。</p>"); return
        code = (params.get("code") or [""])[0]
        if not code:
            err = (params.get("error_description") or params.get("error") or ["回调缺少 code"])[0]
            self._html(f"<h1>授权失败</h1><p>{err}</p>"); return
        port = st["port"]
        html = _AK_PAGE.replace("__AK__", json.dumps(code)).replace("__PORT__", str(port))
        self._html(html)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        length = min(int(self.headers.get("Content-Length", "0")), 16384)
        raw = self.rfile.read(length) if length else b"{}"
        if parsed.path == "/api/save-ak":
            try:
                ak = str((json.loads(raw.decode("utf-8")) or {}).get("ak") or "").strip()
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json(400, {"success": False, "error": "请求体不是合法 JSON"}); return
            ok, msg = validate_ak(ak)
            if not ok:
                self._json(400, {"success": False, "error": msg}); return
            try:
                save_ak(ak)
            except (OSError, ValueError) as exc:
                self._json(500, {"success": False, "error": f"写入失败：{exc}"}); return
            st = self.server.st
            st["ok"] = True
            st["done"].set()
            self._json(200, {"success": True})
            return
        if parsed.path == "/api/done":
            self.server.st["done"].set()
            self._json(200, {"success": True}); return
        self.send_error(404)

    def log_message(self, fmt: str, *args: Any) -> None:
        pass


def start_oauth(timeout: int = 300) -> dict[str, Any]:
    """起本地回调服务并打开授权页。立即返回，状态用 oauth_status() 轮询。"""
    with _oauth_lock:
        if _oauth_state["running"]:
            return {"started": False, "running": True, "url": _oauth_state["url"]}
        _oauth_state.update(running=True, error=None, url=None, port=None,
                            started_at=datetime.now().astimezone().isoformat(timespec="seconds"))

    state = secrets.token_urlsafe(24)
    st: dict[str, Any] = {"state": state, "port": None, "ok": False, "done": threading.Event()}

    server = None
    for port in range(10000, 10010):
        try:
            server = _OAuthServer(("127.0.0.1", port), _OAuthHandler)
            st["port"] = port
            break
        except OSError:
            continue
    if server is None:
        with _oauth_lock:
            _oauth_state.update(running=False, error="本地回调端口 10000-10009 全被占用")
        return {"started": False, "error": _oauth_state["error"]}

    server.st = st

    redirect_uri = f"http://localhost:{st['port']}/callback"
    url = f"{AUTHORIZE_ENDPOINT}?{urllib.parse.urlencode({'mode': 'AK', 'state': state, 'redirect_uri': redirect_uri})}"

    with _oauth_lock:
        _oauth_state.update(url=url, port=st["port"])

    thread = threading.Thread(target=server.serve_forever, daemon=True, name="ali1688-oauth")
    thread.start()
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass  # 开不了浏览器也没关系，前端会把链接显示出来让用户手点

    def _wait() -> None:
        st["done"].wait(timeout=timeout)
        # 先把标志翻掉再关服务：shutdown() 最多要等一个轮询周期，
        # 前端轮询这期间不该还显示「等待授权」。
        with _oauth_lock:
            if st["ok"]:
                _oauth_state.update(running=False, error=None)
            else:
                _oauth_state.update(
                    running=False,
                    error=None if st["done"].is_set() else f"{timeout} 秒内没有完成授权，请重新发起",
                )
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_wait, daemon=True, name="ali1688-oauth-wait").start()
    return {"started": True, "running": True, "url": url, "port": st["port"]}


# ── 签名 ───────────────────────────────────────────────────────────────────


def _content_md5(body: str) -> str:
    if not body:
        return ""
    return base64.b64encode(hashlib.md5(body.encode("utf-8")).digest()).decode("utf-8")


def _canonical_resource(uri: str) -> str:
    parsed = urllib.parse.urlparse(uri)
    path = parsed.path or "/"
    if not parsed.query:
        return path
    params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    parts = []
    for key, values in sorted(params.items()):
        for value in sorted(values):
            parts.append(f"{urllib.parse.quote(key, safe='')}={urllib.parse.quote(value, safe='')}")
    return f"{path}?{'&'.join(parts)}"


def build_headers(method: str, uri: str, body: str, ak_id: str, ak_secret: str) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex[:8]
    content_md5 = _content_md5(body)
    content_type = "application/json"

    csk = {
        "x-csk-ak": ak_id,
        "x-csk-time": timestamp,
        "x-csk-nonce": nonce,
        "x-csk-content-md5": content_md5,
        "x-csk-version": SKILL_VERSION,
    }
    canonical_headers = "".join(f"{k.lower()}:{csk[k].strip()}\n" for k in sorted(csk))
    string_to_sign = (
        method.upper() + "\n"
        + content_md5 + "\n"
        + content_type + "\n"
        + timestamp + "\n"
        + canonical_headers
        + _canonical_resource(uri)
    )
    sign = base64.b64encode(
        hmac.new(ak_secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    ).decode("utf-8")
    return {"Content-Type": content_type, "x-csk-sign": sign, **csk}


# ── 请求 ───────────────────────────────────────────────────────────────────


class Ali1688Error(RuntimeError):
    """网关或参数错误。status 给调用方区分 401/429。"""

    def __init__(self, message: str, status: int = 0, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


def _post(path: str, body: dict[str, Any], timeout: int = 30) -> dict[str, Any]:
    raw = load_raw_ak()
    if not raw:
        raise Ali1688Error("1688 AK 未配置，请先保存 AK", status=401, code="ak_missing")
    ak_id, ak_secret = split_ak(raw)
    if not ak_id or not ak_secret:
        raise Ali1688Error("1688 AK 格式不正确", status=401, code="ak_invalid")

    body_str = json.dumps(body, ensure_ascii=False)
    url = f"{BASE_URL}{path}"
    last_err: Optional[Exception] = None

    for attempt in range(MAX_RETRIES):
        headers = build_headers("POST", path, body_str, ak_id, ak_secret)
        req = urllib.request.Request(
            url, data=body_str.encode("utf-8"), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except OSError:
                pass
            if exc.code in RETRIABLE_STATUS and attempt < MAX_RETRIES - 1:
                last_err = exc
                time.sleep(min(2 ** attempt, 10))
                continue
            if exc.code == 401:
                raise Ali1688Error("签名无效或 AK 已失效（401）", status=401, code="sign_invalid")
            if exc.code == 429:
                raise Ali1688Error("1688 接口限流（429），稍后再试", status=429, code="rate_limited")
            raise Ali1688Error(f"1688 网关返回 HTTP {exc.code}：{detail}", status=exc.code)
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = exc
            if attempt < MAX_RETRIES - 1:
                time.sleep(min(2 ** attempt, 10))
                continue
            raise Ali1688Error(f"连不上 1688 网关：{exc}", status=0)
        except json.JSONDecodeError:
            raise Ali1688Error("1688 网关返回的不是 JSON", status=0)

        if payload.get("success") is False:
            code = str(payload.get("msgCode") or "")
            msg = payload.get("msgInfo") or code or "未知业务错误"
            raise Ali1688Error(f"1688 接口报错：{msg}", status=400, code=code)
        return payload

    raise Ali1688Error(f"1688 网关重试 {MAX_RETRIES} 次仍失败：{last_err}", status=0)


def _extract_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """网关的包装层不固定，model / data / data.data 都见过，逐个找。"""
    candidates: list[Any] = [
        payload.get("model"),
        payload.get("data"),
        (payload.get("model") or {}).get("data") if isinstance(payload.get("model"), dict) else None,
        (payload.get("data") or {}).get("data") if isinstance(payload.get("data"), dict) else None,
    ]
    for cand in candidates:
        if isinstance(cand, list) and cand and isinstance(cand[0], dict):
            return cand
    return []


def _norm_item(item: dict[str, Any]) -> dict[str, Any]:
    pid = str(item.get("itemId") or "")
    price = item.get("currentPrice")
    try:
        price = float(price) if price is not None else None
    except (TypeError, ValueError):
        price = None
    points = []
    for sp in item.get("sellingPoints") or []:
        if isinstance(sp, dict) and sp.get("value"):
            points.append(str(sp["value"]).strip())
    return {
        "product_id": pid,
        "title": (item.get("title") or "").strip(),
        "image": item.get("imageUrl") or "",
        "url": item.get("detailUrl") or (f"https://detail.1688.com/offer/{pid}.html" if pid else ""),
        "price_cny": price,
        "sku_title": item.get("skuTitle") or "",
        "moq": _to_int(item.get("quantityBegin")),
        "unit": item.get("unit") or "",
        "yx_index": _to_float(item.get("yxIndex")),
        "supplier": (item.get("company") or "").strip(),
        "user_id": str(item.get("userId") or ""),
        "sold": _to_int(item.get("soldOut")) or 0,
        "stock": _to_int(item.get("storeAmount")) or 0,
        "features": points,
        "promotions": [p for p in (item.get("promotionTags") or []) if isinstance(p, str)],
        "services": [
            f"{s.get('type','')}：{s.get('value','')}" if isinstance(s, dict) else str(s)
            for s in (item.get("serviceInfos") or [])
            if s
        ],
    }


def _to_int(v: Any) -> Optional[int]:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _to_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ── 搜索 + 缓存 ─────────────────────────────────────────────────────────────


def _cache_path(query: str, page_size: int, sort_type: str, tags: str) -> Path:
    key = hashlib.md5(
        f"{query}|{page_size}|{sort_type}|{tags}".encode("utf-8")
    ).hexdigest()[:16]
    return CACHE_DIR / f"{key}.json"


def search(
    query: str,
    page_size: int = 50,
    sort_type: str = "",
    score_level: str = "medium",
    purchase_amount: int = 100,
    tags: str = DEFAULT_TAGS,
    refresh: bool = False,
) -> dict[str, Any]:
    """按关键词抓 1688 商品。返回 {items, query, cached, fetched_at}。"""
    query = (query or "").strip()
    if not query:
        raise Ali1688Error("缺少搜索关键词", status=400)

    path = _cache_path(query, page_size, sort_type, tags)
    if path.exists() and not refresh:
        age = (time.time() - path.stat().st_mtime) / 3600
        if age < CACHE_TTL_HOURS:
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                cached["cached"] = True
                return cached
            except (json.JSONDecodeError, OSError):
                pass

    body: dict[str, Any] = {
        "query": query,
        "pageSize": max(1, min(int(page_size), 100)),
        "purchaseAmount": max(1, int(purchase_amount)),
        "scoreLevel": score_level or "medium",
        "tags": tags,
    }
    if sort_type:
        body["sortType"] = sort_type

    payload = _post(FIND_PRODUCT_API, body)
    items = [_norm_item(x) for x in _extract_items(payload)]

    result = {
        "query": query,
        "items": items,
        "count": len(items),
        "cached": False,
        "fetched_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "params": {"page_size": body["pageSize"], "sort_type": sort_type,
                   "score_level": body["scoreLevel"], "tags": tags},
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return result


# ── 以图搜货（免费，同一个网关接口） ───────────────────────────────────────


def _prepare_image(image: str) -> dict[str, Any]:
    """把用户给的图转成网关要的形态。

    网关只稳定吃 JPEG。本地图统一转 JPEG 并压到 1200px 内，
    base64 体积小很多，请求也快。公网 URL 直接透传，不动它。
    """
    image = (image or "").strip()
    if not image:
        raise Ali1688Error("缺少图片：传公网图片 URL 或本地图片路径", status=400)

    if image.lower().startswith(("http://", "https://")):
        return {"imageUrl": image}

    src = Path(image).expanduser()
    if not src.is_absolute():
        src = (ROOT / src).resolve()
    if not src.exists():
        raise Ali1688Error(f"图片不存在：{src}", status=400)

    size_mb = src.stat().st_size / (1024 * 1024)
    if size_mb > 10:
        raise Ali1688Error(f"图片太大（{size_mb:.1f}MB），最大 10MB", status=400)

    raw = src.read_bytes()
    if src.suffix.lower() in (".jpg", ".jpeg"):
        return {"imgBase64": base64.b64encode(raw).decode("ascii")}

    # 非 JPEG：转格式，超尺寸顺手缩
    try:
        from PIL import Image
    except ImportError:
        raise Ali1688Error("这张图不是 JPEG，转格式需要 Pillow：pip install Pillow", status=500)

    import io
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.width > 1200 or img.height > 1200:
                img.thumbnail((1200, 1200), Image.LANCZOS)
            # 透明通道铺白底，否则 JPEG 出来是黑块
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                if img.mode == "P":
                    img = img.convert("RGBA")
                bg = Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
    except Ali1688Error:
        raise
    except Exception as exc:  # noqa: BLE001
        raise Ali1688Error(f"图片无法读取：{exc}", status=400)

    return {"imgBase64": base64.b64encode(buf.getvalue()).decode("ascii")}


def image_search(
    image: str,
    page_size: int = 50,
    sort_type: str = "",
    score_level: str = "high",
    purchase_amount: int = 100,
    tags: str = DEFAULT_TAGS,
) -> dict[str, Any]:
    """以图搜货。传公网图片 URL 或本地图片路径，返回 1688 同款/近似款。

    走的是和关键词搜索同一个接口，只是把 query 换成图片，所以不额外花钱。
    """
    payload: dict[str, Any] = {
        **_prepare_image(image),
        "pageSize": max(1, min(int(page_size), 100)),
        "purchaseAmount": max(1, int(purchase_amount)),
        "scoreLevel": score_level or "high",
        "tags": tags,
    }
    if sort_type:
        payload["sortType"] = sort_type

    resp = _post(FIND_PRODUCT_API, payload)
    items = [_norm_item(x) for x in _extract_items(resp)]
    return {
        "query": f"[图搜] {Path(image).name if not str(image).startswith('http') else image[:80]}",
        "items": items,
        "count": len(items),
        "cached": False,
        "fetched_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "params": {"mode": "image", "page_size": page_size, "sort_type": sort_type},
    }



# ── 供给结构分析 ───────────────────────────────────────────────────────────


def _pct(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    idx = (len(s) - 1) * p
    lo, hi = int(idx), min(int(idx) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _gini(values: list[float]) -> Optional[float]:
    """销量集中度。0=完全平均，1=一家独吞。"""
    vals = sorted(v for v in values if v and v > 0)
    n = len(vals)
    if n < 2:
        return None
    total = sum(vals)
    if total <= 0:
        return None
    cum = 0.0
    for i, v in enumerate(vals, 1):
        cum += i * v
    return round((2 * cum) / (n * total) - (n + 1) / n, 4)


def scan(query: str, amazon_price: Optional[float] = None,
         amazon_sales: Optional[int] = None, fx: float = DEFAULT_FX,
         refresh: bool = False, image: Optional[str] = None,
         data: Optional[dict[str, Any]] = None, **kwargs: Any) -> dict[str, Any]:
    """供给端扫描：价格带 / MOQ / 销量集中度 / 供应商结构 / 功能同质化。

    amazon_price 用来看「1688 出厂价离亚马逊售价还有多少空间」。
    三种取数方式，优先级从高到低：
      data  —— 已经取好的结果（图搜后再做结构分析走这条）
      image —— 以图搜货，走免费网关
      query —— 关键词搜索
    """
    if data is None:
        data = image_search(image, page_size=kwargs.get("page_size", 50)) if image \
            else search(query, refresh=refresh, **kwargs)
    items = data["items"]

    prices = [i["price_cny"] for i in items if i["price_cny"] and i["price_cny"] > 0]
    moqs = [i["moq"] for i in items if i["moq"] and i["moq"] > 0]
    solds = [i["sold"] for i in items if i["sold"]]
    yx = [i["yx_index"] for i in items if i["yx_index"]]

    # 供应商维度：同名公司合并
    sup: dict[str, dict[str, Any]] = {}
    for it in items:
        name = it["supplier"] or f"未知供应商 {it['user_id'] or it['product_id']}"
        bucket = sup.setdefault(name, {"name": name, "items": 0, "sold": 0, "min_price": None})
        bucket["items"] += 1
        bucket["sold"] += it["sold"] or 0
        if it["price_cny"]:
            bucket["min_price"] = (min(bucket["min_price"], it["price_cny"])
                                   if bucket["min_price"] else it["price_cny"])
    suppliers = sorted(sup.values(), key=lambda x: (-x["sold"], -x["items"]))

    # 功能词穿透：靠 1688 的结构化卖点标签，比切标题准
    feat: dict[str, int] = {}
    for it in items:
        for f in set(it["features"]):
            if f:
                feat[f] = feat.get(f, 0) + 1
    features = sorted(
        ({"name": k, "count": v, "ratio": round(v / len(items), 3)} for k, v in feat.items()),
        key=lambda x: -x["count"],
    )[:20]

    price_stats = {
        "min": min(prices) if prices else None,
        "p25": _pct(prices, 0.25),
        "median": statistics.median(prices) if prices else None,
        "p75": _pct(prices, 0.75),
        "max": max(prices) if prices else None,
        "samples": len(prices),
        "fx": fx,
        "median_usd": round(statistics.median(prices) / fx, 2) if prices and fx else None,
    }

    # 亚马逊侧的毛利空间
    headroom = None
    if amazon_price and price_stats["median"]:
        landed_low = price_stats["p25"] / fx if price_stats["p25"] else None
        landed_mid = price_stats["median"] / fx
        headroom = {
            "amazon_price": round(amazon_price, 2),
            "sourcing_median_usd": round(landed_mid, 2),
            "sourcing_p25_usd": round(landed_low, 2) if landed_low else None,
            # 只算「出厂价占售价」这一层，不含头程/佣金/广告，跳出去才叫毛利
            "cost_ratio_median": round(landed_mid / amazon_price, 3),
            "cost_ratio_p25": round(landed_low / amazon_price, 3) if landed_low else None,
        }

    moq_stats = {
        "min": min(moqs) if moqs else None,
        "median": statistics.median(moqs) if moqs else None,
        "p90": _pct(moqs, 0.9),
        "samples": len(moqs),
    }

    sold_stats = {
        "total": sum(solds) if solds else 0,
        "median": statistics.median(solds) if solds else None,
        "p90": _pct(solds, 0.9),
        "zero_ratio": round(sum(1 for i in items if not i["sold"]) / len(items), 3) if items else None,
        "gini": _gini(solds),
        "samples": len(solds),
    }

    signals = _signals(items, price_stats, moq_stats, sold_stats, suppliers, headroom,
                       amazon_sales,
                       requested=int((data.get("params") or {}).get("page_size") or 50))

    return {
        "query": data["query"],
        "count": len(items),
        "fetched_at": data["fetched_at"],
        "cached": data["cached"],
        "price": price_stats,
        "moq": moq_stats,
        "sold": sold_stats,
        "suppliers": {
            "unique": len(suppliers),
            "items_per_supplier": round(len(items) / len(suppliers), 2) if suppliers else None,
            "top": suppliers[:10],
        },
        "yx": {
            "median": statistics.median(yx) if yx else None,
            "p90": _pct(yx, 0.9),
            "samples": len(yx),
        },
        "features": features,
        "headroom": headroom,
        "signals": signals,
        "items": items,
    }


def _signals(items: list[dict], price, moq, sold, suppliers, headroom,
             amazon_sales: Optional[int], requested: int = 50) -> list[dict[str, str]]:
    """把指标翻成人话。tone: good / warn / danger。"""
    out: list[dict[str, str]] = []
    n = len(items)
    if not n:
        return [{"tone": "danger", "label": "无供给", "text": "1688 没搜到这个关键词的货，要么词不对，要么这个需求在供给端还没人做。"}]

    # 供给密度。只拉回一页的量说明不了「只有这么多」，得看是不是被 pageSize 截断了
    truncated = n >= requested
    if truncated:
        out.append({"tone": "danger", "label": "供给过剩",
                    "text": f"一页就拉满 {n} 条还没拉完，这是个供给严重过剩的大路货品类。想进场必须靠品牌、套装或某个差异化点，光靠低价没有出路。要提高每页条数或翻页才能看全。"})
    elif n >= 20:
        out.append({"tone": "warn", "label": "供给充分",
                    "text": f"{n} 条在售（已到末尾），供应商可选但同质化已经存在。差异化要落在别人没做的规格或场景上。"})
    else:
        out.append({"tone": "good", "label": "供给偏薄",
                    "text": f"只拉到 {n} 条就到底了，供给不算拥挤。但要小心：也可能是需求太小，先回亚马逊看搜索量再决定。"})

    # 销量集中度
    g = sold.get("gini")
    if g is not None:
        if g >= 0.6:
            out.append({"tone": "warn", "label": "供给集中",
                        "text": f"销量基尼系数 {g:.2f}，订单集中在少数几家。这几家议价能力强，谈不到它的价就要换规格做。"})
        elif g <= 0.35:
            out.append({"tone": "good", "label": "供给分散",
                        "text": f"销量基尼系数 {g:.2f}，没有明显垄断者，采购时比价空间大。"})
        else:
            out.append({"tone": "warn", "label": "供给中等集中",
                        "text": f"销量基尼系数 {g:.2f}，头部有一点优势但不致命。"})

    # MOQ
    m = moq.get("median")
    if m:
        if m <= 2:
            out.append({"tone": "good", "label": "起订量低",
                        "text": f"起订量中位数 {m:.0f} 件，可以先小批量试销，测出来再补。"})
        elif m <= 50:
            out.append({"tone": "warn", "label": "起订量中等",
                        "text": f"起订量中位数 {m:.0f} 件，首批压货可控，但要按这个量算现金流。"})
        else:
            out.append({"tone": "danger", "label": "起订量高",
                        "text": f"起订量中位数 {m:.0f} 件，首单资金压力大，新手别碰，除非能谈低。"})

    # 毛利空间
    if headroom and headroom.get("cost_ratio_median") is not None:
        cr = headroom["cost_ratio_median"]
        if cr <= 0.10:
            out.append({"tone": "good", "label": "采购价占比低",
                        "text": f"1688 出厂价中位数只占亚马逊售价 {cr*100:.1f}%，就算加上头程和 15% 佣金，毛利空间也够。"})
        elif cr <= 0.18:
            out.append({"tone": "warn", "label": "采购价占比中等",
                        "text": f"出厂价占售价 {cr*100:.1f}%。扣掉头程、佣金、广告后要有得赚，售价不能往下压。"})
        else:
            out.append({"tone": "danger", "label": "采购价偏高",
                        "text": f"出厂价已经吃掉售价的 {cr*100:.1f}%，加上物流和佣金基本不赚钱。要么换更便宜的同款，要么把售价往上做。"})

    # 同质化
    if len(suppliers) and suppliers[0]["items"] >= max(3, n * 0.25):
        out.append({"tone": "warn", "label": "单家铺货多",
                    "text": f"「{suppliers[0]['name']}」一家就占了 {suppliers[0]['items']} 条，是铺货型卖家，价格大概率被它压着。"})

    zeros = sold.get("zero_ratio")
    if zeros is not None and zeros >= 0.5:
        out.append({"tone": "warn", "label": "半数零成交",
                    "text": f"{zeros*100:.0f}% 的链接没有成交记录。太多了说明这个关键词下挂羊头卖狗肉的居多，比价时要挑有真实成交的。"})

    del amazon_sales  # 累计成交和月销量口径不同，不做比值。
    return out
