# 4D4Y → 分类 RSS（每天自动更新，公网可订阅）

把 4D4Y 板块的每天新帖生成**分类 RSS**，静态托管到公网。订阅者读静态文件，**不需要服务器常开、不需要你开机**。

## 核心原理

RSS 是静态文件。每天定时跑一次脚本 → 生成新的 feed → 上传覆盖。
订阅者随时去读那个文件，跟服务器开不开机无关。定时动作放在 GitHub Actions（云端、免费），你电脑关机也照常更新。

## 输出的订阅源

| 地址 | 内容 |
|---|---|
| `feed.xml` | 全部订阅源当天新帖汇总（去重，每条带分类+日期 category） |
| `board-<fid>.xml` | 单个板块全量订阅，如 `board-2.xml` = 板块 2 全部主题分类 |
| `type-<typeid>.xml` | 单个主题分类订阅，如 `type-56.xml` = Discovery |
| `archive/feed-YYYY-MM-DD.xml` | 按天归档快照 |
| `index.html` | 订阅说明页，列出所有可选地址（GitHub Pages 首页） |

用户按需订阅：想看全部就订 `feed.xml`，只想看某个分类就订对应的 `type-<typeid>.xml`。
分类清单和编号在 `boards.json`，改完重新跑一次即可增减订阅源，不需要动凭证。

## 已验证

- Cloudflare 绕过：curl_cffi 模拟 Chrome（普通 requests/curl 会 403）
- 多板块 feed / 单板块 feed / 按天归档 / category 标签：XML 校验通过
- 本地订阅：汇总、板块、归档、说明页全部 HTTP 200

## 一、本地用起来

```
py -3.12 -m pip install curl_cffi beautifulsoup4 lxml
```

复制 `config.example.json` → `config.json`，配置：
- `boards`：板块列表（`fid` 板块号、`name` 显示名）
- 凭证二选一：`username`+`password`（自动登录）或 `cookie`（浏览器复制整条）

```
py -3.12 build_rss.py     # 生成到 output/
py -3.12 serve.py         # 本地预览：http://127.0.0.1:8000/
```

## 二、公网 + 每天自动更新（GitHub，全免费）

云端方案：抓取、生成、发布全在 GitHub Actions 上完成，**你的电脑不用开机**。
本目录已配好 `.github/workflows/daily.yml`，每天 UTC 00:00（北京时间 08:00）自动跑；
也可在 Actions 页面点「Run workflow」手动跑一次。

1. 在 GitHub 新建一个**公开**仓库（私有仓库的 Pages 需要付费套餐），把本目录推送上去。
   `config.json` 已被 `.gitignore` 排除，凭证不会被上传。
2. 仓库 Settings → Secrets and variables → Actions → New repository secret，添加：
   - `HIPDA_USER` / `HIPDA_PASS`（账号密码），**或** `HIPDA_COOKIE`（浏览器复制的整条 Cookie）
3. Settings → Pages → Build and deployment → Source 选 `Deploy from a branch`，
   Branch 选 `gh-pages`，点 Save。
4. 在 Actions 页面点「Run workflow」跑一次，确认成功后打开订阅地址。

订阅地址形如（仓库名不是 `<用户名>.github.io` 时带仓库名路径）：
```
https://<用户名>.github.io/<仓库名>/feed.xml
https://<用户名>.github.io/<仓库名>/board-2.xml
https://<用户名>.github.io/<仓库名>/index.html
```

说明：
- 脚本在无 `config.json` 时改用 `HIPDA_*` 环境变量；`RSS_PUBLIC_BASE` 由工作流自动计算，
  生成的订阅链接就是 Pages 地址，不需要 sharecode。
- `state.json` 用 Actions 缓存跨次保存，避免把老帖子重复当新帖。缓存最多保留 7 天，
  若长期未运行后重新启用，可能有少量重复，属正常现象。
- 如果之前的本地定时任务不再需要，可以暂停，避免两套流程同时更新。

## 三、其他托管选择

不想用 GitHub：把 `output/` 整个目录丢到任何静态托管（Cloudflare Pages、Vercel、Netlify、对象存储），定时任务换成对应平台的 cron 即可。原理一样。

## 已知限制

- 论坛要求登录态；Cookie 过期需更新 Secret（账号密码方式会自动重登）
- 自动登录遇图形验证码会失败，此时用 Cookie 方式
- 站点改版后解析规则需调整（集中在 `parse_thread_list` / `parse_thread_body`）
- 正文默认只取第一楼；要全楼层可在此基础上扩展翻页

## 关于版权

RSS 再分发的是论坛内容摘要与正文。公开发布前请确认符合站点条款、必要时取得授权。可只分发你自己有权分享的板块。
