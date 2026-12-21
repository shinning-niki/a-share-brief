#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A股收盘简报 · 手机推送
支持多渠道，按环境变量自动选择（配置了哪个就走哪个，可多配）：
  FEISHU_WEBHOOK   飞书群自定义机器人 webhook
  BARK_URL         Bark（iOS）基础地址，如 https://api.day.app/你的Key
  SCT_KEY          Server酱 SendKey
  PUSHPLUS_TOKEN   PushPlus token
  TG_BOT_TOKEN + TG_CHAT_ID   Telegram
  PAGE_URL         简报页面地址（默认 GitHub Pages）

读 data/brief.json，非交易日直接跳过。
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIEF = os.path.join(ROOT, "data", "brief.json")

DEFAULT_PAGE = "https://shinning-niki.github.io/a-share-brief/"
UA = "Mozilla/5.0 (compatible; AShareBriefBot/1.0)"


def post_json(url, payload, timeout=15, host=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": UA,
    }
    # Bark 服务端按域名路由，缺 Host 头会返回 404。正常情况下 Host 由 URL
    # 自动生成；本机做测试时如果 TLS 握手被掐断需要退回 HTTP + 真实 IP，
    # 此时必须手工补回 Host。云端不需要，默认不传。
    if host:
        headers["Host"] = host
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def get_url(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def build_text(b):
    """纯文本摘要：每条一行。"""
    lines = []
    for it in b.get("items") or []:
        lines.append(f"{it['no']}. {it['text']}")
    return "\n".join(lines)


# --------------------------------------------------------------- 飞书
def send_feishu(url, b, page):
    items = b.get("items") or []
    md_lines = []
    for it in items:
        md_lines.append(f"**{it['no']}. {it['title']}**\n{it['text']}")
    md = "\n\n".join(md_lines)

    first_pct = 0
    idx = (b.get("indices") or {}).get("上证指数") or {}
    if idx:
        first_pct = idx.get("pct", 0)
    template = "red" if first_pct > 0 else ("green" if first_pct < 0 else "blue")

    payload = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text",
                          "content": f"A股收盘简报 · {b.get('date','')} {b.get('weekday','')}"},
                "template": template,
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": md}},
                {"tag": "hr"},
                {"tag": "note", "elements": [
                    {"tag": "plain_text",
                     "content": f"生成于 {b.get('generated_at','')} · 数据仅供参考，不构成投资建议"}
                ]},
                {"tag": "action", "actions": [{
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "查看手机版 ↗"},
                    "url": page,
                    "type": "primary",
                }]},
            ],
        },
    }
    resp = post_json(url, payload)
    return resp


# --------------------------------------------------------------- Bark
INDEX_ORDER = ["上证指数", "深证成指", "创业板指", "科创50", "北证50"]
SHORT = {"上证指数": "上证", "深证成指": "深证", "创业板指": "创业板",
         "科创50": "科创50", "北证50": "北证50"}


def _pct(v):
    """涨跌幅两位小数。0.00 不写成 +0.00%，避免看着像涨了。"""
    if v is None:
        return "—"
    if abs(v) < 0.005:
        return "0.00%"
    return f"{v:+.2f}%"


def _amt_word(d):
    if d > 0:
        return "放量"
    if d < 0:
        return "缩量"
    return "持平"


