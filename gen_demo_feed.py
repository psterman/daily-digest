#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用浏览器实测抓到的真实数据生成演示 feed（供订阅测试）。
真实数据来自 2026-11-30 登录态浏览器：tid/标题/作者/时间。
"""
from datetime import datetime, timezone
from pathlib import Path

from build_rss import build_feed, build_index

OUT = Path(__file__).resolve().parent / "output"
BASE = "https://www.4d4y.com/forum/viewthread.php?tid="

# Discovery 板块当天真实帖子（浏览器 2026-11-30 抓取）
DISCOVERY = [
    ("3478582", "其实现在国内建数据中心也很难", "g518", "2026-11-30 09:37"),
    ("3478636", "绿联的 NAS，emmc 使用情况如何？", "aquari", "2026-11-30 09:37"),
    ("3478503", "拼多多这个杀熟太过分了，一袋18斤的猫粮居然能差30多的价格", "yangds", "2026-11-30 09:32"),
    ("3478537", "牙周治疗，上海九院有推荐的医生吗？", "kidcema", "2026-11-30 09:32"),
    ("3478575", "原来酸奶 并不比牛奶 重", "zhouning", "2026-11-30 09:31"),
    ("3478445", "ChatGPT和Gemini留哪个？", "netzerg", "2026-11-30 09:30"),
    ("3478467", "极空间NAS也出问题了", "yczcn", "2026-11-30 09:29"),
    ("3478456", "现在是不是3000 金额就构成电诈了？", "Trojan", "2026-11-30 09:12"),
    ("3478488", "霍启山终于要结婚了", "catwang", "2026-11-30 09:11"),
    ("3478265", "现在库存的东西真是不计成本的，分享一下刚刚买的两样", "lyztxcj", "2026-11-30 09:10"),
    ("3478634", "A股适合网格交易的新证据", "zhtx", "2026-11-30 09:05"),
]
REAL_BODY = """先说结论：这是一个 KOReader 插件，能把 HiPDA 的帖子下载成专为墨水屏排版的 EPUB。

HiPDA 的连接一直时快时慢：有时秒开，有时盯着转圈。想认真读完一篇有价值的长帖，往往不是内容劝退，是网络先劝退。

真正值得读的，恰恰是收藏夹里躺了很久的那些帖子——文本密度高、节奏慢、不看时效，最适合离线读。"""

def dt(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)

def make_items(rows, board):
    out = []
    for tid, title, author, when in rows:
        body = REAL_BODY if tid == "3478639" else f"作者：{author}　｜　最后回复：{when}\n（正文将在配置登录凭证后由脚本自动抓取）"
        out.append({"tid": tid, "title": title, "link": BASE + tid, "body": body,
                    "date": dt(when), "guid": f"4d4y-2-{tid}",
                    "cats": [board, "2026-11-30"]})
    return out

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    items = make_items(DISCOVERY, "Discovery")
    # 加入已抓到完整正文的那篇插件帖
    items.insert(0, {"tid": "3478639",
                     "title": "[分享] 把 HiPDA 帖子装进 KOReader：hipda.koplugin v1.0.14",
                     "link": BASE + "3478639", "body": REAL_BODY,
                     "date": dt("2026-11-30 10:05"), "guid": "4d4y-2-3478639",
                     "cats": ["Discovery", "2026-11-30"]})
    items.sort(key=lambda x: x["date"], reverse=True)
    build_feed("4D4Y · Discovery", "https://www.4d4y.com/forum/forumdisplay.php?fid=2",
               "Discovery 板块当天新帖", items, OUT / "board-2.xml")
    build_feed("4D4Y · 每日新帖（全部板块）", "https://www.4d4y.com/forum/",
               "所有订阅板块当天新帖汇总，按板块分类", items, OUT / "feed.xml")
    build_feed("4D4Y · 2026-11-30 归档", "https://www.4d4y.com/forum/",
               "2026-11-30 当天新帖快照", items, OUT / "archive" / "feed-2026-11-30.xml")
    build_index({}, [{"fid": 2, "name": "Discovery"}], len(items), "2026-11-30")
    print(f"生成：{len(items)} 条真实帖子")

if __name__ == "__main__":
    main()
