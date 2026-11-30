#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
4D4Y 板块 -> 分类 RSS（每天自动更新）

输出（全部在 output/ 目录）：
  output/feed.xml              汇总：所有板块当天新帖
  output/board-<fid>.xml       每个板块一个独立 feed
  output/archive/feed-YYYY-MM-DD.xml   按天归档快照
  output/index.html            订阅说明页（放 GitHub Pages 首页）

每条 item 带 <category> 标签：板块名 + 抓取日期，方便阅读器分类过滤。

云端每天跑一次，生成静态文件推到 GitHub Pages —— 订阅者读静态文件，
不需要服务器常开、不需要你开机。

依赖：  py -3.12 -m pip install curl_cffi beautifulsoup4 lxml
运行：  py -3.12 build_rss.py
"""

import os
import json
import re
import sys
import html
import time
import hashlib
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from curl_cffi import requests as cq
from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
BOARDS_FILE = HERE / "boards.json"
STATE = HERE / "state.json"
OUT = HERE / "output"
ARCHIVE = OUT / "archive"

# 订阅入口地址：本地默认用当前 WorkBuddy 站点，云端由环境变量覆盖。
# 分享码是公开链接的一部分，不是论坛账号凭证。
PUBLIC_BASE = os.environ.get(
    "RSS_PUBLIC_BASE", "https://daily-rss-4d4y.app.workbuddy.host/").rstrip("/") + "/"
PUBLIC_SHARECODE = os.environ.get("RSS_SHARECODE", "FOW3QHOG6I")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


# ---------- 配置 / 会话 ----------

def board_url(base, b):
    fid = str(b["fid"])
    url = f"{base}/forumdisplay.php?fid={fid}"
    if b.get("typeid"):
        url += f"&filter=type&typeid={b['typeid']}"
    return url


def board_filename(b):
    return (f"type-{b['typeid']}.xml" if b.get("typeid")
            else f"board-{b['fid']}.xml")


def board_state_key(b):
    return f"{b['fid']}:{b.get('typeid', 'all')}"


def load_config():
    # 云端环境没有 config.json：凭证由 HIPDA_* 环境变量提供。
    cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
    cfg.setdefault("base", os.environ.get("RSS_BASE", "https://www.4d4y.com/forum"))
    # boards.json（无凭证）定义多个订阅源：全量 + 每个分类独立 feed
    if "boards" not in cfg and BOARDS_FILE.exists():
        bc = json.loads(BOARDS_FILE.read_text("utf-8"))
        fid = int(bc.get("fid", 2))
        cfg["boards"] = [{"fid": fid, "name": bc.get("name", "全部"),
                          "max_items": bc.get("max_items", 30)}]
        cfg["boards"] += [
            {"fid": fid, "name": t["name"], "typeid": int(t["typeid"]),
             "max_items": int(t.get("max_items", bc.get("max_items", 30)))}
            for t in bc.get("types", [])
        ]
    # 兼容旧版单板块配置 / 环境变量
    if "boards" not in cfg:
        cfg["boards"] = [{
            "fid": int(os.environ.get("RSS_FID", cfg.get("fid", 2))),
            "name": os.environ.get("RSS_BOARD_NAME", cfg.get("board_name", "板块")),
        }]
    user = os.environ.get("HIPDA_USER") or cfg.get("username")
    pw = os.environ.get("HIPDA_PASS") or cfg.get("password")
    cookie = os.environ.get("HIPDA_COOKIE") or cfg.get("cookie")
    cred_ok = (cookie and "在此粘贴" not in cookie) or (user and pw)
    if not cred_ok:
        print("请配置 Cookie 或账号密码（config.json 或 HIPDA_* 环境变量）。")
        sys.exit(1)
    return cfg


def make_session(cfg):
    s = cq.Session(impersonate="chrome")
    s.headers.update({"User-Agent": UA,
                      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    cookie = os.environ.get("HIPDA_COOKIE") or cfg.get("cookie")
    user = os.environ.get("HIPDA_USER") or cfg.get("username")
    pw = os.environ.get("HIPDA_PASS") or cfg.get("password")
    if cookie and "在此粘贴" not in cookie:
        s.headers.update({"Cookie": cookie})
    elif user and pw:
        auto_login(s, cfg, user, pw)
    return s


def auto_login(s, cfg, username, password):
    base = cfg["base"].rstrip("/")
    print("  自动登录中...")
    try:
        lp = f"{base}/logging.php?action=login"
        r = s.get(lp, timeout=30)
        if "Just a moment" in r.text:
            print("  登录页被 CF 拦截，请改用 Cookie")
            sys.exit(1)
        soup = BeautifulSoup(decode(r.content), "lxml")
        fh = soup.select_one('input[name="formhash"]')
        if not fh:
            print("  登录页无 formhash，请改用 Cookie")
            sys.exit(1)
        data = {
            "formhash": fh.get("value", ""),
            "referer": base + "/", "loginfield": "username",
            "username": username,
            "password": hashlib.md5(password.encode()).hexdigest(),
            "questionid": "0", "answer": "", "cookietime": "2592000",
        }
        rp = s.post(f"{base}/logging.php?action=login&loginsubmit=yes",
                    data=data, timeout=30)
        body = decode(rp.content)
        if not ("login_success" in body or "欢迎您回来" in body
                or "现在将转入登录前页面" in body):
            print("  自动登录失败（可能要验证码），请改用 Cookie")
            sys.exit(1)
        print("  登录成功")
    except Exception as e:
        print(f"  自动登录异常：{e}，请改用 Cookie")
        sys.exit(1)


# ---------- 解析 ----------

def decode(raw):
    for enc in ("gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("gbk", errors="replace")


def parse_thread_list(soup, base):
    """返回 [(tid, title, last_reply_date_str), ...]"""
    out, seen = [], set()
    for a in soup.select('a[href*="viewthread.php?tid="]'):
        href = a.get("href", "")
        m = re.search(r"tid=(\d+)", href)
        if not m:
            continue
        tid = m.group(1)
        title = a.get_text(" ", strip=True)
        if not title or tid in seen or len(title) < 4:
            continue
        seen.add(tid)
        out.append((tid, title))
    return out


def parse_thread_body(soup, max_chars):
    # 4D4Y/Discuz 7.2 的正文容器：td.t_msgfont（id=postmessage_xxx），
    # 部分模板也用 div.t_fsz。按优先级找第一个有效节点。
    node = (soup.select_one("td.t_msgfont")
            or soup.select_one("div.t_msgfont")
            or soup.select_one("td.t_fsz")
            or soup.select_one("div.t_fsz"))
    if not node:
        return ""
    for tag in node.select("script, style"):
        tag.decompose()
    text = node.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_chars] if max_chars else text


def parse_date(s):
    if not s:
        return datetime.now(timezone.utc)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


# ---------- RSS 生成 ----------

def build_feed(title, link, desc, items, path):
    now = format_datetime(datetime.now(timezone.utc))
    p = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>',
        f"<title>{html.escape(title)}</title>",
        f"<link>{html.escape(link)}</link>",
        f"<description>{html.escape(desc)}</description>",
        f"<lastBuildDate>{now}</lastBuildDate>",
        "<language>zh-CN</language>",
    ]
    for it in items:
        cats = "".join(f"<category>{html.escape(c)}</category>" for c in it.get("cats", []))
        p += [
            "<item>",
            f"<title>{html.escape(it['title'])}</title>",
            f"<link>{html.escape(it['link'])}</link>",
            f"<guid isPermaLink='false'>{html.escape(it['guid'])}</guid>",
            f"<pubDate>{format_datetime(it['date'])}</pubDate>",
            cats,
            f"<description><![CDATA[\n{it['body']}\n]]></description>",
            "</item>",
        ]
    p += ["</channel></rss>"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(p), "utf-8")
    return len(items)


def build_index(cfg, boards, total, today):
    """生成一个订阅说明页，作为静态站点首页。"""
    q = f"?sharecode={PUBLIC_SHARECODE}" if PUBLIC_SHARECODE else ""
    main_url = html.escape(PUBLIC_BASE + "feed.xml" + q, quote=True)
    rows, discovery = [], []
    for b in boards:
        name = b["name"]
        url = html.escape(PUBLIC_BASE + board_filename(b) + q, quote=True)
        rows.append(f"<li><b>{html.escape(name)}</b>：<code>{url}</code>　<a href=\"{url}\">打开</a></li>")
        discovery.append(
            f'<link rel="alternate" type="application/rss+xml" '
            f'title="每日精选 · {html.escape(name, quote=True)}" href="{url}">')
    discovery.insert(
        0, f'<link rel="alternate" type="application/rss+xml" '
           f'title="每日精选 · 全部汇总" href="{main_url}">')
    links = "\n".join(discovery)
    rows_html = "\n".join(rows)
    share_hint = (f"（必须带 <code>?sharecode={PUBLIC_SHARECODE}</code>；只填域名会被拒绝）"
                  if PUBLIC_SHARECODE else "（Pages 地址可直接订阅）")
    archive_hint = "（同样需要带分享码）" if PUBLIC_SHARECODE else ""
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>每日精选 RSS</title>
{links}
<style>body{{font-family:system-ui;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.7;color:#222}}
a{{color:#185fa5}} code{{background:#f2f2f2;padding:2px 6px;border-radius:4px;word-break:break-all}}</style></head>
<body>
<h1>每日精选 · RSS 订阅</h1>
<p>每天自动更新（{today} 生成，共 {total} 条）。纯文字，为阅读器优化。无需登录、无需装插件。</p>
<h2>订阅地址</h2>
<ul>
<li><b>全部板块</b>：<code>{main_url}</code>　<a href="{main_url}">打开</a></li>
{rows_html}
</ul>
<h2>怎么订阅</h2>
<ol>
<li>在 RSS 阅读器（或 KOReader 的 News Downloader）里选择「手动添加 / 输入网址」</li>
<li>粘贴上面的<b>完整地址</b>{share_hint}</li>
<li>以后每天自动出现新帖，离线可读</li>
</ol>
<h2>按天归档</h2>
<p>历史快照在 <code>archive/feed-YYYY-MM-DD.xml</code>，也可订阅某一天{archive_hint}。</p>
</body></html>"""
    (OUT / "index.html").write_text(doc, "utf-8")