def bark_body_full(b):
    """收盘简报的完整纯文本正文（不带网页链接）。

    为什么取消 url 跳转：
      GitHub Pages 的 185.199.108-111.153 在国内时断时续，Bark 消息一旦
      带 url，iOS 点通知就是直接跳浏览器——链接不通时既看不到内容，也
      退不回通知。改为正文随推送下发后，内容在收到推送的那一刻就已落
      到设备上，点通知只是在 Bark 内展开，不再发起任何网络请求。
    """
    blocks = []

    # 1) 收盘：唯一出现点位与成交额绝对值的地方
    idx = b.get("indices") or {}
    rows = []
    for k in INDEX_ORDER:
        q = idx.get(k)
        if isinstance(q, dict) and q.get("close") is not None:
            rows.append(f"{SHORT.get(k, k)} {q['close']} {_pct(q.get('pct'))}")
    if rows:
        blocks.append("【收盘】" + " ｜ ".join(rows))

    amt = b.get("amount") or {}
    if amt.get("total"):
        seg = f"成交 {amt['total']} 万亿"
        d = amt.get("delta")
        if d:
            seg += f"，较昨日{_amt_word(d)} {abs(d):.0f} 亿"
        if blocks:
            blocks[-1] += "\n" + seg
        else:
            blocks.append(seg)

    # 持仓自选：与大盘对照看自己的票是在跟涨还是逆势
    wl = [x for x in (b.get("watchlist") or [])
          if isinstance(x, dict) and x.get("pct") is not None]
    if wl:
        segs = []
        for x in wl:
            px = x.get("price_text") or (f"{x['price']:g}" if x.get("price") is not None else "")
            segs.append(f"{x.get('name', '')} {px} {_pct(x.get('pct'))}".strip())
        # 每 3 只一行，避免手机端折行把「名称-价格-涨跌」拆散
        lines = [" ｜ ".join(segs[i:i + 3]) for i in range(0, len(segs), 3)]
        blocks.append("【持仓】" + "\n".join(lines))

    # 2) 板块两极：中间档位对判断没有增量
    sec = b.get("sectors") or {}
    top = [x for x in (sec.get("top") or []) if x.get("pct") is not None][:2]
    bottom = [x for x in (sec.get("bottom") or []) if x.get("pct") is not None][:2]
    if top or bottom:
        up = " ｜ ".join(f"{x['name']} {_pct(x['pct'])}" for x in top)
        dn = " ｜ ".join(f"{x['name']} {_pct(x['pct'])}" for x in bottom)
        piece = "【板块】"
        if up:
            piece += "强 " + up
        if dn:
            piece += ("\n弱 " if up else "弱 ") + dn
        blocks.append(piece)

    # 3) 归因四段：结构 / 量能 / 主线 / 催化
    for x in (b.get("attribution") or []):
        k = (x.get("k") or "").strip()
        t = (x.get("t") or "").strip()
        if k and t:
            blocks.append(f"【{k}】{t}")

    # 4) 涨停
    lim = b.get("limit") or {}
    if lim.get("up_count") is not None:
        seg = f"涨停 {lim.get('up_count', 0)} 家 ｜ 跌停 {lim.get('down_count', 0)} 家"
        if lim.get("leader"):
            streak = f"（{lim['max_streak']} 连板）" if lim.get("max_streak") else ""
            seg += f" ｜ 高标 {lim['leader']}{streak}"
        blocks.append("【涨停】" + seg)

    # 5) 港股
    hk = b.get("hk") or {}
    rows = [f"{k} {_pct(v.get('pct'))}" for k, v in hk.items() if isinstance(v, dict)]
    if rows:
        blocks.append("【港股】" + " ｜ ".join(rows))

    # 6) 要闻
    news = b.get("news") or []
    if news:
        rows = [f"· {n.get('time','')} {n.get('title','')}".strip() for n in news[:3]]
        blocks.append("【要闻】\n" + "\n".join(rows))

    # 7) 机构展望
    ot = b.get("outlook") or []
    if ot:
        rows = [f"· {o.get('org','')}：{o.get('title','')}" for o in ot[:3]]
        blocks.append("【展望】\n" + "\n".join(rows))

    return "\n\n".join(blocks)


def fit_body(text, max_bytes=3600):
    """APNs 载荷上限 4096 字节（含 JSON 外壳）。超长时按块截断，避免整条被拒。"""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    parts = text.split("\n\n")
    while len(parts) > 1 and len("\n\n".join(parts).encode("utf-8")) > max_bytes:
        parts.pop()
    out = "\n\n".join(parts)
    while out and len(out.encode("utf-8")) > max_bytes - 3:
        out = out[:-1]
    return out + "…"


