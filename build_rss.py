#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
4D4Y -> RSS 生成器 v4（近实时 / 增量版）

新增输出：
  output/latest.xml    最近 latest_limit 条（默认 30），小体积，给高频轮询用

输出（全部在 output/ 目录）：
  output/feed.xml                      汇总：最近 window_days 天所有新帖
  output/latest.xml                    最近 N 条（小体积）
  output/board-<fid>.xml / type-N.xml  每个板块一个独立 feed
  output/archive/feed-YYYY-MM-DD.xml   按发帖日期归档（仅内容变化时才重写）
  output/index.html                    订阅说明页

v4 相对 v3 的关键改动（为 5 分钟 tick 服务）：
  1. 增量模式（--mode=fast）：只抓主源第 1 页列表（1 次请求），
     feed 内容由 state 里窗口内的全部帖子重建，保证完整性不靠抓全量列表。
  2. 自动调度（--mode=auto）：距上次全量超过 full_interval_min 分钟才走全量，
     其余轮次自动走增量；抓取失败记 fails，连续失败会退避。
  3. 写盘去抖：每个 feed / 每天归档算内容 md5，未变化则不重写，
     Pages 部署时无 diff 自动跳过。
  4. 无变化早退：本轮既没有新帖也没有内容变化时直接退出，
     不产生任何磁盘写入。
  5. 请求节流：列表页间隔不低于 2 秒，正文间隔不低于 1.5 秒，
     增量模式下单轮总请求数通常 ≤ 3。
  6. 分类归属：增量模式从列表页 typeid 链接推断所属分类，
     推断不到则继承 state 里该帖已有分类，下轮全量补齐。

用法：
  python build_rss.py                # auto（推荐，云端用这个）
  python build_rss.py --mode=full    # 强制全量
  python build_rss.py --mode=fast    # 强制增量