# ---------- 主流程 ----------

def main():
    cfg = load_config()
    base = cfg["base"].rstrip("/")
    boards = cfg["boards"]
    max_items = int(cfg.get("max_items", 30))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    s = make_session(cfg)

    OUT.mkdir(parents=True, exist_ok=True)
    ARCHIVE.mkdir(parents=True, exist_ok=True)

    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text("utf-8"))
        except Exception:
            state = {}
    # 旧版 state 用纯 fid 作 key，迁移到「fid:all」，避免全量源重复发老帖
    for k in list(state):
        if str(k).isdigit() and f"{k}:all" not in state:
            state[f"{k}:all"] = state[k]

    all_items, seen_guid, body_cache = [], set(), {}

    def fetch_body(tid, link):
        """同一帖只抓一次；正文为空时重试，避免限流时只剩标题。"""
        if tid in body_cache:
            return body_cache[tid]
        for attempt in range(3):
            try:
                rr = s.get(link, timeout=30)
                ps = BeautifulSoup(decode(rr.content), "lxml")
                body = parse_thread_body(ps, int(cfg.get("max_body_chars", 6000)))
                if body:
                    body_cache[tid] = body
                    time.sleep(0.6)
                    return body
            except Exception:
                pass
            time.sleep(1.5 * (attempt + 1))
        body_cache[tid] = ""
        return ""

    for b in boards:
        fid, name = str(b["fid"]), b["name"]
        key = board_state_key(b)
        url = board_url(base, b)
        limit = int(b.get("max_items", max_items))
        print(f"[{name}] 抓取中...")
        try:
            r = s.get(url, timeout=30)
            if "Just a moment" in r.text or r.status_code != 200:
                print(f"  跳过：被拦截或异常 ({r.status_code})")
                continue
            soup = BeautifulSoup(decode(r.content), "lxml")
            threads = parse_thread_list(soup, base)
        except Exception as e:
            print(f"  跳过：{e}")
            continue
        seen = set(state.get(key, []))
        new = [t for t in threads if t[0] not in seen][:limit]
        print(f"  {len(threads)} 帖，其中新帖 {len(new)}")

        items = []
        for tid, title in new:
            link = f"{base}/viewthread.php?tid={tid}"
            body = fetch_body(tid, link) if cfg.get("fetch_body", True) else ""
            items.append({
                "tid": tid, "title": title, "link": link, "body": body or title,
                "date": datetime.now(timezone.utc),
                "guid": f"4d4y-{key}-{tid}",
                "cats": [name, today],
            })
        state[key] = sorted(seen | {t[0] for t in new})
        if items:
            filename = board_filename(b)
            n = build_feed(
                f"每日精选 · {name}", url, f"{name} 当天新帖（纯文字）",
                items, OUT / filename)
            print(f"  生成 {filename}（{n} 条）")
        for it in items:
            if it["guid"] not in seen_guid:
                seen_guid.add(it["guid"])
                all_items.append(it)

    all_items.sort(key=lambda x: x["date"], reverse=True)
    build_feed(
        "每日精选 · 全部汇总", base + "/",
        "所有订阅板块当天新帖汇总，按板块分类",
        all_items, OUT / "feed.xml")
    build_feed(
        f"每日精选 · {today} 归档", base + "/",
        f"{today} 当天新帖快照",
        all_items, ARCHIVE / f"feed-{today}.xml")
    build_index(cfg, boards, len(all_items), today)

    STATE.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
    print(f"\n完成：{len(all_items)} 条新帖 -> {OUT}")
    print(f"  {OUT/'feed.xml'}")
    print(f"  {ARCHIVE/f'feed-{today}.xml'}")


if __name__ == "__main__":
    main()