def send_bark(base, b, page):
    """POST 推送，全文随消息下发，不带 url。"""
    base = base.rstrip("/")
    payload = {
        "title": f"A股收盘 {b.get('date', '')}",
        "body": fit_body(bark_body_full(b)),
        "group": "A股简报",
        "isArchive": 1,
        "level": "timeSensitive",
    }
    # BARK_URL 形如 https://api.day.app/<device_key>，POST 端点取 origin + /push，
    # device_key 放进 JSON。自建 Bark 同样适用。
    origin, _, key = base.rpartition("/")
    if not origin.startswith("http"):
        origin, key = base, ""
    if key:
        payload["device_key"] = key
    return post_json(origin + "/push", payload,
                     host=os.environ.get("BARK_HOST") or None)


# --------------------------------------------------------------- Server酱
def send_sct(key, b, page):
    url = f"https://sctapi.ftqq.com/{key}.send"
    data = urllib.parse.urlencode({
        "title": f"A股收盘简报 {b.get('date','')}",
        "desp": build_text(b) + f"\n\n[查看手机版]({page})",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", errors="ignore")


# --------------------------------------------------------------- PushPlus
def send_pushplus(token, b, page):
    payload = {
        "token": token,
        "title": f"A股收盘简报 {b.get('date','')}",
        "content": build_text(b) + f"<br><br><a href='{page}'>查看手机版</a>",
        "template": "html",
    }
    return post_json("https://www.pushplus.plus/send", payload)


# --------------------------------------------------------------- Telegram
def send_telegram(token, chat_id, b, page):
    text = f"*A股收盘简报 · {b.get('date','')}*\n\n" + build_text(b) + f"\n\n[查看手机版]({page})"
    payload = {"chat_id": chat_id, "text": text,
               "parse_mode": "Markdown", "disable_web_page_preview": False}
    return post_json(f"https://api.telegram.org/bot{token}/sendMessage", payload)


def main():
    if not os.path.exists(BRIEF):
        print("[SKIP] 没有 brief.json")
        return 0
    with open(BRIEF, "r", encoding="utf-8") as f:
        b = json.load(f)

    if not b.get("is_trading_day"):
        print(f"[SKIP] 非交易日，不推送（{b.get('reason','')}）")
        return 0

    page = os.environ.get("PAGE_URL", DEFAULT_PAGE)
    sent, failed = [], []

    channels = []

    if os.environ.get("FEISHU_WEBHOOK"):
        channels.append(("飞书", lambda: send_feishu(os.environ["FEISHU_WEBHOOK"], b, page)))
    if os.environ.get("BARK_URL"):
        channels.append(("Bark", lambda: send_bark(os.environ["BARK_URL"], b, page)))
    if os.environ.get("SCT_KEY"):
        channels.append(("Server酱", lambda: send_sct(os.environ["SCT_KEY"], b, page)))
    if os.environ.get("PUSHPLUS_TOKEN"):
        channels.append(("PushPlus", lambda: send_pushplus(os.environ["PUSHPLUS_TOKEN"], b, page)))
    if os.environ.get("TG_BOT_TOKEN") and os.environ.get("TG_CHAT_ID"):
        channels.append(("Telegram",
                         lambda: send_telegram(os.environ["TG_BOT_TOKEN"],
                                               os.environ["TG_CHAT_ID"], b, page)))

    if not channels:
        # 推送是本任务的主目标。没有渠道等于什么都没送出去，
        # 静默返回 0 会让工作流显示成功、用户却收不到 —— 必须显式失败。
        print("[ERR] 未配置任何推送渠道，本次未送达任何设备", file=sys.stderr)
        print("       请在仓库 Secrets 中至少配置 BARK_URL / FEISHU_WEBHOOK / "
              "SCT_KEY / PUSHPLUS_TOKEN 之一。", file=sys.stderr)
        return 1

    for name, fn in channels:
        try:
            resp = fn()
            sent.append(name)
            print(f"[OK] {name} 推送成功 {str(resp)[:120]}")
        except Exception as e:
            failed.append(name)
            print(f"[ERR] {name} 推送失败: {e}", file=sys.stderr)
        time.sleep(0.5)

    print(f"[DONE] 成功 {len(sent)} / 失败 {len(failed)}")
    if failed and not sent:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