依赖：  py -3.12 -m pip install curl_cffi beautifulsoup4 lxml
"""

import os
import json
import re
import sys
import html
import time
import hashlib
from datetime import datetime, timezone, timedelta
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
PUBLIC_BASE = os.environ.get(
    "RSS_PUBLIC_BASE", "https://daily-rss-4d4y.app.workbuddy.host/").rstrip("/") + "/"
PUBLIC_SHARECODE = os.environ.get("RSS_SHARECODE", "FOW3QHOG6I")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# 论坛服务器时间（北京时间）
CN = timezone(timedelta(hours=8))

STATE_VERSION = 4

# 请求间隔下限（秒），提频绝不能靠压这个
LIST_SLEEP = 2.0
POST_SLEEP = 1.5


def rfc822(dt):
    if dt is None:
        dt = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN)
    return format_datetime(dt.astimezone(timezone.utc))


def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


def md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


# ---------- 配置 / 会话 ----------

def page_url(base, b, page=1):
    fid = str(b["fid"])
    url = f"{base}/forumdisplay.php?fid={fid}"
    if b.get("typeid"):
        url += f"&filter=type&typeid={b['typeid']}"
    if page and page > 1:
        url += f"&page={page}"
    return url


def board_filename(b):
    return (f"type-{b['typeid']}.xml" if b.get("typeid")
            else f"board-{b['fid']}.xml")


def board_state_key(b):
    return f"{b['fid']}:{b.get('typeid', 'all')}"


def load_config():
    cfg = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
    cfg.setdefault("base", os.environ.get("RSS_BASE", "https://www.4d4y.com/forum"))
    # boards.json 定义全量源 + 各分类源；即使 config.json 里已写 boards，
    # 也把分类源补进来，避免本地/云端行为不一致（本地曾因此丢光 type-*.xml）。
    bc, type_boards = {}, []
    if BOARDS_FILE.exists():
        try:
            bc = json.loads(BOARDS_FILE.read_text("utf-8"))
        except Exception:
            bc = {}
        bfid = int(bc.get("fid", 2))
        type_boards = [
            {"fid": bfid, "name": t["name"], "typeid": int(t["typeid"]),
             "max_items": int(t.get("max_items", bc.get("max_items", 30)))}
            for t in bc.get("types", [])
        ]
    if "boards" not in cfg and bc:
        cfg["boards"] = [{"fid": int(bc.get("fid", 2)),
                          "name": bc.get("name", "全部"),
                          "max_items": bc.get("max_items", 30)}]
    if "boards" not in cfg:
        cfg["boards"] = [{
            "fid": int(os.environ.get("RSS_FID", cfg.get("fid", 2))),
            "name": os.environ.get("RSS_BOARD_NAME", cfg.get("board_name", "板块")),
        }]
    have = {(str(b["fid"]), b.get("typeid")) for b in cfg["boards"]}
    for t in type_boards:
        if (str(t["fid"]), t["typeid"]) not in have:
            cfg["boards"].append(t)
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
                      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                      "Cache-Control": "no-cache"})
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


def parse_cn_time(raw):
    """把 4D4Y 列表页的时间文本解析成北京时间 datetime。解析失败返回 None。"""
    if not raw:
        return None
    s = str(raw).replace("\xa0", " ").strip()
    now = datetime.now(CN)
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4) or 0), int(m.group(5) or 0), tzinfo=CN)
        except ValueError:
            return None
    m = re.search(r"(\d+)\s*(分钟|小时|天)前", s)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        delta = {"分钟": timedelta(minutes=n),
                 "小时": timedelta(hours=n),
                 "天": timedelta(days=n)}[unit]
        return now - delta
    hm = re.search(r"(\d{1,2}):(\d{2})", s)
    if "前天" in s:
        d = now - timedelta(days=2)
    elif "昨天" in s:
        d = now - timedelta(days=1)
    elif "今天" in s or hm:
        d = now
    else:
        return None
    if hm:
        d = d.replace(hour=int(hm.group(1)), minute=int(hm.group(2)),
                      second=0, microsecond=0)
    return d


def parse_thread_list(soup):
    """返回 [{'tid','title','author','dt','typeids'}, ...]，跳过置顶帖。

    typeids：该行内出现的主题分类 id 列表（Discuz 7.2 在列表行里有
    filter=type&typeid=N 的链接），用于增量模式下判定帖子归属哪个分类 feed。
    """
    rows = soup.select('tbody[id^="normalthread_"]')
    if not rows:
        rows = soup.select("tr")
    out, seen = [], set()
    for tr in rows:
        a = (tr.select_one("a.xst")
             or tr.select_one("th.subject a")
             or tr.select_one("td.subject a")
             or tr.select_one('a[href*="viewthread.php?tid="]'))
        if not a:
            continue
        m = re.search(r"tid=(\d+)", a.get("href", "") or "")
        if not m:
            continue
        tid = m.group(1)
        title = a.get_text(" ", strip=True)
        if not title or len(title) < 2 or tid in seen:
            continue
        seen.add(tid)
        cite = tr.select_one("td.by cite a") or tr.select_one("cite a")
        author = cite.get_text(" ", strip=True) if cite else ""
        dt = None
        em = tr.select_one("td.by em") or tr.select_one("td.author em") or tr.select_one("em")
        if em:
            sp = em.select_one("span[title]")
            dt = parse_cn_time(sp.get("title") if sp else em.get_text(" ", strip=True))
        typeids = []
        for ta in tr.select('a[href*="typeid="]'):
            tm = re.search(r"typeid=(\d+)", ta.get("href", "") or "")
            if tm:
                typeids.append(int(tm.group(1)))
        if not typeids:
            for x in re.findall(r"typeid=(\d+)", str(tr)):
                typeids.append(int(x))
        out.append({"tid": tid, "title": title, "author": author,
                    "dt": dt, "typeids": sorted(set(typeids))})
    return out


def parse_thread_body(soup, max_chars):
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


def parse_post_datetime(soup):
    """从帖子页解析精确发帖时间（列表页只有日期，无时分）。"""
    for sel in ("div.postinfo", "em[id^=authorposton]", "div.pi"):
        node = soup.select_one(sel)
        if not node:
            continue
        sp = node.select_one("span[title]")
        if sp:
            dt = parse_cn_time(sp.get("title"))
            if dt:
                return dt
        txt = node.get_text(" ", strip=True)
        m = re.search(r"发表于\s*(\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2})?)", txt)
        if not m:
            m = re.search(r"(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2})", txt)
        if m:
            dt = parse_cn_time(m.group(1))
            if dt:
                return dt
    node = soup.select_one("td.postcontent")
    if node:
        m = re.search(r"发表于\s*(\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2})?)",
                      node.get_text(" ", strip=True))
        if m:
            return parse_cn_time(m.group(1))
    return None


def clean_body(text, max_chars):
    """去掉编辑痕迹、客户端签名、纯符号行，并截断。"""
    if not text:
        return ""
    t = str(text)
    t = re.sub(r"本帖最后由.{0,80}?编辑", "", t, flags=re.S)
    t = re.sub(r"\[?\s*本帖最后由.{0,80}?编辑\s*\]?", "", t, flags=re.S)
    t = re.sub(r"(?i)^\s*(ios|android|ipados|macos?|win(dows)?|wp)\s*fly\s*[~～\-—\s]*$",
               "", t, flags=re.M)
    t = re.sub(r"(?i)(ios|android|ipados|macos?)\s*fly\s*[~～]", "", t)
    t = re.sub(r"(?m)^\s*[-=_*~·\s]{3,}\s*$", "", t)
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if max_chars and len(t) > max_chars:
        t = t[:max_chars].rstrip() + "…"
    return t


# ---------- RSS 生成 ----------

def build_feed_text(title, desc, items, self_url=None, ttl=15, link=None):
    link = link or (PUBLIC_BASE.rstrip("/") + "/")
    # lastBuildDate 必须由内容决定（取最新条目的发帖时间），不能用当前时间：
    # 否则每轮生成的 XML 都不同，写盘去抖与 Pages 的「无 diff 跳过」会全部失效。
    newest = None
    if items:
        newest = items[0].get("date") or items[0].get("dt")
    p = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>',
        f"<title>{esc(title)}</title>",
        f"<link>{esc(link)}</link>",
        f"<description>{esc(desc)}</description>",
    ]
    if newest:
        p.append(f"<lastBuildDate>{rfc822(newest)}</lastBuildDate>")
    p += [
        "<language>zh-CN</language>",
        "<generator>rss_mvp v4</generator>",
        f"<ttl>{ttl}</ttl>",
    ]
    if self_url:
        p.append(f'<atom:link href="{esc(self_url)}" rel="self" '
                 f'type="application/rss+xml"/>')
    for it in items:
        cats = "".join(f"<category>{esc(c)}</category>" for c in it.get("cats", []))
        body = it.get("body") or it.get("title") or ""
        body_html = esc(body).replace("\n", "<br/>\n")
        payload = (f"<p>{body_html}</p>"
                   f'<p><a href="{esc(it["link"])}">阅读原文 / 查看回复</a></p>')
        payload = payload.replace("]]>", "]]&gt;")
        author = it.get("author") or ""
        p += [
            "<item>",
            f"<title>{esc(it['title'])}</title>",
            f"<link>{esc(it['link'])}</link>",
            f"<guid isPermaLink=\"false\">4d4y-tid-{esc(it['tid'])}</guid>",
            f"<pubDate>{rfc822(it.get('date') or it.get('dt'))}</pubDate>",
            (f"<dc:creator>{esc(author)}</dc:creator>" if author else ""),
            cats,
            f"<comments>{esc(it['link'])}</comments>",
            f"<description><![CDATA[{payload}]]></description>",
            "</item>",
        ]
    p += ["</channel></rss>"]
    return "\n".join(p)


def build_index_text(boards, total, window_days, arch, today, latest_n):
    q = f"?sharecode={PUBLIC_SHARECODE}" if PUBLIC_SHARECODE else ""
    main_url = esc(PUBLIC_BASE + "feed.xml" + q)
    latest_url = esc(PUBLIC_BASE + "latest.xml" + q)
    rows, discovery = [], []
    for b in boards:
        name = b["name"]
        url = esc(PUBLIC_BASE + board_filename(b) + q)
        rows.append(f'<li><b>{esc(name)}</b>：<code>{url}</code>　<a href="{url}">打开</a></li>')
        discovery.append(
            f'<link rel="alternate" type="application/rss+xml" '
            f'title="每日精选 · {esc(name)}" href="{url}">')
    discovery.insert(
        0, f'<link rel="alternate" type="application/rss+xml" '
           f'title="每日精选 · 全部汇总" href="{main_url}">')
    discovery.insert(
        1, f'<link rel="alternate" type="application/rss+xml" '
           f'title="每日精选 · 实时" href="{latest_url}">')
    arch_rows = "\n".join(
        f'<li><a href="{esc(PUBLIC_BASE + f"archive/feed-{d}.xml" + q)}">{d}</a>'
        f'（{n} 条）</li>' for d, n in arch[:60])
    share_hint = (f"（必须带 <code>?sharecode={PUBLIC_SHARECODE}</code>；只填域名会被拒绝）"
                  if PUBLIC_SHARECODE else "（Pages 地址可直接订阅）")
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>每日精选 RSS</title>
{chr(10).join(discovery)}
<style>body{{font-family:system-ui;max-width:720px;margin:40px auto;padding:0 20px;line-height:1.7;color:#222}}
a{{color:#185fa5}} code{{background:#f2f2f2;padding:2px 6px;border-radius:4px;word-break:break-all}}
li{{margin:4px 0}}</style></head>
<body>
<h1>每日精选 · RSS 订阅</h1>
<p>最近 {window_days} 天滚动更新（{today} 生成，主 feed 共 {total} 条）。纯文字，为阅读器优化。</p>
<h2>订阅地址</h2>
<ul>
<li><b>实时（最近 {latest_n} 条）</b>：<code>{latest_url}</code>　<a href="{latest_url}">打开</a></li>
<li><b>全部板块</b>：<code>{main_url}</code>　<a href="{main_url}">打开</a></li>
{chr(10).join(rows)}
</ul>
<h2>怎么订阅</h2>
<ol>
<li>在 RSS 阅读器（或 KOReader 的 News Downloader）里选择「手动添加 / 输入网址」</li>
<li>粘贴上面的<b>完整地址</b>{share_hint}</li>
<li>服务端每 5 分钟抓一次，新帖会自动出现，离线可读。
    注意：<b>阅读器自己的刷新间隔才是你的实际延迟</b>，
    多数阅读器默认 15–60 分钟刷一次，想更快请在阅读器里把刷新改成 5–15 分钟，
    或订阅 <code>{latest_url}</code> 这个小体积版本。</li>
</ol>
<h2>按天归档</h2>
<p>按发帖日期归档，历史快照在 <code>archive/feed-YYYY-MM-DD.xml</code>：</p>
<ul>
{arch_rows}
</ul>
</body></html>"""
    return doc


