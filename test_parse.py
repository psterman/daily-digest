#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用构造的 Discuz 7.2 结构验证解析逻辑（不依赖真实 Cookie）。"""
from bs4 import BeautifulSoup
from build_rss import parse_thread_list, parse_thread_body, build_feed, FEED

LIST_HTML = """
<table id="threadlisttableid">
 <tbody id="normalthread_3478639">
  <tr><th class="new"><a href="viewthread.php?tid=3478639&extra=page%3D1">[分享] 把 HiPDA 帖子装进 KOReader</a></th>
      <td><a href="space.php?uid=555012">asup</a></td></tr>
 </tbody>
 <tbody id="normalthread_3478640">
  <tr><th><a href="viewthread.php?tid=3478640">最近半年看了很多格斗比赛</a></th>
      <td><a href="space.php?uid=1">DREAMED</a></td></tr>
 </tbody>
</table>
"""

BODY_HTML = """
<div class="t_fsz">
  <table><tr><td class="t_f">
    先说结论：这是一个 KOReader 插件。<br />
    能把帖子下载成 EPUB。
  </td></tr></table>
</div>
"""

def main():
    soup = BeautifulSoup(LIST_HTML, "lxml")
    threads = parse_thread_list(soup, "https://www.4d4y.com/forum")
    print("解析到帖子:", threads)
    assert len(threads) == 2, "列表解析失败"

    bs = BeautifulSoup(BODY_HTML, "lxml")
    body = parse_thread_body(bs, 6000)
    print("正文:", repr(body))
    assert "KOReader" in body, "正文解析失败"

    items = [{"tid": t, "title": ti, "link": f"https://x/tid={t}",
              "body": body, "date": __import__("datetime").datetime.now(__import__("datetime").timezone.utc)}
             for t, ti in threads]
    n = build_feed({"board_name": "Discovery"}, items)
    txt = FEED.read_text("utf-8")
    print(f"RSS 生成: {n} 条, {len(txt)} 字节")
    assert "<rss version=\"2.0\">" in txt and "<item>" in txt, "RSS 格式错误"
    print("全部自测通过 ✅")

if __name__ == "__main__":
    main()