# ---------- 主流程 ----------

def load_state():
    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text("utf-8"))
        except Exception:
            state = {}
    ver = state.get("version")
    if ver not in (3, 4):
        if ver:
            print("检测到不兼容的旧 state，弃用并靠列表页重建。")
        state = {}
    state.setdefault("posts", {})
    state["version"] = STATE_VERSION
    if ver != STATE_VERSION:
        # 从 v3 升级：posts 结构兼容，保留；hash 表与全量时间重置
        state.pop("feed_hash", None)
        state.pop("arch_hash", None)
        state["last_full"] = None
    state.setdefault("feed_hash", {})
    state.setdefault("arch_hash", {})
    state.setdefault("fails", 0)
    state.setdefault("last_full", None)
    return state


def write_if_changed(path, text, store, key, label=None):
    h = md5(text)
    if store.get(key) == h and path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    store[key] = h
    if label:
        print(f"  {label} 已更新")
    return True


def main():
    argv = sys.argv[1:]
    mode = "auto"
    for a in argv:
        if a in ("--full", "--mode=full"):
            mode = "full"
        elif a in ("--fast", "--mode=fast"):
            mode = "fast"
        elif a.startswith("--mode="):
            mode = a.split("=", 1)[1].strip()

    cfg = load_config()
    base = cfg["base"].rstrip("/")
    boards = cfg["boards"]
    window_days = int(cfg.get("window_days", 3))
    archive_days = int(cfg.get("archive_days", 90))
    body_keep_days = int(cfg.get("body_keep_days", 10))
    desc_chars = int(cfg.get("desc_chars", 1200))
    max_body_chars = int(cfg.get("max_body_chars", 8000))
    max_pages = int(cfg.get("max_pages", 3))
    main_limit = int(cfg.get("main_limit", 200))
    latest_limit = int(cfg.get("latest_limit", 30))
    full_interval_min = int(cfg.get("full_interval_min", 30))
    do_fetch_body = bool(cfg.get("fetch_body", True))

    now = datetime.now(CN)
    today = now.strftime("%Y-%m-%d")
    window_start = now - timedelta(days=window_days)

    state = load_state()
    posts = state["posts"]

    # ---- 决定本轮模式 ----
    last_full = None
    if state.get("last_full"):
        try:
            last_full = datetime.fromisoformat(state["last_full"])
        except Exception:
            last_full = None
    if mode == "auto":
        if last_full is None or not posts:
            mode = "full"
        elif (now - last_full) >= timedelta(minutes=full_interval_min):
            mode = "full"
        else:
            mode = "fast"
    print(f"运行模式：{mode}（上次全量：{last_full.strftime('%H:%M') if last_full else '无'}）")

    # typeid -> 分类名
    tid2name = {int(b["typeid"]): b["name"] for b in boards if b.get("typeid")}
    main_board = next((b for b in boards if not b.get("typeid")), boards[0])

    s = make_session(cfg)
    OUT.mkdir(parents=True, exist_ok=True)
    ARCHIVE.mkdir(parents=True, exist_ok=True)

    post_cache = {}

    def fetch_post(tid, link):
        """返回 (正文, 精确发帖时间或 None)。"""
        if tid in post_cache:
            return post_cache[tid]
        res = ("", None)
        for attempt in range(2):
            try:
                rr = s.get(link, timeout=30)
                ps = BeautifulSoup(decode(rr.content), "lxml")
                body = parse_thread_body(ps, max_body_chars)
                pdt = parse_post_datetime(ps)
                if body or pdt:
                    res = (body, pdt)
                    post_cache[tid] = res
                    time.sleep(POST_SLEEP * 0.6)
                    return res
            except Exception:
                pass
            time.sleep(POST_SLEEP * (attempt + 1))
        post_cache[tid] = res
        return res

    collected = {}
    ok_pages = 0

    def absorb(row, board_name, board_key):
        dt = row["dt"] or now
        if dt < window_start:
            return False
        tid = row["tid"]
        it = collected.get(tid)
        if it is None:
            it = {"tid": tid, "title": row["title"], "author": row["author"],
                  "dt": dt, "cats": [], "sources": [],
                  "link": f"{base}/viewthread.php?tid={tid}"}
            collected[tid] = it
        if board_name and board_name not in it["cats"]:
            it["cats"].append(board_name)
        for t in row.get("typeids") or []:
            nm = tid2name.get(t)
            if nm and nm not in it["cats"]:
                it["cats"].append(nm)
        if board_key not in it["sources"]:
            it["sources"].append(board_key)
        return True

    if mode == "full":
        # ---- 全量：所有源、多页 ----
        for idx, b in enumerate(boards):
            name = b["name"]
            key = board_state_key(b)
            deep = (not b.get("typeid")) or idx == 0
            pages = max_pages if deep else 1
            print(f"[{name}] 抓取列表…")
            for page in range(1, pages + 1):
                url = page_url(base, b, page)
                try:
                    r = s.get(url, timeout=30)
                except Exception as e:
                    print(f"  第 {page} 页失败：{e}")
                    break
                if r.status_code != 200 or "Just a moment" in r.text:
                    print(f"  第 {page} 页被拦截或异常（{r.status_code}）")
                    break
                rows = parse_thread_list(BeautifulSoup(decode(r.content), "lxml"))
                if not rows:
                    print(f"  第 {page} 页解析为空，停止翻页")
                    break
                ok_pages += 1
                fresh = 0
                newest = None
                for row in rows:
                    dt = row["dt"] or now
                    if newest is None or dt > newest:
                        newest = dt
                    if absorb(row, name, key):
                        fresh += 1
                print(f"  第 {page} 页：{len(rows)} 条，窗口内 {fresh} 条")
                if newest and newest < window_start:
                    break
            time.sleep(LIST_SLEEP)
    else:
        # ---- 增量：只抓主源第 1 页，1 次请求 ----
        b = main_board
        url = page_url(base, b, 1)
        print(f"[{b['name']}] 增量探测第 1 页…")
        try:
            r = s.get(url, timeout=30)
        except Exception as e:
            state["fails"] = int(state.get("fails", 0)) + 1
            STATE.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
            print(f"  列表页请求失败：{e}（连续失败 {state['fails']} 次），本轮跳过")
            return 0
        if r.status_code != 200 or "Just a moment" in r.text:
            state["fails"] = int(state.get("fails", 0)) + 1
            STATE.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
            print(f"  列表页被拦截（{r.status_code}），连续失败 {state['fails']} 次，本轮跳过")
            return 0
        rows = parse_thread_list(BeautifulSoup(decode(r.content), "lxml"))
        if not rows:
            state["fails"] = int(state.get("fails", 0)) + 1
            STATE.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
            print(f"  列表页解析为空，连续失败 {state['fails']} 次，本轮跳过")
            return 0
        ok_pages += 1
        fresh = 0
        for row in rows:
            if absorb(row, b["name"], board_state_key(b)):
                fresh += 1
        print(f"  第 1 页：{len(rows)} 条，窗口内 {fresh} 条")

    # ---- 用 state 重建窗口内完整视图（增量模式下 feed 完整性靠这里）----
    view = {}
    for tid, p in posts.items():
        try:
            pdt = datetime.fromisoformat(p["t"])
        except Exception:
            continue
        if pdt < window_start:
            continue
        view[tid] = {"tid": tid, "title": p.get("title") or "",
                     "author": p.get("author") or "", "dt": pdt,
                     "cats": list(p.get("cats") or []),
                     "body": p.get("body") or "",
                     "prec": bool(p.get("prec")),
                     "link": f"{base}/viewthread.php?tid={tid}"}
    for tid, it in collected.items():
        v = view.get(tid)
        if v is None:
            view[tid] = it
            continue
        for c in it["cats"]:
            if c not in v["cats"]:
                v["cats"].append(c)
        if it["dt"] and (not v.get("dt") or it["dt"] > v["dt"]):
            v["dt"] = it["dt"]
        if not v.get("author"):
            v["author"] = it["author"]

    items = sorted(view.values(), key=lambda x: x["dt"], reverse=True)
    print(f"\n窗口内共 {len(items)} 条（最近 {window_days} 天）")

    # ---- 抓正文（有缓存则复用），并校正为精确发帖时间 ----
    fetched = 0
    if do_fetch_body:
        for i, it in enumerate(items, 1):
            tid = it["tid"]
            old = posts.get(tid) or {}
            same = (old.get("body") and old.get("title") == it["title"]
                    and old.get("prec"))
            if same:
                it["body"] = old["body"]
                try:
                    it["dt"] = datetime.fromisoformat(old["t"])
                except Exception:
                    pass
                it["prec"] = True
            else:
                raw_body, pdt = fetch_post(tid, it["link"])
                it["body"] = clean_body(raw_body, desc_chars)
                if pdt:
                    it["dt"] = pdt
                    it["prec"] = True
                else:
                    it["prec"] = False
                fetched += 1
            if not it["author"]:
                it["author"] = old.get("author", "")
            if fetched and fetched % 10 == 0:
                print(f"  新抓正文 {fetched} 条…")
    else:
        for it in items:
            old = posts.get(it["tid"]) or {}
            it["body"] = old.get("body", "")
            it["prec"] = bool(old.get("prec"))
            if it["prec"]:
                try:
                    it["dt"] = datetime.fromisoformat(old["t"])
                except Exception:
                    pass
            it["author"] = it["author"] or old.get("author", "")

    items.sort(key=lambda x: x["dt"], reverse=True)
    print(f"  本轮新抓正文 {fetched} 条；精确时间覆盖 "
          f"{sum(1 for x in items if x.get('prec'))}/{len(items)} 条")

    # ---- 判定是否真有新内容 ----
    prev_tids = set(posts)
    new_tids = [t for t in (x["tid"] for x in items) if t not in prev_tids]

    # ---- 写回 state，并按保留期清理 ----
    for it in items:
        posts[it["tid"]] = {
            "title": it["title"], "t": it["dt"].isoformat(),
            "author": it["author"], "body": it["body"], "cats": it["cats"],
            "prec": bool(it.get("prec")),
        }
    cutoff_archive = now - timedelta(days=archive_days)
    cutoff_body = now - timedelta(days=body_keep_days)
    dropped = 0
    for tid in list(posts):
        p = posts[tid]
        try:
            pt = datetime.fromisoformat(p["t"])
        except Exception:
            pt = now
        if pt < cutoff_archive:
            posts.pop(tid)
            dropped += 1
        elif pt < cutoff_body:
            p.pop("body", None)
    if dropped:
        print(f"  清理超过 {archive_days} 天的旧记录 {dropped} 条")

    # ---- 各板块 feed ----
    changed = False
    for b in boards:
        name = b["name"]
        sel = [x for x in items if name in x["cats"]]
        fn = board_filename(b)
        text = build_feed_text(
            f"每日精选 · {name}",
            f"{name} 最近 {window_days} 天新帖（纯文字，按发帖时间倒序）",
            sel, self_url=PUBLIC_BASE + fn, ttl=15, link=page_url(base, b, 1))
        if write_if_changed(OUT / fn, text, state["feed_hash"], f"feed:{fn}"):
            changed = True
            print(f"  {fn}：{len(sel)} 条（有变化）")

    # ---- 主 feed ----
    text = build_feed_text(
        "每日精选 · 全部汇总",
        f"4D4Y 最近 {window_days} 天新帖汇总，按发帖时间倒序，已按帖子去重",
        items[:main_limit], self_url=PUBLIC_BASE + "feed.xml", ttl=15, link=base + "/")
    if write_if_changed(OUT / "feed.xml", text, state["feed_hash"], "feed:feed.xml"):
        changed = True
        print(f"  feed.xml：{min(len(items), main_limit)} 条（有变化）")

    # ---- 实时 feed（小体积）----
    text = build_feed_text(
        f"每日精选 · 实时（最近 {latest_limit} 条）",
        f"4D4Y 最新 {latest_limit} 帖，服务端每 5 分钟更新",
        items[:latest_limit], self_url=PUBLIC_BASE + "latest.xml", ttl=5, link=base + "/")
    if write_if_changed(OUT / "latest.xml", text, state["feed_hash"], "feed:latest.xml"):
        changed = True
        print(f"  latest.xml：{min(len(items), latest_limit)} 条（有变化）")

    # ---- 按发帖日期重建归档（只写有变化的日期）----
    by_day = {}
    for tid, p in posts.items():
        try:
            dt = datetime.fromisoformat(p["t"])
        except Exception:
            continue
        by_day.setdefault(dt.strftime("%Y-%m-%d"), []).append((tid, p, dt))
    arch, arch_index = [], []
    for d in sorted(by_day, reverse=True):
        arr = []
        for tid, p, dt in by_day[d]:
            arr.append({"tid": tid, "title": p["title"],
                        "link": f"{base}/viewthread.php?tid={tid}",
                        "date": dt, "body": p.get("body") or p["title"],
                        "author": p.get("author", ""), "cats": p.get("cats", [])})
        arr.sort(key=lambda x: x["date"], reverse=True)
        fn = f"feed-{d}.xml"
        text = build_feed_text(f"每日精选 · {d}", f"{d} 全部新帖快照",
                               arr, self_url=PUBLIC_BASE + "archive/" + fn,
                               ttl=1440, link=base + "/")
        if write_if_changed(ARCHIVE / fn, text, state["arch_hash"], f"arch:{d}"):
            changed = True
            print(f"  archive/{fn}：{len(arr)} 条（有变化）")
        arch.append((d, len(arr)))
        arch_index.append((d, len(arr)))
    # 清掉已过期归档的 hash 记录
    live_days = {f"arch:{d}" for d, _ in arch}
    for k in list(state["arch_hash"]):
        if k not in live_days:
            state["arch_hash"].pop(k)

    # ---- index.html ----
    text = build_index_text(boards, min(len(items), main_limit), window_days,
                            arch_index, today, latest_limit)
    if write_if_changed(OUT / "index.html", text, state["feed_hash"], "index"):
        changed = True
        print("  index.html（有变化）")

    # ---- 收尾 ----
    state["version"] = STATE_VERSION
    state["updated"] = now.isoformat()
    state["fails"] = 0
    if mode == "full":
        state["last_full"] = now.isoformat()
    STATE.write_text(json.dumps(state, ensure_ascii=False), "utf-8")

    if not changed:
        print(f"\n无变化（新帖 {len(new_tids)} 条），本轮不产出任何更新。")
    else:
        print(f"\n完成：主 feed {min(len(items), main_limit)} 条，"
              f"实时 feed {min(len(items), latest_limit)} 条，新帖 {len(new_tids)} 条")
    print(f"  {OUT / 'latest.xml'}")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
