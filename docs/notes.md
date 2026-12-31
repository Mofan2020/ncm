# 实施与验证笔记

记录本轮（2026-09-30）做的事、**实测数据**，以及"没做 / 做不到的事和原因"。
接口清单与开发约定见 [`../AGENTS.md`](../AGENTS.md)。

> **2026-10-31 起，安卓版已停止支持**，代码和构建流程都已经删除，只保留
> Windows 与 macOS。安卓那段的实施与排障记录搬到了
> [`notes-android.md`](notes-android.md)，留着是为了说明当初为什么那么做，
> 不要再照着它们排活。停掉的原因见 [`announcement.md`](announcement.md)。

---

## 1. 起点：不是"没做完"，而是核心功能全坏

盘点时用真实请求验证了代码里在用的每一个端点：

| 代码里用的端点 | 实测结果 | 影响 |
|----------------|----------|------|
| `/api/song/url/v1` | **HTTP 404 接口未找到** | 每首歌都拿不到下载地址 → 所有下载必然失败 |
| `/api/login/status` | **404** | `is_logged_in` 恒为 False → 登录永远不可能成功 |
| `/api/sent/verificationcode` | **404** | 手机验证码永远发不出去 |
| `/api/login/cellphone` | 401 `无权限访问. ENC` | 需要加密参数，非加密调用一律被拒 |
| `/api/login/qrcode/unikey` | 200 ✅ | 唯一还能用的登录端点 |
| `/weapi/*` | **HTTP 200 + 空响应体**（连故意写坏的参数也一样） | 该通道在本机网络下被 CDN 黑洞，无法当回退 |

另外二维码登录的状态码语义写反了（真实语义 `800=过期 / 801=等待扫码 / 802=已扫码 /
803=成功`，代码里按 `800=等待 / 803=过期` 处理），所以即使端点可用也登不进去。

`cryptography` 一直在依赖里却从未被 import —— 说明加密层当初压根没写。

---

## 2. 换用的可用通道（全部实测通过）

请求走官方桌面端同款 **eapi**（AES-ECB + MD5 摘要签名，实现见 `src/core/crypto.py`）：

* 播放地址 `eapi /api/song/enhance/player/url/v1` → 免费曲目返回 200 + 真实 URL（128kbps/320kbps/FLAC 均可）
* 歌单详情 `eapi /api/v6/playlist/detail` → 热歌榜 200 首完整返回
* 曲目详情 `eapi /api/v3/song/detail` → 用于补齐 `trackCount > len(tracks)` 的大歌单
* 账号状态 `/api/w/nuser/account/get` → 未登录 `account: null`，登录后返回 account + profile
* 二维码登录 `/api/login/qrcode/unikey` + `client/login` → 返回 `801 等待扫码`
* 验证码 `/api/sms/captcha/sent`（参数名是 **`cellphone`**）、登录 `/api/w/login/cellphone`
* 退出登录 `/api/logout` → 200

踩坑记录：

* eapi 的签名摘要对**参数顺序敏感**（服务端会按自己的结构体顺序重算），因此
  `build_client_header()` 生成的 `header` 必须排在常规参数之后，且每个请求要用新的
  `requestId`，复用同一 requestId 会被拒。
* 请求发太快会返回 `code 400`（看起来像签名错误），必须限速 + 退避重试；
  `NeteaseAPI.MIN_REQUEST_INTERVAL` / `MAX_RETRIES` 负责这件事。

---

## 3. 本轮实测数据（真机、真下载）

| 项目 | 结果 |
|------|------|
| 歌单 `3778678`（热歌榜） | 200 首，名称/创建者/曲数正确 |
| 歌曲地址解析 | 免费曲目返回真实 URL；`fee>0` 且需登录的返回 `-110` → 归类为 `copyright_unavailable` |
| 单文件下载 | 4.1 MB，实测 **5.34 MiB/s** |
| 顺序下载 1 并发 | 4 首 / 12.8 MB / 2.06 s（≈6.2 MiB/s 合计） |
| 并列 3 并发 | 4 首 / 12.8 MB / 2.49 s → **0.83×（没有提速）** |
| 跳过已存在 | 第二次运行 4 首全部 `skipped`，未重复下载 |
| 打包产物 | `SkycMedia.app` 50 MB / arm64 / bundle id `com.skyc8266.skycmedia` |
| 打包后自检 | 9 项（资源、翻译、eapi 签名、下载器、设置、桥接、pywebview、qrcode）**全部 PASS** |
| 单元测试 | 131 passed / 1 skipped（真实接口用例需 `NCM_LIVE=1`） |
| ruff | All checks passed |

关于并发：**并发不等于更快**。实测这台机器的链路总带宽已经被占满，1 个和 3 个并行下载的
总吞吐一样（甚至略低）。并发选项是按需求保留的（用户可选 1–3），它真正有用的场景是
单文件被服务端限速、或大量小文件时摊薄握手开销；UI 上不做"提速"承诺。

---

## 4. 本次改动清单

* `src/core/crypto.py`（新）：eapi 签名（AES-ECB + MD5 + 新 requestId/次）
* `src/core/api.py`（重写）：可用端点 + legacy 回退 + 限速/退避/域名轮换 + 质量逐级降级
  + 歌单 TTL 缓存；`get_song_url_info()` 返回 `type/size/br/level`（扩展名不再靠猜）
* `src/auth/login.py`（重写）：修正 QR 状态码语义、`cellphone` 参数、`w/login/cellphone`、
  账号状态缓存（不再每次调用都发网络请求）、cookie 导入/退出
* `src/core/downloader.py`（重写）：URL 解析移入工作线程、并发 1–3、`.part` + 原子改名、
  字节数校验、暂停/继续/取消、失败清单、每任务独立统计
* `src/gui/bridge.py`（重写）：补齐 `set_theme` / `reset_settings` / `get_system_theme` 等，
  选中集合由前端显式传入（此前 JS 与 Python 的选择状态不同步，导致"点了开始没反应"）
* `src/gui/theme.py`（新）：深浅色同步到原生窗口（macOS `NSAppearance`、Windows 深色标题栏）
* `src/resources.py`（新）：打包后资源定位（此前用 `__file__`，冻结后必然找不到 HTML）
* `src/version.py`（新）：版本/名称/包名唯一来源（原 spec 里写死版本号）
* `main.py`：去掉 Windows 强制 `gui='cef'`（未打包 cefpython3 会直接启动失败）、
  窗口尺寸按屏幕裁剪并居中、按主题设置窗口底色、URL 带 `theme/mode/lang` 消除首帧闪白、
  新增 `--self-test` / `--report` 供 CI 冒烟
* 前端：**i18n 全覆盖**（151 个键，含 `data-i18n*` 与全部 JS 文案）、进度按 `song_id` 映射、
  响应式布局（780×560 起）、深浅色 + 跟随系统（含原生标题栏）、主题快捷切换按钮、
  失败原因本地化、自绘窗口按钮移除（改用系统原生标题栏）
* `main.spec`：图标、bundle id、版本、`argv_emulation=False`、macOS 关闭 UPX、
  只打包目标平台的 GUI 后端、排除 Qt/GTK/cef
* `.github/workflows/build.yml`：macOS 双架构（arm64=`macos-15`，x64=`macos-15-intel`；
  原先的 `architecture` 参数在 macOS 上无效，实际产出两个 arm64 包）、新增 test job、
  DMG 改用 `hdiutil`（不再 `|| true` 吞错）、产物大小校验、打包产物跑 `--self-test`、
  Release 用 gh CLI 并校验资产齐全
* 仓库规范：`LICENSE`（MIT）、`pyproject.toml`（ruff + pytest 配置）、
  `requirements-dev.txt`、`.gitignore`、应用图标（`scripts/make_icon.py`）、
  README 重写、AGENTS.md 重写、旧 CLI 移入 `legacy/`

---

## 5. 没做 / 做不到的，以及原因

1. **登录后的非公开歌单与会员歌曲，没有用真实账号验证。**
   接口、cookie 复用、`/api/w/nuser/account/get` 状态确认都已实现，但需要真实账号
   （扫码或 MUSIC_U cookie）才能端到端验证。用户自行测试；QR/手机/Cookie 三条链路都
   有本地单测覆盖（除真实网络交互）。
2. **macOS x64（Intel）产物只有 CI 能验证。** 本地是 Apple M2，只能构建 arm64。
3. **Windows 的深色标题栏无法在本地验证。** 代码是 best-effort（属性 20 → 19 逐级尝试，
   全部失败只记日志不报错），CI 只跑打包产物的 `--self-test`，不启动 GUI。
4. **没有代码签名/公证。** 没有 Apple 开发者账号，也未购买 Windows 代码签名证书：
   macOS 首次打开需右键 → 打开（或 `xattr -dr com.apple.quarantine`），
   Windows SmartScreen 会提示"未知发布者"。这是费用/账号问题，不是代码问题。
5. **没有实现 weapi 回退。** 本机网络下 weapi 一律返回空响应（连坏参数也一样），
   写成回退只会在排障时误导人。若换到 weapi 可用的网络，可以按 `docs/notes.md` 第 1 节
   的结论自行加回。
6. **没有断点续传（HTTP Range）。** 播放地址是短时效签名 URL，续传要先重新取地址，
   收益有限；当前策略是"失败即重试整首"。如需，可在 `_download()` 里加 Range + 校验。
7. **专辑封面仍未落盘**（v2.2.0 起歌词已落盘，见第 8 节）。封面只在界面显示，不写文件。
8. **Linux 不支持。** pywebview 在 Linux 需要 GTK/Qt 依赖，与"Windows + macOS"的范围不符。
9. **并发数上限固定 3。** 这是需求明确要求的范围，刻意没做更高并发（风控 + 收益低）。

---

## 6. 复核方式（不需要图形界面）

```bash
ruff check .                                  # 静态检查
pytest -q                                     # 131 个单元测试，不联网
NCM_LIVE=1 pytest tests/test_live_api.py -q    # 真实接口/真实下载冒烟
python3 main.py --self-test                    # 资源与依赖自检
pyinstaller --clean --noconfirm main.spec      # 打包
dist/SkycMedia.app/Contents/MacOS/SkycMedia --self-test
```

## 7. CI 首轮失败与修复（首次推送后由"打包产物自检"抓出）

首轮 CI（run `36704638395`）lint + 单测通过，两个平台构建失败 —— 都是真问题：

1. **Windows：`UnicodeEncodeError: 'charmap' codec can't encode characters`**
   应用名是中文，而 windowed 打包产物的 stdout 是 cp1252/cp936 控制台，
   自检在打印报告时直接抛异常。
   → 修复：`_self_test()` 先把 `sys.stdout/stderr` 重设为 UTF-8（`errors="replace"`）。
   同时把 PowerShell 冒烟改成 `Start-Process -Wait -PassThru` 取 `ExitCode`：
   GUI 子系统的 .exe 不会阻塞 PowerShell 也不设置 `$LASTEXITCODE`，用 `& $exe` 会误判失败。

2. **macOS x64：`ImportError: Symbol not found: _SSL_get0_group_name`**
   `src/core/crypto.py` 依赖 `cryptography`，其原生扩展在 Intel runner 上加载到了
   被打包进来的**版本不匹配的 `libssl.3.dylib`**（arm64 恰好自洽，所以只在 x64 暴露）。
   → 修复：eapi 只用到 AES-128-ECB，改为**纯 Python 实现** `src/core/aes.py`，
   从 `requirements.txt` 移除 `cryptography`，并在 `main.spec` 的 `excludes` 里排除它
   （pywebview 仅在其可选 `ssl=True` 服务器路径里才 import 它，本项目不使用）。
   顺带把 bundle 从 50 MB 降到 **38 MB**，并彻底消除各平台 OpenSSL 错配的可能。

正确性保证：`tests/test_aes.py` 同时验证 FIPS-197 官方向量（AES-128：
`000102…0f` / `001122…ff` → `69c4e0d86a7b0430d8cdb78070b4c55a`）**与**
对同一批输入逐字节比对 `cryptography` 的输出，两者完全一致；真实接口冒烟
（`NCM_LIVE=1 pytest tests/test_live_api.py`）在换用纯 Python AES 后依然全绿。

---

## 8. 歌词下载（v2.2.0 新增）

### 接口选择（2026-09-30 实测）

| 端点 | 实测结果 |
|------|----------|
| `eapi /api/song/lyric`（POST，`id`/`lv=-1`/`kv=-1`/`tv=-1`） | **code 200**，热歌榜 40/40 首都有 `lrc.lyric` ✅ 采用 |
| `eapi /api/song/lyric/v1` | code 400，不可用 |
| `GET /api/song/lyric`（legacy） | 已死（该网络下 legacy 只剩登录流程的几条） |

响应里 `tlyric`（翻译）字段存在但中文歌为空；`klyric`/`yrc`（逐字歌词）为空，
且**没有** `romalrc`（罗马音）字段，所以这三类不做（见第 5 节未做清单）。

### 行为

* 音频落地后在**同目录**写 `<歌手 - 歌名>.lrc`，同样走 `.part` + 原子改名。
* 翻译按**时间戳就地合并**：原句一行、翻译一行、同一个时间戳（绝大多数播放器都会两行都显示）。
  多时间戳行（`[00:10][01:20]副歌`）的翻译会在每个时间戳下都出现。
* 已存在的 `.lrc` 默认不动（`lyrics_status=exists`）；打开「覆盖已存在文件」才重写。
* 已下载过音频的歌再跑一次会**补歌词**（音频跳过的分支也会取歌词）。
* 取不到歌词、或歌词请求报错，**绝不**影响歌曲本身的成功状态，只记在任务上
  （`lyrics_status = none | failed`，附 `lyrics_error`）。
* 统计里单列 `lyrics_saved` / `lyrics_missing`，界面在下载完成后提示。

### 真机验证（真网络、真文件）

* 下载「芮恩 - 讨厌」：音频 4,126,555 字节 + `.lrc` 2,407 字节 / 79 行，含真实时间戳；
  关闭歌词时同批任务不产生任何 `.lrc`；清掉 `.lrc` 只留音频再跑，音频 `skipped` 且歌词补回。
* 翻译合并用真实外文歌验证通过，例如 Michael Jackson《Whatever Happens》：
  `[00:20.730]He gives another smile tries to understand her side`
  紧接 `[00:20.730]他再次微笑，试图站在她的角度去理解她`。
* 单元测试 `tests/test_lyrics.py`（解析/合并/原子写/边界）、`tests/test_api_lyrics.py`
  （端点与回退）、`tests/test_downloader.py`（落盘、回填、失败不影响歌曲、统计）全覆盖；
  `NCM_LIVE=1` 的真实用例包含歌词取回与「下载即带歌词」。

### 代价与取舍

* 每首歌多一次 API 请求（受 `MIN_REQUEST_INTERVAL=0.3s` 限速），200 首歌大约多花 1 分钟
  的接口时间，和下载并行进行。不想要可以在界面关掉。
* 不做逐字（yrc/klyric）与罗马音：接口没给可用数据，硬做只能自己造轮子。
* 不往音频文件里写 ID3/FLAC 内嵌歌词：那会改动音频字节与校验（见第 5 节）。

---

## 9. 登录问题排查（v2.2.1）

用户报告：① 发短信验证码提示"频繁"不能发；② 二维码扫码并授权后一直显示
"已扫码，请在手机上授权"，不推进到成功。

### 实测（2026-09-30，大陆网络）

| 探测 | 结果 |
|------|------|
| `GET /api/login/qrcode/unikey?type=1` | `{"code":200,"unikey":"..."}`，每次都是新的（无缓存） |
| `GET /api/login/qrcode/client/login?key=&type=1` | `{"code":801,"message":"等待扫码"}`；**响应头 `cache-control: no-cache, no-store`**，CDN 不缓存 |
| 轮询换成 `unikey=` / 去掉 `type` | `400 参数错误` → 现有参数名与组合是正确的 |
| **`POST /eapi/api/login/qrcode/client/login`（eapi 签名）** | 同样返回 `{"code":801,...}` ✅ **可作第二条通道** |
| `/weapi/...` | HTTP 200 + 空 body —— 确认被 CDN 黑洞，官方加密通道在本网络不可用 |
| `POST /api/sms/captcha/sent`（**非法号码**） | `{"code":200,"data":true}` —— 该接口对任何号码都回"已受理"，所以 `code==200` 本身不能当作发送成功 |

### 找到并修掉的三个真问题

1. **登录成功也会被显示成"卡在已扫码"**（最可能的直接原因）：二维码返回 `803` + cookie
   后，我们立刻查 `/api/w/nuser/account/get` 校验；cookie 在服务端生效有几百毫秒延迟，
   校验失败 → 状态置为 `failed`，而**前端 `onLoginStatusChange` 没有 `failed` 分支**，
   文字就停在上一句"已扫码，请在手机上授权"。
   现在：校验失败会重试 3 次（间隔 0.8s）；前端补齐 `failed` 分支；
   未知状态码/服务端原文也会显示在二维码下方，不再静默。
2. **重复打开登录面板会重新申请 unikey**，把手机上正在确认的那次扫码作废。
   现在 `login_qrcode()` 对仍在等待（pending/scanned）的二维码**复用**，
   只有显式「刷新二维码」才申请新的（`force=True`）——有单测钉住"只发一次 unikey 请求"。
3. **验证码按钮失败后可以立刻再点**：每多一次请求就把网易云的风控锁得更久
   （这就是"频繁"越点越严重的原因）。
   现在：请求进行中禁用按钮；失败后也进入倒计时（普通失败 60s，被限流 180s）；
   `频繁` 会走专门的提示文案并建议改用扫码。

顺带修的：
* 轮询改为**双通道交替**（普通 `/api` ↔ eapi 签名），并支持 `code 200 + cookie`、
  嵌套 `data.code` 等多种成功形态；轮询间隔 1.5s（原来 2s）。
* 会话带上 PC 客户端身份 cookie（`os=pc` / `appver` / `channel` / `_ntes_nuid`），
  与真实客户端一致。
* 新增 `login-debug.log`（配置目录内，256KB 滚动，手机号打码）：记录 unikey、
  每次状态变化的状态码与原文、cookie 是否到手、校验结果 —— 用户遇到问题可以直接把这个
  文件发出来，不用再靠猜。

### 没验证到的部分（说清楚）

* **没有真机扫码验证过 803 全链路**：本地无法完成"手机扫一扫 + 确认"这一步，所以
  只验证到 801 与双通道可用、以及上述状态的单元测试。若仍卡住，`login-debug.log`
  会直接显示服务器在那一步给的原文（例如是否根本没出现 803）。
* **短信验证码无法端到端验证**：不拿真实号码发短信（会打扰陌生人）。已验证的是：
  接口可达、请求形状被接受、限流/失败的分类与倒计时逻辑（有单测）。
  网易云的限流是按号码（+IP）判定的，被锁后只能等待；本版能保证的是**不再越点越糟**。

## 10. 播放器（v3.0.0：下载 + 播放两个标签页）

### 范围

顶部拆成「下载 / 播放」两个标签页，下载侧保持原样。播放侧：账号歌单与「我喜欢的」、
本地目录、最近播放、在线搜索五个数据源；单曲循环 / 列表循环 / 随机；滚动歌词；
收藏；一键下载；播放次数；关机续播；自定义背景图。

### 关键设计决定

| 决定 | 原因 |
|------|------|
| 音频统一走 `127.0.0.1` 回环 HTTP 媒体服务（`src/core/mediaserver.py`） | 网易云 CDN 直链需要桌面端 `Referer`，WebKit 对 `file://` 和自定义请求头都不可控；本地文件走同一个出口还能白拿 Range 拖动。绑定 127.0.0.1 + 随机 token，只服务白名单根目录内的文件 |
| 标签解析自己写（`src/core/localmusic.py`） | mutagen 是 GPL-2.0，会污染 MIT 项目。自写 ID3v2 / FLAC Vorbis / MP4 atom / WAV / OGG，读不到就从文件名兜底 |
| 播放次数以本地 `library.json` 为准，云端上报可选（默认关闭） | `/api/scrobble`、`/api/v1/play/record`、`/api/radio/like` 都不可用（-460 / -2 / 404）；`/api/feedback/weblog` 可用，但默认不发，只在设置里打开且已登录时才发，失败不影响播放。设置里可一键清空本地次数 |
| 随机播放是均匀随机 | 用户明确要求「不要根据播放次数改变概率」。实现里不读播放次数，只避开「刚播过的那一首」 |
| 背景图复制到配置目录 | 原图被删/被移走之后壁纸不该失效 |

### 端点（2026-10-01 实测）

| 能力 | 端点 | 结果 |
|------|------|------|
| 搜索 | eapi `/api/cloudsearch/pc` | code 200，返回 `ar` / `al` / `dt` |
| 账号歌单 | eapi `/api/user/playlist` | code 200，每页 100 + `more` 翻页 |
| 收藏 / 取消 | eapi `/api/song/like` | 301（未登录）；登录后可用 |
| 我喜欢的 | eapi `/api/song/like/get` | 同上 |
| 播放上报 | eapi `/api/feedback/weblog` | code 200 |
| ~~`/api/radio/like`、`/api/scrobble`、`/api/v1/play/record`~~ | | -460 / 404 / -2，不用 |

### 实测数据（本机 macOS，真文件、真 HTTP）

| 项目 | 数值 |
|------|------|
| 进程常驻（含 pywebview 后端与媒体服务） | 约 46 MB |
| 索引 3000 个本地文件 | +13 MB，首次 0.27s，二次 0.07s |
| 每个本地文件的常驻开销 | 约 3 KB（曲目负载 + 标签缓存） |
| 一次下发给前端的本地分页 | 200 首 / 64 KB |
| 过滤一次 3300 首 | 约 3.5 ms |
| 60 MB 文件：取 1 MB Range | 16 ms；整曲流式读完只增加约 1 MB 常驻 |
| 封面缓存预算 | 12 MB（单图上限 4 MB） |
| 2000 首的续播存档 | 254 KB |
| 随机播放 | 6 首队列跑 24 万次，每首偏离均值 < 1%，与播放次数无关 |

### 本次改动清单

* 新增 `src/core/library.py`：播放次数、收藏、最近播放、续播存档，落 `library.json`
  （临时文件 + 原子改名，损坏文件降级不崩；收藏/最近/次数都有上限）
* 新增 `src/core/localmusic.py`：目录扫描 + 零依赖标签 / 内嵌歌词 / 封面解析，
  索引缓存到 `local-index.json`（按 mtime + size 判断是否需要重解析）
* 新增 `src/core/mediaserver.py`：回环媒体服务，Range、HEAD、封面、背景图、
  在线代理（带 Referer）、URL 缓存与封面缓存
* `src/core/api.py`：搜索、账号歌单、收藏、播放上报端点与 `get_song_url_info`（含降级）
* `src/core/lyrics.py`：`parse_lrc_timed` / `build_timed_lyrics`（多时间戳展开、翻译配对容差 800ms）
* `src/config/settings.py`：`PlaybackSettings`（优先级 / 音质 / 模式 / 音量 / 续播 /
  上报开关 / 歌词翻译 / 本地目录）与背景图存取
* `src/gui/bridge.py`：播放器侧全部接口（解析、歌词三来源、收藏、计数、续播、
  五个数据源、快捷下载、背景图、`reveal_path`）；网络调用统一经 `_safe()` 兜底
* `main.py`：启动/关闭媒体服务，`--self-test` 增加播放器检查项
* `src/gui/assets/`：`index.html` / `style.css` / `app.js` 重写，液态玻璃 + 壁纸
* `scripts/check-player-js.mjs`：随机播放的统计校验（node 运行，不进 pytest）
* 测试新增 5 个文件：`test_library` / `test_localmusic` / `test_mediaserver` /
  `test_lyrics_timed` / `test_player_bridge`，配套 `tests/audio_fixtures.py`
  逐字节合成 MP3(ID3v2) 与 FLAC

### 写的过程中发现并修掉的问题

* **扫描是 O(n²) 的**：`sidecar_lyrics_path()` 在找不到 `.lrc` 时会把所在目录整个列一遍，
  而它每个文件都会被调用一次。1500 个文件扫描要 12s，目录列表还被反复重建。
  改成按目录缓存（按 mtime 失效）的 `stem -> .lrc` 表之后，同样的 1500 个文件 0.12s，
  重扫 0.03s。
* **标签缓存从来没生效过**：`refresh()` 收尾时拿「按路径索引的缓存」去和
  「按曲目 key（`local:/path`）索引的曲目表」比对，于是每次扫描都把缓存清空。
  原本那版测试用 `Path.read_bytes` 计数，而解析器走的是 `open()`，所以测不出问题；
  现在改成替换 `read_metadata` 计数，重扫时调用次数必须是 0。
* **死锁**：在线 URL 解析里嵌套了两次 `with self._cache_lock:`（`threading.Lock` 不可重入），
  第一次解析在线歌曲就会把媒体服务线程挂死。测试里的超时抓到了这个。
* **播放次数上限会吃掉新曲目**：次数表按上限裁剪时把「刚播的那首」也裁掉了，
  于是每首歌每次都从 1 重新开始。现在裁剪一定保留刚播放的 key。
* **续播存档每 5 秒重写一遍整个队列**：加了变更检测，队列/序号/模式没变、位置只挪了
  不到 1 秒就直接返回，不落盘。
* **USLT 内嵌歌词**：描述字段（descriptor）之前被当成歌词的一部分带出来，
  显示成 `desc [00:01.00]...`。合成样本用的是规范布局，问题在测试夹具上，
  已按 `encoding + language + descriptor\0 + text` 修正。
* **翻译行会渲染出空行歌词**：翻译里对不上原文的时间轴会生成一条没有正文的行。
  现在这类孤行直接丢弃，不再显示成幽灵行。

### 没做 / 做不到的，以及原因

* **没有手测界面**：按约定只保证「功能理论上可用 + 自测通过」，点界面、真实播放、
  原生文件对话框、扫码登录这些都要用户自己跑一遍。
* **滚动歌词用的是 `scrollTop`**：不是逐帧动画，滚动平滑度依赖浏览器默认行为。
* **在线歌曲的歌词每次播放都会请求一次**：接口有节流，没有再做一层歌词缓存。
* **本地文件只做只读索引**：不改标签、不写回文件，也没有重命名/整理功能。
* **不支援 Live2D / 在线音源扩展**：与本次需求无关。
* **播放上报的语义**：网易云那边只接受 weblog，不是完整的听歌记录（没有播放完成度），
  所以「云端次数」和本地次数不会完全一致。
* **应用名与 bundle id 没改**：现在它不只是下载器，但改名会挪配置目录、让已装的版本失效，
  所以仓库名、产物名、`com.skyc8266.skycmedia` 都保持原样。
* **`/api/song/like` 的返回没有再次校验**：只按 code 判定成功，没有回查一次收藏列表。

### 复核方式

```bash
ruff check .                                   # 静态检查
pytest -q                                      # 全部单测（不联网）
node scripts/check-player-js.mjs               # 随机播放的统计校验
python3 main.py --self-test                    # 打包前的资源/依赖自检
```

---

## 4. 播放页 Bug 修复 + 媒体缓存（2026-10-19）

### 改了什么

| 模块 | 改动 |
|---|---|
| `src/gui/assets/app.js` | `showView('player')` 改为无条件 `selectSource(player.sourceTab)`;`backToPlaylists` 清空 `#track-list` 与 `player.visible`;`mountVirtualTrackList` 在 `clientHeight<=0` 时 rAF 重试,并加 ResizeObserver;新增 `coverSrc`/`setCoverImg`/`collectArtworkUrls` 走封面缓存代理;album/artist 详情模板的封面 `<img>` 改为 `setCoverImg` |
| `src/core/cache.py`（新） | `MediaCache` 单例,`cache/audio/<song_id>/<quality>.<ext>` + `cache/cover/<url_hash>.<ext>`;按字节预算 LRU 驱逐;线程安全;`.part` 原子重命名 |
| `src/core/mediaserver.py` | `_online` 命中磁盘走本地 `_stream_file`;`_proxy` 仅在「非 Range + 200」时把字节 tee 到内存,响应结束后写磁盘;`_cover(url)` 路由:先查磁盘,未命中拉 CDN 写缓存再返回;`forget_online` 同时清磁盘 |
| `src/gui/bridge.py` | `resolve_cover_url(track)` 与 `cache_stats()` |
| `tests/test_cache.py`（新） | 14 个测试:基本存取、quality 隔离、LRU 驱逐、并发写入、path traversal sanitisation、singleton、etc. |
| `tests/conftest.py` | `_reset_stores` 增 reset MediaCache 单例 |
| `tests/test_frontend_assets.py` | `_JS_GLOBALS` 增 `ResizeObserver` |

### 实测数据

- `pytest tests/` → 341 passed, 6 skipped(327 之前 + 14 新增 cache 测试)
- `ruff check .` → All checks passed
- `node -c src/gui/assets/app.js` → 无错误

### Bug 根因

1. **首次进入播放页不刷新**:`showView('player')` 的旧条件 `!player.queue.length && !player.current` 在恢复 session 后会跳过 `selectSource`,所以 `#playlist-list` 永远是空的。`selectSource` 自身有幂等保护,无条件调一次最稳。
2. **退出歌单后歌曲残留在「收藏」**:`#playlist-list` 和 `#track-list` 是同一个 `.list-area` 内的两个 flex 子元素,`backToPlaylists` 只重渲染前者、漏清后者,导致两者并列出现,看上去像「歌单歌曲出现在收藏里」。
3. **13 首歌后剩余空白但占位**:virtual scroll 在 `container.clientHeight === 0`(容器未 layout)时只渲染 1 行 + 大量 placeholder;窗口/侧边栏变化后窗口大小不会重算。

### 没做 / 留着的

- 真实启动 app 看效果 — 按星空喵偏好,机器不实际跑界面测试,由他本人手测。
- 缓存的回收上限目前是 audio 2 GB + cover 256 MB(写死在 `cache.py`),UI 还没暴露调整入口。
- 锁屏/控制中心的 mediaSession artwork 同时给本地代理 URL 和原 URL 兜底;只在 `coverUrlCache` 命中代理时去掉原 URL。

---

## 5. Windows 启动即报错 + 桌面歌词缺失（2026-10-20）

### 现象

Windows 上一启动就是 WebView2 的提示页「文件可能已删除或者已移动」。Win10、Win11 两台机器同样报错。macOS 正常。

### 排查过程

先排除掉几个看似最像的:

| 猜测 | 结论 | 怎么排除的 |
|---|---|---|
| URL 里的 `?theme=…` 被 WebView2 拒绝 | **不是** | 在真实 Chromium 里加载 `file:///…index.html?theme=dark`,DOM 正常渲染 |
| `Path.as_uri()` 在 Windows 生成非法 URI | **不是** | 空格、中文用户名、8.3 短路径(`RUNNER~1`,CI 里就是这种)都生成合法 URI |
| 资源没打进包 | **不是** | CI 日志 `[PASS] ui assets: …\_MEI00000ec42\src\gui\assets` |
| pywebview 后端选错 | **不是** | `guilib.py` 在 Windows 只会选 winforms,是对的 |
| **onefile 临时目录(_MEIPASS)不可读** | **是** | 目录一旦消失,WebView2 立刻渲染那一句提示;已在浏览器里复现 |

macOS 没事是因为它是 onedir(`.app/Contents/Frameworks`),根本没有 `_MEI` 这回事——所以这类问题只可能出现在 Windows。

### 为什么 CI 一直是绿的

`--self-test` 只断言「文件在磁盘上」,而且**开窗前就 return 了**,从不验证浏览器能不能加载那个 URL。onefile 临时目录被清理/被安全软件隔离这类事只发生在真实机器上,CI 复现不了。

### 改了什么

| 模块 | 改动 |
|---|---|
| `src/resources.py` | 新增 `extracted_resources_dir()` / `ensure_resources()`。仅在 **frozen + win32** 时,把 zip 解到 exe 同级的 `_resources/`;其余情况全部走原来的 `bundle_root()` 逻辑,一行没动 |
| `main.spec` | Windows 分支把 `src/gui/assets` + `src/i18n` 打成 `ncm-resources.zip`;`datas` 改成**整目录**打包(顺手补上漏掉的桌面歌词) |
| `main.py` | 启动时 `ensure_resources()`;`--self-test` 增加 `resource unpack` 和 `ui url` 两项 |
| `tests/test_resources.py`(新) | 13 个测试:解包位置、URL 不含 `_MEI`、幂等、损坏修复、缺包降级、zip 路径穿越防护、以及「非 Windows 平台钩子必须为空」 |
| `tests/test_spec.py`(新) | 8 个测试:**真跑 spec 源码**并在 win32/darwin 下分别断言 datas 构造 |
| `.github/workflows/build.yml` | Windows 增加一步:断言 `dist\_resources\` 及各资源文件真的存在 |

解包是原子的:先解到 `_resources.new/` 再整体换入,中途崩溃不会留下半个目录;zip 里的绝对路径和 `..` 一律拒绝。

### 开发中被测试抓出来的三个真 bug

1. `ensure_resources()` 一开始从 `bundle_root()` 找 zip——但 `_resources` 一旦存在,`bundle_root()` 就指向它,于是永远找不到 zip,**残缺目录永远修不好**。改成固定从 `_MEIPASS` 读。
2. spec 里写成 `SPEC_DIR`,实际变量是 `_SPEC_DIR`——只在 Windows 分支执行,macOS 本地构建完全测不到。
3. spec 里 `import shutil as _shutil` 写在 `if` 块内,块外用会 `NameError`。两条都是 `test_spec.py` 跑真实 spec 源码时炸出来的。

### 实测数据

- `pytest -q` → 362 passed, 6 skipped
- `ruff check .` → All checks passed
- macOS `PyInstaller` 构建 → 成功;`--self-test` 全绿,新增两项显示 `resource unpack: not used on this build` / `ui url: scheme=file query=theme=dark&mode=dark&lang=zh_cn`
- macOS 打包前后对比:资源目录多了 `desktop-lyrics.html` / `desktop-lyrics.js`(之前完全没进包);`Contents/Frameworks/src/` 路径不变
- Windows 分支:用真实 spec 源码在 `sys.platform='win32'` 下执行,产出 8 个成员的 zip,与源码目录逐一比对一致
- 最终 URL 实测:`file:///…/app/_resources/src/gui/assets/index.html?theme=dark&mode=dark&lang=zh_cn`,在真实浏览器里加载出完整界面

### 没做 / 留着的

- **没有在真实 Windows 上跑过**。星空喵主要用 Mac,Win10/Win11 上没条件复测。CI 的 Windows runner 会跑到新的解包断言,但"用户机器上 Defender 是否还会拦"只能等他方便时手测一次。
- 这个改动的依据是"文件不在 `_MEIPASS` 里 WebView2 就报错"这个已在浏览器里复现的机制 + 你在两台机器上同样报错;**具体是哪个进程删的 `_MEI` 目录仍未定位**(候选:Defender 实时扫描、onefile 退出清理、其他安全软件)。
- `libssl.3.dylib` 仍在 macOS 包里(虽已 exclude `cryptography`)。这是**本次改动之前就有**的,CI 日志里的历史包同样有,没动。
- 桌面歌词在 macOS 上本来就没法用(需要 pywebview 第二个窗口);这次只补齐了缺失的资源文件,**没有**验证它在打包版里真能弹出窗口。

---

## 6. Windows 仍然打不开:真因是中文路径（2026-10-21）

### 上一版为什么没修好

3.2.1 把资源从 `_MEIPASS` 挪到 exe 同级目录,CI 全绿、Windows runner 上 `[PASS] ui assets: D:\a\ncm\ncm\dist\_resources\src\gui\assets`——**路径确实换了,文件确实在**,但用户那边一字不差的同一个报错。

错的不是路径位置,是**这条路径本身**。用户把 zip 解压到了中文目录(实测确认),于是 URL 长这样:

```
file:///D:/下载/NCM/_resources/src/gui/assets/index.html?theme=dark&...
```

**WebView2 打不开含非 ASCII 字符的 `file://` URL。** 这一条解释了所有此前的矛盾:

| 现象 | 解释 |
|---|---|
| CI 全绿 | runner 路径是 `D:\a\ncm\ncm`、`C:\Users\RUNNER~1`,纯 ASCII |
| macOS 没事 | `.app` 是 onedir,不走 `file://` 的这套逻辑 |
| Win10 / Win11 一样错 | 两台都是中文路径 |
| 换路径位置没用 | 问题不在 `_MEIPASS` vs `_resources`,在「非 ASCII」本身 |

**连续两次靠推测定位都错了**,教训记在 `docs/notes.md` 和 skill 里:排除 URL 理论必须用真实引擎跑,不能只推 URL 长得对不对。

### 改了什么:界面改走 HTTP,彻底不用 file://

播放器本来就有一个 127.0.0.1 的本地服务(`src/core/mediaserver`),直接给它加一条 `/ui` 路由来发界面文件:

| 模块 | 改动 |
|---|---|
| `src/core/mediaserver.py` | 新增 `/ui/<路径>` 路由、`set_ui_root()`、`ui_url()`、`resolve_ui_asset()`;`_content_type_for` 显式钉死 `.js`/`.css`/`.html`(Windows 的 mimetypes 注册表会把 `.js` 映射成奇怪的值,浏览器就不执行了) |
| `main.py` | 界面改用 `media.ui_url(...)`;服务没起来时退回 `file://`;新增 `ncm-startup.log` 诊断文件 |
| `src/gui/bridge.py` | 桌面歌词同样改走 HTTP |
| `tests/test_ui_server.py`(新) | 15 个测试,**核心那条就是「中文路径下 URL 必须是纯 ASCII」** |
| `.github/workflows/build.yml` | 新增一步:把 exe 复制到 `dist\下载测试\` 这种中文目录里跑一遍,并断言 `ncm-startup.log` 里的 `ui_url` 是 `http://127.0.0.1:*` 且不含非 ASCII |

关键在于生成的 URL **只含 ASCII**,中文目录被百分号编码掉了:

```
http://127.0.0.1:49336/m/mx0-QDM0BOwzSd2qykYYww/ui/index.html?theme=dark&...
```

安全上和原来的媒体服务一致:token 保护 + 只允许 `_resources` 内的文件,`..` 和绝对路径一律 404(测试覆盖)。

### 诊断文件

启动时在 exe 同级写 `ncm-startup.log`(JSON):平台、frozen 状态、exe 目录、资源根、`ui_url`、各资源文件大小;窗口加载完再追加一次,把 webview 当时的 `location.href` 和页面文字记下来。以后再出「打开是错误页」的问题,这个文件能直接告诉我们真实 URL 和页面内容,不用再猜。

### 实测数据

- `pytest` → 377 passed, 6 skipped
- `ruff check .` → All checks passed
- **中文目录下的真实浏览器实测**:`/tmp/下载/NCM/_resources/...` 起服务,URL 纯 ASCII,浏览器加载出完整界面(`data-theme=dark` 生效、`app.js` 加载、`style.css` 生效)
- HTTP 路由实测:index.html 59026 B / style.css 68254 B / app.js 210054 B 全部 200,Content-Type 正确;`../../../../etc/passwd`、`..%2f..`、错误 token 全部 404
- macOS 重新构建 + `--self-test` 全绿,新增 `[PASS] ui over http: 200 text/html 59026B, ascii_url=True`

### 没做 / 留着的

- **仍然没在真实 Windows 上跑过**。但这次的验证不再是「文件在不在」,而是「URL 是不是纯 ASCII」和「服务是否真的返回了界面」,这两点都已在 CI 上用中文目录实测。
- 具体是 WebView2 哪一段拒绝非 ASCII `file://`,没有深挖到浏览器内部;机制层面的依据是「非 ASCII 路径 + 两台中文目录机器同样报错 + CI 纯 ASCII 路径正常」这三条观测。
- 桌面歌词仍未在真实 Windows 上验证过能否弹出窗口。

---

## 6. 手机号注册 + 免责声明 + 三项旧 bug（2026-10-22）

### 手机号注册

网易云没有公开注册接口，普通 `/api/*` 路由一律返回 `400 手机号或ursToken不能为空`，必须走 **eapi 签名路由**：

| 用途 | 路由 |
|---|---|
| 号码是否已注册 | `/eapi/cellphone/existence/check` |
| 注册 | `/eapi/w/register/cellphone` |

实测语义（脚本见会话记录，全程只用未注册号码与错误验证码）：

- `exist` 返回 `1`（有密码）/ `2`（无密码或第三方登录）/ `-1`（未注册）。同一号码跨 session 两次查询结果一致，可以当本地判据用。
- 注册响应：`200 注册成功`、`503 验证码错误`、`408` 频率限制。密码按 **MD5** 传。
- ⚠️ **该接口对已注册号码等同「重置密码」**。所以 `register_phone()` 之前必须先 `check_phone_registered()`，已注册的直接在本地拒绝，绝不发请求。这条是整个功能里唯一有破坏性的地方，测试 `tests/test_register.py` 里专门锁死。
- 短信验证码接口对未注册号码也可用，所以不能靠「发码失败」判断号码是否已注册，必须先查存在性再分流。
- 注册成功后服务端不一定下发会话 cookie，`register_phone()` 会用同一验证码补一次 `verify_login(force=True)`；失败时提示改用验证码或扫码登录。

前端：登录弹窗加了第 4 个 tab「注册账号」，流程是「查号码 → 发验证码 → 设密码 + 昵称 → 注册并登录」。`registerState.canRegister` 只有在 `registered === false && known === true` 时才为真，查询失败（`known === false`）不允许继续。

### 免责声明

首次启动弹一次，勾选后才能点「同意并继续」，否则只能退出。不响应遮罩点击、没有关闭按钮 —— 只能是同意或退出。

- 文案在 `src/i18n/{zh_cn,en_us}.json` 的 `disclaimer` 段，正文是一个字符串数组。
- 记录的是 `ui.disclaimer_accepted_version`，与 `src/version.py::DISCLAIMER_VERSION` 比较。**改了文案就把 `DISCLAIMER_VERSION` 加一**，老用户升级后会重新看到。
- `flatten_translations()` 现在会把数组摊平成 `disclaimer.body.1`、`disclaimer.body.2`…；前端按数字序收集。之前它只认 dict，数组会被原样塞进 `flat`，`test_i18n.py` 的「值是字符串」断言会挂。

### 三项旧 bug

1. **大歌单打开后空白**（`mountVirtualTrackList`）：虚拟滚动量的是 `container.clientHeight` / `container.scrollTop`，但 `#track-list` 是 `height: auto`，真正滚动的是父级 `.list-area`。于是高度和 `scrollTop` 恒为 0，可视窗口塌成 0 行 —— 超过 200 首的歌单渲染出来就是一片空白。改成量 `container.closest('.list-area')`，滚动监听和 `ResizeObserver` 一并挂到它上面。
2. **桌面歌词关不掉**：`toggleDesktopLyrics()` 判断的是 `player.desktopLyricsWindow`，但这个句柄只在浏览器兜底路径里赋值。打包后的窗口由 Python 持有，JS 永远看不到 → 每次点击都走「打开」分支，`open_desktop_lyrics()` 发现窗口已存在就只调 `restore()`，所以关不掉。新增 `desktop_lyrics_open()` 让前端问后端，`toggleDesktopLyrics` / `closeDesktopLyrics` 改走桥接。
3. **桌面歌词始终为空**：`pushLyricsToDesktop()` 只在窗口打开 500 ms 后和 `onDesktopLyricsWindowReady` 里各推一次。如果打开时还没在放歌，那一次推的是空数组；之后歌词加载完了也没人再推 → 一直是空的。现在歌词加载/清空时 `pushLyricsToDesktop(true)` 强制全量推，`updateLyricHighlight()` 每换行推一次索引；`force` 参数用来绕过 33 ms 去抖（去抖本来会吞掉「换了首歌」这种关键推送）。
4. **双行歌词高亮错位**：双行模式每行是两个 `.lyric-line`（原文 + 翻译），扁平节点数比 `player.lyrics` 多一倍，`lines[found]` 指错。现在按 `player.dualLine` 分别取 `.lyric-line-wrapper[found]` 或 `.lyric-line[found]`。

### 实测数据

- `pytest` → 405 passed, 5 skipped（含新增 `test_disclaimer.py` 5 项、`test_register.py` 18 项）
- `ruff check .` → All checks passed
- `node -c` → app.js / icons.js / desktop-lyrics.js 均无错误
- 免责声明在真实 Chromium 里跑过：6 段正文、标题、勾选框、按钮禁用态都正确，勾选后按钮解禁、点击后弹窗关闭
- 未机器验证（按偏好交本人手测）：真机开桌面歌词的关闭路径、大歌单在真实 pywebview 里的滚动、注册的真实发码

---

## 7. 自动更新检测 + 账号面板（2026-10-22 续）

### 自动更新

`src/core/updates.py` 读 GitHub releases API，和 `__version__` 比数字版本（`3.2.10` > `3.2.9`，字符串比较会反过来）。只提示、不下载、不安装：命中新版本时右下角弹一张可关闭的卡片，点「查看」跳 release 页。启动后异步查一次，结果缓存 6 小时；**失败不缓存** —— 否则一次断网会让「没有更新」一直被记住。

预发布版也算：本项目功能版常标 pre-release，跑在 pre-release 上的用户也应该收到提示。草稿（draft）跳过。

### 账号面板

点头像/昵称打开，展示服务端返回的真实资料：头像、昵称、签名、用户 ID、等级、会员、关注/粉丝、歌单数、累计听歌、注册时间。

**昵称与签名无法在第三方客户端修改。** 实测结论：

- `/api/user/profile/update` 这个路由**存在**（匿名访问返回 `301`，已登录返回 `250 用户资料初始化或修改失败`，都不是 `404 接口未找到`）。
- 参数名和字段与开源参考实现（`user_update.js` 的 `nickname/gender/signature/province/city/birthday`）完全一致；我用**当前昵称原样回传**做过幂等测试（不发新值、不可能改动账号），各种组合都是 `code 250`：
  - 只传 nickname → 250
  - nickname + `csrf_token` → 250
  - 全字段回传 → 先 `400 操作过于频繁`，等待重试后仍是 `250`
  - 换 `os=android` / `os=ios` / `os=pc 3.0.0` 的 eapi header → 250 / 250 / 400
- 所以面板做成**只读**，并在底部写明原因。放一个必然失败的输入框只会骗人。

`update_nickname()` 仍然留在 `LoginManager` 里（含空值、超长、未登录、原值相同的本地拦截），将来路由放开可以直接接上，但 UI 不暴露。

### 实测数据

- `pytest` → 全部通过, 5 skipped（新增 `test_updates.py` 17 项、`test_account.py` 8 项、`test_desktop_lyrics.py` 7 项、`test_lyrics_pairing.py` 7 项）
- `ruff check .` → All checks passed
- 账号面板在真实 Chromium 里跑过：9 个字段、真实资料值、提示文案全部正确
- 更新卡片在真实 Chromium 里跑过：标题、当前版本、按钮文案正确
- 未机器验证：真机 pywebview 下的浮层关闭、真实大歌单滚动（交本人手测）；GitHub API 实时请求在本机被 hosts 加速器的自签证书挡住，逻辑用 `gh api` 拿到的真实 release 数据验证过

---

## 8. 性能与本地占用（2026-10-22 续）

### 实测到的

- 启动不是 import 瓶颈：`-X importtime` 显示 `import main` 共 64 ms，其中 `yaml` 11 ms、`logging` 17 ms。慢的是别的（首屏要等网盘接口），砍 import 收益极小，没动。
- 本机缓存实测：音频 0 个，封面 22 个 / 10.4 MB。缓存上限写死 2 GB 音频 + 256 MB 封面（`src/core/cache.py`），UI 里没有调整入口。

### 做了什么

- **设置 → 高级 → 本地缓存**：显示音频 / 封面 / 合计占用，三个按钮分别清空。清空是安全的 —— 缓存里的东西全都能重新下。
- 顺手修了一个真 bug：`MediaCache.forget_audio()` 开头 `if not self._available: return 0`。这个标志只有 `_ensure_root()` 建过目录才为 True，所以「磁盘上有缓存、但本次会话没写过」的情况下点「清空音频」**静默什么都不做**。改成「不可用且目录不存在才返回 0」。`tests/test_cache_panel.py` 锁死了这个行为。
- 大歌单的虚拟滚动本来就是省内存的（200 首以上只渲染可视窗口的行），这轮又修了它的滚动位置丢失，滚动时的重建次数反而更少。

### 没做 / 留着的

- 没动缓存上限的默认值（2 GB / 256 MB）。要暴露成设置项就得存状态、还得让用户自己填数字，收益不大；清空按钮已经够用了。
- 没做首屏预加载、没做图片懒加载之外的渲染优化 —— 那是另一个量级的改动，风险高于收益。
- 打包体积没动：`main.spec` 把 `src/gui/assets` 整目录打进去，`icons.js` 增加了约 30 KB（37 个图标），换掉 emoji 之后总体是持平的。

### 实测数据

- `pytest` → 全部通过, 5 skipped（新增 `test_cache_panel.py` 5 项）
- `ruff check .` → All checks passed
- `node scripts/check-player-js.mjs` → all player checks passed

---

## 9. v3.3.0 发布（2026-10-22）

`v3.2.2` 已转正式版；本次发 `v3.3.0`，CI 通过，产物 6 个（Windows exe + zip、macOS arm64/x64 的 zip + dmg）。

### 发布流程里踩到的两件事

1. **CI 建的 release 是正式版，不是 prerelease。** `build.yml` 的 release job 里 `gh release create` 只带了 `--title` / `--generate-notes` / `--latest`，**没有 `--prerelease`**。结果 `gh release list` 显示 v3.3.0 的 `isPrerelease: false`，`/releases/latest` 会指向它 —— 和「先发 prerelease、等实测再转正式」的流程直接冲突。发完必须 `gh release edit v3.3.0 --prerelease` 改回来。
   → 下次改 `build.yml`：建 release 时加 `--prerelease`，或者按 tag 决定。别依赖事后手改。
2. **`--generate-notes` 生成的说明没法用。** 自动 notes 是 commit 列表，里面是「feat:」「fix:」这类开发信息，不该出现在公开产物里。改成自己写 notes 文件，用 `gh release edit --notes-file` 覆盖。

### 发布前自检（这次实际跑过的）

| 检查 | 结果 |
|---|---|
| `pytest` | 444 passed, 6 skipped |
| `ruff check .` | All checks passed |
| `node -c` × 3 | app.js / icons.js / desktop-lyrics.js 均无错误 |
| `node scripts/check-player-js.mjs` | all player checks passed |
| JS 调用的 86 个 bridge 方法 | 全部有实现（`MISSING: none`） |
| HTML 里 25 个 `data-icon` | 全部在 icons.js 里（`MISSING: none`） |
| 四个 UI 文件的 emoji | 0 |
| 打包目录 | 只有 icons.js / FEATHER-LICENSE.txt 是新增，无测试残留 |
| 浏览器实测 | 注册页 / 免责声明 / 账号面板 / 更新卡片 / 缓存占用 / 登录徽章 全部正常 |

CI 那边还跑了一个额外的验证：`Smoke test the .exe` + `Run the app from a non-ASCII path` —— Windows 产物在非 ASCII 路径下真的能启动。

---

## 10. 已知问题：Windows 端播放页偶现排版异常（2026-10-22）

### 现象

Windows 上多次启动后，**播放页面**的排版突然异常。窗口是最大化的。macOS 端暂未确认复现。

### 现状

**偶现，无法给出稳定的复现步骤。** 星空喵判断它对正常使用影响不强，决定先转正式版、后续再修。因此 v3.3.0 已按正式版发布（`gh release edit v3.3.0 --prerelease=false`），这个问题**没有**在 release notes 里写 —— 它是未验证、未定位的偶发问题，写进公开说明等于给用户一个没有答案的疑问。

### 已知线索（还没验证）

「多次启动后开始出现」这句话很关键，指向**跨次启动残留的状态**，而不是随机的布局抖动：

- `settings.yaml` 里持久化的字段（窗口尺寸、主题、壁纸、玻璃效果、播放器状态）会跨启动保留。最大化窗口 + 某次保存的尺寸组合，可能在下次启动时和当前的 CSS 布局前提冲突。
- 播放器状态走 `src/core/library.py` 的 session resume：退出时记住队列、当前曲目、进度。下次启动 `restoreSession()` 会把队列灌回来 —— 如果灌回来的行数和虚拟滚动的窗口计算不一致，排版就会错位。
- 虚拟滚动（`mountVirtualTrackList`）依赖 `.list-area` 的 `clientHeight` / `offsetTop`。窗口最大化时它的值和未最大化时不同，缓存下来的某个尺寸一旦被复用，就会算出错误的窗口。
- `ResizeObserver` 只在 `mountVirtualTrackList` 里挂了，且绑在 `scroller` 上。窗口尺寸变化会触发它，但如果此时 `renderTrackList()` 正在跑，就会重入。

### 下一步怎么查

需要一个能复现的抓手，否则改什么都是猜。三个方向，按性价比排：

1. **先分辨是哪一类排版异常。** 文字重叠？行高塌陷？列宽错位？还是整个播放页布局散架？截图比描述有用得多 —— 让星空喵下次遇到时截一张。
2. **跨启动状态的嫌疑最大** → 让用户试一次：删掉 config 目录（`~/Library/Application Support/SkycMedia` 或 Windows 上的对应路径）再启动。如果不再出现，就是持久化状态的问题，不是渲染的问题。这个测试成本最低、结论最硬。
3. **如果和 session resume 有关** → 启动后立刻切换到别的 tab 再切回播放页。如果复现，就和 restoreSession 的时序有关（队列灌回来和虚拟列表 mount 的先后）。

在拿到 (1) 或 (2) 之前不动代码 —— 这个项目刚发完正式版，没有复现路径的改动就是在猜。

---

## 11. 性能实测（2026-10-22）—— **已作废，见第 12 节**

> 这一节的数据是错的：只测了孤立的 Python 进程，漏掉了 WebView 的子进程。
> 正确数据在第 12 节（跑真实编译产物 + 进程树 diff）。本节仅留作对照。


不是估计，是在这台机器上跑出来的数。环境：macOS 27.2，M2 / 8GB，Python 3.14.7（项目自己的 `.venv`）。

### 启动

| 阶段 | 耗时 |
|---|---|
| `import main`（全部 156 个模块） | **41 ms** |
| 读 settings | 28 ms |
| import `src.gui.bridge` | 79–214 ms（首次 214 ms，含 `requests` / `webview` / `yaml`） |
| 媒体服务器起端口 | **2.9 ms** |
| 首屏 UI 资源取回（5 个文件，387 KB） | **19.7 ms**（index.html 12.7 / app.js 2.3 / icons.js 1.4 / style.css 1.5） |

**结论：启动不是 import 瓶颈。** 最大的单项是 `requests`（含 `urllib3` + `chardet` + `charset_normalizer`），但它本来就要用；`yaml` 7 ms。把这 41 ms 砍到 20 ms 对一个要联网、要起 WebView 的桌面应用没有意义。真正决定「打开多久能用」的是网络请求，不是 import。

import 之后那 214 ms 里有一次明显的分叉：bridge 的 import 链把 `requests`、`webview`、`yaml` 全拉进来。第一版 PyInstaller 打包时它们就都在包里，所以**运行时不付这个钱** —— 付钱的是打包体积。

### 内存

- Python 进程常驻：**52.5 MB**（已拉起媒体服务器 + 缓存完一个 200 首的歌单）
- 纯 import 完（还没建 bridge）：41.1 MB
- 也就是说**整个后端的常驻内存不到 55 MB**。

WebView 是另一个进程（WKWebView / WebView2），不在这 52.5 MB 里。

### 磁盘

| 位置 | 实测 | 说明 |
|---|---|---|
| `src/`（打包进 app 的全部代码 + UI） | **2.4 MB** | 其中 UI 资源 387 KB |
| 打包产物 | macOS dmg 17–20 MB / Windows exe 19 MB | 含 Python 运行时 |
| 本地配置目录 | 34 MB | **其中壁纸 23 MB** |
| 本地缓存 | 11 MB | 22 张封面 10.4 MB |
| 日志 | 1.5 MB 上限 | `RotatingFileHandler` 512 KB × 3 |

### 这轮实际改掉的：壁纸

**23 MB 的 PNG 存进了配置目录**，而这个图在应用里是要模糊 + 压暗 + 垫在毛玻璃后面的 —— 多出来的像素一点用都没有。3600×2400 的 RGBA PNG 就是这个体积。

改成存 JPEG：同样 3600×2400，**22.7 MB → 3.09 MB**（JPEG q=88，progressive），编码耗时 352 ms（一次性，只在换壁纸时）。超过 3840 px 的会等比缩小。

老用户怎么办？`Settings.migrate_background_image()` 在启动时跑一次：发现存的是超过 2 MB 的 PNG 就原地改写成 JPEG，删掉旧的，改 `settings.yaml` 里的文件名。已经是 JPEG 的、或体积不大的，不动。

`tests/test_background_image.py` 10 项锁住这个行为。

### 没动的（和理由）

- **缓存上限**（2 GB 音频 / 256 MB 封面）：本机实测只用了 11 MB，没碰到上限。UI 里能一键清空了（上一轮做的），比让用户填数字实际。
- **`app.js` 232 KB / 5983 行**：单文件 IIFE，没有组件拆分。这是**结构问题不是性能问题** —— 真要拆是重写，不是优化。而且它压缩后只有 ~60 KB，走本地 HTTP server，19.7 ms 取完全部 UI 资源。
- **WebView 侧的 DOM 节点数**：200 首以上的歌单走虚拟滚动，只渲染可视窗口那十几行。已经在做了。
- **import 优化**：41 ms，不值得。
- **启动时预取歌单 / 图片懒加载**：会改变首屏行为（先看到空列表再看到内容），风险高于收益，没做。

### Android 要接着做的话

已有的基础：`style.css` 有一整套 `max-width: 720px` 的移动端样式 —— token 覆盖（更大的圆角、更软的玻璃）、header 收窄、侧栏变抽屉（带 `env(safe-area-inset-*)`）、全屏 now-playing 视图。`app.js` 里有 `initMobileLayout()` 和 `npm-*` 那套全屏播放控件。

**但那套是「桌面窗口缩窄」的响应式，不是「手机应用」的原生体验。** 真要做 Android，还差：触摸手势（滑动切歌、长按菜单）、底部导航栏替代顶部 tab、安全区适配刘海屏、后台播放与通知栏控制、离线状态。**不能直接把 pywebview 打包成 APK** —— pywebview 只有桌面后端（WinForms / GTK / Cocoa / Qt），没有 Android 后端。

两条路：
1. **Capacitor / Tauri 壳 + 复用现有前端**：`src/gui/assets/` 的 HTML/CSS/JS 本身是响应式的，能复用大部分；Python 后端要么改成 HTTP API 让壳去调（但那会动到整个 bridge），要么用 WebView + 本地服务。改动集中，但要重新设计前后端边界。
2. **Kotlin / Compose 原生重写**：Android 体验最好，但等于重写一遍，Python 的 eapi 签名、歌词解析、媒体缓存逻辑全要翻成 Kotlin。

等星空喵定方向再动。

---

## 12. 性能实测（重做：跑真实编译产物，2026-10-23）

第 11 节那版数据**是错的**，作废。那次测的是 `.venv` 里跑起来的孤立 Python 进程，
只算了 `resource.getrusage(RUSAGE_SELF)`，既没走 PyInstaller 冻结后的代码路径，
也没算 WebView 的子进程 —— 实际使用中占大头的恰恰是那些子进程。这次重做。

### 怎么测的

- 先 `pyinstaller --clean --noconfirm main.spec` 重新打包（`dist/SkycMedia.app`，38 MB），
  `--self-test` 16 项全 PASS。
- 启动的是**打包后的 `.app`**，不是源码。
- **进程树怎么找**：macOS 会把 WebKit 的辅助进程 re-parent 给 launchd（ppid 变成 1），
  所以 `pgrep -P` 走父子链只能看到 Python 那一个进程，什么都找不到。
  正确做法是**启动前后做 `ps` 快照 diff** —— 新出现的 PID 就是这个 app 造成的
  （Python 进程 + WebContent + GPU + Networking + 音频沙箱助手）。
- **「起来了」的判据**是 app 自己的窗口出现（`CGWindowListCopyWindowInfo` 查
  on-screen 窗口里 owner 是本 app 的），不是进程存在 —— 进程比窗口早得多。
- 内存同时看 `ps` 的 RSS 和 `footprint -p <pid>` 的物理占用（RSS 会重复计共享页）。

### 结果

单个实例（`dist/SkycMedia.app`，本机 M2 / 8GB）：

| 指标 | 实测 |
|---|---|
| 进程启动 → 窗口出现 | **565 ms**（另一次 13.7 s，是因为 Little Snitch 弹了授权框，见下） |
| 启动过程内存峰值 | **288 MB**（整棵树） |
| 稳态（跑 40 s） | **115 – 155 MB**，均值 151 MB，末值 117 MB |
| 稳态时 Python 进程 | **19 – 50 MB**（启动后从 108 MB 回落到 19 MB，macOS 内存压力回收） |
| `footprint` 物理占用（Python 进程） | **65 MB** |
| 空闲 CPU | **0.0%**（30 s 采样全程 0） |
| 打包后 app 体积 | **38 MB**（dmg 17–20 MB） |

各进程拆解（稳态）：

| 进程 | 内存 |
|---|---|
| SkycMedia（Python） | 19–50 MB |
| com.apple.WebKit.WebContent | 40–49 MB |
| com.apple.WebKit.GPU | 22–33 MB |
| com.apple.WebKit.Networking | 6–12 MB |
| com.apple.audio.SandboxHelper | 6 MB |
| 合计 | 115–155 MB |

**所以：整棵进程树约 150 MB，其中 Python 只占三分之一，两块是 WebView 的渲染进程。**
我上一版报的「52.5 MB」只算到了 Python 那一块，实际是它的 3 倍。

### 启动那 13.7 s 是什么

Little Snitch 弹出了「Terminal via SkycMedia wants to connect to
music.163.com」的授权框，等它超时了 5 s 才继续。**这是本机的网络拦截，不是应用慢。**
正常的机器上窗口 565 ms 就出来了。

顺带发现：日志里 `account query failed ... ConnectTimeoutError` 每隔十几秒一条，
是 Little Snitch 挡的必然结果，不是应用的重试风暴 —— 观察 30 s 日志行数 **+0**，
说明应用没有在反复打这个接口。

### 打包体积

38 MB 里最大的一块是 **PIL 11 MB** —— 它是 `qrcode[pil]` 的传递依赖，
我们只用来做两件事：渲染登录二维码、把壁纸缩放成 JPEG。
其余：Python.framework 5.2 MB + python3__dot__14 5.2 MB + libcrypto 4.6 MB。

**没动它**：去掉 PIL 意味着二维码得自己画（要写 QR 编码器）或改成 SVG 交给前端渲染，
壁纸缩放则要退回原样拷贝 —— 都是拿功能换体积。而且 PIL 只影响安装包大小，
**不影响运行时的内存占用**（那 65 MB 里 PIL 只占 2 MB）。

### 这一轮真正改掉的

- **壁纸 22.7 MB 的 PNG → 3.09 MB 的 JPEG**，超 3840 px 的等比缩小。
  迁移逻辑在真实安装上验证过：本机配置目录 **34 MB → 15 MB**，
  `settings.yaml` 里的文件名跟着改成 `background.jpg`，旧 PNG 已删。
- 顺手发现并修了一个 UI 侧的浪费：`MediaCache.forget_audio()` 用 `_available` 当闸，
  而该标志只在本次会话建过目录时为 True —— 磁盘上有缓存时点「清空音频」静默无效。

### 结论：性能不是当前的问题

| 维度 | 状态 |
|---|---|
| 启动到能用 | 565 ms —— 够快 |
| 空闲 CPU | 0% —— 不空转 |
| 内存 | 150 MB，其中 100 MB 是 WebView 的 —— 正常范围 |
| 磁盘 | 本地 15 MB（含 11 MB 缓存）—— 够小 |
| 打包体积 | 38 MB —— 对 pywebview 应用正常 |

**没有值得动的地方。** 真要省，唯一的空间在 PIL（11 MB 安装体积）和
WebView 的 WebContent 进程（那不是我们能控制的）。

### 教训（下次别再犯）

1. **不要用 `resource.getrusage` 报内存。** 它只算当前进程，漏掉 WebView 的子进程，
   数字会差 3 倍。要么用 `ps` 快照 diff + 进程树，要么用 `footprint`。
2. **macOS 上不能靠父子链找 WebKit 辅助进程** —— 它们被 re-parent 给 launchd。
   必须用启动前后的进程快照 diff。
3. **「进程存在」不等于「应用可用」。** 窗口出现才是。
4. **测编译后的产物，不测源码。** PyInstaller 的 import 行为和源码跑不一样
   （第一版 PyInstaller 打包把 `requests` / `webview` / `yaml` 都收进去了，
   运行时不付 import 的钱，付的是包体积）。
5. **本机 Little Snitch 会挡出站请求**，会污染启动时间和网络相关的测量 ——
   测启动前先看一眼有没有它的弹窗。

---

## 13. 缓存、桌面歌词与性能（2026-10-23）

### 内存：实测结论是「没什么可省」

用**编译版**（`dist/SkycMedia.app`）跑完整进程树，交错 A/B 三轮：

| 变体 | 峰值中位数 | 稳定态中位数 |
|---|---|---|
| 带壁纸 | 251.1 MB | 146.8 MB |
| 无壁纸 | 231.5 MB | 110.1 MB |

Chromium 单实例对照（同一 profile、3 个进程，可比数字）：

| 页面 | RSS 合计 |
|---|---|
| 空白页 | 245.9 MB |
| 应用真实 index.html | 246.8 MB |

**结论：页面内容几乎不占内存（+0.9 MB），`backdrop-filter` 约 +10 MB，
其余全是 WebView 引擎基线。** 壁纸净占约 20 MB 峰值 / 37 MB 稳定态。

已落地且保留：壁纸存 JPEG（22.7 MB PNG → 3.09 MB）、启动时迁移旧 PNG、
预生成 1920 px 显示副本（浏览器按原图尺寸解码，3600×2400 会变成 ~34 MB
RGBA 像素）。

**教训（第一次测错了）**：壁纸 A/B 最初无效 —— 所谓「完整图」请求仍被应用
按需缩放，测的不是全尺寸解码。改成绕过应用、直接加载两张文件对比才拿到真值。

### 缓存（`src/core/metacache.py`）

磁盘 JSON 缓存，三类 TTL：歌曲元数据 7 天 / 歌词 30 天 / 歌单列表 10 分钟。
单条 4 MB 上限，每类 2000 条 LRU，临时文件 + `os.replace` 原子写入，
损坏条目丢弃而不是抛错。

接入点：`get_songs_detail`（按单曲粒度，只请求缺失的 id）、
`get_lyrics`、`get_playlist_songs`、`get_playlist_info`（服务器不可达时
用缓存兜底返回名称和封面）、`get_user_playlists`。

**实测效果**（独立进程、共享配置目录，模拟真实重启）：

```
第 1 次启动: 2 次网络请求
第 2 次启动: 0 次
第 3 次启动: 0 次
```

歌曲文件缓存本来就按 `song_id/quality` 分键（`audio_path(song_id, quality, ext)`、
URL 缓存键 `(song_id, quality)`），所以**改音质天然切到另一份文件**。

**踩的坑**：元数据缓存是模块级单例，`tests/conftest.py` 的 `_reset_stores()`
没重置它 —— 歌词测试因为「上一个测试的歌词从磁盘缓存里返回了」而全红，
看起来像是代码坏了，其实是测试隔离漏了。另外 `MetaCache.root` 原来只在
第一次访问时算一次，改成每次从当前 settings 解析，否则换配置目录的测试
会写进旧位置。

### 强制刷新

设置里加「强制刷新」按钮：`bridge.force_refresh()` 清掉元数据缓存、媒体缓存
（音频 + 封面）、内存里的歌单/响应缓存和已解析的 URL 缓存，然后重启应用。

重启用 `subprocess.Popen` 起新进程、旧进程 2 秒后 `os._exit(0)` ——
媒体服务器绑的是随机端口（port 0），新旧两个实例不会抢端口。

### 桌面歌词

**偏移的根因**：原生浮窗固定 `height=120`，而内容随字号增长
（18 px → 112 px，24 px → 140 px，28 px → 159 px，36 px → 196 px）。
`reportContentHeight()` 原来**只在 `applyStyles()` 里调用一次**（启动时、
歌词到达之前），歌词渲染后再没人要求加高窗口，于是文字被裁掉。

修法：`renderLyricLines()` 末尾重新上报高度，且测量包在 `requestAnimationFrame`
里 —— 同一 tick 读到的是旧高度，窗口会慢一帧。

浏览器实测（带 pywebview stub）：长歌词请求 125 px，短歌词 82 px，
`resize_desktop_lyrics` 的调用值和实测高度一致。

**顺带修掉一个真 bug**：桌面歌词的设置（字号/颜色/透明度/背景）**从来没有被保存过** ——
`bridge.update_settings` 的 ui 白名单里没有这些字段，全被丢掉了。用户改了字号，
界面变了，下次启动又回到默认。

### 歌单预览图

不是磁盘缓存的问题（`/cover` 已经发 `Cache-Control: public, max-age=604800`，
字节也落盘）。真正的原因是**每张封面都要一次 Python IPC 往返**：
`proxyCoverUrl` 只能问后端要 loopback URL，而 `base_url` 从未暴露给前端。

修法：`get_app_info` 增加 `media_base_url`，前端用 `buildCoverUrl()` 直接拼
`/cover?u=...&ext=...`（URL 完全确定），不再往返、不再等最后一个响应才出图。

---

## 14. 歌词区域：居中、空状态、双行与逐字（2026-10-23）

### 歌词整体偏下的根因

两条独立原因叠在一起：

1. **`padding: 40% 18px`** —— CSS 的百分比 padding 是相对**宽度**解析的，
   不是高度。面板宽 1128 px 时上下各 451 px，恰好等于面板高度的一半，
   于是「看起来居中」。窗口一变成宽而矮（比如最大化播放页），40% 的宽度
   就远大于高度的一半，歌词被推到底部甚至推到可视区外。
2. **`offsetTop` 量错了参照物** —— `.lyrics` 没有 `position`，所以最近的
   定位祖先是 `.lyrics-panel`，而它包含标题栏。`offsetTop` 于是多了标题栏
   的高度，滚动目标每次都差 47 px，高亮行停在中心偏上。

修法：竖向 padding 改为脚本按 `clientHeight / 2` 写进 `--lyrics-pad`；
滚动一律用 `getBoundingClientRect()` 算（与 offsetParent 无关）；
`.lyrics` 加 `position: relative` 让语义也对上。

实测（多窗口尺寸）高亮行离中心偏移从 **-47 px** 变成 **0 ~ -0.5 px**。

### 「暂无歌词」看不见

同一个 `padding: 40%` 也作用在空状态上：提示语被顶到 464 px 处，面板一矮
就整个落到可视区外。现在空状态切 `.lyrics.is-empty`（flex 居中、padding 归零），
提示语恒在区域正中（实测偏移 0），手机端的全屏播放页同样处理。

### 双行 / 逐字「用不了」

- **双行**：切模式会重建 DOM，把 `scrollTop` 归零、`lyricIndex` 重置为 -1，
  而重新高亮只发生在下一次 `timeupdate`。暂停时切换，列表跳回第一行、
  一行都不高亮 —— 看起来就是功能坏了。现在 `renderLyricLines()` 结尾直接
  按当前播放位置重新高亮并居中。
- **逐字**：`renderKaraokeLines()` 原本只加了个 class，靠 CSS `::before`
  在整行激活时把宽度拉满 —— 那是整行块高亮，不是逐字。而且那段 CSS 写了两遍。
  现在按字符切 span（中文逐字、英文逐词），用「本行起始 → 下一行起始」的
  时间区间线性推进，每个播放 tick 更新 `is-sung`。

### 滚动动画不能只靠浏览器

调试时发现 `behavior: 'smooth'` 在 headless WebView 里完全不生效，
`scrollTop = x` 也无效，只有 `scrollTo({behavior:'auto'})` 可靠。
更糟的是 `requestAnimationFrame` 在某些环境下根本不回调（遮罩/无头窗口），
而原来「按内容高度调窗口」和「滚动到目标」都只挂在 rAF 上。

现在滚动由自己的定时器缓动（`smoothScrollTo`，16 ms 步进、easeOutCubic、
新目标取消旧动画），桌面歌词的高度上报同时挂 rAF 和 setTimeout。
这条对**所有**平台都更稳：reduced-motion、无头、掉帧都不会让歌词停在原地。

---

## 15. v3.4.0 发布（2026-10-23）

版本 `3.3.0` → `3.4.0`（新增缓存面板、强制刷新、桌面歌词文字样式，属功能增量，
按 minor 走）。tag `v3.4.0` 触发 CI，五个 job 全绿，产物 6 个，**按 prerelease 发布**，
等实测确认后再 `gh release edit v3.4.0 --prerelease=false`。

release notes 由手工撰写后 `--notes-file` 写入，不用 `--generate-notes`。

**这一版踩到的一点：** `gh release view --json ...` 偶发返回 `release not found`，
紧接着 `gh release list` 能正常列出同一个 tag，`gh run view` 中途也报过 HTTP 502 —— 都是
GitHub API 的瞬时抖动，隔几秒重试即恢复。判断发布是否成功以 `gh release list` 为准，
不要因为一次 `view` 失败就以为 release 没建出来。

---

## 16. 收藏同步、歌单写操作与歌单权限（2026-10-23 续）

### 收藏同步失败：不是代码问题，是服务端拒绝

用户在搜索结果里点收藏，本地成功、网易云失败。逐层排查后定位到
**`/api/song/like` 返回 `code 524 当前环境异常，已取消喜欢`**。

实测排除了所有客户端侧原因：

- 同一账号、同一时刻、同一 payload，部分歌曲 200、部分 524
- 换 eapi host（interface / interface3 / music.163.com）无效
- 换客户端身份（os=pc/android/ios/linux，四种 appver）无效
- 带 `csrf_token`、换 `alg` 值、`like` 传字符串或布尔，都无效
- 换参考实现用的 `/api/radio/like` 路由，同样 524
- 换 weapi 通道无效 —— 详见下一节

524 有明显的**连续 id 段特征**：

```
3440655476 -> 200  万相由心何妨问天机
3440655477 -> 200  月声尽，心灯明
3440655478 -> 524  一宵同尘，灯月长圆
3440655479 -> 524  万相由心何妨问天机 (Instrumental)
3440655480 -> 524  月声尽，心灯明（instrumental）
3440655481 -> 524  一宵同尘，灯月长圆（Instrumental）
3440655482 -> 524  熬油.wav
```

而且 `unlike` 返回 200（能取消）、紧接着 `like` 仍是 524 —— 说明这批歌曲在
网易云侧有服务端标记，客户端改不掉。

**结论**：这是网易云对特定曲目/专辑的风控限制，客户端无法绕过。
能做的是把不同的失败区分开，让用户知道发生了什么：

| cloud | 含义 | 界面提示 |
|---|---|---|
| `ok` | 服务端已接受 | 收藏成功 |
| `unsupported` | 这首歌不被网易云接受（524） | 该歌曲暂不支持云端收藏，已保存在本地 |
| `rate_limited` | 请求太密（405），稍后重试即可 | 操作太频繁，稍后再试一次即可同步 |
| `not_logged_in` | 会话失效（301） | 需要重新登录 |
| `login_required` | 未登录 | 仅保存在本地 |
| `failed` | 其他（网络错误等） | 同步失败 |

改之前 `set_song_like` 返回 bool，`code != 200` 一律算 False，三种完全不同的
原因被压成同一句「同步失败」。

### weapi 通道在这台机器上是死的

按参考文档复刻了完整的 weapi 加密（AES-128-CBC 双层 + RSA PKCS#1 v1.5，
`secKey` 先反转再 RSA，密钥 `0CoJUm6Qyw8W8jud` / IV `0102030405060708`），
并用项目自己的纯 Python AES 实现实现。

结果：**每个 weapi 请求都返回 HTTP 200 + 空 body**。故意发垃圾 payload 也是
空 body —— 说明不是签名错，是通道被吞掉了。这与 2026-09-30 的记录一致，
weapi 在这条网络上不可用。参考文档主要讲 weapi，对本项目没有帮助。

### 歌单写操作的路由全部换了

代码里原来用的四个端点，实测：

| 操作 | 旧路由 | 实测 | 新路由 |
|---|---|---|---|
| 重命名 | `/api/playlist/update` | 404 | `/api/playlist/update/name` |
| 增删歌曲 | `/api/playlist/tracks/add` `/del` | 404 | `/api/playlist/manipulate/tracks` |
| 删除歌单 | `/api/playlist/delete` | 400 | `/api/playlist/remove` |

参考实现（`xgxdmx/NeteaseMusic-API` 的 `module/*.js`）给出了正确的 payload：

```python
# 增删歌曲：tracks 是 [{"type":3,"id":"<song id>"}] 的 JSON 字符串
{"op": "add"|"del", "pid": pid, "trackIds": "[id]", "imme": "true"}
# 重命名：走 /api/batch，一次改多个字段
{"/api/playlist/update/name": '{"id":pid,"name":name}'}
# 删除歌单
{"ids": "[pid]"}
```

实测：重命名 200、删除 200、增删歌曲 200（增删歌曲在**别人**的歌单上返回
401「无权限操作歌单」，在**自己**的歌单上返回 200 并真的生效）。

### 歌单权限模型

权限在**后端**判定（`_playlist_payload`），前端只按后端给的标志渲染按钮 ——
前端从名字或标志位猜权限，猜错就是用户在别人的歌单上看到「删除」。

| 歌单类型 | 取消收藏 | 重命名 | 增删歌曲 | 删除 |
|---|---|---|---|---|
| 别人创建的 | 允许 | 禁止 | 禁止 | 禁止 |
| 自己创建的 | 禁止 | 允许 | 允许 | 允许 |
| 「我喜欢的音乐」(specialType 5) | 禁止 | 禁止 | 禁止 | 禁止 |

后端在 `update_playlist` / `delete_playlist` / `add_tracks_to_playlist` /
`remove_tracks_from_playlist` 里再查一遍账号的歌单列表做校验 —— 前端按钮
只是提示，真正的拦截在服务端。

### 「我喜欢的音乐」里的红心

账号的网易云收藏和本地收藏是两个列表，之前红心只看本地，所以「我喜欢的音乐」
歌单里的歌全是空心。现在 `get_play_stats` 返回的是**合并后**的列表
（本地收藏 ∪ 云端收藏，云端用 `online:<song id>` 键，和本地同格式）。

云端列表在收藏/取消收藏之后要**绕过响应缓存**重新读 —— 缓存里存的是
点击前的答案，不绕过的话红心不会跟着点击变。

---

## 17. v3.4.1 发布（2026-10-23 续）

v3.4.0 已经发出去了，所以这一版是 **v3.4.1** —— tag 不可复用（v3.4.0 的
产物里没有这批修复）。CI 五个 job 全绿，产物 6 个，prerelease 发布。

release notes 手工撰写（`--notes-file`），按「收藏 / 歌单 / 修复」分块。

**这一版顺带确认的一件事：** `gh release view` 又返回过一次 `release not found`，
隔几秒 `gh release list` 就能正常列出同一个 tag。GitHub API 的瞬时抖动，
判断发布是否成功以 `gh release list` 为准，不要因为一次 view 失败就重发。

---

## 18. 云端收藏 524 的真正原因：登录时伪造的 PC 客户端身份 cookie（2026-10-24）

### 结论

`code 524 当前环境异常，已取消喜欢` 的原因是**本项目自己装的假 PC 客户端
cookie**：

```python
# src/auth/login.py
CLIENT_COOKIES = {"os": "pc", "appver": "8.9.70", "channel": "netease"}
```

这三个 cookie 让会话"自称"是官方 PC 客户端，但服务器并没有把它发给这个
客户端。网易云的风控看到这种身份不符的会话，就拒绝把歌加进"我喜欢的音乐"。

**把它们去掉，524 就消失了。**

### 怎么测出来的（这一步绕了很多弯路）

一开始的排查全部指向"服务端对某些歌做了限制"：换 host、换 os/appver 请求头、
带 csrf_token、换 `alg`、换 `/api/radio/like` 路由、复刻完整的 weapi 加密，
全部无效。而且 524 有明显的**连续 id 段**特征：

```
3440655476 -> 200
3440655477 -> 200
3440655478 -> 524
3440655479 -> 524
3440655480 -> 524
```

看起来像"这批歌被服务器拉黑了"。**但这个结论是错的。**

关键在于**测法有污染**：一旦某首歌被 like 成功过一次，之后再对同一首歌 like
就是幂等的，永远返回 200 —— 所以"后来全好了"根本不是"限制解除"，而是
"那首歌已经在收藏列表里了"。

正确的测法必须是：**每个变体用一首从没被 like 过、已知会 524 的歌**，
测完立刻 unlike 还原。用这个测法重跑，cookie 变体的差异就出来了：

```
完整 cookie 集（现状）      -> 524, 524, 524, 524, 524, 524, 524, 524
去掉 os                      -> 200
去掉 appver                  -> 200
去掉 channel                 -> 524
去掉 os+appver+channel       -> 200
去掉 NMTID                   -> 524
去掉 _ntes_nuid              -> 524
去掉反爬三件套                -> 524
只留 MUSIC_U + __csrf        -> 200
```

`os` 和 `appver` 就是元凶。最后做了**同歌 A/B 反复对照**确认（每轮先确保
那首歌没被收藏，再 full/thin 各测一次）：8 首全部 full=524、thin=200，
8/8 一致。

### 修法

- `CLIENT_COOKIES` 清空（保留常量并写清原因，避免以后有人又加回去）
- `apply_cookie_string()` 在读入时丢弃 `os`/`appver`/`channel`
  （旧版本存下来的 cookie 里还有它们）
- `_cookie_string()` 写回时不再带上它们

### 验证

- 通过**应用自己的代码路径**（`LoginManager` → `NeteaseAPI` → `set_song_like`）
  实测：那首一直失败的歌现在 `set_song_like` 返回 `ok`，并且真的出现在云端
  收藏列表里；测完 unlike 还原，账号前后一致
- 其余端点在两种 cookie 集下**完全一致**（账号、收藏 id、歌单列表、歌曲
  详情、搜索、歌单详情、歌词、播放链接全部 code 200 且返回相同数据）
- **二维码登录不受影响**：去掉 cookie 后 unikey 正常拿到（code 200），
  plain 和 eapi 两条轮询通道都正常返回 801「等待扫码」

### 官方 App 的逆向（顺带）

`~/Documents/temp/网易云音乐.app`（3.1.9，Cef + 原生）用 IDA 9.5 headless
分析：

- 二进制里**没有** eapi 用的盐值 `36cd479b6b5`，但**有** weapi 的 IV
  `0102030405060708` —— 说明官方客户端这条链路走的是 weapi
- 官方客户端访问的域名里有 `interfacepc.music.163.com`（PC 专用），
  本项目原来只用 `interface` / `interface3`
- 所有 API 路径都是加密存放的（`resources.pack` 是加密包），明文字符串里
  只有 8 个 `/api/` 开头的

不过这些都没有直接用上 —— 真正的原因是自家 cookie，IDA 这一趟确认了
"不是客户端协议版本不对"这个方向。

### 教训

**测写接口时，每首歌只能测一次。** like 是幂等的，一旦成功，后续所有
"像失败"的结论都会被污染。测试脚本必须记录哪些 id 被碰过，并用一首
全新的歌去测下一个变体。

---

## 19. v3.4.2 发布（2026-10-24）

524 的真正原因找到并修好了（见第 18 节）。这一版只改了一处根因：
登录管理器不再伪造 PC 客户端身份 cookie。

CI 五个 job 全绿，产物 6 个，prerelease 发布。

**发布后账号状态核对：** 调试期间我一共往账号里加了 14 首（探针歌 + 之前
误删的 `3440655478`）。全部清掉后，「我喜欢的音乐」回到 **202 首**，
与 2026-10-23 会话开始前用 `at` 时间戳判定的原始集合完全一致
（`session leftovers: []`，ids 端点也是 202）。

---

## 20. v3.4.3 缓存失效（2026-10-24）

用户反馈：**收藏了新歌，歌单内容不刷新**。

### 根因

缓存本身没坏（它的作用是别把服务器打爆），坏的是**写操作不失效缓存**。
一共 7 层缓存，写操作一次都没碰过它们：

| 层 | TTL | 存什么 | 写操作后失效？ |
|---|---|---|---|
| `_response_cache`（内存） | 60s | 每个 API 响应 | ❌ |
| `_playlist_cache`（内存） | 300s | `get_playlist_info` —— **整个歌单对象，含歌曲列表** | ❌ |
| disk `meta` `song:*` | 7d | 歌曲元数据 | ✅ 内容不变 |
| disk `meta` `playlist:*` | 7d | 歌单名称/封面 | ❌ 改名后旧名 |
| disk `playlist` `tracks:*` | 10min | 歌单歌曲列表 | ❌ |
| disk `playlist` `userplaylists:*` | 10min | 账号歌单列表（含曲目数） | ❌ |
| disk `lyric` | 30d | 歌词 | ✅ 内容不变 |

具体到用户的场景：点红心 → `set_song_like`（写，不走缓存）→
`get_liked_song_ids` 命中 60 秒响应缓存 → 「我喜欢的音乐」不显示新歌。
打开歌单时更糟：300 秒内存缓存里存的是**整个歌单对象**（含歌曲列表），
所以哪怕磁盘上 10 分钟的列表过期了，内存里那份 5 分钟前的快照还在，
旧列表又被端上来。

### 改法

**作用域（scope）**：每个缓存条目记住它**依赖什么**，这个依赖从请求本身
推导（`liked:<uid>` / `userplaylists:<uid>` / `playlist:<pid>`），不靠调用方
传参 —— 调用方不可能忘记传。

**失效**：`invalidate_liked()` / `invalidate_playlist()` / 
`invalidate_user_playlists()` 精确丢掉被写操作改坏的那部分。
所有写接口接上了：

| 写操作 | 失效什么 |
|---|---|
| 红心 / 取消红心 | liked + 「我喜欢的音乐」歌单 + 账号歌单列表 |
| 新建歌单 | 账号歌单列表 |
| 改名 / 改封面 | 该歌单 + 账号歌单列表 |
| 删除歌单 | 该歌单 + 账号歌单列表 |
| 加歌 / 删歌 | 该歌单（含内存快照） |
| 订阅 / 退订 | 该歌单 + 账号歌单列表 |

**内存缓存存整个歌单对象**这件事本身是坑：`get_playlist_info` 把
`tracks` 一起存了 300 秒。改成 `_fetch_playlist_detail`（只问服务器）
与 `get_playlist_info` / `get_playlist_songs`（各自缓存）分开，
歌曲列表不再从元数据缓存里读 —— 否则会把旧列表盖上**新**的时间戳，
让陈旧内容再活一个 TTL。

**手动刷新**：歌单列表标题右边加了一个刷新按钮，重新读当前列表，
跳过所有缓存。另外红心成功后立刻刷新屏幕上的列表（`liked_dirty`）。

### 验证

- **真实接口**（自己的账号）：点红心 → id 列表和「我喜欢的音乐」的
  歌曲列表**立刻**都出现新歌；测完还原，账号前后完全一致（204 → 204）
- **负向测试**：把修复在临时副本上拆掉，18 个新测试里 **11 个失败**
  —— 说明测试真的咬得住
- 全量：**585 passed, 6 skipped**，ruff 干净，`node -c` 干净
- **浏览器实测**（真实 index.html + stub 掉 pywebview 桥）：
  - 收藏后 → `set_favorite` 然后 `get_liked_tracks(true)`
  - 刷新按钮（歌单列表页）→ `get_playlists(true)`
  - 刷新按钮（我喜欢的音乐页）→ `get_liked_tracks(true)`
  - 刷新按钮（打开某个歌单）→ `get_playlist_tracks("42", true)`

### 发布

CI 五个 job 全绿（lint+tests / macOS arm64 / macOS x64 / Windows x64 /
Publish release），产物 6 个，prerelease 发布。

release notes 手工撰写（`--notes-file`），两块：修复 + 其它。

### 顺带清掉的一个坑

调试时我往真实 `src/gui/assets/index.html` 注入过浏览器测试用的 stub，
`git checkout` 把刷新按钮一起revert了，后来手动补回。**教训**：
浏览器测试的桩只放 scratch 目录的副本里，不要碰仓库里的真文件。

## 21. 收藏/退订失败：illegal request!（2026-10-25）

### 现象

收藏和**退订**歌单失败，提示「收藏失败：illegal request!」。退订别人的
歌单必现。仓库里搜不到 `illegal request!` 这个字符串 —— 是服务器返回的。

### 两个原因叠在一起

**原因一：路由形状错了。** 老代码一个路由走两个方向：

```python
# 改之前
PLAYLIST_SUBSCRIBE_ENDPOINT = "/api/playlist/subscribe"
payload = {"id": pid, "t": 1 if subscribe else 2}
```

实测（自己的账号，真歌单）：

| 形状 | 答案 |
|---|---|
| `/api/playlist/subscribe` + `t=1` | 200 |
| `/api/playlist/subscribe` + `t=2` | 403 illegal request! |
| `/api/playlist/unsubscribe` | 200 |

参考实现（`module/playlist_subscribe.js`）也是**按方向选路由**的：
`const path = query.t == 1 ? 'subscribe' : 'unsubscribe'`，payload 只有
`{id}`，没有 `t`。方向在路由里，不在参数里。

**原因二：写接口被风控门控。** 光把路由改对还不够 —— 同一个
`/api/playlist/unsubscribe`，不带身份还是 403。带 `os=pc` 就过了。

### 门控矩阵（2026-10-25 实测，每个都是真实请求）

| 路由 | 无身份 | 只带 os | os+appver+channel |
|---|---|---|---|
| `/api/playlist/subscribe` | **403** | 404（过了门） | 404 |
| `/api/playlist/unsubscribe` | **403** | 404（过了门） | 404 |
| `/api/playlist/update/name` | **403** | 404（过了门） | 404 |
| `/api/playlist/create` | **403** | 200 | 200 |
| `/api/batch`（内层 rename） | **内层 403** | 内层 404 | 内层 404 |
| `/api/playlist/remove` | 200 | 200 | — |
| `/api/playlist/manipulate/tracks` | 404 | **-462 风控** | 404 |
| `/api/playlist/cover/update` | 400 | 400 | 400 |

三条结论：

1. **门控是按路由的**，不是所有写接口都要身份。
2. **只有 `os` 能开门**：`appver` 单独带还是 403。
3. **身份要写完整**：`os` 单独带在 `manipulate/tracks` 上得到
   `-462 检测到您的网络环境存在风险`，什么都不带反而正常
   （404 = 过了门，只是歌单不存在）。

第 3 条后来在真歌单上又测了一遍（探针 20），结果更清楚：

| `manipulate/tracks`（真歌单） | 答案 |
|---|---|
| 只带 `os` | **-462 风控** |
| os+appver+channel | 200 |
| 完全不带身份 | 200 |

为什么？本项目的 eapi **header** 里带的是 `os=pc` **和**
`appver=8.9.70`。cookie 只写 `os` 就是在说「我是 pc 客户端，但我不说
版本」—— 和 header 对不上，看起来像伪造了一半的身份，风控就拦了。
写完整（和 header 说同一个客户端）就没事。

**这跟官方客户端的做法是同一回事**：它把整个 eapi header 当 cookie 发
（`createHeaderCookie(header)`）。本项目取 header 里和身份有关的那几项。

所以身份**只发给被门控的那几条路由**，而且**要写完整**。

### 官方客户端是怎么做的

`~/Documents/temp/NeteaseMusic.app`（3.1.9，Cef）的逆向报告
（`~/Documents/temp/Netease/API.md`）给出的答案和实测一致：

- 官方客户端**把整个 eapi header 当 cookie 发**
  （`createHeaderCookie(header)`），header 里就有 `os` / `appver` /
  `osver` / `channel` / `deviceId` / `requestId` / `__csrf`
- 写操作走 **weapi**，需要 `__csrf` 和登录 `MUSIC_U`
- eapi body 顶层强制追加 `os="OSX"` / `verifyId=1` / `deviceId`

参考实现（NeteaseMusic-API）也是同一套：`createHeaderCookie(header)` 把
header 逐字段拼成 cookie。本项目只取其中**能开门的最小那块**。

### /api/batch 的外层 200 是个谎

`/api/batch` 的外层 `code` **永远是 200**，里面的路由成没成都一样。
所以老代码的改名一直是坏的，只是没人发现：

```
outer code=200  inner code=403  inner msg=illegal request!
```

界面报「改名成功」，服务器上歌单名字没变。

### 改法

**身份按路由决定**，不靠每个调用点记得传：

```python
# src/core/api.py
IDENTITY_REQUIRED_ROUTES: frozenset[str] = frozenset({
    PLAYLIST_CREATE_ENDPOINT,
    PLAYLIST_UPDATE_ENDPOINT,
    PLAYLIST_SUBSCRIBE_ENDPOINT,
    PLAYLIST_UNSUBSCRIBE_ENDPOINT,
    "/api/batch",
})
```

`_eapi_once()` 里查这个集合决定要不要加 cookie。这样**新写方法不可能
忘记带身份**，也**不可能给不该带的路由乱带**。

身份写完整（`os` / `appver` / `channel`），和 eapi header 说同一个
客户端；而且**只在这一个请求上带**（`requests` 的 `cookies=` 参数，
合并进请求头但不写回 session jar）：

- 第 18 节说「session 里带 os+appver，like 接口会回 524」—— 那是
  **session jar** 的问题。现在身份是 per-request 的，like 路由不在集合
  里，永远不带身份，所以 524 的修复完好
- 登录时读进来的旧 cookie 里的 `os`/`appver`/`channel` 依然被丢掉
  （`apply_cookie_string()`），session jar 一直是干净的

**退订走自己的路由**，payload 只有 id，没有 `t`：

```python
if subscribe:
    endpoint = PLAYLIST_SUBSCRIBE_ENDPOINT
else:
    endpoint = PLAYLIST_UNSUBSCRIBE_ENDPOINT
payload = {"id": playlist_id}
```

**batch 看内层结果**：`_batch_result()` 把内层第一个失败挑出来当答案，
这样改名失败会真的报出来。

**文案分开**：退订失败不再显示「收藏失败」。i18n 补
`player.unsubscribe_failed`（中英各一份）。

### 验证

**真实账号闭环**（`8425278693`，别人创建的歌单，正是用户的操作），
身份带全套：

```
S1  订阅前:      subscribed
S2  订阅:        200（探针 17 用只带 os 也 200）
S3  订阅后:      subscribed
S4  退订:        code=200          ← 用户的那个操作
S5  退订后:      absent            ← 状态真的翻了
S6  再订阅:      （撞上 405 限流，见下）
S7  最终:        subscribed         ← 账号恢复原状
```

**账号最终状态没变**：`8425278693` 回到 subscribed（探针开始前就是
subscribed），收藏列表 183 → 184 → 183 没多没少，歌单总数 19 没变，
探针建的临时歌单已删干净。

**batch 内层**：真实歌单上实测 `outer 200 / inner 200`（带身份），
`outer 200 / inner 403`（不带身份）。

**create**：不带身份 403，带身份 200。

**like 没被带坏**：写操作带身份之后，like 路由（不带身份）仍然是 200，
而且那首「524 组」的歌**真的进了收藏列表**（183 → 184），unlike 之后
又真的出去了（184 → 183）。这是最尖的一次测试 —— 第 18 节那批歌就是
会 524 的。

**风险控制没被踩到**：真歌单上 `manipulate/tracks` 带全套身份 200，
不带身份 200，带半个身份 -462。所以那个路由不在集合里。

### 顺带发现的另一个坏：写接口的限流

探针 9 退订了 `8425278693` 之后，恢复一直撞 405
（`操作过于频繁，请稍后再试`），那个歌单在账号上少了将近一天。
写接口的 405 比读接口频繁得多 —— 探针间隔从 40 秒放到 80 秒才稳，
探针 22 打十几个写请求之后更是连着 405，退订成功之后**补订阅的那一步
差点没做上**（探针的退避最多到 450 秒，不够）。

**教训**：测写接口要留足退避，并且**每个探针都要能把账号还原回去**，
哪怕是靠另一个脚本兜底。

### 教训

- **`/api/batch` 的外层 code 不能信**。改批量接口时先看内层。
- **风控门控是按路由的**。给不需要身份的接口乱加身份，可能把
  「正常」变成「-462 风控」——比不加更糟。
- **测写接口要考虑幂等**：like 过一次的歌再 like 永远 200（第 18 节）。
  测完要还原。
- **身份 cookie 要和 eapi header 说同一个客户端**，不能只写一半。
  半截身份在 `manipulate/tracks` 上直接吃 -462。
- **写接口的限流比读接口狠**。连打十几个写请求就会被限流到 405，
  探针的退避要留够，而且必须留一条「把账号还原回去」的路。

## 22. 客户端身份与写请求节奏

### 起因

第 21 节修好了「收藏/退订报 illegal request!」，但 2026-10-25 下午
排查 405 的时候把用户的账号打进了风控：登录态失效、公网不可见、所有
设备被踢下线。

**先说清楚结论：405 不是身份形状不对，是打的次数太多。**

证据在同一批 `/api/batch` 内层路由、同一个身份、同一时刻：

```
batch rename   → outer 200  inner 200
batch desc     → outer 200  inner 405   ← 只有它被限流
batch privacy  → outer 200  inner 200
```

身份错了三个都得过不去。按路由计数才对 —— 探针打 `subscribe` 的次数
远多于 `unsubscribe`，所以 `subscribe` 405 而 `unsubscribe` 200。

**所以「把请求伪装得更像」不是防封的关键，节奏才是。** 身份该修还是修
（自相矛盾的身份是不必要的风险），但真正保命的是写请求别连发。

### 身份：按官方客户端改

用 IDA Professional 9.5 反编译官方客户端（`网易云音乐.app`
`Contents/MacOS/NeteaseMusic`），核对了报告里写的几处。地址与伪代码：

| 函数 | 地址 | 结论 |
|---|---|---|
| `+[YYYSystemInfoHelper systemInfo]` | `0x10018EC7C` | header 字典只有 7 个键 |
| `+[YYYSystemInfoHelper getUserAgent]` | `0x10018EE20` | UA 格式 |
| `+[CloudMusicCoSDK internalGenerateSerial:jsonDict:type:]` | `0x1006A00B0` | body 顶层追加三个字段 |
| `+[YYYRequestSecureHelper _secureParamStringWithURI:params:]` | `0x1001ACD20` | requestId 加在哪 |

**header 字典**（`systemInfo`）：`deviceId` / `osver` / `appver` /
`buildver` / `mobilename` / `os` / `brand`，其中 `os="osx"`、
`brand="Apple"` 是硬编码常量。

**body 顶层**（`internalGenerateSerial`）强制追加三个字段：
`os="OSX"`（大写，和 header 里的 `osx` 不是一回事）、
`verifyId=1`（NSNumber）、`deviceId`（CoSDK 的，和 header 里那个
**不是同一个值**，报告特别警告别混用）。

**requestId**：报告 §6.2 漏了它。反编译显示它是在
`_secureParamStringWithURI` 里加到 `systemInfo` 的**副本**上，所以最终
header 是 8 个键。值是每次请求新生成的 UUID。

**UA**：`... Chrome/120.0.0.0 Safari/537.36 NeteaseMusicDesktop/%@`，
参数是 `appver.buildver`。系统版本和 Chrome 版本在官方客户端里也是
硬编码的，跟真实机器无关。

**改之前的样子**：`os=pc` 配 `appver=8.9.70` —— **8.9.70 是安卓客户端
的版本号**，一个自称 Windows PC 的请求带着安卓发行号。它没炸（网易云
收下了），但那是个白送的矛盾。现在换成官方桌面客户端的身份：
`os=osx` / `appver=3.1.9` / `buildver=3364` / `brand=Apple`，
`mobilename` 读 `hw.model`（`Mac14,7`），UA 结尾同步。

**cookie 和 body header 同源**：`build_client_identity(header)` 直接从
那份 header 生成，所以两个地方不可能对不上。以前 cookie 是手写的
三个字段常量，跟 header 各写各的。

### 节奏：写请求串行 + 405 自动退避

`WRITE_ROUTES` 列出会改账号的路由（`/api/song/like`、`/api/playlist/*`
的写接口、`/api/batch` 等）。注意 `/api/song/like/get` 是**读**，不在
里面 —— 搞错了会让每次读收藏列表都排在写队列后面。

- **写请求排队**：`_write_lock` 保证同一时刻只有一个写在飞。第二个人
  的写请求排队等着，连退避等待也在队列里。
- **写请求之间有间隔**：`WRITE_MIN_INTERVAL`（0.4 秒）+ 抖动。不做成
  几秒级，因为写操作是用户点的，等太久体验就差了。
- **405 自动退避重试**：`RATE_LIMIT_BACKOFF` 是 3 → 8 → 15 → 30 → 60
  秒的阶梯，每挨一次拒绝对应一级，最多试 6 次。挨完就放弃，把 405
  原样返回给调用方。
- **退避是共享的**：一次 405 抬起的冷却对所有写请求生效，所以一个路由
  被拒了，其它路由也会慢下来。
- **读请求不受影响**：读照常走自己的节流（0.15 秒 + 抖动），不会被写
  的冷却挡住。读被限流了也只在自己这条路上退避，不牵连写。

### 验证

全部离线，没有碰任何账号：

- `tests/test_request_pacing.py`（新）：写请求不重叠（用假 session
  统计在飞数量）、读请求不被写的冷却挡住、405 会重试、退避阶梯逐级
  变长、共享冷却生效、阶梯走完会放弃、`403 illegal request!` 不被误判
  成限流、身份 cookie 仍与 header 一致。
- `tests/test_crypto.py`：header 的字段集、`os` 大小写两处不同、两个
  deviceId 不是同一个值、requestId 每次都新。
- `tests/test_playlist_write_routes.py`：身份 cookie 与 header 同源、
  身份不自相矛盾、身份按路由决定、session jar 保持干净。

`647 passed, 6 skipped`，Ruff 干净。

**测试自己也要验**：光看测试全绿不算数，得确认测试真的能抓住回归。
用「改坏代码，看测试会不会红」的方式逐个试过：

| 改坏的地方 | 被谁抓住 |
|---|---|
| 写请求不拿锁（会重叠） | `test_two_writes_never_overlap` |
| 405 不抬冷却 | `test_a_rate_limited_write_is_retried_after_a_wait` |
| 写请求的间隔没了 | `test_writes_are_spaced_out` |
| 冷却不起作用 | `test_the_next_write_waits_for_the_cooldown` |
| 读请求也抬写冷却 | `test_a_read_does_not_raise_the_write_cooldown` |
| 把 403 当成限流 | `test_another_refusal_is_not_a_rate_limit` |
| 写请求无限重试 | `test_a_refusal_is_not_retried_forever` |
| 任何 code 都当限流 | 5 个测试 |
| `appver` 换回安卓号 | `test_the_identity_does_not_contradict_itself` |
| `os` 换回 pc | 4 个测试 |
| body 的 `os` 变小写 | 2 个测试 |
| 少掉 `verifyId` | `test_the_header_and_the_body_state_the_same_client` |
| 两个 deviceId 变成一个 | `test_the_two_device_ids_are_different` |
| 丢掉 `brand` | `test_client_header_defaults_and_overrides` |

备份功能那边也照样试过：去掉「没决定就不写」的闸门、去掉「已有的收藏
不重复加」、去掉「别人建的歌单跳过」、去掉同名冲突检测、去掉分批 ——
五处全被测试抓住。

**第一版的节流测试是废的**：它只断言「等过」，而通用节流（每请求
0.15 秒）自己就满足了这个断言，所以把写队列整个拆掉测试还是绿的。
现在的测试断言的是**具体的那次等待**（退避阶梯的哪一级、写间隔、
共享冷却），并且把通用节流也 stub 掉，逼着等待只能来自被测的那段
代码。

教训：**测试绿了不代表它在测东西。** 改坏一次看看它会不会红。

### 教训

- **探针打的是真账号，代价是真的。** 这次把账号打进了风控，所有设备
  被踢下线。以后测写接口只用假 session，真实账号只留给用户自己手动
  验。
- **先读完逆向文档再设计探针。** 报告 §5.4/§6.2 早写清楚了 body 顶层
  追加三个字段这件事，我先探了三个小时才发现。
- **报告也会有不准确的地方**，用 IDA 核一遍比信报告快。§6.2 漏了
  requestId 就是这么发现的。
- **「同一个错误码」不一定同一个原因。** 405 有两种来源：打太快，和
  身份不对。分清它们靠的是「同一批请求里只有一路被拒」这个细节。
- **退避要留够，而且必须留一条「把账号还原回去」的路。** 探针 9 退订了
  用户的歌单，恢复脚本撞 405 差点没还原回去。


## 23. 歌词自动滚动：居中、手动接管、空闲回弹（2026-10-25）

### 原来的毛病

`app.js` 里旧的做法是这样：

```js
['wheel', 'touchstart', 'mousedown'].forEach((name) => {
    lyricsBox.addEventListener(name, () => {
        player.autoScroll = false;
        player.lastScrollAt = Date.now();
    });
});
lyricsBox.addEventListener('scroll', () => {
    if (!player.autoScroll && Date.now() - player.lastScrollAt > 4000) {
        player.autoScroll = true;
    }
});
```

空闲判断写在 `scroll` 回调里。`scroll` 事件只在**列表正在动**的时候触发，用户
停手之后就不会再有事件，那句 `Date.now() - player.lastScrollAt > 4000` 永远得不到
重新求值 —— 所以「自动回弹」在旧代码里实际上是失效的：手动滚走之后，歌词再也回
不到正在唱的那一行。`player.autoScroll` 也就此变成一个只能被置 false 的单向开关。

另外旧代码绑的是 `mousedown`：在歌词面板里点一下鼠标（哪怕只是想拖选一段歌词）
也会把自动跟随关掉。

### 改法

把「谁在驱动列表」这件事变成显式的状态机，每个歌词列表一份：

| 字段 | 意思 |
|------|------|
| `following` | 列表是否跟着歌曲走 |
| `idleTimer` | 待执行的「回到正在播放的那一行」定时器 |
| `autoScrollUntil` | 这段时间内的 `scroll` 事件是面板自己造成的 |
| `refocus` | 把正在播放的那一行放回中间 |

- **接管**：`wheel` / `touchmove` / 用户造成的 `scroll` → `following = false`，
  同时挂一个 `setTimeout`。
- **回弹**：定时器到期 → `following = true` → 调用 `refocus()` 重新定位。**这个
  定时器是回弹唯一的驱动力**，不依赖任何 `scroll` 事件，所以用户停手之后照样
  会回弹。
- **不误判**：面板自己滚动前先 `markLyricsAutoScroll(box)`，记一个 120 ms 的
  窗口，窗口内的 `scroll` 事件不算用户操作。
- **动画让位**：`smoothScrollTo` 的每一步都检查 `following`，用户中途接手，正在
  跑的滑动立刻停。
- **重建后复位**：歌词重新渲染（`renderLyricLines` / `initMobileLyricsRenderer`）
  会清掉旧的 DOM，滚动位置随之消失，所以这时要 `resetLyricsList(box)` 让列表
  重新跟随歌曲。

两个歌词面板（播放器旁边的 `lyrics-scroll` 和窄窗口下全屏的 `npm-lyrics`）各
有一份独立状态，互不干扰。

### 设置项

`playback.lyrics_scroll_idle_seconds`，单位秒，默认 4，取值 1–30。走的是现成的
链路：`Settings` → `GuiBridge.get_settings()` → `state.settings` → 设置面板
→ `update_settings('playback', ...)`，没有另起一套。

| 位置 | 内容 |
|------|------|
| `src/config/settings.py` | `PlaybackSettings.lyrics_scroll_idle_seconds`，`_normalize()` 里夹到 1–30 |
| `src/gui/bridge.py` | `get_settings()` 带上它，`_clean_playback()` 放行它 |
| `src/gui/assets/app.js` | `player.lyricsScrollIdleSeconds` 运行时值、`lyricsIdleMs()`、设置面板的滑块 |
| `src/gui/assets/index.html` | 设置 → 播放 → 歌词滚动 → 回弹等待 |
| `src/i18n/zh_cn.json` / `en_us.json` | `settings.lyrics_scroll` / `_idle` / `_idle_hint` |

界面上是 1–30 秒的滑块，旁边显示当前秒数；改完立刻生效（正在等待回弹的列表会
按新的间隔重新计时），保存后写进 `settings.yaml`。

### 验证

- `node scripts/check-lyrics-scroll.mjs` —— 15 项全过。这个脚本用假时钟加载
  真的 `app.js`，把「用户滚动 → 接管 → 定时器回弹」整条路走一遍。
- **反向验证**（把实现改坏，看断言会不会红），6 处全被抓住：

  | 改坏的实现 | 被哪条抓住 |
  |------|-----------|
  | 回弹改回由 `scroll` 事件驱动 | the panel returns to the playing line on its own |
  | 用户滚动后歌曲仍然把列表拉回去 | the song does not pull the panel back while the user reads |
  | 认不出面板自己的滚动 | the panel's own scroll is not read as a takeover |
  | 空闲间隔写死成 4 秒 | the configured delay is used |
  | 改设置不重新计时 | changing the setting re-arms the pending return |
  | 不标记面板自己的滚动 | the panel's own scroll is not read as a takeover |

- `pytest` 659 passed, 6 skipped（新增 `tests/test_lyrics_layout.py` 7 条、
  `tests/test_settings.py` 3 条、`tests/test_bridge.py` 2 条）。
- `ruff check .` All checks passed；`python3 main.py --self-test` result: OK。

### 没做的事

- **没有动 `src/gui/assets/desktop-lyrics.js`**：那是独立的桌面歌词浮窗，没有
  自己的滚动状态机（`grep -n "scroll\|autoScroll\|lastScrollAt\|4000"` 只命中
  一句说明文字），改它没有意义。
- **没有加「0 = 永不回弹」**：回弹是这次需求的核心，滑块下限取 1 秒。
- **`npm-lyrics` 的回弹只在窄窗口下生效**：全屏播放视图只在移动端布局出现，
  桌面端那个容器是空的。

## 24. 歌手主页与关注（2026-10-26）

### 顺手修掉的一个旧 bug

歌手页一直显示「热门单曲 0 首」。原因不在前端，在接口形状：
`/api/v1/artist/{id}` 的返回是

```
{ "artist": {...}, "hotSongs": [...50], "code": 200, "more": true }
```

`hotSongs` 是 `artist` 的**兄弟节点**，不是它的字段。旧代码读的是
`artist.get("hotSongs")`，永远拿到空列表 —— 不报错，只是什么都没有。
`get_artist_detail()` 现在把歌曲折回 `artist` 里再返回，调用方不用再关心这个
分层。

### 新增的接口（全部 2026-10-26 实测）

| 用途 | 路由 | 要点 |
|------|------|------|
| 歌手自己的全部歌曲 | `/api/v1/artist/songs` | `id`/`limit`/`offset`/`total=true`，返回 `total` + `more`；周杰伦 total=580 |
| 歌手专辑 | `/api/artist/albums/<id>` | 路径式；扁平的 `/api/artist/album` 恒返回 `400 参数错误` |
| 关注状态 | `/api/artist/follow/count/get` | `isFollow` / `fansCnt` / `followDayCnt` |
| 关注 / 取关 | `/api/artist/sub`、`/api/artist/unsub` | 两个方向是**两条路由**，不是 `t` 字段 |
| 已关注歌手 | `/api/artist/sublist` | `data` / `count` / `hasMore`；未登录返回 `code 301` |

### 两个容易踩的点

**参数名是 `artistId`，不是 `id`。** 传 `id` 得到的是 `400 参数错误`，看起来像请求
格式坏了，实际上只是字段名不对。匿名探测时 `artistId` 会得到 `301 未登录` ——
这才说明路由和参数都对，只差登录态。

**`/api/v1/artist/songs` 的歌曲字段名跟别处不一样。** 歌单和搜索接口用
`ar` / `al` / `dt`，这个接口用 `artists` / `album` / `duration`。所以
`_track_payload()` 和新加的 `Controller._track()` 都同时认两种拼法，否则歌手页
的每一行都会是「未知歌手」。

### 写请求没有自动验证

关注/取关是**写操作**。之前用真实账号跑自动写探测，把账号打进了风控状态（第 22
节），所以这次的规矩是：写路由只做匿名探测确认「路由存在、参数名正确」，真正的
关注/取关由人手动点一次确认。单元测试用假的传输层覆盖成功、限流、未登录、异常
四种返回。

匿名探测结果（不带 MUSIC_U，不可能改动任何数据）：

```
/api/artist/sub    -> code=301 未登录
/api/artist/unsub  -> code=301 未登录
```

### 关注状态实测

拿已关注列表里的歌手和未关注的歌手各验一次，确认按钮不会永远显示「关注」：

```
win7mus            follow_state=True   artist_page.followed=True    fans=279
封茗囧菌            follow_state=True   artist_page.followed=True    fans=2599437
周杰伦（未关注）     follow_state=False  artist_page.followed=False   fans=19139626
```

## 26. 卸掉 Pillow：安装包 38 MB → 26 MB（2026-10-26）

### 起因

`requirements.txt` 里 `qrcode[pil]` 的 `[pil]` 把 Pillow 拖进了运行时依赖。
Pillow 自己不说，它还带进来一堆 dylib（libavif / libbrotli* / libharfbuzz /
libjpeg / libpng / libwebp* / libfreetype ...）。PIL 在运行时只干三件事：

| 位置 | 用途 |
|------|------|
| `src/auth/login.py` `get_qrcode_image()` | 把登录二维码 URL 画成 PNG |
| `src/config/settings.py` `_write_background()` | 壁纸缩到 ≤3840 px 存成 JPEG |
| `src/core/mediaserver.py` `scaled_background()` | 壁纸再缩到 ≤1920 px 给 WebView |

### 改法

- **二维码：自己写 PNG。** `qrcode` 的 `QRCode.get_matrix()` 直接给布尔矩阵，
  `src/core/png.py` 用 `zlib` + `struct` 拼 IHDR/IDAT/IEND 输出 8-bit 灰度 PNG
  （约 90 行，纯标准库）。`get_qrcode_image()` 的返回类型、`data:image/png;base64,`
  这条契约、前端 `<img>` 一行都没动。每个模块给同样的像素数（不再像以前那样
  LANCZOS 缩到 256），扫码反而更清楚。
- **壁纸：交给系统自带的工具。** 新增 `src/core/imaging.py`：
  - macOS → `/usr/bin/sips`（`-z` 精确重采样 + `-s format jpeg`）；
  - Windows → Windows PowerShell 5.1 + `System.Drawing`（脚本写临时 .ps1 再 `-File`
    跑，避开任意路径的引号地狱）；
  - 都没有 / 工具失败 → `downscale_to_jpeg()` 返回 False，调用方沿用原来的降级：
    存原文件、`scaled_background` 返回 None（`/bg` 直接发原图）。
  **注意 `sips -Z` 会把小图放大**（800x600 会被撑到 1920x1440），所以尺寸先在
  `target_size()` 里算好，只传 `-z`，且只缩不放。
- `requirements.txt`：`qrcode[pil]` → `qrcode`。`pillow` 留在 requirements-dev
  （`scripts/make_icon.py` 和壁纸测试的 fixture 要用），它不进包。
- `main.spec`：hiddenimports 去掉 `PIL` / `PIL.Image` / `qrcode.image.pil`，
  并把 `PIL`、`qrcode.image.pil`、`qrcode.image.styles.moduledrawers.pil` 等写进
  `excludes`。**这一步是必须的**：`qrcode/image/styles/moduledrawers/__init__.py`
  在 try/except 里 import 了 `.pil`，PyInstaller 静态分析照样会收进去；光把 Pillow
  从环境里卸掉不够。
- `main.py --self-test`：qrcode 那一项改成真的画一张 PNG（不再只是 `import qrcode`），
  并新增 `image scaling` 一项——冻结包里实际跑一次平台缩放，macOS runner 验 sips、
  Windows runner 验 PowerShell，两边各自证明。

### 验证

- `du -sh dist/SkycMedia.app`：**38 MB → 26 MB**（−12 MB，−32%）。
  包里 `find -iname "*PIL*"` 为空；libjpeg/libwebp/libavif/libfreetype 也都不在了。
- 体积是在 **venv 里装着 pillow** 的情况下量出来的（CI 就是这条路径：requirements-dev
  装了 pillow 再打包），说明 main.spec 的 excludes 真拦住了，不是靠卸包凑出来的。
- 冻结产物 `--self-test`：`qrcode: 288B png, no imaging library`、
  `image scaling: 5155B jpeg`，`result: OK`。
- 新二维码不是"看着像"：用 macOS CoreImage 的 `CIDetectorTypeQRCode` 解回来，
  拿到的正是原 URL（`tests/test_qrcode_image.py::test_the_qr_code_decodes_back_to_the_url`）。
- `pytest -q` 全绿（含新增 `tests/test_qrcode_image.py`、`tests/test_imaging.py`、
  `tests/test_runtime_deps.py`）；把 pillow 从 venv 卸掉后再跑一遍，同样全绿。

### 没做的 / 需要知道的

- **libcrypto.3.dylib 4.6 MB + libssl.3.dylib 848 KB 还在包里。** 它们不是 Pillow
  独有的：`requests` → `urllib3` → `ssl` 这条链要 `_ssl` 扩展，`_ssl` 就链着 OpenSSL。
  除非把 HTTPS 换成别的实现，这部分动不了。（`main.spec` 里对 `cryptography` 的
  exclude 仍然有效——那是 pywebview 可选的 HTTPS server 路径。）
- **Windows 那条 PowerShell 路径本机没法实测**（只有 macOS）。它被设计成失败即降级
  （存原图、壁纸照常显示），并且 `--self-test` 的 `image scaling` 会在 Windows CI
  上真跑一次；但真机上第一次缩放值得手动看一眼。
- **两边认的格式不一样。** macOS 的 sips 本机实测能读 png/jpg/webp/bmp（HEIC 没测）；
  Windows 的 `System.Drawing` 走 GDI+，只认 BMP/GIF/JPEG/PNG/TIFF，WebP/HEIC 壁纸
  会走降级：原文件照原样复制成 `background.jpg`（浏览器按内容嗅探，仍然能显示），
  不吃缩放这层优化。

## 28. 备份补全：剩下的收藏面和云端播放次数（2026-10-27）

`.ncmbk` 升到 3 版，把账号能迁移的东西补齐。

2 版已经有的：账号资料、收藏的歌曲、所有歌单（自己建的 + 订阅的）和歌单里的歌、
关注的歌手、本机的播放次数 / 收藏 / 最近播放。

这次补的是**剩下的收藏面**，之前一节都没有：

| 一节 | 接口 | 备份里的键 |
|------|------|-----------|
| 收藏的专辑 | `/api/album/sublist` | `liked_albums` |
| 订阅的电台 | `/api/djradio/get/subed` | `subscribed_djradios` |
| 收藏的 MV | `/api/cloudvideo/allvideo/sublist` | `liked_mvs` |
| 云端听歌排行 | `/api/v1/play/record` | `play_record` |

都是 eapi 路由，真实账号实测（2026-10-27）：专辑 2 张、电台 3 个、MV 1 个、
听歌排行 100 条；整次导出 4.4 秒，`errors` 为空。歌单 9 个 / 1749 首、
收藏 184 首、关注的歌手 20 位照旧。

### 三个容易踩的地方

- **MV 的 id 和名字不叫 id/name**，是 `vid` 和 `title`。导出时认错键，
  这一节就会变成 0 条还不报错。
- **听歌排行只有前 100 首**。接口只收 `{uid, type}`，没有翻页参数，
  也没有 `more`，100 条就是全部。
- **云端的播放次数只写本地**：键是 `online:<歌曲 id>`（和本机计数器一样），
  导入时两数取大的那个，**不会向网易云报告**。云端本来就有这份数据，
  本地记一份只是为了让「播放次数」换机之后也还在。

### 没做的 / 不在范围内的

- **云盘（自己上传的歌）不在备份里。** `.ncmbk` 是 JSON，带不了音频；
  重新上传属于写操作，也不该由备份导入悄悄做掉。
- **动态、评论、评论点赞不在备份里**，这些内容没法迁到别的账号。
- **导入是写操作**：收藏专辑、订阅电台、收藏 MV 都会真的动账号。
  备份模块只提供方法，由用户在界面里点确认，程序自己不会去碰。

### 测的时候踩的一个坑

实测时先用了错的那个 uid（8425278693），歌单接口返回 `code 200` 但列表是空的，
看着像代码坏了。这个号有 184 首收藏、20 位关注的歌手，但没有歌单；
真正在用的号是 9641982263，9 个歌单都在它下面。**两个号指向同一个人的数据**，
但只有后者能读到歌单。

## 31. 小屏幕的排版，和 Windows 换版本后残留的旧资源（2026-10-27）

两件事，都是在 Windows 上试出来的。

### 窄窗口把左边那一栏顶到上面

原来的 `@media (max-width: 1024px)` 把下载页和播放页的两栏折成一栏，
音源列表（左边那一栏）被顶到内容上面，变成从上到下的纵向排列。
1366×768 配 150% 缩放的机器，逻辑屏只有 911×512，正好落进这个区间，
界面于是看着像坏了：显示不全，播放条也够不着。

两栏自己就放得下（280 + 320 = 600），所以把折行留给手机档（≤720px），
桌面档一直保持两栏。顺带补了三处 `min-width: 0`：顶栏、`.app-main`、
`.view` 都是 flex item，默认的 `min-width: auto` 等于内容宽度；
顶栏内容一宽（用户名 + 按钮 221px），整个 body 就被撑宽，右边的按钮跑出屏幕。

改完在 1280 / 1024 / 911 / 860 / 800 / 721 / 720 / 640 / 560 / 480
十个宽度上量过：scrollWidth 都不超过视口，721px 以上两栏保持，
720px 以下才进手机布局。

### 窗口本身比屏幕还大

`MIN_SIZE = (780, 560)` 是硬下限，而 `_initial_geometry` 写的是
`max(MIN_SIZE[0], min(width, screen * 0.92))` —— 屏幕不够大的时候，
下限反而把窗口撑到屏幕外：911×512 的逻辑屏上，窗口最小 560 高，
直接顶出屏幕，底部播放条被切掉。

改成屏幕说了算：`_fit_to_screen()` 先按屏幕夹，夹完再对下限取下限；
`min_size` 也按屏幕收（`_window_min_size()`）。屏幕实在太小，
窗口下限跟着降到 `FLOOR_SIZE`（360×300）。

### 换版本后 exe 换了，旁边的资源还是旧的

Windows 的包是 onefile：界面打成一个 zip 塞在 exe 里，启动时
`ensure_resources()` 把它解到 exe 旁边的 `_resources/`（WebView2 不能从
onefile 的临时目录读文件）。原来只检查「文件在不在」就复用，
所以换新 exe 之后，旁边那套旧 CSS/JS 还在 —— 新 Python 配旧界面。

现在按**内容摘要**判断：解包时把资源 zip 的 sha256 写进 `_resources/`
里的 `.ncm-resources.digest`，每次启动拿当前 exe 自带的 zip 摘要比对，
不一致就重新解包（整个目录换掉，不是合并）。没有摘要文件的旧安装
（也就是所有老版本）第一次启动会重解一遍。

判据用摘要而不是版本号：版本号要人肉维护，而且同一份源码重新构建一次
就会看起来像「更新了」。

## 40. 桌面歌词卡片宽度：用 px 不用 em

卡片宽度本来写的是 `26em`。em 是相对于元素自身的 font-size 算的，而 JS 会把
用户设定的字号写到卡片的 font-size 上（`content.style.fontSize = s.fontSize +
'px'`）。于是 em 跟着字号一起变：18px 时卡片 468px，28px 时 `min(26em, 100vw
- 40px)` 里的 26em 已经超过视口宽，卡片被夹成视口宽度减边距。

结果就是宽度不恒定了——这正是这次要消除的那个抽动，只不过从「跟着歌词长度
变」变成了「跟着字号变」。

改成固定 `468px`。字号只影响高度，而高度本来就由 JS 测出来动态报给原生
窗口。

**原生浮窗宽度是 600px**，所以卡片左右各留 66px 空。这是原来就有的（胶囊
也是居中的），不算更差。窄视口下 `min(468px, 100vw - 40px)` 仍然兜底。

**顺带把原生窗口的高度上限从 400 提到 600。** 卡片定宽之后长句在 36px 字号
下换行成多行，内容高 381px，400 的上限会把最后一行裁掉。

浏览器实测（600px 视口，即原生浮窗的真实宽度）：18/28/36 三种字号下卡片宽
度恒为 468px，左右各 66px，横向不溢出，高度 145/266/381px。

### 拖拽把手曾经被卡片盖住

把手是 `position: absolute` + `z-index: auto`，卡片在 DOM 里排在它后面且背景
不透明。绘制顺序上后画的盖先画的，所以那根横杠根本看不见——截图上只有一
张卡片，没有任何拖拽提示。

加 `z-index: 2`，位置从 `top: 8px` 挪到 `top: 11px`（避开第一行文字）。

**教训**：绝对定位的元素叠在有背景的元素上面时，`z-index: auto` 不等于「在
上面」。DOM 顺序决定绘制顺序，`position: absolute` 只改变定位基准，不改变
层级。

## 42. 二维码图片只走了一条路（2026-10-29）

桥修通之后，安卓的二维码还是裂的，底下写着「二维码取不到，稍后重试」。

桌面端拿二维码图片靠 `onQrcodeUpdate` 事件推送，安卓端是轮询——调
`login_qrcode`，然后直接用 `result.qr_code` 画图。而 `login_qrcode` 只返回
`{success, error_key}`，图片从来没有进过返回值。

安卓没有 `onQrcodeUpdate` 这个监听函数，push 也送不到它那儿。

改成 `login_qrcode` 同步返回图片（data URL）。桌面端那条推送照旧，两边不用
互相迁就。

顺带修了一个边界：key 请求被拒时不返回旧码。失败后 `_qrcode_key` 还是上次的
值，把它画出来等于给一个没人轮询的二维码。

## 43. 隐藏之后点不回来（2026-10-29）

桌面歌词双击会隐藏整个浮窗——这是个会被误触的手势，而且隐藏后卡片
`pointer-events: none`，**再也点不回来**，只能关掉重开。

删掉双击绑定，隐藏只留在右键菜单里。再把拖拽把手改成隐藏态下依然可见可点，
点一下就恢复。

**教训**：一个「隐藏」的动作必须自带恢复入口，否则它就是单向门。淡出 + 禁用
指针事件是最容易写出单向门的地方。

## 44. 浮窗外面那圈白底（2026-10-29）

桌面歌词浮在一块纯白不透明的圆角矩形里，深色卡片压在它中间。

白底是**原生窗口的背景色**，不是网页画的：pywebview 默认 `background_color`
是不透明的 `#FFFFFF`，macOS 把无边框窗口画成那个形状。

10 月 3 日那次提交（`3bc1d81`）把 `transparent=True` 和
`background_color="#00000000"` 删掉了，理由写的是「for better
compatibility」——于是白底回来了。

恢复透明，另加 `vibrancy=True`（系统材质）；卡片本身从深色渐变换成主窗口同款
的液态玻璃：半透明中性灰 + backdrop-filter + 高光描边，文字另加一层阴影兜底
（底色半透明，壁纸会透上来）。

## 47. 桌面歌词窗口根本没建起来（2026-10-30）

用户点「打开桌面歌词」完全没反应。日志里连着二十多行同一个错：

```
WARNING ncm.bridge: Failed to create desktop lyrics window:
  #00000000 is not a valid hex triplet color
```

第 44 节把浮窗改成透明时，`background_color` 写成了八位的 `#00000000`。
pywebview 的校验是 `^#(?:[0-9a-fA-F]{3}){1,2}$`——**只认 3 位或 6 位**，
8 位 RGBA 会被 `create_window` 直接拒掉，窗口从来没建过。

`transparent=True` 时 Cocoa 后端自己把 alpha 设成 0
（`nscolor_from_hex(window.background_color, 0)`），颜色写 `#000000` 就够。

**教训**：改 pywebview 的窗口参数时，`background_color` 的**格式**本身就是
契约的一部分。测试里之前断言的是 `#00000000`——把非法值固化成了「正确」，
所以 CI 全绿也拦不住。断言要对着 pywebview 的正则写。

## 48. 测试不能读注释（2026-10-30）

给安卓前端补契约测试时踩的坑：我把 `min-height: 100dvh` 从 `.app` 里删掉了，
测试却报「规则里还有这个值」——因为**我自己在注释里写了这句话**。

同一个坑踩了三次：CSS 规则体里的注释、JS 函数体里的注释（「用户住在
`status.user` 里」）、以及查 `'"throttled"'` 时匹配到了
`result.get("throttled")` 而不是返回字典的键。

**教训**：断言要读**解析后的结构**，不是源码文本。CSS 剥注释、JS 剥注释、
Python 用 `ast` 拿字典的键。写完还得反向验证一次——把实现改坏一次，看测试
会不会红。这次 12 处改坏全部被杀才算数。

## 2026-11-01 B站六项缺陷

用户报的六件事：登录报网络错误、独立窗口和部分视频放不了、部分按钮没字、
账号备份不支持 B站、别人头像取不到、部分分区空着。逐条查下来都不是「网络问题」。

### 登录：用错了路由，不是网络

web 端那套（`/x/passport-login/web/login`）**强制校验极验滑块**，客户端拿不到
滑块结果，服务端一律回 `-105`（验证码错误）。旧代码还把 GET 用在只收 POST 的
路由上（405），短信发码和短信登录的路径根本不存在（404）。三种错叠在一起，
界面就只显示「网络异常」。

改用 app 端那条路，2026-11-01 实测：

| 请求 | 结果 |
|------|------|
| 签名正确 + 假密码 | `-629` 用户名或密码错误（进了凭据校验） |
| 缺 appkey | `-3` 签名错误 |
| 签名错 | `-3` 签名错误 |
| web 端不带滑块 | `-105` 验证码错误 |

app 端不看滑块，所以密码登录彻底能用。细节见
[`bili-notes.md`](bili-notes.md) 的「登录路由」一节。

密码要 RSA 加密，自己写了 `src/core/bili_rsa.py`——`requirements.txt` 明确写了
不引原生加密扩展，打包体积不允许（`src/core/aes.py` 是同样的理由）。

短信发码在风控触发时会返回 `recaptcha_url` 而不是 `captcha_key`。这个滑块没法
替用户完成，所以界面加了出路：打开验证页，或改用扫码登录（扫码不要滑块）。
注册被 B站下线了（`/web/reg/tel` 回 `code 20000`），注册实际是短信登录顺带的。

### 播放：代理白名单漏了一个域

muxed 流的主机换成了 `*.edge.mountaintoys.cn:4483`，不在白名单里：

```
同一 URL 直连 CDN -> HTTP 206
同一 URL 经代理   -> HTTP 403
```

macOS 上 WKWebView 没有 `MediaSource`，只能吃 muxed 单文件流，所以漏这一个域
等于**一个视频都放不了**。修完实测：起真实 MediaServer，12 个热门视频的
muxed/video/audio 三类流**36 条全部经代理取回，零失败**，其中 14 个 host 正是
那个域。

### 头像和分区

- `/x/space/wbi/acc/info` 对第三方客户端一律回 `-352`。回落
  `/x/web-interface/card?mid=`，实测三个用户都拿到头像、昵称、等级。
- 分区原来靠「关键词搜索再按 tids 过滤」，纪录片和番剧只回 0～1 条。改用
  `/x/web-interface/ranking/region`，实测 11 个分区全部有内容
  （rid 0/1/3/4/24/28/29/33/36/160/2）。

### 两个在前端潜伏的 bug

- **`localRecordCount` 读错了形状**：导出传的是整个回答（计数在
  `local_restored` 里），导入传的是 `local_restored` 本身。函数只认第一种，
  所以「恢复 N 条本机记录」永远显示 0。改成两种都认。
- **列表里的中文括号被镜像**：`.folder-row span` 用 `direction: rtl` 做左侧
  截断，bidi 算法会把「收藏（12 个视频）」渲染成「12 个视频）收藏（」。
  改成把文字放进 `<bdi>` 隔离，行保持左侧截断，名字保持自己的顺序。

### 一件该早点做的事：把 node 检查接进 CI

`scripts/check-player-js.mjs` 和 `check-lyrics-scroll.mjs` 之前**没人跑**——
AGENTS.md 写的是「不进 CI，手动运行」，pytest 里也没有包装器。这就是为什么
上面那两个前端 bug 能活下来。

现在三个脚本（新增 `check-backup-js.mjs`）都由 `tests/test_node_checks.py`
调用，CI 也加了一步。当时还配了一个反向验证脚本：把每个修复改坏一次，
确认检查会红——**不会红的检查等于没有检查**。

实测：4 处改坏全部被抓到。

### 没做 / 验不了的

- 真机登录没跑过。需要一个真实账号加一次真人拖滑块。
- GUI 没启动过。按钮文字、头像、独立窗口播放都只验到 Python 层和 CDN 层，
  没在真实 pywebview 窗口里看过。
- `AGENTS.md` 里「node 检查不进 CI」那几行没改（受保护文件，写不进去），
  要手动同步。
## 2026-11-01 B站四项缺陷（续）

用户报的：视频放不了、缓冲慢得离谱、私信内容和头像取不到、B站设置保存不生效。

四条都查到了根因，都不是「网络问题」。

### 播放：慢的不是代理，是 B站给的节点

先量了代理本身：同一个 URL，直连 CDN 和经回环代理取 6 MB，差值在噪声里
（1004 vs 997 kB/s、1097 vs 1143 kB/s、8211 vs 8079 kB/s）。**代理不是瓶颈。**

真正的差别在主机。同样取 6 MB：

| 主机 | 速度 |
|------|------|
| `upos-sz-estgoss.bilivideo.com` | 8211 kB/s |
| `upos-sz-mirrorhwo1.bilivideo.com` | 1097 kB/s |
| `upos-sz-estghw.bilivideo.com` | 1005 kB/s |
| `*.edge.mountaintoys.cn:4483` | 331 kB/s |
| `*.mcdn.bilivideo.cn:8082` | 211 kB/s，还两次读超时 |

B站把 `*.mcdn.bilivideo.cn:8082` 放在 `baseUrl` 的第一位——那是离用户近的
P2P 节点，连得上却经常一个字节都不发。用户日志里那两条
`Read timed out` 就是它。

改法两处：

- `src/core/bilibili.py` 给主机排了序（`_bili_host_rank`）：`upos-*` 官方镜像
  最先，`mountaintoys` 次之，`mcdn` 最后；同时把 `backupUrl` 一起交给界面
  （`backup_urls`）。
- `src/core/mediaserver.py` 的 `/bili` 路由支持多个候选（`alt=` 参数）：先读
  第一台的**第一个数据块**，不发数据就换下一台；记住这台能用的主机，同一个
  文件后面的 Range 请求直接用它。

实测：拿一个假的主机排在前面，代理 1.0 s 内换到真主机取回 1 MB（206），
紧接着的第二个 Range 请求 0.1 s。

### 播放：MSE 把整个文件下完才出画面

`src/gui/assets/bili-player.js` 原来是这样：把整条视频和整条音轨
**全部** append 完，再 `endOfStream()`，然后才 `play()`。用户看到的就是
「缓冲加载极慢」——其实它在下完整个文件。

改成流式的：初始化段先进去，之后按 1 MB 一段取 Range，边到边 append，缓冲
够两秒就开播；播过的数据超过 30 秒就 `remove()` 掉，SourceBuffer 不会撑爆。

真机 WKWebView 实测（1080p，26 MB 的视频，走回环代理）：

```
status: buffering 42 ms -> ready 534 ms -> streaming 634 ms
t+1s  currentTime 0.2  readyState 4
t+7s  currentTime 6.5  1080p 在正常往前走
```

**顺带纠正上一轮笔记里的一个错误说法**：这台机器的 WKWebView 是有
`MediaSource` 的（`MediaSource.isTypeSupported('video/mp4; codecs="avc1.640032"')`
为 true），而且 http 来源的页面上 `sourceopen` 会正常触发。上次写的
「macOS 上 WKWebView 没有 MediaSource，只能吃 muxed」是错的——那次是在
`html=` 内联页面上测的，内联页面不是 http 来源，WebKit 直接把 MSE 掐了
（`video.error.code = 4`）。**测 WebView 能力必须在 http 来源的页面上测。**

另外 `sourceopen` 现在加了 3 秒超时：这个 WebView 不支持 MSE 时，以前是
永远等下去，视频黑着不播；现在会退回合并流。

### 拖动进度条：交给合并流

MSE 的解码器没法从分片中间起播（把 fragment 切开喂进去，WebKit 回的是
decode error，整个画面就没了）。试过按码率估算字节位置再对齐 box 边界，
实测还是 decode error（`source buffer failed`）——压缩画面里到处是假的
`moof` 标记，扫出来的位置不可靠。

所以：进度拖到缓冲区外，就把画面交给**合并流**（普通 mp4 文件，浏览器自己
会 seek），画质从 1080P 降到 720P（合并流 B站只给到 720P），但能拖、能播。
实测拖到 70.5 s：1 秒后 currentTime 70.5，缓冲 [70, 141]，一路播下去。

### 私信：路由是 GET，不是 POST

`/session_svr/v1/session_svr/fetch_session_msgs` 回 **404**（用户日志里就有）。
网页端读消息走的是 `svr_sync` 网关上的 **GET**：

```
GET https://api.vc.bilibili.com/svr_sync/v1/svr_sync/fetch_session_msgs
    ?session_type=1&talker_id=<mid>&session_id=<id>&size=20&build=0
    &mobi_app=web&platform=web
```

实测回 `code 0`，消息正文正常（`content` 是 JSON 字符串，里面再包一层
`{"content": "..."}`）。老的 POST 路由留作回落。

系统通知（登录提醒一类）没有 `content`，正文在 `text`、标题在 `title`，
只认 `content` 的话这类消息会显示成一串 JSON，现在也一起处理了。

### 头像：会话列表里根本没有对方的资料

`get_sessions` 只给「关注过的人」带 `account_info`（名字 + 头像），没关注过的
会话这一项是空的，界面于是只剩一串 uid。补的办法是
`GET /account/v1/user/cards?uids=1,2,3`——一次能问 50 个，网页端私信列表也是
这么做的。实测 20 个会话全部拿到了名字和头像。

### 设置：保存的时候压根没写进文件

`src/config/settings.py` 的 `save()` 写出去的 payload 里**没有 `bili` 这一段**。
设置页点保存，内存里的值变了、界面也变了，就是没落盘，重启回到默认值。
加上这一段就好了（`test_bili_settings_survive_a_restart`）。

### 账号头像：登录时存下来的缓存是空的

`src/auth/bili_login.py` 的 `account_info()` 原来只要缓存**非空**就拿它当答案。
登录那一刻保存的 cookie 旁边，`mid`/`uname`/`face` 都是空的（登录流程没带
账号信息），于是这个「空缓存」被当成账号一直用下去——界面永远显示不出名字
和头像。现在只有缓存里真的有 `mid` 才算缓存。

### 没做 / 验不了的

- 进度条拖到缓冲区外会降到 720P（合并流的限制）。要保住 1080P 又能跳，
  得自己解析 DASH 的 sidx 索引做真分段，本次没做。
- GUI 没有完整跑一遍：验证用的是真实 WKWebView + 真实 B站流 + 真实回环代理，
  但没有在完整的应用窗口里点过按钮。
- B站画质选择（1080P/4K 那些）在本次改动里没碰，仍然受账号权限限制。

## 2026-11-01 B站第二批：独立窗口、收藏、投币、推荐、下载

用户报的六条加三条功能。逐条查到的根因记在下面，**没有一条是「网络问题」**。

### 独立窗口黑屏：子窗口有时候拿不到 JS 桥

用真实 `GuiBridge` 跑了完整路径（主窗口点播放 → 子窗口），两次结果不一样：

```
成功：子窗口 src=blob:... status=正在缓冲，Python 侧打印 get_bilibili_video_streams
失败：子窗口 src="" title="" status 显示成裸 key bili.video_error
```

失败那次的页面根本没拿到 `window.pywebview.api`（连 `get_translations` 都没发出），
`waitForApi()` 等 8 秒后放弃，窗口就是一片黑，而且因为翻译也没拿到，连提示文字都是空。

根因在 pywebview：运行期新建的窗口，`webView_didFinishNavigation_` 里
`BrowserView.get_instance('webview', ...)` 查不到实例时会**整段跳过注入**，于是
`window.pywebview` 永远不会出现，`events.loaded` 也永远不会 fire。

修法（`src/gui/bridge.py::_ensure_window_bridge`）：窗口建好后等 `loaded` 最多 6 秒，
没等到就自己调 `webview.util.inject_pywebview('cocoa', window)`。这条注入走的是
`run_js`，不检查 `loaded`，所以不会自我死锁。页面那边把等待时间从 8 秒放到 20 秒，
并且翻译缺失时也要有兜底文案（以前黑屏连一句「连不上后台」都没有）。

**验证**：独立探针三轮，`loaded=True api=True`；真实 GuiBridge 路径下子窗口拿到了流。

### 评论头像：字段叫 avatar

`/x/v2/reply/main` 的 `member` 里，头像是 `avatar`（实测
`https://i1.hdslb.com/bfs/face/f1d9...jpg`），`face` 是 `None`。取错名字，整片评论
头像都是空的。等级同理，在 `level_info.current_level`。

### 收藏：rid 和收藏夹 id 装反了

`/x/v3/fav/resource/deal` 的正确形状是
`rid=<稿件 aid>`、`type=2`、`add_media_ids=<收藏夹 mlid>`（纯数字，逗号分隔）。
旧代码是 `rid=<folder_id>` + `add_media_ids="<aid>:2"` —— 两个都错，必回「请求错误」。
`:2` 那个格式属于 `/x/v3/fav/resource/{copy,move,batch-del}` 的 `resources`，不是这里。
另外 `list-all` 回来的 `id` 是 mlid（= fid + mid 尾两位），`deal` 吃的是 mlid。

### 投币：余额不刷新 + 上限没告知

`/x/web-interface/archive/coins?bvid=` 能读到「这个视频已投几枚」（实测 `{"multiply":0}`）。
现在打开投币面板先问一次，按钮按剩余名额禁用，面板写明「还可以投 N 枚 / 已经投满 2 枚」，
投完立刻刷新余额和统计。以前是点下去让服务器回错误，用户以为没投成。

### 推荐：网页端没有兴趣标签接口

查了首页 bundle 全部 38 条 `/x/` 路径，`preference`、`tag_id` 出现 0 次；
16 条候选路径（`/x/web-interface/preference`、`.../feed/rcmd/tag/list`、
`api.vc.bilibili.com/x/feed/tag` 等）匿名探测全是 openresty HTML 404 —— 路由不存在。
网页端能用的只有 `/x/web-interface/wbi/index/top/feed/rcmd`（推荐）和
`/x/web-interface/feedback/dislike`（逐条「不感兴趣」）。

所以：B站分区默认进「推荐」页（实测拿到 11 条真实推荐），偏好做成**本地关键词**——
屏蔽词命中的不显示、兴趣词命中的排前面，设置里可编辑，界面上写清「只在本地生效」。

### 播放历史与播放上报

读历史本来就有（`/x/web-interface/history/cursor`），空是因为**从来没上报过播放**。
现在加了 `POST /x/click-interface/web/heartbeat`（15 秒一次，播完发 −1），
并且**默认关闭**——打开才写账号。历史翻页的游标改成整体回填
`cursor{max, view_at, business}`：以前只回填 `max` 又自己编一个 `view_at`，翻页会重复。

### B站下载：独立目录、进度、合并

- 目录：`bili.download_dir`，空则跟网易云共用一个；设置里有单独的「选择目录」。
- 进度：以前只有完成/失败一个 toast。现在右下角常驻面板（文件名 + 进度条 + 字节数），
  合并阶段显示「正在合并音视频」。
- 合并：设 `bili.merge_audio`（默认开）时用 ffmpeg `-c copy` 合成一个 mp4，成功后删掉
  两个分片；**没有 ffmpeg 就明说「画面和声音保持两个文件」**，不装作成功。

### 顶部导航

- 首页隐藏导航，进分区才出现：网易云「播放 / 下载」，B站「播放 / 下载 / 我的 / 私信」。
- 标题左边加了退出分区的返回按钮。
- 标题下的描述删掉。

### 没做 / 验不了的

- 这批 UI 改动只过了 `node --check`、i18n 校验和 Python 测试，**没有在完整应用窗口里
  点过一遍**。
- 「不感兴趣」按钮没做：接口参数拿到了，但那是写操作，要单独加确认再上。
- 心跳上报的真实返回没验（写操作，不拿用户账号试）。

## 2026-11-01 第三批：编码选择、B站下载页、自动更新

### 只剩声音没有画面：挑错了编码

B站 `/x/player/wbi/playurl` 对**同一个画质**会返回三条 `dash.video`：avc1（H.264）、
hvc1（HEVC）、av01（AV1），带宽各不相同。`_pick_video` 原来按 `(height, bandwidth, id)`
倒序取第一条——AV1 的带宽常常最高，于是挑中了它。

实测本机 WKWebView 的 MediaSource：

```
avc1.640033        true
hvc1.1.6.L150.90   true
av01.0.08M...      false     ← 解不出来
```

解码失败不会抛错，只是画面不更新：声音照放，图是黑的。这就是「只有声音没有画面」。
修法是加 `_codec_rank()`，把编码偏好插进排序键的**第二位**（height 之后、bandwidth 之前），
H.264 优先、HEVC 次之、AV1 最后。画质档位不变（`id` 的过滤在前），只是同档位内换编码。
**代价**：同档位内 H.264 的码率通常低于 HEVC/AV1，画面细节会略降——能播比码率高重要。

### 顶部菜单把 B站用户踢回网易云

`#top-tabs` 里「播放」「下载」两个按钮 `data-sections="netease bili"`，两个分区都显示，
但 `data-view` 指向 `player`/`download`——那是网易云的视图。B站分区里点「下载」就跳到
网易云的下载页。现在按钮多带一个 `data-bili-view`，点击时先看当前分区（`currentSection()`
认 `bili-download`），在 B站就切到 B站的目标视图。`showView`/`showSection` 同时维护
`lastView`，否则点击处理器不知道自己在哪个分区。

### B站下载页与批量

- 后端本来就是批量的：`BiliDownloader.download(items)` 走 `ThreadPoolExecutor`，
  `bilibili_bridge.download(tracks, options)` 直接吃数组。**这次没改后端**。
- 前端加了 `biliDownloadQueue`：卡片按钮从「下载」改成「加入下载」，下载页里勾选 + 批量启动。
  单个下载和批量走同一条路径，只是选中集大小不同，行为不会分叉。
- 进度复用右下角全局浮层 `#bili-download-stack`，没有另起一套进度显示。
- 「打开目录」新增 `open_bili_download_folder()`：B站有独立的 `bili.download_dir`，
  用网易云那个会开错文件夹。

### 自动更新

- 核心是 `src/core/updater.py`（新），**删掉了 `src/core/updates.py`（旧）和它的测试**。
  旧的只提示、不下载；两套并存会漂移。旧的 13 个测试全部被新的 38 个覆盖。
- **根因**：旧 `bridge.check_for_update()` 调 `self._update_checker`，而那个属性
  **从来没被初始化过**——一调就 `AttributeError`，被 `except` 吞掉返回 `success: False`。
  也就是说启动时那次检查**永远是失败的**，功能从来没工作过。
- 现在 `check_for_update`（角落提示）和 `check_app_update`（设置页）都走
  `src/core/updater`，两处答案不可能不一致。
- 默认两个开关都关：`ui.check_updates_on_start` / `ui.auto_install_updates`。
  自动装更新会在用户没看着的时候换掉正在用的程序，这得他自己选。
- `checkForUpdates(false)` 从 `loadSettings()` **之前**挪到之后：开关存在设置里，
  读早了 `state.settings` 还是空的，永远是关。
- 设置回包和白名单都补了这三个字段（`check_updates_on_start` / `auto_install_updates` /
  `skipped_update_versions`）——跟 `report_playback` 那次是同一个坑：回包漏字段，
  设置面板读回来永远是默认值。

### PyInstaller 里的 TLS

`urllib` 的 TLS 上下文来自编译进解释器的 OpenSSL 路径，**打包后那些路径不存在**，
冻结应用里每个 HTTPS 请求都会 `certificate verify failed`。`requests` 靠 `certifi`
绕开了这个，`updater.py` 也加了同样的兜底（`_ssl_context()`，`try/except ImportError`，
不加依赖）。

### 没做 / 验不了的

- 全量 `1154 passed, 6 skipped`、`ruff 0.12.12 All checks passed!`（与 CI 同版本）。
- **没有在真实应用窗口里点过**这批 UI：下载页的勾选/批量、更新面板的三步、
  顶部菜单在 B站分区里的跳转。只过了 `node --check`、i18n 校验和 Python 测试。
- 真实 GitHub API 从 Python 没打通：本机 MITM 代理的证书没有被任何 CA bundle 信任，
  `requests` 一样失败。逻辑用关闭校验的临时脚本验证过（返回 v3.5.4、6 个资产分类正确；
  预发布路径返回 v3.9.2、新资产名 `SkycMedia-*`）。**真实 TLS 和冻结应用的安装流程没验。**
- `.dmg` 安装路径（走 `hdiutil attach`）没验，没有 dmg fixture。
- 写操作（投币、发私信、上报播放）都没拿真实账号试。

### 启动头几秒私信会失败：Session 被多线程共用

现象：应用刚起来时点「私信」，面板显示「拿私信会话列表失败」；等十几秒再点就正常。
同一份代码在 Python 里直接调 `get_bilibili_messages()` 一次都没失败过。

根因是 `requests.Session` **不是线程安全的**。GUI 启动时会同时要账号、推荐、热门、
历史、私信，全压在 `BiliClient` 那一个 Session 上；连接池在多线程下会把一个请求的
回答串给另一个。晚一点就只剩零星请求，所以看不出来。

修法：`BiliClient` 加一把 `RLock`（`request_lock`），`_get_response`、`_post_request`、
`_passport_request` 和 `BiliIm._get`/`_post` 全部在锁里发请求。实测五个请求并发发出，
耗时按 0.28 → 0.40 → 0.72 → 1.05 秒累加（说明确实串行了），**五个全部成功**。

代价是 B站请求变成串行，每次几百毫秒。B站本来就该节流，这个代价值得。
`BiliIm._lock()` 对没有 `request_lock` 的假 client 返回 `nullcontext()`，
所以测试里的 fake 不用改。

### 私信和头像其实是好的（实测）

用真实应用窗口验证过：账号头像 `naturalWidth 1792 / complete true`，
私信面板 20 个会话、20 张头像、19 张加载成功（第 20 张是对方没有头像）、
消息正文正常渲染、`#bili-im-state` 无错误。**没有代码要改。**

### 「独立窗口没有评论/没有互动/没有画质」的真根因：bridge 提前放行

先纠正上一节的说法：**AV1 不是「只有声音没画面」的原因**。实测 AV1 被
`MediaSource.isTypeSupported` 拒绝后会回退到 muxed 单文件流并正常播放
（512x384，mean_luma 120.44）；HEVC 在本机也能解（mean_luma 80.76）。
`_codec_rank` 仍然是好改动（避免回退到 512x384 的低清 muxed），但它不是这条症状的根因。

真正的 bug 在 `bili-player-window.js` 的 `waitForApi()`：

```js
if (window.pywebview && window.pywebview.api) { resolve(...); }   // 旧
```

pywebview **先建出 `window.pywebview.api` 这个对象，过一会儿才把方法注进去**。
只判对象存在，就会拿到一个「每个方法都返回 undefined」的句柄。于是：

- `get_translations()` → undefined → 按钮标签全空（看起来像「没有互动按钮」）
- `get_settings()` → undefined → 画质列表 0 项（看起来像「没有画质调节」）
- `get_bilibili_comments()` → undefined → 评论只剩占位（看起来像「没有评论」）
- `get_bilibili_video_streams()` → undefined → 没有流 → 不放画面
- `#bp-status` 显示原始 i18n key `bili.video_error`（翻译没加载，只能显示 key）

主窗口的 `app.js:apiReady()` 一直有这层检查（`typeof api.get_settings === 'function'`），
独立窗口那份没有。现在两份用同一个判据。

同一窗口里事后 replay 同一批 API 调用全部 success=true 并播放成功——这就是
「等一会儿再点就好了」的真相。

### 「只有声音没画面」的兜底顺序

`bili-player.js` 的 `play()` 原来这样收尾：

```js
if (streams.video && streams.video.url && !streams.audio) { ... }  // 只在没有音轨时才用画面
if (streams.audio && streams.audio.url) { status('audio_only'); }  // 否则落到纯音频
```

MSE 失败、muxed 又没取到（`bilibili upstream error: no host answered` /
`mcdn.bilivideo.cn:8082 Read timed out` 是旁证）时，它会**安静地播纯音频**，
用户看到的就是黑屏加声音。现在去掉 `&& !streams.audio`：画面优先于声音，
`audio_only` 只作为最后一档兜底。

### 实测（真 pywebview 窗口，修复后）

```
docTitle         B站播放器          （翻译加载了）
apiCallable      true              （bridge 方法可调用）
qualityOptions   2                 （自动 / 480P 标清）
commentRows      10                （真实用户名和正文）
like/coin/fav    点赞 / 投币 / 收藏
video            readyState=4, 1280x720, currentTime=19.03, paused=false, error=null
```

另外：用户机器上 `settings.yaml` 的 `separate_player_window=false`，所以实际走的是
主窗口弹窗那条路。那个弹窗**功能是齐的**（统计、点赞/投币/收藏、评论列表、评论输入、
弹幕都在，实测评论 17 条、`mean_luma` 161.41），它之前也受同一个「数据没加载」的影响。

### 「只有声音没画面」查到底了：DOM 判据全是假的

这一节记的是方法，不是结论。

先前用 `readyState=4`、`videoWidth=1280`、`canvas.drawImage()` 的直方图
当「画面正常」的证据，**全都不成立**：

- `readyState` 只说缓冲区够了
- `videoWidth` 只说解码器认出了这个尺寸
- `canvas.drawImage()` 读的是解码缓冲区，**不是屏幕**

真正能看到画面的办法是把当前帧导出成图片文件再看。新加的
`--frame-dump PATH`（配合 `--bvid`）就是干这个的：开一个真窗口，播一个
视频，把画面画进 canvas，`toDataURL()` 取回来写成 PNG。

用它跑出来的结果：

```
源码版      meanLuma 80.5   帧是真实视频画面（能看见人物和字幕）
本地打包版  meanLuma 80.5   同上
```

也就是说这两个都能出画面，而用户装的那版是黑的。**排查时不能再拿 DOM
属性当证据，只能拿图片当证据。**

### 播放时自己检查画面

既然程序判不了「有没有画面」，那就让程序自己判：

`bili-player.js` 里加了 `frameIsBlack()`（把当前帧画进 canvas 算平均
亮度）和 `pictureAppeared()`（在若干秒内反复采样，只要有一帧不是黑的
就算出画面了）。`watchPicture()` 在播放开始后**在后台**盯着，7 秒内
一直是黑的就换一个播放源重试——先单文件后分片，反之亦然——两个都不行
才报 `error`。

三点要注意：

1. **不阻塞首帧。** 检测是 fire-and-forget 的，播放照常开始，正常视频
   完全感觉不到。
2. **跳过片头黑场。** 采样时 `currentTime < 1.2` 的帧不算数，很多视频
   开头就是黑的。
3. **用户换视频后要停。** 记住起播时的 `videoEl.src`，检测回来发现变了
   就直接退出，不然会对着一个已经不存在的画面报错。

### 为什么打包版可能不一样

打包出来的 app 是 ad-hoc 签名（`TeamIdentifier=not set`）。这跟 macOS
对系统媒体服务的要求有关，是「源码能播、打包版黑屏」这类差异的一个
候选方向。本次没能在 CI 产物上复现（本地打的包是正常的），先记着。

### `--frame-dump` 为什么进不了 CI

它要开窗口，CI 是无头的。本地打包完跑一次：

```
dist/SkycMedia.app/Contents/MacOS/SkycMedia \
    --frame-dump /tmp/frame.png --bvid BV1Baxj61ESa
```

会同时写一个 `frame.png` 和一个 `frame.png.txt`（里面有 readyState、
分辨率、src 类型、字节数）。

### 续播开关差点又是一次「点了没反应」

`resume_playback` 这个字段一开始只加在了 `BiliSettings` 里，续播的判断
读的是 `state.settings.bili.resume_playback`，而：

- `settings.py` 的 `_normalize` 没把它列进 bool 校验
- `bridge.get_settings` 的回包没有它
- `bridge.update_settings` 的白名单没有它
- 前端没有对应的 checkbox，`app.js` 里 `state.settings.bili` 也没有这个键

四处都漏了，功能等于不存在——开关不显示，就算读到了也是 `undefined`。

独立窗口还多一个坑：窗口里根本没有 `state.settings` 这个对象（它只从
`get_settings()` 里取几个自己要的字段），所以 `state.settings && ...`
恒为假。窗口改成自己记一个 `state.resumePlayback` 标志。

**教训**：这类「加了字段但没接线」的问题要靠测试兜住。`test_bridge.py`
里加了一个逐字段的往返测试：`BiliSettings` 的每个字段都必须能通过
`get_settings` / `update_settings` 走一个来回。做过一次反向验证——把
`resume_playback` 从白名单里拿掉，测试确实红了
（`resume_playback did not travel through the bridge`）。

### 续播的数据从哪来

B 站的历史接口本身是带进度的：`/x/web-interface/history/cursor` 返回
的每条里有 `progress`（秒）和 `duration`，`_from_history_item()` 把秒换算
成百分比。实测账号里：

```
BV1Lvxx6vEQN progress=2   duration=1419   -> 续播到 28 秒
BV1UUxv6mEu1 progress=13  duration=214
BV1HgxJ6tEsM progress=0   duration=1713   -> 没看过，不跳
```

前端用 `duration * progress / 100` 算跳转位置，低于 1% 不跳（片头那点
进度不值得跳）。

注意续播依赖 `report_playback` 开着——历史是上报出来的，没上报就没有
位置可读。

### 2026-11-01 第四批：搜索合并、账号中心、B站备份的空数据

**搜索只剩一个。** 侧栏那个只搜网易云的框改成只带关键词去聚合搜索页，
`doMultiSearch` / `renderSearchResults` / `switchSearchType` 整套删掉，
源列表里那个「搜索」入口和下面的分类标签（全部/歌曲/歌单/歌手/专辑/MV）
也删了。侧栏在「本地」时仍然过滤本地库——那是另一个意思，没动。

**聚合搜索里的 B 站视频直接播。** 原来点结果是 `open_external` 跳浏览器，
现在走 `playBiliTrack`，独立窗口还是当前窗口由设置决定。

**B 站分区进了聚合搜索。** `search_bilibili_tracks` 本来就收 category
（分区名或 rid），聚合搜索一直传 `'all'`。现在来源里有 B 站时多出一排
分区 chip，选一个就把 B 站那半限在那个分区；只看网易云时这排隐藏。

**账号中心。** 原来网易云账号在顶栏按钮上，B 站账号在顶栏另一个按钮 +
一个下拉菜单，两个账号还各有一个登录弹窗（`#login-modal` /
`#bili-login-modal`）。现在：

- 顶栏只剩一个 `#btn-account-center`
- 两个登录表单的 HTML 搬进 `#account-center-modal`（元素 id 全没变，
  app.js 里只有 `#login-modal .tab-panel` 这种选择器要改）
- 账号中心里两张卡片：头像、昵称、等级、VIP、状态、该账号的操作
- 登录和注册就在卡片里展开
- 网易云的个人资料弹窗、B 站个人空间（自己的那个）里点账号名字能进账号中心

顺手修了一个老 bug：`closeModal()` 在 app.js 里定义了**两次**，后一个
覆盖了前一个，前一个里的 `cancel_login()` 就一直没生效——关掉登录窗
之后后台还在轮询二维码。现在只剩一个定义，顺手把 B 站的轮询也停了。

**B 站备份导出的是空的。** 用户问「.ncmbk 能不能也给 B 站账号导出数据」，
查下来是：导出的 `bilibili` 一节里，11 个收藏夹**一个视频都没有**，
而且 `errors` 是空的，看起来一切正常。

根因：B 站 `/x/v3/fav/resource/list` 一页最多给 40 条，给 41 就返回
`code=-400 请求错误`。`backup.BILI_FOLDER_PAGE` 写的是 50，于是每个
收藏夹都拿到了空列表。`favorite_videos()` 把 `code != 0` 静默转成空
列表，调用方根本看不出来。

修法三处：
1. `favorite_videos` 的 page_size 上限 50 → 40
2. `BILI_FOLDER_PAGE` 50 → 40
3. `favorite_videos` 失败时带上 `error`，`export_bilibili_data` 记进
   `errors`，不再假装成功

实测：11 个收藏夹、835 个视频（之前 0 个），写出来的 .ncmbk 188 KB，
`bilibili` 一节里 account/folders/errors 都在。

回归测试加了三条，其中一条做了反向验证：把 `BILI_FOLDER_PAGE` 改回 50，
测试确实红了。

**独立窗口「有声音没视频」，找了很久，根因是一行 CSS 被漏了。**

症状：内联播放器正常，独立窗口一直黑屏但有声音。走了不少弯路——以为是
AV1 不解码、以为是 MSE 在 WKWebView 里只出声不出画、以为是 pywebview 第二个
窗口没有硬件解码。都改过，都没解决，因为那些都不是原因。

真正的判据是 `document.elementFromPoint()`：在视频中心点上取最顶层的元素。
探针回来的是 `bp-overlay-card`，不是 `bp-video`。也就是说视频在播、声音在出，
上面盖着一层 `rgba(10, 12, 16, 0.72)` 加 `backdrop-filter: blur(3px)` 的遮罩。

遮罩本来该在播放开始后被 `hidden` 掉。`bili-player.css` 里 `.bp-overlay` 写了
`display: flex`，而 `hidden` 属性只有浏览器默认样式的 `display: none` 撑着——
作者样式优先级更高，直接盖掉。少写一条规则：

```css
[hidden] { display: none !important; }
```

主窗口的 `style.css` 第一行就有这条，所以内联播放器一直正常；独立窗口是另一份
样式表，漏了。同一个坑还压着 `#bp-fatal`（`position: fixed; inset: 0` 的不透明层，
z-index 10）和几个 popover——整个窗口都被盖着，不只是视频。

修法就是补这一条。另外写了个扫描器（`tests/test_hidden_attribute_css.py`）：
把每个页面里带 `hidden` 属性的元素找出来，看有没有样式给它设了 `display`、
却没有对应的 `[hidden]` 规则把它收回去。加规则、删规则都做了反向验证。

**教训**：`readyState`、`videoWidth`、`canvas.drawImage()` 读到的像素，全部只能
证明「解码器产出了帧」，证明不了「屏幕上有画面」。判断「用户看不看得见」要看
合成结果——`elementFromPoint()` 是最便宜的那个。

**取流超时是个假的。** 之前给独立窗口加了 20 秒超时，写的是
`AbortController` + `setTimeout(() => controller.abort())`。问题是 pywebview 的
bridge 方法没有 `signal` 参数，这个 abort 从来没有连到调用上，timer 到期只是
触发一个没人监听的 abort 事件，请求照样无限等下去。用户说「卡在正在获取视频」
就是它。

改成 `Promise.race([桥接调用, 到期就 reject 的 promise])`。桥接调用本身没法取消，
就让它自己在后台跑完，调用方立刻拿到超时。

顺手把两边重复的编排抽成了 `src/gui/assets/bili-stream-loader.js`：取流、超时、
错误映射、续播 seek 全在这一份里，内联播放器和独立窗口都走它。之前两边各有一份
几乎一样的代码，正因为如此才会一边有超时一边没有、一边有续播一边没有。
`scripts/check-bili-stream-loader.mjs` 真跑这个模块（vm + 假桥接），其中一条
就是把 `Promise.race` 换回旧写法，测试立刻挂住不动。

**推荐页的「加载更多」按钮压根没做。** `#btn-bili-more` 只在热门 tab 渲染，
推荐 tab 没有。而且 `loadBiliRecommend()` 每次都是覆盖 `biliSection.items`，
就算有按钮也只会刷出同一批。后端那边 `fresh_type`、`fresh_idx`、`brush` 三个参数
全绑在 `fresh_index` 上，所以只能拿到「第 n 次刷新」，拿不到「第 n 页」。

实测出来的正确形状：首页用 `fresh_type=1, fresh_idx=1`；往下翻用
`fresh_type=4, fresh_idx=N, fresh_idx_1h=N, brush=N`，每次 N+1 就是新的一批。
前端加了 `biliSection.recommendPage`，第一次 `scroll=false`，之后 `scroll=true`
并把结果 `concat` 上去，空批次才算到底。

`scripts/check-bili-recommend-paging.mjs` 在 vm 里加载 app.js 真跑这两个函数，
断言第二页是追加的、按钮在推荐 tab 可见。三处改坏（按钮藏回去、改成覆盖、
去掉 scroll 标志）全被抓住。

**B 站：合集、追番、番剧、动态。** 四条都是只读接口，字段口径踩了几个坑。

「订阅的合集」不在 `seasons_series_list`（那条给的是某个 mid 名下的合集，
这个账号上一片空），真正装订阅合集的是 `/x/v3/fav/folder/collected/list`，
而且必须带 `platform=web`，条目用 `type` 区分：**21 是视频合集，11 是收藏夹**，
不按 type 过滤会把收藏夹当合集塞进来。验证办法很简单——按 `ps=20` 请求，
结果正好 20 条，说明过滤没有白丢东西。

追番的 `/x/v2/follow/bangumi/v3/follows` 已经整条 404，要用
`/x/space/bangumi/follow/list`，**必须带 vmid**，不带就 `code=-400`。
`follow_status` 取 0（全部）就够。进度只有一句人话（`看到第3话`），接口不给
结构化的百分比，`progress_percent` 是由集数和 `follow_status` 推出来的近似值；
`ep_id` 只能取 `new_ep.id`（最新一集），接口不返回「用户看到的那一集」。
用户这个账号实测 total=0，一条都没追——空列表是正确答案，不是失败。

番剧播放走 `/pgc/player/web/playurl`，**不打 WBI 签名**（不在 `/wbi/` 下）。
非会员的剧集 dash 为空、只有 `durl` 的 MP4 预览，所以 dash 空时用 durl 兜
muxed。会员专享的剧集接口直接回「大会员专享限制」，这句话原样给用户看——
它说的是实话，换成「网络错误」才是撒谎。

动态走 `/x/polymer/web-dynamic/v1/feed/space`，字段按 `type` 分叉且分两代：
图文老版在 `major.draw.items[].src`，新版（`MAJOR_TYPE_OPUS`）在
`major.opus.pics[].url`，只认一种就会得到空图片列表；视频在 `major.archive`，
时长只有 `duration_text`（`12:34`）没有秒数；转发把原动态整个塞在 `item["orig"]`，
结构一模一样，直接递归。别人的动态只要账号是公开的就能读。

**本地视频：不要在 webview 里用 file:// 读用户文件。**
播放页是媒体服务器提供的 http 页面，去读 `file://` 的视频和字幕会被挡。
正确做法是 `media.set_allowed_roots()` 把视频目录加进去（它会**整个替换**列表，
所以原有的 roots 要带上，不然后台封面和本地音乐一起失效），再用
`media.url_for_local()` 拿回环地址。字幕不走文件路径，直接把解析好的 WebVTT
文本用 query 传给页面，页面转成 blob URL 挂到 `<track>`——这样不依赖任何
跨目录读权限。

字幕只做手动指定（用户明确要求不自动发现）。srt 走最小解析、ass 转成等价的
WebVTT cue，都不引第三方库。时长解析用标准库读 mp4/mkv 的容器头，读不到就是 0，
不装依赖也不假装知道。

## 这一版没动的与原因

- **番剧/动漫没有做成「全站浏览」入口。** 现在能做的三条都在：分区里的动画
  （rid 1）和番剧（rid 2）走分区榜；「追的番剧」能选集播放；番剧条目没有 bvid，
  所以不塞进按 bvid 播放的那套模型里。全站番剧排行要靠 `/pgc/web/rank/list`，
  它要不要 wbi 签名、返回的条目带不带 ep_id 都没实测过，这一版不做。
- **独立播放窗口只做了「一个视频进多个收藏夹」，没做批量。** 窗口里一次只有
  一个视频，批量改收藏夹是收藏夹页的事，放在那里更顺。
- **批量下载没有做暂停 / 取消。** `BiliDownloader.cancel()` 早就有，但界面没有
  入口，这次只加了取流排队，不顺手加一个没验过的按钮。
- **搜索没有扩到 PGC。** 搜索仍然只查 UGC 视频（`search_type=video`），
  `media_bangumi` 那套的返回结构和字段没实测，硬接会让结果列表里混进播不了的条目。

- **漫画没接。** `manga.bilibili.com` 的搜索接口要它自己的设备凭据（裸请求回
  `code 99`），应用里也没有漫画阅读器，搜到了也只能丢给浏览器。要接的话是
  单独一件事：漫画的登录态、接口签名、阅读器界面，和视频这边没有共用部分。
- **PGC 搜索只取第一页。** 聚合列表的翻页由网易云和 B站视频两半驱动，番剧
  这一路只在第一次搜索时问一页（最多 20 条）。搜索结果里的番剧够用来点进去
  看剧集，不够用来「翻着找」。

---

## 29. Bangumi（番组计划）支持（2026-10-27）

### 概述

给 SkycMedia 加了 Bangumi（番组计划）的完整支持。Bangumi 是 ACG 资料库，不托管视频——它给条目资料、评分、章节列表；下载要靠用户配的资源站模板给出的外部链接。

### 核心能力

| 能力 | 实现 | 实测结果 |
|------|------|----------|
| 搜索 | `POST /v0/search/subjects` + filter.type | 搜「葬送的芙莉莲」→ 3 条相关结果 |
| 详情 | `GET /v0/subjects/{id}` | 含集数、评分、收藏统计、简介、标签 |
| 选集 | `GET /v0/episodes?subject_id=` | 正片/OP/ED/SP 分组，正片在前，含 label（自动补集数/类型名） |
| 镜像 | `bangumi.wiki/api/v1/mirrors` + 内置 | 1 个官方镜像 + 3 个官方域名，顺序可调、自定义可加 |
| 收藏/历史 | 本地 `bangumi.json` | 纯本地，不登录、不带 cookie、不写云端 |
| 资源链接 | 模板渲染 | 直链显示下载按钮、网页链接开新标签 |
| 下载 | `BangumiDownloader.save_url()` | `.part` 原子改名、长度校验、取消、进度回调 |
| 导出 txt | `export_subject_text()` | 条目+章节表，离线可用 |
| ncmbk 备份 | `export_bangumi_data` / `apply_import` | 纯本地导入，无账号也能恢复 |

### 关键实现细节

**搜索用 POST，不是 GET**  
`GET /v0/subjects?keyword=` 的 keyword 参数**无效**——搜「葬送的芙莉莲」给鲁路修、高达。正确端点：`POST /v0/search/subjects`，body `{"keyword":"...", "filter":{"type":[2]}}`。

**选集按类型分组**  
接口返回的章节按 `sort` 混在一起（正片、OP、ED、SP、OVA 交错），只按 `sort` 排会让空标题的插到正片中间。修法：先按 `type` 分组（0=正片最前），组内再按 `sort` / `ep`。

**缓存按需建目录**  
`metacache` 只在初始化建 `meta`/`lyric`/`playlist` 三目录，Bangumi 用的 `bangumi_search` 等 kind 目录不存在，写入全被 `OSError` 吞掉。修法：`set` 时按需 `mkdir(parents=True, exist_ok=True)`，**顺手修好了 B 站缓存从未真正落盘的既有 bug**。

**空结果也缓存**  
空列表包一层 `_EMPTY_MARK` 再存，读出来拆回去，防止重复搜不存在的词每次都打服务器。

**设置单例与测试**  
`Settings` 是单例，`__init__` 有 `_initialized` 守卫。测试用 `object.__new__(Settings)` 绕过单例，手动设 `_initialized=True`、`_config_path=tmp_path/"settings.yaml"` 后再 `load()`，给每个测试独立实例。

**缓存单例与测试**  
`BangumiCache` 用全局 `get_meta_cache()`，测试间会串。修法：`BangumiBridge` 接收可选 `cache` 参数，测试注入 `BangumiCache(cache=FakeCache())`。

**BangumiBridge 方法名**  
`record_history`、`history()`、`history()` 返回全量 dict，用 `items` 字段取列表。

**下载器**  
`BangumiDownloader.save_url()`：先写 `.part`，下完 `os.replace`；长度不符、取消、异常全删 `.part`；同名文件不覆盖，自动加 `(1)` `(2)`……；进度回调带 `{url, path, downloaded, total, progress}`。

**设置面板**  
Bangumi 标签页：镜像列表（增删改序、官方刷新/重置）、资源站模板（增删）、API 主机/网页主机/请求间隔/SSL 开关/下载目录（原生文件夹选择）。

### 前端

* 视图：搜索页、收藏页、历史页、详情页（选集 + 资源链接）
* 详情页：封面、元数据、简介、标签、选集列表（正片在前）、资源链接（直链显示下载按钮、网页链接开新标签）
* 收藏切换、记录历史、清空历史、导出 txt、取消下载、选择下载目录

### 反向验证

* 后端：7 项（空结果不缓存、merge 覆盖、搜索不缓存、收藏不记元数据、章节不排序、历史重复、空列表不入缓存）全抓住
* 前端：下载/导出/渲染路径 8/8 抓住
* 设置清洗：7 项（纯数字主机、无主机镜像、镜像去重、无地址资源站、少了 bangumi 段、间隔不夹紧、主机不清洗）全抓住
* 下载器：2/3 抓住（剩下 pattern 空白差异 match 不上）

### 测试数量

* Python：`test_bangumi.py` (33)、`test_bangumi_backup.py` (10)、
  `test_bangumi_settings.py` (13)、`test_bangumi_download.py` (15)、
  `test_bangumi_bridge_more.py` (11)、`test_bangumi_queue.py` (10)，共 92 项
* 前端：`scripts/check-bangumi-js.mjs` (25 项契约 + 设置 4 项)
* 全量回归：`1352 passed, 7 skipped`

### 文件清单

新增：
```
src/core/bangumi.py
src/core/bangumi_store.py
src/core/bangumi_download.py
src/gui/bangumi_bridge.py
tests/test_bangumi.py
tests/test_bangumi_backup.py
tests/test_bangumi_settings.py
tests/test_bangumi_download.py
tests/test_bangumi_bridge_more.py
scripts/check-bangumi-js.mjs
```

修改：
```
src/config/settings.py
src/core/backup.py
src/core/metacache.py
src/core/bili_cache.py
src/gui/bridge.py
src/gui/bilibili_bridge.py
src/gui/assets/app.js
src/gui/assets/index.html
src/gui/assets/style.css
src/i18n/zh_cn.json
src/i18n/en_us.json
tests/test_bilibili_bridge.py
tests/test_settings.py
```

### 下载队列（`BangumiDownloadQueue`）

一个条目几十集，一次只能下一个太弱。队列**串行**——资源站是用户自己配的第三方
站点，并发猛冲会被封，封了用户自己都没得下。

* `enqueue(url, filename, label)` → 任务 id；`start()` 起一个 daemon 线程。
* 状态 `pending` / `running` / `done` / `failed` / `cancelled`，失败记 `error`。
* 一个失败不拖累后面的；`cancel()` 停整个队列并把等待中的标成 cancelled。
* `start()` 会调 `downloader.reset()`——不重置的话上一次取消的信号还在，
  第一个任务直接被判 cancelled。这个是反向验证逼出来的。
* `wait(timeout)` 给测试用。
* 前端「全部下载」只把**直链**放进队列（`isBangumiDirectLink`），网页链接下回来
  是一页 HTML，没有意义。入队后每秒轮询一次队列状态，空闲时自动停掉轮询
  （不停的话 node/浏览器会一直挂着定时器）。

### 测试隔离（踩过的坑）

缓存根目录来自 `get_settings().config_path.parent`，而大多数测试从不移动配置
目录——于是测试写的缓存条目落进了开发者真实的 `cache/meta`，`subject`、
`episodes` 两个空目录就是这么来的。

修法不是运行时清理，是 `tests/conftest.py` 里一个 autouse fixture 把
`MetaCache.root` 钉到 `tmp_path/meta-cache`。只钉缓存根，不动 Settings——
那一千多个测试都读 Settings，动它风险大。唯一需要真实解析路径的
`test_the_cache_lives_next_to_the_config` 打 `real_cache` 标记豁免
（`addopts` 带 `--strict-markers`，所以标记必须先在 pyproject 里注册）。

验收：跑完 96 个 Bangumi 测试后，真实缓存目录一个字没动。

### 前台检查器的 bug（`tests/test_frontend_assets.py`）

`_JS_REGEX_PRECEDERS` 里有 `return`，但扫描器把**所有**关键字一律降级成空格，
于是 `return /\.(mp4|mkv)/i` 的正则体被当成标识符，`mp4`、`mkv`、`lastIndex`
之类全跑进「未定义标识符」列表。改成：关键字若在 preceders 里就保留原样。
负向验过——加一个 `definitelyNotDefined(1)` 调用，检查器照样会红。

### 假 DOM 的 `innerHTML` 语义

`check-bangumi-js.mjs` 的假元素原来设 `innerHTML = ''` 不清 `children`，导致多次
渲染后子节点累积，断言读到的是上一次的节点（空态 div 没有子节点，直接
TypeError）。改成赋值 `innerHTML` 就把 children 清空，跟真实 DOM 一致。

### Issue #1 —— 扫码登录报 8821（2026-11-07）

**现象**（用户贴的 `login-debug.log`）：

```
poll api:  code=801 msg='等待扫码'
poll api:  code=802 msg='授权中'
poll eapi: code=8821 msg='请切换其他登录方式或升级新版本再试'
```

3.3.0 用同样的端点拿到的是 `code=803`（授权成功）。

**定位**：不是身份 cookie 的问题，也不是轮询循环的问题（循环遇到未知码会
继续轮询）。是**登录端点的形态变了**，而我们还在用旧形态：

| | 旧（3.3.0 能用） | 新（3.14.0 被拒） |
|---|---|---|
| 票据类型 | `type=1` | `type=3` |
| 主机 | `interface.music.163.com` | `interfacepc.music.163.com` |
| eapi 身份 | body 里只有 `key`/`type` | body 带 `os`/`verifyId`/`deviceId`/`header` |
| 身份 | cookie `os=pc appver=8.9.70 channel=netease` | header `os=osx appver=3.1.9 buildver=3364` |

`39746c2` 把 eapi 身份换成了从 IDA 逆向出来的 macOS 桌面端身份
（`os=osx/appver=3.1.9`），`206804d` 又把 session 里的身份 cookie 删了。
对普通端点这两处都是对的（喜欢接口会因为身份 cookie 报 524），但**登录
端点不吃这一套**：它要的是电脑客户端的身份。

**证据**：2026-11-07 实测。同一套代码，用 `os=osx/appver=3.1.9` 轮询，
等待扫码和等待授权都正常（801/802），**手机确认的那一刻**才被拒（8821）；
换成 PC 身份（`os=pc/appver=3.1.17.204416`）+ `type=3` + interfacepc，
unikey 和轮询都正常（实测 801）。

同行的两个实现独立得出了同一个结论（2026-10 的记录）：
`NeteaseCloudMusicApiEnhanced` 的 `login_qr_key`/`login_qr_check` 用
`type: 3`，`GuitaristRin/Ncrust` 的 `spec/tools/qr-login.mjs` 写得更直白：
「weapi type=1 的 unikey 会被回 -462（风控校验），改走 eapi + PC 客户端身份
+ type=3，打 interfacepc」。

**修法**（`src/core/crypto.py` + `src/auth/login.py`）：

* 新增 **PC 身份**，与 macOS 身份完全分开：`build_pc_header()` 出
  `os=pc / appver=3.1.17.204416 / osver=Microsoft-Windows-10-... /
  versioncode=140 / channel=netease / resolution / buildver / requestId`，
  UA 是 `NeteaseMusicDesktop/3.1.29.205117`，deviceId 是 26 字节随机 hex。
* unikey 与轮询都走 **eapi + PC 身份 + type=3**，打 `interfacepc.music.163.com`。
* body 是 `{...data, e_r: false, header}`，**不加** macOS 那套
  `os=OSX/verifyId/deviceId`——登录端点不吃它们。
* 同一个 header 也放进请求的 `Cookie` 头，两边必须一致。
* cookie 除了 body，还从 **响应头的 Set-Cookie** 取（参考实现是这么拿的）。
* 登录用的 PC 身份 cookie **不进 session jar**：`_post_eapi_pc` 每次都把
  `os/appver/channel` 从 jar 里剔掉，否则「喜欢」接口又会 524。
* 备用通道（plain GET）保留，也改成 `type=3`，实测两个主机都认。

**没验的部分**：手机扫码确认那一步本地做不了（需要真人）。代码路径、
请求形态、unikey 与轮询都实测过，803 那一跳要用户自己扫一次。

### Issue #2 —— 大歌单查询崩（2026-11-07）

**现象**（用户贴的栈）：

```
File "src\gui\bridge.py", line 1045, in _track_payload
TypeError: sequence item 0: expected str instance, NoneType found
```

**根因**：`a.get("name", "Unknown")` 只在**键不存在**时给默认值。网易云在
大歌单里给某些 artist 一个**键存在但值为 null** 的 name，于是 join 收到
None，抛 TypeError。整个歌单（917 首）一条都读不出来。

**修法**：`str(a.get("name") or "Unknown")`——`or` 让默认值赢过 null。

**测试**：`tests/test_playlist_null_artists.py`，6 项，含一个 917 首的整单。
反向验证：退回原写法被抓、空列表不兜底被抓。

### Bangumi 的三个界面问题（2026-11-07）

**点下载链接没反应**：资源链接渲染成 `<a target="_blank">`，而 pywebview
默认不开第二个窗口，那个链接点了什么都不会发生。改成拦截 click，调
`state.api.open_external(url)` 交给系统浏览器。

**不能在线播放**：Bangumi 不托管视频，但用户配的资源站给的是**直链**。
在 `mediaserver` 加了 `/bgm-media?u=` 代理：转发 `Range`（播放器先要开头
一段再要剩下的），`Referer` 设成**资源站自己的地址**（不少资源站只把
文件发给带着自己 Referer 的请求，而网页里的 `<video>` 设不了 Referer）。
前端加一个内联 `<video>`，直链多一个「播放」按钮。

**详情不能滚**：`.bangumi-detail` 是 `.bili-page` 的**兄弟节点**，不是它的
子节点，所以没有继承那个滚动容器（`overflow-y: auto`），内容超出窗口就
够不着。给 `.bangumi-detail` 补上 `min-height: 0; overflow-y: auto;
overscroll-behavior: contain`。实测：clientHeight 590 / scrollHeight 3236，
scrollTop 从 0 移到 500。

### 已知未完成

1. 资源站模板的 `{ep}` `{title}` 占位符在详情页点集时才填，搜索页只填
   `{keyword}` `{subject_id}` `{name}` `{name_cn}`
2. 队列没有断点续传，也没有并发数配置（刻意的：串行是安全选择）
3. 没有真正的多镜像自动切换——主机不通时会报错让用户自己换，不静默重试
4. 真实网络验收脚本在 `~/.hermes/cache/scratch/bgm_live_verify.py` 与
   `bgm_download_verify.py`，不在仓库里

## 收藏夹改成分页（v3.20.0）

原来是「累加 + 加载更多」：翻到第 8 页时前面 7 页两百多条全留在 DOM 里，
越往后越卡，而且翻不回已经看过的位置，只有一条单行道。每页 30 条写死在
`loadBiliFavoriteVideos` 里，改不了。

现在是页码：上一页 / 第 N / M 页 / 下一页 / 每页条数。翻页**整页替换**，
格子里只有当前这一页。

几个必须知道的点：

- **每页条数上限 40，不是随便定的。** `/x/v3/fav/resource/list` 的 `ps=41`
  回来是 `code -400 请求错误`，而一个把非零 code 变成 `[]` 的包装会把它
  渲染成「收藏夹是空的」。`favorite_videos` 里已经 `min(..., 40)` 夹住了，
  界面的下拉也只有 10/20/30/40 四档。
- **页数要总数才算得出来。** 后端从 `data.info.media_count` 取 `total`，
  界面用 `ceil(total / pageSize)` 算。接口不回 `info` 时 `total` 是 0，
  这时标签只写「第 N 页」，下一页由 `has_more` 决定——不编一个假总数。
- **换页清空勾选。** 批量下载/移动/移出用的是 `selectedBiliFavTracks()`，
  它按 `biliFavorites.items` 过滤。整页替换之后，上一页勾的条目已经不在
  `items` 里，留着勾选会让「N 条已选」和实际被处理的数量对不上，而且是
  静默的——操作成功但少做了几条。
- **批量操作之后重读当前页，不是回第一页。** 移出几条之后跳回第一页会把
  用户翻到的位置丢掉。
- 重试按钮重读当前页，不是回第一页。

`localStorage` 在这个项目里是死的（每个 pywebview 窗口各自独立的 JS 上下文），
所以每页条数没有做跨会话记忆。要做的话得走 settings。

测试：`scripts/check-bili-fav-paging.mjs`（33 项），注册在
`tests/test_node_checks.py` 和 `.github/workflows/build.yml` 两处。
它把真实的 `zh_cn.json` 注入 `state.translations`，否则 `t()` 会返回键名，
「第 2 / 4 页」这种断言永远不可能对。

## 番剧播放源（Kazumi 规则，v3.21.0）

用 Kazumi 那套社区规则去第三方站点找番、取章节、找播放地址。

### 规则格式

`Predidit/KazumiRules` 的 JSON，一条规则用 XPath 描述三件事：搜索地址
（`@keyword` 占位）、搜索结果（`searchList` / `searchName` / `searchResult`）、
章节（`chapterRoads` / `chapterResult`）。字段随 API 版本增长，仓库里同时
存在 api 1 到 9，所以按字段名容错读，认不出的留在 `raw` 里。

几个必须照抄的细节：字段名是 **`muliSources`**（少个 t，Kazumi 自己的拼写），
隐私位、`deprecated` 之类都是可选的。

### 用了 lxml，这是有理由的

规则是 XPath，而且真实规则里位置谓词 `[n]` 出现了近两百处、`contains()` 二十
多处、还有并集和轴。标准库 `ElementTree` 只认一个子集，位置谓词语义也不同。
自己写一个引擎，出错时是**静默返回空节点**——比多一个原生依赖糟得多。

决定前拿全部 87 个规则文件、394 个 XPath 表达式验过：lxml 编译通过 392 个，
失败的 2 个是**仓库自己的规则写错了**（把 CSS 的 `[@class*='x']` 当 XPath 写、
只剩一个 `//`）。这两条会被记进 `Rule.problems` 而不是让整个仓库不可用。

打包要注意：`main.spec` 里加了 `lxml` / `lxml.etree` / `lxml.html`，原生扩展
静态分析看不全。

### 子表达式必须改成相对路径

**这是最容易写错、又最难发现的一处。** 规则里的 `searchName`、`chapterResult`
大量写成 `//div/...`。XPath 里 `//x` 在某个节点上求值仍然是**全文档**搜索，
不是"这个节点里面"。照原样用的话：

- 每条线路都会返回全站所有剧集，`chapterRoads` 形同虚设；
- 每一行搜索结果都会取到页面上第一个标题。

而且不报错，界面看起来还挺正常。所以 `relative()` 把这类表达式改成 `.//x`
（`/self::x` 改成 `self::x`，并集逐段处理），只对子表达式这么做。

### 播放地址：规则里没有

Kazumi 是 webview 里 hook JS / 拦请求拿到的（README 的 "JavaScript hook-based
parser"）。这里做不到，退一步做两件事：正则扫页面源码找 m3u8/mp4/flv，以及
按属性找（`src` / `data-src` / `data-url` / `data-video` / `data-player` /
`data-original`）。

**两个坑：**

- 地址常写在 JSON 里、斜杠是转义的（`https:\/\/...`）。正则必须允许反斜杠，
  解转义发生在匹配之后，那时已经太晚。
- 按属性找要**按属性选元素**，不是按标签。播放地址常挂在 `<div data-src>` 这种
  懒加载容器上，只扫 `video`/`source` 会漏掉一大半站点。

用户自己配了 `stream_patterns` 时，内置的扩展名白名单不再否决它——他写了那条
正则说明他知道自己要什么。

找不到流是**正常结果**，如实告诉用户「地址可能在脚本里拼出来的」，不假装能播。

### 网络开关

- `skip_ssl_verify`：同时作用在规则拉取和 `/bgm-media` 代理上，默认关。
- `auto_mirror`：GitHub raw 依次试 `gh-proxy` / `ghproxy` / `ghfast`，默认关
  （用户自己走代理时多试几个只会更慢）。
- 请求间隔沿用 `request_interval`。

### 媒体服务器

`/bgm-media` 加了 `ref` 参数：站点要的是详情页的 Referer，不是播放地址自己的
域，所以不能就地推。没给 `ref` 才退回原域。

### 三个界面契约

`tests/test_bangumi_source_ui.py` 钉住三件事，它们的共同点是**不报错**：
桥方法不存在（TypeError 被 try/catch 吞）、元素 id 不存在（`null.hidden`
静默失败）、i18n 键不存在（原样显示键名）。只能静态比对。

### 已知边界

- 地址在 JS 里运行时拼出来的站点拿不到流。要覆盖它们得做 webview 请求拦截，
  这次没做。
- 规则仓库里真有写错的规则，坏在哪记在 `problems` 里，界面上不显示细节。
- 没有在真实站点上跑过一遍完整链路（搜索→章节→播放），第一次用请自己确认。

## 分P / 收藏夹总页数 / Hi-Res 开关（v3.22.0）

### 收藏夹分页看不到总页数

`favorite_videos()` 在核心层就算好了 `info.media_count`（整个收藏夹的
条数），前端也早就有 `bili.page_status` = 「第 {page} / {pages} 页」的
文案，缺的是**桥接层没把 `total` 传出去**——前端 `Number(undefined) || 0`
拿到 0，`pages` 恒为 0，于是永远走 `page_status_unknown`。

一条字段的事，但它说明了一类问题：前端写好了、核心算好了，中间的传输
丢了值，两边都不会报错。测试里钉住桥接层的返回值，而不是只测核心。

### 分P（选集）

普通投稿也能有多集：合集投稿和「分P」在接口里是**同一个 `pages` 数组**，
每条带 `cid`。之前完全没解析它，所以一集 40 分钟的视频只能看第一集。

- `_from_view()` 解析 `pages`（字段名是 `part`，不是 `title`）
- `video_streams(bvid, quality, with_muxed, cid=0)` 和 `audio_url(..., cid=0)`
  接受指定集；`cid=0` 时用视频自己的默认集
- 下载器 `_resolve(bvid, cid)` 一路透传，文件名后面补上集名，几集不会
  互相覆盖
- 播放窗口多一个「选集」下拉，只有一集时整条隐藏

**兼容写法**：`cid=0` 时**不传**这个参数。测试替身和旧客户端没有它，
无脑多传一个关键字参数会让它们 TypeError——那个异常在桥里会被当成
「取流失败」，界面只显示错误。

### Hi-Res 开关

`QUALITY_ORDER` 里本来就有 `hires`，问题不在请求，在**它的失败方式**：
这首歌没有 Hi-Res 版权时接口照样回 200，只是音质低一级。用户看不出
区别，带宽白花。

所以加的是「允许 Hi-Res」开关，默认关：关掉时 `cap_quality()` 把请求
压在 `lossless`，下载和在线播放共用这一个开关。

设置写盘走 `_as_bool`——界面传的是 JSON，`"false"` 进 `bool()` 是 True，
不处理的话用户关掉了、重启又自己开。


## B 站视频全部播不了：参数的个数（v3.23.0）

用户报「无论什么视频都提示没能拿到这个视频的播放地址」。不是取流接口挂了，
是**函数签名和调用点的参数个数对不上**：

```js
// bili-stream-loader.js
api.get_bilibili_video_streams(bvid, quality, cid || 0)   // 三个
```
```python
# bridge.py
def get_bilibili_video_streams(self, bvid, quality=0):    # 两个
```

v3.22.0 加分P 时，`cid` 加到了前端和 `BilibiliBridge.video_streams`，中间的
`GuiBridge` 包装漏了。pywebview 按位置喂参数，多一个直接 `TypeError`，JS 那边
只是一次 promise 拒绝：界面看到的就是「取流失败」，看起来跟网络问题一模一样。

**修法**是补上第三个参数并透传。**真正值钱的是 `tests/test_bridge_arity.py`**：
它扫 `src/gui/assets/*.js` 里每一处 `api.xxx(...)`，用括号配平数出顶层参数
个数（字符串里的括号先抹掉），再和 `bridge.py` 里每个 `def` 能收的位置参数
比。把 `cid` 改回去那两条断言立刻红——这个洞以后不会再静默出现。

## Pixiv（v3.23.0）

接口全部走 `www.pixiv.net/ajax/*`，登录态就是一个 `PHPSESSID` cookie。
完整的事实、坑和逐条验证结论写在 `docs/pixiv-notes.md`。三条最要紧的：

- **详情和列表的字段名不一样**：列表 `url` / `userId` / `tags: ["a"]`，
  详情 `urls.*` / `tags: {tags: [{tag}]}`。`normalize_work()` 是唯一出口。
- **`/ajax/*` 的失败是 HTTP 200 + `error: true`**，`body` 还可能是空数组。
  `/ranking.php` 和两条老 PHP 路由没有包络、字段是下划线风格。
- **图片必须带 `Referer: https://www.pixiv.net/`**，`<img>` 设不了请求头，
  所以走媒体服务器的 `/pixiv` 路由（主机白名单 + 磁盘缓存）。

## 更新包：进度、速度、借 SDM（v3.23.0）

`src/core/update_fetch.py`。判据是「能不能借」：macOS + `sdm` 在 PATH +
`sdm ping` 有回答 + **没有打开忽略证书校验**。

最后一条是硬的：`sdm add` 只有 `--referer/--filename/--category/--threads`，
**没有「不校验证书」这一档**。开着忽略证书还硬让 SDM 下，结果是每次连接都
证书失败，用户看到一个不动的进度条。所以这种情况直接走内置下载。

SDM 有自己的下载目录，命令行没有「下到这个路径」，所以流程是「按文件名下 →
等完成 → 把文件 move 过来」。退回内置之前会 `sdm cancel`，但只掐**非终态**
的：`failed` / `cancelled` 已经结束，取消没有意义；`awaiting_new_link` 还占着
任务槽，必须掐。（这条一开始测试写反了，改的是测试不是代码。）

进度推到界面每 0.25 秒一次：一个几十兆的包会回几千次进度回调，每条都是一次
`evaluate_js`，不限频界面会跟着掉帧。


## Pixiv 进公共位置（v3.24.0）

Pixiv 一开始是自带一套东西的：自己的登录框、自己的设置、自己的详情面板。
用户的原话是「Pixiv 账号那么特殊啊？不能账号中心统一登录注册和管理啊」——
所以这一版把它拆开塞进各处该在的位置。

- **账号中心**：`app.js` 的 `accountCenter` 多一张卡，刷新走
  `refreshPixivAccountCard()`。Pixiv 没有二维码也没有密码框（它的登录就是
  「开一个真的 pixiv 页面让人自己登」），所以卡里只有「登录 / 注册 / 粘贴
  PHPSESSID」三条路。登录窗口登好之后 `pixiv.js` 会
  `dispatchEvent('pixiv-state-changed')`，卡片跟着刷——两个文件之间只有这一个
  事件，不互相直接调用。
- **设置**：从「Pixiv 页面里的一段」搬进设置弹窗的 `data-panel="pixiv"`。
  **同一个设置在两个地方出现比没有设置更糟**：改一处另一处不动，用户以为开关
  没生效。搬走的时候把页面里那份删掉了，`tests/test_pixiv_surfaces.py` 里
  有一条数 `id="pixiv-nsfw-mode"` 出现次数。
- **聚合搜索**：第三个来源。Pixiv 只有一页（它的搜索按相关度给一屏），所以
  它不参与翻页，`combinedExhausted()` 把它算进「翻完了没有」，只选一个来源
  的时候另外两个当场置成结束——不然「没有更多了」那一行永远不出现。
- **详情页**：见下一节。

## 详情页为什么会「各种元素重叠」（v3.24.0）

不是运气不好，是布局方式错了。原来是 `.pixiv-detail` 一列 flex，舞台用
`max-height: 62vh` 定高，脚注再往下堆。窗口高 760 时大概刚好，窗口一矮、
描述一长，总高超过容器就开始滚，几块互相压。

改成 grid 三行：`auto / minmax(0, 1fr) / auto`。`minmax(0, 1fr)` 是关键——写成
`1fr` 的时候内容撑开的最小高度会把行顶高，等于没限制。中间那行再分两栏
（舞台 + 侧栏），舞台 `img` 用 `object-fit: contain` 吃满，侧栏 `overflow-y: auto`
自己滚，谁都不压谁。窄窗口（<900px）改成上下排，而且舞台给
`minmax(240px, 1fr)`——给 `auto` 的话画面会被侧栏挤成一条缝，那是「重叠」的
另一种样子。

验收是量出来的，不是看出来的：1280×760 / 880×620 / 1024×520 三个尺寸下取
`.pixiv-detail-head` / `-body` / `.pixiv-stage` / `-side` / `-foot` 的
`getBoundingClientRect()`，断言相邻块的边界不交叠、页面不出现纵向滚动。

## i18n 的顶层键不许带点（v3.24.0 踩到）

加文案时用 `data.setdefault("pixiv.page_size", "每页数量")` 写在了**顶层**，生成了
`"pixiv.page_size": "..."` 这样的扁键。`flatten_translations()` 摊平之后跟嵌套
写法长得一模一样，键位对比全过——**但运行时 `t()` 是顺着层级找的**，找不到就
把 `pixiv.page_size` 原样显示到界面上。

`tests/test_i18n.py::test_no_dotted_keys_at_the_top_level` 就是挡这个的：顶层键
带点直接红。加文案一律按 `data[family][key]` 写。

## 设置存不进去：根因在三处，不在一处（2026-11-16）

用户报了两个存不住的设置：自动更新里的「借 SDM 下载更新包」，Pixiv 设置里的
「搜索时向服务器请求素材（R-18）」。

看着像前端问题，实际三处都在别的地方，**只修一处不生效**：

1. **`src/gui/bridge.py` 的保存白名单漏键**。`update_settings("ui", ...)` 有一份
   自己的允许键集合，`update_use_sdm` 和 `update_threads` 不在里面，`_clean` 把
   它们当未知字段丢掉。前端发过去了，后端静默扔掉，界面上的值纹丝不动。
2. **`get_settings()` 缺 `pixiv` 顶层段**。回包里没有这一段，前端打开设置
   弹窗时拿不到真值，只能拿 HTML 的默认值填表——用户点保存，把默认值写回去。
   这就是「怎么改都存不住」的完整链条。
3. **`src/config/settings.py::_normalize()` 把 `include_r18` 清零**。
   `nsfw_mode == "hide"` 时无条件 `pixiv.include_r18 = False`，用户显式勾选
   被静默改写。

还有一条容易漏的：**设置弹窗每次打开都要重新拉一次**。控件是从 HTML 默认值
起步的，不重拉就填，屏幕上显示的是上一次的残留值。现在两个入口都走
`openSettingsModal()`，它会调 `loadSettings()`。

**`include_r18` 和 `nsfw_mode` 从此解耦**：前者管「要不要向服务器要 R-18」，
后者管「拿到了怎么显示」。hide 模式下底层 `_search_mode()` 仍然返回 `safe`，
所以保留 `include_r18 = True` 不会绕过隐藏。之前那条「hide 就强制清零」的规则
是在替用户做决定，改掉之后显式选择才不会被吃掉。

## 测「设置存不进去」不能只测后端（2026-11-16）

上面三个根因里，第 2、3 条都发生在浏览器里，只测 Python 抓不到。所以前端
也要有行为测试，做法是**从真实源码里把函数抠出来跑**，不另写一份 mock：

- `scripts/check-settings-form.mjs`：按花括号配平从 `app.js` 里抠出
  `setValue` / `setChecked` / `fillSettingsForm` / `saveSettings` /
  `openSettingsModal` / `loadSettings`，喂一份假的服务器回包，断言控件真的
  被填成回包里的值、真的把字段发出去、真的在打开弹窗时重拉。

抠函数有两个坑：`async function` 要连 `async` 一起抠（否则里面的 `await`
语法错）；`vm` 里顶层 `const` 不在 sandbox global 上，要显式注入。

## Pixiv 全屏查看器（2026-11-16）

点详情页的大图进全屏。三条要求各有各的坑：

**等比例放大**。前景图片用 `max-width/max-height: 100%` + `object-fit: contain`
吃满窗口，长宽比不变，占不满的地方留白。留白处不是纯黑：背景层放同一张图，
`cover` + `blur(28px)`，所以暗色图也不会显得突兀。

**缩放要用 transform**。改 `width`/`height` 会让浏览器每帧重排，滚轮和拖动
都会掉帧。`translate(x, y) scale(s)` 走 GPU 合成层，拖起来是顺的。
缩放值 1 表示「按窗口适配」，范围 0.1 ~ 12。

**缩放锚点**。光标下的那个点必须钉住不动。屏幕坐标和图像坐标是两套，
混用会让图在缩放时往一边漂：

```
screenX = clientX - 舞台中心X
imageX  = screenX - offsetX          （offsetX 是缩放前的偏移）
缩放后   offsetX = screenX - imageX * ratio
```

**滚轮和触控板要分开算**。鼠标滚轮一格 deltaY 约 120，触控板捏合只有几，
用同一个除数要么滚轮太猛、要么捏合几乎没反应。捏合在浏览器里报成
`ctrl+wheel`，按 `event.ctrlKey` 分流。单次缩放的幅度还要封顶（0.5 ~ 2）：
触控板甩一下的 delta 能到几百，不封顶的话一甩就直接顶到最大倍率。

**换页必须先撤旧图**。`image.removeAttribute('src')` + 显示「加载中」，
新图 `onload` 了才显示新图。直接覆盖 src 的话，旧图会一直挂在新图到达之前，
用户看着就像翻页没生效。顺便说一句：只改 src 不撤掉旧图这个区别，用
「src 等于新值」这种断言是测不出来的——得单独断言旧 src 被**移除**过。

**键盘不能两套一起管**。查看器开着的时候，详情页的 keydown 监听器要直接
return，不然一次方向键既翻查看器又翻详情页。

行为测试在 `scripts/check-pixiv-viewer.mjs`（真实 `pixiv.js` 加载进 vm 驱动），
14 种坏实现全被抓住。
界面的契约（元素 id、文案键、样式、z-index）在 `tests/test_pixiv_viewer.py`。

## 反向验证：改副本，不改源码树（2026-11-16）

> 这类脚本已于 2026-11-26 全部删除，理由见文末「变异测试移出测试流程」。
> 下面记的是当时踩的坑，跟那套流程本身无关。

脚本把源码复制到临时目录再改，跑完删掉。
不碰源码树，所以跑到一半被杀也不会留下改坏的代码——上一轮用「临时改源码
再还原」的方案就踩过这个坑，被用户明确拒绝过。

改副本之后要盯一件事：**片段必须还能在源码里找到**。重构改了那一段，脚本
会报 `the snippet is not in ...`，整轮一条都没跑。脚本对这种失败要单独报
（`[SKIP]` + 非零退出），不能混进「抓到」里——量具坏了不是「没抓到」。

另外，断言不能从被测的状态反推自己。锚点那条我一开始写成
「用 state.offsetX 反推 imageX 再算回来」——那等于把被测公式重排一遍，
改成什么样都对。得在测试里**独立算出期望值**再比。

## B 站私信的图片（2026-11-25）

私信发图片是**两步**：先把图片传上去，拿到地址，再把地址作为一条
`msg_type=2` 的消息发出去。

**图片走的是第三个网关** `customerservice.bilibili.com`。私信的文字消息
在 `api.vc.bilibili.com` 上，但图片上传那条路由只存在于客服域名下，
往 `api.vc.bilibili.com` 上 POST 是 404。路由、字段名（multipart 的
`file`）、`msg_type=2`、`content` 里图片地址的字段名是 `url`——这四样都是
从 B 站私信应用自己的前端打包文件里读出来的，不是猜的。

读侧要分开看：**`content` 里有 `url` 才算图片**。别的卡片消息
（`{"title": …, "text": …}`）的 `msg_type` 同样是 2，按图片处理就会丢掉正文。
会话列表里最后一条是图片时给 `[图片]` 占位，不然界面上是一串 JSON。

**没有拿真实账号打过这些接口**，只验证到「路由和参数名对得上」：匿名 POST
上传路由回 `code 1200201 获取用户信息失败`，说明路由活着、multipart 的字段名
对，只差登录态。真机上第一次发图片时要看的是：B 站现在收不收这个上传路由，
以及收下来的 `content` 里字段名有没有变。

反向验证 10 条全抓（改副本，不改源码树）。其中一条一开始是打偏的：把
「发送失败要报错」那个分支改坏，测试却全绿——因为上传失败早就 return 了，
那个分支在图片这条路上根本走不到。
**改坏要打在会走到的分支上**，否则测的是另一条路。

界面那侧另有一个 node 检查（`scripts/check-bili-im-picture.mjs`），从真实的
`app.js` 里抠出函数跑，假 DOM 的 `appendChild` 按真语义做（移动节点而不是
复制）。4 处前端改坏全红。

## 发私信的路由换过了（2026-11-26）

用户实测 v3.29.0 报「B站现在没有开放发私信的接口」——那是 404 分支的提示，
说明发消息那条路由已经没有了。老笔记里留着两条候选
（`/session_svr/v1/session_svr/send_msg` 和 `/sess_svr/v1/sess/send_msg`），
两条都是死的。

重新扒了一遍 `message.bilibili.com` 的打包文件，真路由是
`/web_im/v1/web_im/send_msg`，而且**表单格式也变了**：每个字段都带
`msg[...]` 前缀，查询串里另外要带 `w_sender_uid` / `w_receiver_id` /
`w_dev_id`。图片上传也从客服域名挪到了主站的
`/x/dynamic/feed/draw/upload_bfs`，文件字段名是 `file_up`（不是 `file`）。

**教训**：路由和字段名这种会变的东西，抄一份旧笔记不够，要对着当下的
前端实现抄。而且**匿名探针能分清「路由没了」和「参数不对」**：404 是路由
没了，`code -101 账号未登录` 是路由活着、只是没登录态。这次三个路由
（旧的 send、新的 send、旧的 upload、新的 upload）各打一次匿名请求，
四个结论全对上了，不用真账号。

又一条：这次改完跑反向验证，「发送失败要报错」那条改坏**存活**了。查下来
是测试自己写错了——上传路由还是老的，上传先失败，根本走不到发送那步，
那条断言一直是空的。**改坏存活先查测试，再查实现**。

## 作品卡片的大小可以调了（2026-11-26）

设置里加了「作品卡片大小」（小/中/大），B 站和 Pixiv 的作品列表一起变。
两边的列表用的是同一个网格类（`.bili-grid`），所以一个设置两边生效：
类挂在 `<body>` 上，CSS 改 `grid-template-columns` 的 `minmax()` 下限。

小 132px / 中 180px（默认，不写类）/ 大 248px。中号是默认值，所以
「不写类」就是中号——省掉一次多余的类名切换。

## 私信发出去两遍、顺序还反了（2026-11-26）

用户实测：点了发送，**没有立刻的反馈**，又点了一次，结果发出去两条；
而且**最后发的那条显示到了最前面**。

三个原因，一个是交互，两个是协议：

- **没有立刻的反馈。** 输入框是发完才清的，消息也是等服务端回答完才出现。
  现在改成：点发送就把输入框清掉、立刻把自己那条显示在会话末尾（乐观回显），
  服务端回答之后再刷新一次。**输入框清空本身就是防连点的机制**——第二次点击
  时里面已经没有内容可发了。图片那条路径没有输入框可清，所以它自己要一把锁，
  不然第二次点击会再开一个文件选择框。
- **顺序反了。** 服务端给的 `messages` 是**最新在前**，网页端 reverse 之后才
  显示（`e.inverse ? u(r.items.reverse()) : u(r.items)`）。这里照抄：后端
  `items.reverse()`，界面上就是最旧在上、最新在下。
- **图片没发出去。** 上传那一段只在 HTTP 层失败时才记日志，服务端回了一个
  非零 code 的话日志里什么都没有——所以看不出是哪一步被拒的。现在把 code 和
  服务端的原话都写进日志，另外加了 20 MB 的大小守卫（私信应用自己也是这么
  挡的），并且失败时把原因同时写在面板里，不只是弹一下就消失的 toast。

反向验证在这一轮又逮到一条**空断言**：把「发送失败要报错」改坏，测试是绿的
——因为那条测试里的上传路由还是老的，上传先失败，根本走不到发送那步。
**改坏存活先查测试，再查实现。**

## 2026-11-26 · 变异测试移出测试流程

**变异测试（把实现改坏，看测试会不会红）从流程里移出，相关脚本全部删除：**

- `scripts/check-backup-mutations.sh`
- `scripts/check-bili-im-mutations.py`
- `scripts/check-hires-mutations.py`
- `scripts/check-pixiv-fixes-mutations.sh`
- `scripts/check-pixiv-viewer-mutations.mjs`
- `scripts/check-settings-form-mutations.mjs`
- `tests/test_settings_save_mutation_check.py`（在内存里替换实现的写法，不是常规测试文件，但同样是变异测试）

**为什么移出**：维护成本高，实际收益有限。

成本是实打实的：那些脚本靠**按字面片段替换**源码来「改坏」实现——
源码里那一行改了字、挪了位置、重构了一次，脚本就找不到片段了，得跟着改
一遍。改一次源码要改两处，量具自己在慢慢腐化。

收益有限：它证明的是**「测试不是摆设」**，不是**「需求被覆盖」**。断言会红
只说明断言没写空；需求本身有没有测到，它答不了。而 ncm 这边真正抓到的产品
bug，没有一次是变异测试先发现的。

**留下的**：行为测试（`scripts/check-*.mjs` 那批）全部保留，一行没动。那些
才是真正在测功能的——从真实源码里把函数抠出来，喂假 DOM，跑断言，测的是
实现本身的行为。变异测试是量具，行为测试才是被量的东西。



## 2026-11-30 · Bangumi 播放源：ECH、弹幕、批量下载

### ECH（加密 Client Hello）

**它解决什么**：SNI 墙认的是 ClientHello 里明文的那一段服务器名。ECH 把
这一段加密，墙看到的只是一个中转域名，正要访问的站点名不在这条连接里。
规则仓库（`raw.githubusercontent.com`）和各个镜像站在某些网络下正是这么被
挡住的。

**实现方式是换传输层，不换业务代码。** `src/core/ech.py` 的 `http_get()` 是
唯一的出口：

| 情况 | 走哪条路 |
|------|----------|
| `ech_enabled` 关着 | `requests`（原来的路） |
| `ech_enabled` 开着，本机有支持 ECH 的 curl | 那个 curl（带 `--ech`） |
| `ech_enabled` 开着，但没有这样的 curl | 退回 `requests`，并把原因讲清楚 |

两条路返回同一个 `EchResponse`，所以 `BangumiClient`、`Fetcher`（规则仓库和
页面）不用知道自己脚下换没换。设置里两个键：`bangumi.ech_enabled`（默认
**关**）、`bangumi.ech_curl`（指定用哪个 curl，留空自己找）。

**为什么必须靠外部 curl。** ECH 发生在 TLS 握手的最前面：ClientHello 要先
被加密才能发出去。标准库的 `ssl` 不给这个口子，Python 生态里也没有把 ECH
暴露出来的 TLS 绑定（本机 Python 3.14 的 `ssl` 是 OpenSSL 3.6.3，ECH 是
OpenSSL 4 才有）。能发 ECH 的是用 BoringSSL 或 OpenSSL 4 编出来的 curl：
curl 8.16 起在 `configure.ac` 里检查 `SSL_set1_ech_config_list`，有就把
`USE_ECH` 打开——**而且要 `--enable-ech` 才查**，不传就是没有。

**探过的路**：

| 方案 | 结果 |
|------|------|
| macOS 自带 `/usr/bin/curl`（8.7.1，SecureTransport） | 没有 `--ech` |
| Homebrew 的 curl 8.23（依赖 `openssl@4` 4.1.0） | 选项表里有 `--ech`，但**构建时没开**：报 "the installed libcurl version does not support this" |
| `curl_cffi` 0.17 自带的 libcurl（8.23.0-IMPERSONATE，BoringSSL） | `CURLOPT_ECH` 收下就回 `CURLE_BAD_FUNCTION_ARGUMENT`（43），它那个构建也没开 |
| Node 26 的 `tls` | 没有 ECH 的接口 |
| 纯 Python 实现 | 要自己写 TLS 1.3 握手（ClientHello 注入 + 记录层），不现实 |

**能用的那个是自编的。** `curl --enable-ech --with-openssl=<OpenSSL 4>` 编出
来的二进制才带 ECH。本机把它装在 `~/Applications/curl-ech/bin/curl`，程序
的候选路径里有这一条；要指到别处就填 `bangumi.ech_curl`。

**探测是能力探测，不是拿命令输出当数据。** `curl --help all` 里有没有
`--ech` 只用来判断这个二进制行不行，结果缓存起来，不会每个请求都跑一遍。

### 番剧的弹幕

番剧自己不带弹幕，**B 站有**。所以映射是：番名 → B 站搜番剧
（`search_pgc`，主站搜索只回 UGC 稿件，搜番名会得到一堆二创）→ 取那一季
的选集（`bangumi_season`）→ 按集数对上 → 读那一集的弹幕。

**oid 用的是 ep_id（番剧的 aid），不是 cid。** 弹幕接口对普通稿件收 cid，对
番剧收 ep_id。传错了接口不报错，只是安静地返回空——界面上就成了「这个视频
没有弹幕」，看着像没弹幕，其实是查错了地方。实现上把 `ep_id` 当标识传进
`BiliDanmaku.danmaku()`、把 `aid` 放在 `cid` 那个位子上，它就会拿 aid 当
oid 去查。

**集数认出来了却对不上，就当没对上。** 拿别的集来顶比没有更糟。这样上层还
能去看下一季（同一部番在 B 站常常按季分开）。集数根本认不出来的时候才按
序号兜底，而且标出来是「按顺序猜的」。

**弹幕跟着片子走**：下完写在 `<片名>.danmaku.json` 旁边（JSON 存的是每条
弹幕的时间、颜色、模式，程序能原样读回来；ASS 是给别的播放器用的，转换
规则各家不同，没做）。

### 批量下载

规则播放源那一栏可以勾选多集，一次入队。每一集先去找播放地址（慢的是这
一步），再按顺序下——队列一次只下一个，不轰炸那些第三方站点。找不到播放
地址的那一集会单独报出来，不会悄悄少下一集。

### 没做的

- **条目库那一栏（bangumi.lat 的章节）没有弹幕。** 那一栏播的是资源站模板
  给出的链接（多半是网页），不是视频流，弹幕没有落点。
- **ECH 只覆盖 Bangumi 这一摊**（规则仓库、镜像、API）。B 站和网易云没动。
- **弹幕只到「规则播放源」这一栏**，条目库那一栏同上。

## 2026-12-01 · 五组需求落地：弹幕显示区域、聚合搜索多平台、导入导出按节、番剧播放地址

### 弹幕的显示区域

`danmaku_display_area` 三个取值：`full`（整幅）、`top`（上半）、`bottom`（下半）。
它跟「弹幕模式」是两件事：模式说的是弹幕自己怎么画（滚动/顶部/底部/防挡/
精确），显示区域说的是画面里哪一块允许出现弹幕。混在一起就没法既让弹幕
只在底部飘、又不挡住画面中央。

**游标的顺序是个真 bug。** 旧代码先 `cursor += 1` 再判断 `item.time > now`，
于是还没播到的弹幕被永久跳过——拉得到（1406 条）但屏幕上什么也没有。改成
先比时间再推进游标，未来弹幕留在原地等下一帧。主窗口和独立播放窗口两处
都改了。

### 聚合搜索的平台可以多选

`combined.source`（单值）改成 `combined.sources`（数组）。点一下加一个平台，
再点去掉；一个都没勾就算「全部」。原因是「全部」不是第五个平台，而是其余
四个加起来——写成第五个按钮的话，取消勾选之后就没有「全部」这个概念了。

番剧进了聚合搜索，有自己的 loader、行渲染（副标题是放送日期、平台、集数）
和徽标。点结果跳到番剧页。

### 导入导出按节挑选

核心本来就有 `SECTIONS` 清单和 `sections=` 参数，这次把它接到界面上：设置
面板的「账号数据」页签里多一排勾选框，切到那一页才去问后端要节的清单。

**标签键用核心算好的 `backup.section.<编号>`**，不在 JS 里另写一份映射表——
两份真相迟早会对不上。

**节清单跟着文件走。** 写文件时记下这份文件带了哪几节（`sections`），
读回来时照着它答；老文件没有清单就看内容。

**裁剪用的是节的路径。** `BackupSection.path` 是一串路径（`("bilibili",
"folders")`），B站、番剧、Pixiv 的数据在自己的子字典里。裁剪时按路径走，
不能只看顶层键。

### 番剧的播放地址：MacCMS 系站点

规则里**没有**播放地址（Kazumi 是靠 webview hook JS 拿的）。这条路能做到
的是解析页面：

- **MacCMS 系站点（苹果 CMS）**：`player_aaaa` 这个 JSON 里给地址，
  `encrypt` 说编法：0 明文、1 反斜杠转义、2 是 base64 解出来再百分号解码。
  线路表在单独的 `playerconfig.js` 里，键就是 `from` 那个线路号，每条给一个
  `parse` 前缀，地址接在后面。
- **取 JSON 必须按括号配平，不能用正则。** `\{.*?\}` 停在对象里第一个 `}`，
  切出来的 JSON 看着像对的，`json.loads` 才报 `Extra data`，位置还离真正
  的问题很远。找开头的 `{`，然后数括号（字符串和转义要单独处理），切到配对
  的 `}`。

**实测（2026-12-01，真实网络，只读）**：

- 规则仓库索引 18 条规则，规则文件解析正常
- 搜索「葬送的芙莉莲」：7sefun 命中 2 条、章节 20 个；akianime 命中 2 条、
  章节 84 个
- `encrypt: 2` 解出 `https://www.lmm85.com/play/7817_1_1.html`

**章节里混着导航链接。** 规则的章节选择器常常是 `//li/a`，页面导航栏里的
`<li><a>` 也会被选中，混进剧集列表之后点开就是 404——看着像「站点坏了」。
现在排掉三类：占位链接（`javascript:`、`#`）、详情页（`/show/638133.html`
是整部番不是第 1 集）、站内的功能页（`/ranklist/`、`/search/` 这些路径段）。

**规则本身对不上站点的**，那是站点那边的事，通用代码救不了：baimao 的
`chapterRoads` 指向的就是导航栏那个 `ul`，清掉导航链接之后那一栏是空的。

### 播放页不是媒体文件

`.html` 结尾的地址是播放页，真正的媒体文件在它后面。有些站点把地址放在
页面的 JS 里（甚至是 jsjiami 混淆的），静态拿不到。

**用 webview 跑那一页。** 开一个看不见的窗口加载播放页，注入一小段脚本，
脚本在那一页自己的上下文里跑，地址一变就通过 pywebview 的 `js_api` 报回
Python。这一步踩了三个坑：

1. **注入的脚本顶层不能有 `return`。** pywebview 用 `eval(script)` 执行它，
   `eval` 里顶层 `return` 是语法错误，脚本整段不执行——不报错，只是永远
   拿不到地址。
2. **`loaded` 事件不一定触发**（窗口建在 GUI 线程之外时尤其如此）。改成
   自己轮询：每半秒问一次「脚本跑起来没有」，没有就注入一次。
3. **注入完要确认它真的跑起来了。** `evaluate_js` 遇到语法错误会把异常包
   成字典返回，不检查的话就会静默地什么都拿不到。

**这条路的边界**：有些站点的播放页要 Referer 才给内容，webview 设不了请求
头（那是媒体服务器的活），纯 Python 也解不了混淆的 JS。这类站点拿不到
地址，如实说拿不到，不编一个。

### 没做的 / 验不了的

- **弹幕显示区域没在真机窗口里看过。** 只做了静态检查和定向测试。
- **B站评论的写操作（点赞、回复）仍需手测。** 自动测试只验证请求字段。
- ~~**webview 探针在真实播放页上没拿到过地址。**~~ 这一条到 2026-12-02 变了：
  探针在真实站点上拿到地址了，见下一节。
- **ECH 只覆盖 Bangumi 这一摊。** B站和网易云没动。

## 2026-12-02 · 弹幕取不到的真因 + 番剧播放地址真跑通了

### 弹幕「又取不到了」：字号上限把弹幕全滤掉了

**根因不在接口，也不在解析。** B站的普通弹幕原始字号固定是 25（实测一集
284 条，size 分布只有 25）。设置里的「弹幕最大字号」被填成了 14，
`apply_preferences()` 忠实地把 284 条全滤成 0 条，界面写的是「这个视频
还没有弹幕」。

两件事叠在一起：设置把弹幕滤光了，界面还说了假话。

**改了三处。**

- 字号上下限从数字输入框改成下拉框，只有「不限 / 12 / 18 / 25」四个值。
  B站的原始字号就这三档，手打进去的数（比如 14）必然一条都命中不了。
  旧配置里存着的数在下拉框里选不中，按「不限」读。
- 桥接层报出来的 `total`（拉回来多少条）之前前端压根没用。现在前端知道
  原始有多少条，显示为 0 时就能分清「本来就没有」和「被设置滤光了」。
- 空状态改了：原始有弹幕但一条都没显示时，写「这个视频有 N 条弹幕，都被
  你的弹幕设置滤掉了」，并给一个打开设置的按钮。原来的「这个视频还没有
  弹幕」只在原始一条都没有时说。

**教训。** 一个过滤设置把结果清空时，界面不能报「没有数据」——那是把
设置的问题说成数据的问题，用户会去查接口。「拉回来多少条」和「显示出来
多少条」这两个数必须一起送到界面。

### 番剧播放地址：四道坎

上一节说「探针在真实播放页上没拿到过地址」。这一节把地址真拿到了
（7sefun 实测，2026-12-02）。四道坎，每一道的症状都跟原因离得很远。

**一、令牌不是地址。** 苹果 CMS 的 `player_aaaa.url` 有时是一个不透明的
令牌（`1071_0bc33…`、`Doki-4915745f…`），不是地址。老代码把它当地址
交出去，播放器去请求一个必然 404 的东西，而真地址从来没被找过。现在
没有线路模板、裸值又不像个地址时，返回空，不编地址。

**二、线路表要先取。** `player_aaaa.url` 是令牌时，要过
`playerconfig.js` 里的 `MacPlayerConfig.player_list`（键是线路号
`from`，值里的 `parse` 是前缀）才成地址。老代码是「页面上找到东西就
返回」，于是令牌被当成了地址，线路表永远没被取。现在先把线路表取下来
再统一解析。

**三、解析页写在 iframe 上。** 苹果 CMS 的本地播放器（`/static/player/*.js`）
把真正的地址写在 `<iframe>` 的 `src` 上，而且是延时之后才写的。探针原来
只扫 `video` 和 `source`，整个 iframe 这一层看不见。现在也扫 `iframe`，
另外扫 `MacPlayer` 上的字段。

**四、解析页后面还有解析页。** 一层不够：剧集页 -> 播放页 -> 解析页 ->
媒体文件，最多追四层。而且**剧集页本身也要探**：静态解析看不见 iframe，
只探「静态拿到的地址」的话，剧集页上那条真正能走的路就被漏掉了。

**另外两处。** 页面用混淆过的 `href.js` 跳到下一个地址时，探针靠盯着
`location.href` 的变化抓到跳转目标（跳过去之后的页面是新上下文，注入的
脚本没了，所以要一直注入到它跑起来为止）。页面里随便一个广告 mp4 也会
被扫出来，所以候选按来源排序：播放器标签上的地址优先，扫全文找到的靠后，
拿到媒体地址就只留媒体地址。

**实测（2026-12-02，真网络）**

| 站点 | 搜索 | 章节 | 播放地址 |
|---|---|---|---|
| 7sefun | 2 条 | 20 个 | `https://groupvideo.photo.qq.com/1071_0bc33….f0.mp4?dis_k=…` |
| akianime | 2 条 | 84 个 | `https://aniplayer.xn--gmqr9gevarqk8t.cn/?url=Doki-…`（解析域名在本机连不上） |

**没做的 / 验不了的**

- **拿到的地址有时效。** `dis_k` 签名和云播令牌都会过期，下载要尽快开始。
- **有些站点的解析域名在当前网络下连不上**（akianime 的
  `aniplayer.xn--gmqr9gevarqk8t.cn` 就是）。webview 设不了请求头，这类只能
  靠 ECH 换一条路，ECH 只覆盖 Bangumi 这一摊。
- **自动测试没有真跑 webview。** 探针机制用本地假页面验过（能加载、能
  注入、能报地址），真实站点上的地址是手动探测脚本跑出来的，没有进
  CI——CI 里开窗口不可靠。

## 2026-12-04 · 晋江小说：搜索、阅读、收藏、下载、备份

新增晋江文学城这一摊。**不登录**，只看公开免费的章节——VIP 章节在章节列表里
标出来，点开会说明不支持查看，不假装能读。

### 一、端点是实测出来的，调研结论有一半是错的

先派了个子代理去调研接口，它查到一半额度用尽挂了，留下的结论有两处是错的。
自己用 curl 逐个打了一遍真实端点，纠正过来：

| 事项 | 调研说的 | 实际是 |
|---|---|---|
| 搜索端点 | `bookbase_slave.php` | **`bookbase.php`**（`bookbase_slave.php` 的关键词搜索只匹配标题完全包含的新书，搜「难哄」只能搜到一本同名的衍生文） |
| 关键词编码 | UTF-8 | **GB18030**（「总裁」是 `%D7%DC%B2%C3`） |

**`search.php` 完全无视筛选条件。** 把 `xx` 从言情改成纯爱，返回的结果一字
不差。真正生效的是 `bookbase.php`——它才是带筛选的那一页（实测：言情 85 条、
纯爱 61 条、百合 18 条，完结筛选再砍到 11 条）。

**`bookbase.php` 不能带 `m_p`。** 带上它之后关键词搜索会退化成只搜标题完全
包含关键词的新书。`m_p` 是晋江站内跳转时带的标记，外部请求带了就有毒。

筛选参数一共八个，全部实测有效：`fw`（范围）、`yc`（原创性）、`xx`（性向）、
`mainview`（视角）、`sd`（时代）、`lx`（类型）、`isfinish`（进度）、
`sortType`（排序）。选项表写死在 `SEARCH_FILTERS` 里，界面上的下拉框从
后端这张表生成——晋江改了选项不用改代码。

标签是另一套：`lib/getattrib.php` 返回 279 个（`tagid` / `tagname` / `hot`），
动态取，不写死一份会跟站点脱节。

### 二、章节正文走 App 的 JSON 接口

`app.jjwxc.org/androidapi/chapterContent?novelId=&chapterId=` 直接给结构化
数据，还带 `isvip` 标记：免费章的 `content` 是正文（带全角缩进），VIP 章回
`code=1004`、正文是空的。

网页版要解析 HTML，而且 VIP 页面 302 到登录页。`androidapi/chapterList` 只给
前 10 章且没有分页参数，所以**章节列表走 `onebook.php` 的 HTML**，正文走 App
的 JSON。

**VIP 章的识别方式有两种**：免费章的链接是 `href="...&chapterid=1"`，VIP 章
没有 `href`，只有 `rel="...onebook_vip.php?...&chapterid=15"` 和一个 `[VIP]`
标记。两种都要认。

### 三、详情页按 schema.org 取，不按中文标签找

晋江把书籍信息放在 `itemprop` 上：`genre`（文章类型）、`updataStatus`（进度）、
`wordCount`（字数）、`collectedCount`（收藏）、`reviewCount`（书评）、
`scoreCount`（积分）、`author`。比按「文章类型：」这种中文标签找稳——标签后面
的值在不同的 `<li>` 里，格式还会变（有的带 span，有的是裸文本）。

主角、配角和标签在 `meta Keywords` 里，格式是
`《难哄》,竹已,欢喜冤家 天之骄子 甜文 轻松,主角：温以凡，桑延 ┃ 配角： ┃ 其它：|…`。

### 四、收藏、历史、进度全在本地

跟 Bangumi 一样是三套互不相干的数据，各存各的 JSON（`jjwxc.json`），备份时
各导各的段（`jjwxc` 一节，四小段：收藏 / 历史 / 进度 / 下载记录）。

**进度变化小于 2% 不落盘。** 滚动条在小范围里抖一下不该每次都写文件。

### 五、阅读器：开不开新窗口由用户定

设置里一个开关：开就单独一个窗口（走媒体服务器的 `/ui/` 路由，跟 B 站播放器
一个路子），关就在主窗口里读。两边共用 `jjwxc-reader.js` 里的渲染和排版，
所以字号、背景、行距、字体这几项只有一份实现。

背景五种：跟随应用 / 浅色 / 深色 / 米黄 / 护眼绿。字号 12–32 px，行距
1.2–2.6，字体可以填名字（留空用系统默认）。设置落在容器上的 CSS 变量上，
改一次全篇跟着变。

### 六、前端分了两个文件

`app.js` 已经一万六千行了，晋江的页面自成一套，单独放：

- `jjwxc.js` —— 搜索页、筛选、详情、章节表、收藏、历史、内嵌阅读器
- `jjwxc-reader.js` —— 渲染和排版（主窗口和独立窗口共用）
- `jjwxc-reader-window.js` —— 独立窗口那一半
- `jjwxc-reader.html` / `jjwxc-reader.css` —— 阅读器页面

跟主界面只通过三样东西打交道：`state.api.jjwxc_*`、`t(key)`、`JjwxcUI.enter()`。

**app.js 里不出现裸的 `JjwxcUI` 名字**，一律 `window.JjwxcUI`——那个检查脚本
只扫 app.js，跨文件的全局名会算成「未定义」。

### 七、两个只有真跑网络才能发现的 bug

单元测试全绿之后，用真网络把整条链路跑了一遍（搜索 → 详情 → 章节 → 正文 →
标签），发现两个错：

**一、筛选条件的默认值是错的。** 晋江自己的页面把下拉框的初始值设成 1
（言情、男主、近代现代……），照抄过来就等于**默认把一半的书藏起来**：
发 ``xx=1`` 只返回言情，发 ``mainview=1`` 只返回男主视角。实测搜「总裁」：
真正的「不限」是 126 页（言情 45、纯爱 46、百合 8、多元 1），发成一组 1
就只剩 4 页 100 条言情；而 ``xx=2&mainview=1`` 一条都不剩（纯爱书不会有
男主视角）。

所以每个筛选的默认值改成 **0（不限）**，选项表第一项也加上「不限」。

顺带一个更隐蔽的坑：筛选值转成整数时写成 ``chosen.get(k) or 默认值``，
**0 会被换成默认值**——「不限」变成了「第一个真实选项」。用
``_filter_int()`` 显式处理。

**二、标签接口回的不是裸 JSON。** ``lib/getattrib.php`` 回的是 JSONP 套壳
``([{"tagid":...}])``，外面那对括号不是 JSON 的一部分。直接 ``.json()`` 报
``Expecting value: line 1 column 1``，标签下拉框就一直是空的。剥掉括号再
解析。

**缓存也跟着改了两处。** 缓存键之前用「用户填的那几个筛选」拼，默认值改了
键却没变，旧结果会被当成新的用；现在用**真正发出去的参数**拼，并且带一个
版本号（``SEARCH_CACHE_VERSION``）。

### 八、界面上的四个毛病（v3.34.1 修）

用户装上 v3.34.0 之后一个一个报出来的：

**「阅读时开新窗口」不生效。** 页面读的是 ``jjwxcState.readerSettings``，
而那份只有**保存过设置之后**才有值——刚启动时是空的，于是
``reader_window`` 是 undefined（假），永远走内嵌阅读。设置要从 app.js 的
``state.settings`` 里读：那边是启动时就加载好的，每次保存设置后也会更新。

**搜索结果的卡片一片灰。** ``bookbase.php`` 的结果表格里**没有图片字段**
（封面只在详情页上）。但封面地址只要小说号就能拼出来——
``novelimage.php?novelid=…`` 直接回图（实测 200，400x560），
详情页上多出来的 ``coverid`` / ``ver`` 不是必需的。

**收藏了星星不变红。** 按钮加了 ``is-active``，但没有对应的样式，图标也没
填色。补了一条 ``.jjwxc-detail-actions .btn-icon.is-active``（红色），
图标按 B 站/Pixiv 的写法用 ``setIcon(…, { filled: … })`` 填上。

**「选下载目录」的按钮写着「选择图片」，点了也没反应。** 两个毛病叠在一起：

* 标签抄错了——用了 ``settings.choose_background``（"选择图片"）。番剧和
  Pixiv 的下载目录按钮也是这个错，一并改了（``settings.choose_dir``
  这个键本来就存在，只是没人用）。
* 事件没接。Pixiv 的下载目录按钮一直就没有事件。

还有一处更隐蔽的：番剧的按钮接了事件，但读的是 ``choose_directory()`` 的
返回值——那个方法返回的是**一串路径**，界面这边按 ``{success, path}`` 读，
于是永远读不到 ``success``，按钮点了没反应；而且它会顺手把**全局**的
下载目录改掉（每个来源各有各的下载目录，动全局的会连累别的来源）。
新加的 ``choose_folder()`` 返回 ``{success, path}`` 并且**不写任何设置**。

### 九、进度条和阅读器窗口的三个毛病（v3.34.2 修）

**下载更新时进度条变成「[object Object]」。** 这个是我自己弄坏的：上一轮加
``onJjwxcReaderFallback`` 时用的 patch 锚点没有精确命中，工具退回「块匹配」，
顺手把 ``onAppUpdateProgress`` 里的 ``renderUpdateProgress(payload)`` 改成了
``renderAppUpdate(payload)``。后者把参数当一行文字写进状态栏，传进去的是
``{received, total, speed}`` 对象，界面上就成了「[object Object]」。
``git log -S`` 能直接追到那次提交。

教训就是那条老规矩：patch 返回 ``Non-exact match`` 的时候必须逐行读 diff，
我那次只看了新增的行，没看被改掉的那一行。

**阅读器窗口的两个按钮点了没反应。**

* 换背景：排版设置写在了 ``#jr-reader`` 上，而背景是 ``.jr-root`` 画的。
  CSS 变量只往下继承，写在子节点上永远到不了父节点的 ``background``。
  改成写在根节点上。
* 关窗口：只写了 ``window.close()``。那个 API 只对浏览器里 ``window.open``
  出来的弹窗有效，pywebview 的独立窗口里是空操作。窗口是后端建的，所以开
  窗口时发一个随机 token 下去，阅读器拿它请后端 ``jjwxc_close_reader`` 销毁
  那个窗口。

顺带补了「跟随应用」的一个洞：``applySettings`` 之前会把这个标记删掉，而
深色规则的选择器正是 ``[data-jjwxc-background="system"]``，于是一路删了个
干净，深色下阅读器是白的。现在留着标记、只清颜色变量。

这三处都配了检查，而且都拿「故意改坏的副本」验过会红：
``scripts/check-update-progress.mjs``（改坏后 7 项红）、
``scripts/check-jjwxc-reader-window.mjs``（改坏后 5 项红）。

### 十、下载改成排队，看得见也能停（v3.35.0）

原来的 ``jjwxc_download`` 是**同步**的：桥接调用进去，一路把几十上百个
章节全下完才返回。界面上只有一个「开始下载」的提示，之后就干等着——
一本 200 章的书要好几分钟，用户既不知道下到哪儿了，也没法停。

改成跟番剧下载同一个形状：``JjwxcDownloadQueue`` 入队，工作线程一本一本
地下，``status()`` 里带 ``index`` / ``total``（下到第几章、共几章），
``cancel()`` 停得下来。前端一秒问一次队列，页面上画成一行一行。

几个容易踩的点：

* **``enqueue`` 之后立刻 ``start()``**，别指望调用方记得去开线程。
* **进度回调只更新 ``index`` / ``total``**，不碰状态机——状态机在下载
  返回之后统一收口，不然「已经 done 了还在报进度」会打架。
* **完成回调（``set_finish_callback``）负责写下载记录**。写在轮询里不行：
  用户切走页面之后没人再问队列，记录就丢了。
* **假 DOM 的 ``innerHTML = ''`` 必须清 children**。这条又踩了一次：不清的
  话 ``list.children`` 一直累加，断言读到的永远是第一次画出来的那一行，
  看着「失败」其实是读错了东西。
* **假 ``t()`` 要有真的模板表**。只替换占位符不够——键本身不含
  ``{index}``，替换完还是原样，测不出「第几章」有没有带上。

检查放在 ``scripts/check-jjwxc-page.mjs``，拿「改回同步下载」的副本验过
会红（4 项）。

### 十一、聚合搜索的筛选按平台分开（v3.36.0）

原来是一条筛选栏套所有来源：一个「排序」、一个「时长」、一个「分类」，不管
当前选的是哪个平台。问题不在难看，在于**那些控件根本不成立**：

* 网易云的搜索接口不接受排序，翻页之外没有参数；
* B站的搜索只认分区和排序，不认时长；
* 番剧（PGC）搜索没有条件；
* Bangumi 只有条目类型；
* Pixiv 有排序和类型；
* 晋江有八个条件加标签。

「时长」那一条从头到尾**没有任何后端读过它**，选了什么都不变——一个一直在
骗人的控件。

现在每个来源自己声明能接受什么（``src/core/search_filters.py`` 一张表），
界面按当前选中的来源生成控件，值只发给支持它的那一路：

| 来源 | 条件 |
|---|---|
| 网易云 | 类型（客户端筛选，不发请求） |
| B站 | 排序、分区（分区清单现问后端） |
| 番剧 | 无 |
| Bangumi | 条目类型 |
| Pixiv | 排序、类型 |
| 晋江 | 八个条件 + 标签（标签清单现问后端） |

几个决定：

* **「全部」不出控件，只给一句提示。** 五个平台的条件互不相同，硬凑一套
  就回到了原来那个问题。选一个来源才有那一套。
* **表的默认值必须真的在选项里。** 不在的话下拉框画出来一个都不选中，
  界面看着像「还没选」，后端收到的却是空值。测试里有一条专门钉这个。
* **晋江的 0 还是「不限」。** 前端把 0 原样发成数字；写成
  ``Number(value) || 默认值`` 就会把 0 换成 1，搜索悄悄窄掉一半。
  这条也有专门的检查（改坏的副本跑出来会红）。
* **客户端重排删掉了。** 以前按「播放量」在本地重排合并后的列表，现在排序
  是各来源自己的请求参数，后端给什么顺序就用什么顺序。
* **分区和标签不写死。** 站上的清单会变，写死就会越用越旧，所以走
  ``options_from`` 现问后端。

### 十二、没做的 / 做不到的

- **VIP 章节读不了。** 不登录就只有免费章节能看，这是晋江的限制，不是没实现。
- **没有做导出成图片或者别的格式。** 下载只出 TXT。
- **收藏和阅读记录不上云。** 跟 Bangumi 一样，纯本地。
- **筛选选项的文案是两种语言各一份。** 选项表在后端（下拉框从它生成），
  所以每个选项都带一个翻译键，英文界面用翻译、没有就退回中文。

### 十三、每个平台自己的搜索（v3.37.0）

平台页原来只有 Pixiv / 晋江 / Bangumi 有搜索，网易云和 B站没有：

* **网易云页**的搜索框直接把关键词丢给聚合搜索，等于这个页面没有自己的搜索；
* **B站页**四个标签（推荐 / 热门 / 我的收藏 / 观看历史）里没有搜索，只能搜
  完整站或去聚合搜索；
* 聚合搜索的条数统计把所有非 B 站的条目都算进网易云，番剧、Pixiv、晋江的
  数量都记在网易云名下；`updateCombinedState` 也只认网易云和 B站的错误。

改动：

* **网易云**：侧栏搜索走 ``search_multi``，一次把单曲 / 歌单 / 专辑 / 歌手 /
  用户五类取回来，框下面的类型下拉只重画、不重新请求。歌曲进原来的列表，
  歌单、专辑、歌手、用户各自用侧栏的行样式；点用户开他的歌单弹窗。
* **B站**：新增「搜索」标签，排序（默认 / 播放量 / 发布时间）和分区是这一路
  自己的请求参数，分区下拉和热门那一排的 chip 共用同一份清单。
* **Pixiv**：搜索加作品类型（全部 / 插画 / 漫画）。顺带修了一个静默 bug：
  筛选表里写的是 ``illust``，而 ``PixivClient.search`` 的路由表只认
  ``illustrations``，选「插画」会悄悄退回「全部作品」。现在两边都改成
  ``illustrations``，客户端也留着 ``illust`` 别名。
* **收藏弹窗**：顶上加了新建收藏夹（名字 + 私密），建完直接勾上，保存时进
  ``add_media_ids``。没有收藏夹的账号不用再退出去找管理入口。
* **Pixiv 发现**：加「换一批」，后端跳过发现缓存重取；发现流同时遵守
  ``nsfw_mode`` / ``include_r18``（以前写死默认 safe，设置开了也不生效）。
* **聚合搜索**：未勾选的来源按 ``combined.sources`` 统一标记为已结束（以前
  只处理「只剩一个来源」的情况，勾两个平台时「加载更多」永远不结束）；
  条数按来源分别统计；错误按来源全部列出。番剧这一路以前只有空结果才标记
  结束，点「更多」会把同一批再追加一遍，现在一次就收口。

验证：``scripts/check-source-search.mjs`` 把 app.js 真加载起来跑这三条路
（建收藏夹后新行是勾上的、``data-was='0'``；网易云切类型不再请求；B站搜索
参数与翻页原样到位）。把「建完勾上」改成 ``false`` 的副本跑，脚本退 1，
两条断言红。``check-combined-search.mjs`` 补了 ``navigator`` 桩之后也接进
``tests/test_node_checks.py``。

### 十四、桌面歌词窗口的黑边（v3.37.1）

现象：浮窗四周有一圈深色底，卡片像被塞在一个更大的黑色窗口里。

三个原因叠在一起：

1. ``create_window`` 同时传了 ``transparent=True`` 和 ``vibrancy=True``。
   pywebview 的 vibrancy 会在 webview 下面铺一个 NSVisualEffectView，尺寸
   是**整个窗口**。卡片比窗口小一圈，这层系统材质就从四周露出来，看起来
   就是黑边。歌词卡片自己已经有渐变、描边和阴影，不需要系统材质；去掉
   ``vibrancy`` 之后窗口只负责透明。
2. 窗口尺寸从来没生效过。旧代码写 ``target.height = wanted``，而
   pywebview 的 ``Window.height`` 是只读属性（``window.py`` 里只有
   getter），这句只是给对象挂了一个没人读的属性。窗口一直停在创建时的
   600×120，卡片实际只有 468 宽，左右各剩 66px 的窗口背景。现在走
   ``Window.resize(width, height, FixPoint)``，宽高一起设。
3. 宽度写死 468px，窗口却要跟着「文字长度」走。卡片改成
   ``width: max-content``，上下限 220–560px：短句收窄，长句到 560 换行。
   用 max-content 而不是 fit-content，是因为 fit-content 会把当前视口宽度
   当可用空间，窗口一缩卡片就不肯再缩，两者互相追着变小。

窗口缩放后以中心为基准：``resize`` 默认固定左上角，卡片会在桌面上往右下
爬。按 ``(旧尺寸-新尺寸)/2`` 把窗口挪回去，歌词换行时中心不动。

顺带两件相关的：

* pywebview 的 API 在 load 事件之后才注入，init 时量尺寸会静默跳过；
  监听 ``pywebviewready`` 再量一次。
* 原生窗口用 ``easy_drag`` 拖动，页面里那套 ``left/top`` 拖拽是给浏览器
  fallback 用的。窗口现在正好是卡片大小，页面里再挪一次只会让卡片和窗口
  各走一半，所以在原生 API 存在时跳过；旧的 ``localStorage`` 位置也会把
  卡片顶偏，原生模式下清掉。

选窗口 URL 加了 ``?v=<版本号>``：尺寸逻辑在 HTML/JS 里，WebView 缓存住旧
文件就会继续画旧的黑框。

验证：``tests/test_desktop_lyrics_style.py`` 钉住「调 ``Window.resize`` 而
不是写只读属性」「窗口中心不动」「没有 vibrancy」「宽度是 max-content」；
headless Chromium 加载真的 ``desktop-lyrics.html``，短句量到 220px、长句
560px、300 个字符不横向溢出（scrollWidth 558 < 560）。

### 十五、Bangumi 页的条目类型（v3.37.2）

每个平台页的搜索都要有自己的筛选，Bangumi 页原来没有：``searchBangumi``
把 ``subject_type`` 写死成 2（动画），书籍、游戏、音乐、三次元都搜不到。
现在搜索框旁边有类型下拉，默认动画，换类型会用当前关键词重搜一次。

顺带修了聚合搜索筛选表里的一个静默错：``search_filters.py`` 写的是
6=音乐、3=三次元，而 Bangumi 的编号是 3=音乐、6=三次元。实测
``POST /v0/search/subjects``，``filter.type=[3]`` 回来的是专辑
（「孤独マテリアル」），``[6]`` 回来的是真人剧（「孤独のグルメ」）。
以前选「音乐」实际请求的是真人剧，选「三次元」拿回来的是专辑，界面上完全
看不出来。``tests/test_search_filters.py`` 改成钉真实编号。

验证：``scripts/check-source-search.mjs`` 把 Bangumi 搜索也跑起来，断言
``search_bangumi("芙莉莲", 24, 3)`` 的参数原样到达、页面里有那个下拉。

搜索本身还有一层坑：默认的 ``api.bgm.lat`` 现在 301 到 ``api.agm.lat``，
而 ``requests`` 跟随 301 时会把 POST 改成 GET，``/v0/search/subjects``
回 404。也就是说 Bangumi 搜索在这之前一直是空的，和类型参数无关。客户端
现在从 ``response.history`` 里取 301 的 ``Location``，把同一份 JSON 再
POST 一次，镜像照旧可用。实测 ``BangumiClient().search``：type=3 返回
专辑（KODOKU），type=6 返回真人剧（孤独のグルメ）。

## 2026-12-15 · 收藏弹窗新建收藏夹、评论置顶与排序（v3.38.0）

### 收藏弹窗底部的新建收藏夹

主窗口的收藏弹窗早就有「新建收藏夹」，独立播放窗口的收藏弹窗（``bp-fav-panel``）
只有勾选列表和保存。这次在它的列表下方加了同一套：名称输入、私密勾选、新建按钮，
文案复用现有的 ``bili.folder_create_title`` / ``folder_private`` / ``folder_create``。
建好之后新行直接勾上（``data-was="0"``），点保存时进 ``add_media_ids``；空列表里的
``bp-empty`` 占位会先删掉。建文件夹走已有的桥方法 ``bili_create_favorite_folder``，
后端没有新增接口。

### 评论：置顶标签与顺序

``/x/v2/reply/main`` 的置顶评论有两份：``data.top_replies`` 与 ``data.top.upper``
（UP 主置顶）、``data.top.admin``（管理员置顶）。2026-12-15 用 ``curl`` 匿名只读
探测热门前 10 条视频的评论首屏：5 条有置顶，``top_replies`` 里那一条与
``top.upper`` 是同一个 rpid，``reply_control.is_up_top`` 为 ``true``，
``top.admin`` 全是 ``null``。

- ``_with_pinned()`` 把 ``top.upper`` / ``top.admin`` / ``top_replies`` 合并、按 rpid
  去重，对已经出现在 ``replies`` 里的条目只补 ``pinned`` 不重复放；然后稳定排序：
  置顶 > 自己的（``is_owner``，mid 等于当前账号）> 其他。``_from_reply()`` 新增
  ``pinned`` 字段，只认 ``reply_control.is_up_top`` / ``is_admin_top``。
- 两条渲染路径都做了同样的排序与徽章：独立播放窗口（``bili-player-window.js`` /
  ``bili-player.css`` 的 ``.bp-comment-pin``）和主窗口详情（``app.js`` / ``style.css``
  的 ``.bili-comment-pin``），徽章文案用新键 ``bili.comment_pinned``（置顶 / Pinned）。
- 发评论的回答 ``data.reply`` 是完整条目：``post_comment`` 把它归一化后带回
  ``comment``，桥接层原样透传；两个前端在刷新第一页后如果列表里还没有这条、且不是回复
  （``parent == 0``），把它放在顶部并标 ``is_owner``。
- 限制：接口没有「按视频查询当前账号评论」的路由，``is_owner`` 只能认出已加载页面里
  出现的自己的评论（或刚发的这一条）；旧评论若不在当前页，不会额外翻页去找。评论缓存
  5 分钟，登录状态切换后旧缓存里的 ``is_owner`` 可能还是旧的。

### 验证

- ``pytest -o addopts='' -q``：2141 passed, 7 skipped
- ``.venv/bin/python -m ruff check .``：All checks passed
- ``node scripts/check-bili-folder-and-relations.mjs``：在真实 ``app.js`` 上跑出评论顺序
  ``[置顶公告, 我的评论, 其他评论]``、置顶徽章文本为「置顶」，原有检查全绿
- ``tests/test_bilibili.py`` 新增三条：置顶+自己+其他排序、``top.upper`` 兜底、
  ``post_comment`` 回传 ``comment``；``tests/test_bili_player_window.py`` 新增弹窗底部
  新建（含 Node 行为验证：新行勾上、``data-was=0``、发 ``privacy=1``）与徽章排序检查
- 真实接口只读验证：``.venv/bin/python`` 跑 ``BiliClient().comments("BV11sCRzdEA2")``，
  首条 ``pinned=True``（UP 主置顶评论），其余 ``pinned=False``，``count=4``

## 2026-12-15 · 收藏夹播放量与点赞状态（v3.38.1）

### 收藏夹全是 0 播放

``/x/v3/fav/resource/list`` 的条目里播放数在 ``medias[].cnt_info.play``，顶层没有
``play``。``favorite_videos()`` 归一化条目时没读这一层，桥接层读 ``play_count`` 只能拿到
默认值 0，卡片就全是 0 播放；播放器里的视频详情走 ``/x/web-interface/view``，所以计数正常。
现在归一化时从 ``cnt_info.play`` 取 ``play_count``，测试 fixture 也补上 ``cnt_info`` 并断言
``play_count``，桥接层加了从真实路由到 ``items[0].play_count`` 的用例。

### 点赞状态

B 站播放器的点赞按钮之前只切换文字，没有状态样式；而且 ``bili.liked`` 的中文是「已赞」，
看不出已点赞。现在：

- 文案 ``bili.liked`` 改成「已点赞」；已点赞时按钮加 ``is-liked`` 类，播放器窗口按钮与
  主窗口详情的 ``#btn-bili-like`` 都变红（``#f43f5e``），再点一次取消点赞、未点赞点一次点赞。
  播放窗口 ``renderStats()`` 会同步 ``aria-pressed``，``toggleLike()`` 把 1/2 两个方向都交给
  ``bili_like_video(bvid, next)``。
- 打开视频时要知道账号以前有没有点过赞：``video_stat`` 在登录后顺带请求
  ``GET /x/web-interface/archive/relation?aid=&bvid=``，读回答的 ``data.like`` 并带出
  ``liked``；匿名或请求失败时不带 ``liked``（桥接层返回 ``None``），前端不覆盖当前状态。
  这样从收藏夹等入口打开一个已经赞过的视频，按钮一上来就是红的「已点赞」。
- 这条字段按官方前端用法实现，没有用真实登录账号发请求验过；用假 transport 断言了
  ``data.like=1`` 透传成 ``liked=True``，播放窗口的按钮渲染与双向切换用 Node 沙箱测过。

### 验证

- ``pytest -q`` 全量通过（2146 passed, 7 skipped）
- ``.venv/bin/python -m ruff check .``：All checks passed
- ``tests/test_bilibili.py`` 新增 ``video_stat`` 已赞状态与收藏 ``play_count`` 断言；
  ``tests/test_bilibili_bridge.py`` 新增播放数透传、``liked`` 透传两例；
  ``tests/test_bili_player_window.py`` 新增点赞文案/红色样式检查与
  ``renderStats`` + ``toggleLike`` 的 Node 行为测试（已赞其实红、点一下取消、再点一下回来）
- 播放窗口与主窗口的评论排序、新建收藏夹相关测试继续通过

## 2026-12-16 · 番组计划直接播与 DoH / SNI 欺骗（v3.39.0）

### 番组计划详情里直接播

番剧详情页的每一行新增「播放」按钮，走新桥接方法
`resolve_bangumi_source_episode(titles, episode, number, index)`：
后端 `BangumiBridge.resolve_episode_source()` 依次拿中文名、原名、罗马字去搜当前规则，
挑最像的命中（完全同名 > 包含 > 第一条），用第一条线路的剧集按集数（`第N集`/`第N话`
或标题数字）或 Bangumi 集号对应的下标选一集，再调既有的 `rule_streams()` 取地址。
`rule_streams()` 返回的 `play_url` 已经带上本地 `/bgm-media` 代理和 Referer，前端直接把它
交给播放器；搜不到、页面没有剧集、没有这一集分别回 `bangumi.source_no_hits`、
`bangumi.source_no_chapters`、`bangumi.source_no_episode`，界面在同一行状态里显示。

### DoH 与 SNI 欺骗

传输层还是 `src/core/ech.py`，curl 的能力探测改成通用的 `find_curl(preferred, required)`
（按 `--ech` / `--doh-url` / `--connect-to` 查 `--help all`），`ech_status()` 多了
`doh_enabled`、`doh_url`、`sni_spoof`，`http_get()` 新增同名参数。开关放在设置的
`bangumi` 段：`doh_enabled`、`doh_url`（留空用 `https://doh.pub/dns-query`）、
`sni_spoof_enabled`、`sni_spoof`（归一化成主机名）。`Fetcher` 与 `BangumiClient`
在任意一项开启时都走 curl；`save_source_settings()` 接收这四个键、保存后重建 client
并把开关推给媒体服务器。

SNI 欺骗的做法：把 HTTPS URL 的主机名换成伪装名（TLS 握手的 SNI 跟着换），用
`--connect-to 伪装名:端口:真主机:端口` 把连接指回真主机，同时保留 `Host: 真主机`。
证书是真站点的，主机名校验必然对不上，所以这时强制 `--insecure`；提示文案在面板里
写明这一点。顺带修了 `_curl_request` 带 JSON 体（POST）时命令行漏掉 URL 的旧问题，
并在 `tests/test_bangumi_ech.py` 的探测缓存清理里加上 `_HELP_CACHE`。

媒体服务器 `/bgm-media` 在 DoH / SNI 欺骗开启时改走 curl 流式转发：`--dump-header`
把响应头写到临时文件，`--output -` 的 stdout 按块写回本地客户端，Range 头照转，
206 与 `Content-Range` 保留；curl 不可用时退回原来的 `requests` 路径。ECH 也共用
这套转发。

限制：SNI 欺骗要求目标站点接受伪装的主机名，按 SNI 路由的 CDN 会拒绝（实测直接对
Cloudflare 上的 `api.bangumi.lat` 伪装 `www.bing.com` 返回 400）；`--location` 跟随跨主机
跳转时自定义 Host 头仍可能对不上。DoH 用真实 curl 对 `https://example.com` 实测过
200；SNI 欺骗的真实网络效果还需要在能用的目标站点上验证。

### 播放源面板的接线修复

`bgmSourceEnhance.init()` 之前从来没被调用，ECH 开关、批量下载、弹幕开关的监听器
其实都没绑上。现在 `renderSettings()`（打开面板回显设置时）会先调 `init()`，并补上
DoH、SNI 欺骗两个开关和两个输入框的 `change` 监听；状态区改用
`bangumi.source_net_*` 统一显示三种绕行手段的结果。

### 验证

- 全量 `pytest`：2167 passed, 7 skipped；`.venv/bin/python -m ruff check .` 全部通过
- `node scripts/check-bangumi-js.mjs`：在真实 `app.js` 上跑通「每集有播放按钮 → 点播放
  调用 `resolve_bangumi_source_episode` → 播放器拿到 `play_url`」，原有检查全绿
- `node scripts/check-bili-folder-and-relations.mjs` 通过
- 新增 `tests/test_bangumi_net_options.py`（假 curl 验证 `--doh-url`、SNI 改写 URL /
  `--connect-to` / `Host` / `--insecure`、POST 带 URL、设置落盘与非法值丢弃）、
  `tests/test_bangumi_rule_playback.py`（标题挑选、线路与集数选择、搜索结果兜底、
  错误 key）、`tests/test_bangumi_media.py` 三条 curl 流式代理测试（200、206 Range、
  无 curl 时退回 requests）
- 真实网络只读验证：系统 curl 加 `--doh-url https://doh.pub/dns-query` 请求
  `https://example.com` 返回 200

后续：v3.39.0 的 tag CI 因为 qrcode 8.3 在导入时调用 `find_spec("PIL")` 而失败
（旧测试在 find_spec 里直接抛 ImportError，把探测当成导入了）。测试改为拦截
`builtins.__import__`，用 8.3 的 wheel 在本地验证通过；v3.39.0 的 tag 与 release
保留不动，修复随 v3.39.1 发布。

## 2026-12-17 · Pixiv 收藏列表 400（v3.39.2）

现象：打开 Pixiv 收藏页显示「服务器回了 400。」。先用本机保存的会话做只读探针
确认根因：`refresh_self()` 正常，`bookmarks(rest="show")` 返回 27 条、`rest="hide"`
8 条，只有默认的 `rest=""` 回 HTTP 400 `不正确的请求`；试出 `rest=all` 返回 35 条
（公开 27 + 私密 8），这才是现在「公开 + 私密」的取值。

改动：
- `PixivClient.bookmarks()` 把空 `rest` 映射成 `all`；看别人的收藏时把 `all` 降级为
  `show`。client 尚未知道自己 id 时先 `refresh_self()`，不再把已登录的人说成没登录。
- 这条路线没有会话/会话失效都回 400 而不是 401；带 cookie 收到 400 时摘掉请求头
  里的 Cookie（存着的 cookie 留着）、返回「登录已失效，请重新登录。」。
- 前端收藏筛选里「公开 + 私密」的 option value 从空串改成 `all`。

验证：本地保存会话只读调用 `bookmarks(rest="")` 得到 35 条、无 error；`show` 27 条、
`hide` 8 条。`tests/test_pixiv.py` 新增 4 条（空 rest 变 all、show/hide 原样、
先取自己的 id、400 带 cookie 转登录失效）。

## 2026-12-18 · 暂时下线番组计划入口（v3.39.3）

Bangumi 的规则源在客户端里显示「规则不能用：{detail}」（`bangumi.rule_unusable`
的占位符也没被替换），考虑到规则源实现复杂，先把整个番组计划入口收起，代码与数据
保留，等规则能力可用后再恢复。

改动（只动入口层）：
- `index.html`：移除顶部 `data-view="bangumi"` 标签、聚合搜索 `#aggr-source` 的
  `bangumi` 按钮；首页 `#home-entry-bangumi` 卡片保留在 DOM 里但加 `hidden`
  （app.js 按 id 找它的计数位置，删掉会让前端资源守卫报缺元素）；设置页签
  `data-tab="bangumi"` 和面板 `data-panel="bangumi"` 也加 `hidden`。
  `#view-bangumi` 页面、`bangumi-source.js`、桥接与接口全部保留。
- `app.js`：`COMBINED_SOURCES` 去掉 `bangumi`；`combined.bangumiDone` 默认改为
  `true`，`renderCombinedSearch()` 里重置那一行也改成 `true`——否则
  `combinedExhausted()` 会永远等它，「没有更多了」永远不显示。
  Bangumi 的 loader / 行打开逻辑仍留在代码里。
- README 去掉「番组计划」章节和聚合搜索里的「番剧」字样。
- 测试：新增 `tests/test_bangumi_entry_disabled.py`（顶部标签与聚合搜索来源消失、
  首页卡片和设置页签隐藏、页面代码保留、bangumiDone 默认已结束），
  `tests/test_combined_sources.py` 的平台表与来源按钮改成四个。

恢复步骤：把上面四处入口加回 `index.html`，`COMBINED_SOURCES` 加回 `'bangumi'`，
`combined.bangumiDone` 的默认值与重置行改回 `false`，README 补回，去掉设置页签
与面板的 `hidden`。

## 2026-12-18 · YouTube 只读来源与 B 站直播（v3.40.0）

需求：YouTube 不登录、只读评论、本地收藏并支持导出导入；B 站搜索能搜到直播、
点开只看画面。用户另外要求 YouTube 请求每 5 分钟最多 4 次，实现里加了进程级
滑动窗口限流。

### YouTube

- `src/core/youtube.py`：只走 `youtubei/v1/search`（WEB）、`player`（ANDROID）、
  `next`（WEB，评论与翻页共用）；不登录、不带 Cookie、没有写接口。搜索第 1 页存
  continuation，下一页只发 `continuation`；没有 token 不再请求。视频取
  `streamingData.formats` 里 `avc1` + `mp4a` 的带声音 MP4（实测最高 360p）；
  自适应流没有可用直链，不把它当可选画质。评论从 `engagementPanels` 的
  `engagement-panel-comments-section` 取 token，解析
  `frameworkUpdates.entityBatchUpdate.mutations[].payload.commentEntityPayload`
  并按 `commentKey` 关联。视频编号用正则校验。
- `YouTubeRateLimiter`：模块级共享实例，所有 `YouTubeClient` 共用；5 分钟
  （300 秒）滑动窗口最多 4 次请求。每个 `_post` 先占位再发请求，失败也计数；
  第 5 次不创建 HTTP 请求，返回 `error_key="youtube.rate_limited"` 和剩余秒数。
  `/yt` 代理的媒体流量不占这个额度（那是播放分片，不是 InnerTube API）。
- `src/core/youtube_store.py`：收藏写在配置目录里（跟 settings.yaml 同目录）的
  `youtube.json`，上限 1000，导出/导入按 id 合并去重。
- `src/gui/youtube_bridge.py` 与 `src/gui/bridge.py`：`youtube_*` 方法；导出/导入
  走原生保存/打开对话框；播放地址只给 `/m/<token>/yt?u=` 代理地址，代理不可用时
  `available=false`，不把原始 googlevideo 地址交给页面。
- 前端：顶部 YouTube 标签、首页卡片、搜索/本地收藏两个页签和只读视频弹窗；
  `src/gui/assets/youtube.js` 的 `init()/enter()` 不发搜索请求，只在提交搜索、
  点卡片、点更多评论/更多结果、点收藏时调用桥。错误文案优先读 `error_key`，
  限流中英文提示都有。Esc 或关闭按钮会停视频并清空 `src`，异步返回的旧请求
  不能把已关掉的播放器重新打开。
- `src/core/mediaserver.py`：`/yt` 只放行 `googlevideo.com`、`*.googlevideo.com`，
  转发 Range/206/Content-Range，`Cache-Control: no-store`（签名地址按 IP 过期）。

### B 站直播

- `src/core/bilibili.py`：`search_live()` 走 WBI 搜索 `search_type=live_room`
  （字段 `roomid`/`title`/`uname`/`online`/`user_cover`，剥离标题里的 `<em>`）；
  `live_room()` 先读 `/room/v1/Room/get_info`（`getInfoByRoom` 无登录回 `-352`
  风控，改用公开的 get_info），再读 `/xlive/web-room/v2/index/getRoomPlayInfo`，
  整理 HLS/FLV 候选，按 HLS 优先、qn 最高排序；`live_status != 1` 返回「没有开播」
  且不再请求播放地址。
- `src/gui/bilibili_bridge.py`：`search_live` 带缓存，`live_room` 把流地址改写成
  `/bl?u=`；`track_payload` 保留 `kind="live"`、`room_id`、空白 `bvid`，不把
  直播间混进视频列表。
- `src/gui/bridge.py`：`search_bilibili_tracks(..., live=True)` 把直播间并入
  `tracks`（播放器来源搜索不传，仍只有视频）；新增 `get_bilibili_live_room`。
- `src/core/mediaserver.py`：`/bl` 白名单放行 B 站及 `*.acgvideo.com`，补直播
  Referer/Origin，读取 m3u8 后把变体/分片/`EXT-X-MAP`/`EXT-X-KEY` 的 URI 全部
  改写成本机 `/bl` 地址；分片直接流式转发。页面 `<video>` 不直接访问 CDN。
- 前端：B 站搜索调用 `search_bilibili_tracks(..., live=true)`；直播卡片显示
  「直播」角标和「看直播」，隐藏下载按钮；点开使用 `#bili-live-modal` 的
  `<video>`（muted/autoplay）只播画面，没有聊天、礼物、关注、弹幕入口；关闭、
  切换或 Esc 会暂停并清空 `src`。

### 验证

- `tests/test_youtube.py`：搜索两页与无 token 停止、不发送 Cookie、ANDROID player
  选带声音 MP4、评论 continuation 与 payload、限流 4/5 分钟（前 4 次成功、第 5 次
  无 HTTP 请求、299.9 秒仍拦、300 秒放行）、评论首跳占两次请求、多个 client
  共享额度、本地收藏与导出导入。
- `tests/test_bilibili_live.py`：直播搜索字段、`get_info` + `getRoomPlayInfo`
  URL 组装、未开播不发播放请求、bridge 代理、直播/视频 payload 分离、`/bl` m3u8
  改写与 Referer、白名单。
- `scripts/check-youtube-js.mjs`（已接进 `tests/test_node_checks.py` 和 CI）：进入
  不发请求、搜索、收藏只写本地、打开视频拿代理流、读评论/更多、没有评论输入或
  点赞按钮、本地收藏导出导入。
- `scripts/check-source-search.mjs` 增加「B站搜索把直播间也一起问」断言。
- 真实 YouTube 请求在用户提醒后停止，之后没有再次探测；B 站直播接口在实现前做过
  一次只读探测，后续只用假数据。
- 还没做：Windows WebView2 不原生支持 HLS，直播暂只在 macOS WebKit 播放；如需
  Windows 支持要另加 HLS/MSE 播放库（第三方资源先问用户）。YouTube 真机播放需
  安装 v3.40.0 手动确认。

## 2026-12-18 · 直播错误明细与 P2P 决定（v3.40.1）

- B 站直播失败、被举报、风控的情况多，出错时界面要显示具体原因。`BiliClient._get_live`
  把失败细节记进 `last_live_error`：HTTP 状态、网络异常文本（`_get_response` 记到
  `last_transport_error`）、非 JSON/非对象响应、API 的 `code`/`message`；`_live_failure`
  把这些拼成错误文案，`live_room` 返回 `error` 与 `detail`（含 code/message/live_status/stage），
  同时保留 `room`。未开播/轮播给出 `live_status`；`getRoomPlayInfo` 无流时带 code、message
  和 live_status；BilibiliBridge 若所有流都被本机代理白名单拒掉，报出被拒的 host 列表
  并写入 `detail.blocked_hosts`。
- 前端 `playBiliLive` 把 `result.error` 原样放到 `#bili-live-status`（该行允许换行），没有
  error 时用 `detail.message`/`blocked_hosts` 补；`<video>` 的 error 事件显示
  `code=... MEDIA_ERR_*` 与浏览器 message，`video.play()` 被拒也显示错误名与说明。
  直播搜索失败时 `search_bilibili_tracks(live=True)` 返回 `live_error`，搜索页视频结果
  照常显示，另起一行展示直播搜索错误。
- 验证：`tests/test_bilibili_live.py` 补 API code/message、HTTP 429、网络异常、播放地址
  接口错误、无流、代理白名单拒绝、直播搜索错误的用例；`scripts/check-bili-live-errors.mjs`
  （已登记进 `tests/test_node_checks.py`）加载真实 app.js，验证后端详细错误、`<video>`
  error 码与 `play()` 拒绝三种状态下状态栏的文字。
- P2P 加速暂不做：官方 B 站网页播放器会参与 P2P/PCDN 上传（画质越高上传连接越多），
  本项目只取 `getRoomPlayInfo` 返回的 HLS/FLV 直链，经本机 `/bl` 代理播放，不加载官方 JS、
  不加载网页，也不引入 WebRTC/P2P 代码，因此不会向其他观众上传。后续若因 CDN 限速或房间
  必须有 P2P 才能看而考虑加速，要先评估上行带宽占用和隐私，单独经用户同意再加，默认保持
  不做。

## 2026-12-23 · 手机验证码登录 8821 与官方网页登录（v3.40.2）

- 症状：手机验证码登录填对验证码后界面报「登录失败: 请切换其他登录方式或升级新版本再试」，
  服务端码 8821。`login-debug.log` 里短信发送 `code=200 data=True` 照常成功，之后没有登录
  成功记录；此前四次成功的记录在 2026-11-12 到 12-13 之间。
- 根因：验证码登录走旧的网页路由 `/api/w/login/cellphone`（weapi 形状）。2026-12-23 用同一
  份参数打这个路由：验证码不对回 `503 验证码错误`，验证码正确才回 `8821`。同一时段手机端
  eapi 形状（`interface3.music.163.com`，iOS 9.5.37 / iOS 18.7.2 / build 7010，`e_r: true`，
  RN 登录字段）错验证码回 `503`，不出现 8821。8821 的语义是「这个客户端身份不再被登录路由
  接受」，不是验证码的问题。参考：api-enhanced PR #201 与 Fika 的 `mobile_login_data()`。
- 改动：
  - `LoginManager.send_phone_code(purpose="login")` 与 `login_phone` 改走手机端 eapi：
    `/eapi/api/sms/captcha/sent`、`/eapi/api/login/cellphone`，带设备 cookie（`_ntes_nuid`、
    `deviceId`、`WNMCID` 等，存在 `auth.device_cookies` 里跨启动复用）以及 `x-aeapi`、
    `x-os`、`x-appver` 等头。响应先按 JSON 解，再按 AES-ECB（eapi 密钥）解，支持 gzip。
    设备 cookie 与身份 cookie 不进会话 jar、不导出（沿用 2026-10-24 的 524 教训）。
    `purpose="register"` 仍用注册流程验证过的 `/api/sms/captcha/sent`。
  - 8821 与 -462 归为 `login.risk_blocked`：界面提示改用「网页登录」或「二维码登录」，
    不重试（重复请求会延长风控冷却）。
  - 新增「网页登录」：`src/gui/netease_web_login.py` 在独立窗口打开
    `https://music.163.com/#/login`，轮询 webview 的 cookie store 等 `MUSIC_U`，交给
    `LoginManager.adopt_web_cookie` 校验保存；窗口不注入 js_api。cookie 解析提到
    `src/core/webview_cookies.py`，与 Pixiv 登录窗口共用。
- 未验证：手机端 eapi 发短信、登录在本机探针上拿到 `-462`（`verifyType 40`，
  `verifyUrl https://st.music.163.com/encrypt-pages`），即网易云会要求先完成安全验证。
  真实验证码登录没有实测（不能拿真实手机号探测），需要手动确认；若仍 -462，用网页登录。
- 测试：`tests/test_login.py`（手机端请求形状与签名、8821/-462 映射、响应解密、设备 cookie
  跨启动、注册仍走旧路由）、`tests/test_netease_web_login.py`（SimpleCookie 解析、登完自动
  关窗、手动关窗也算登录、取消、复用窗口）。

## 2026-12-24 · YouTube 走 yt-dlp 与下载、AO3 只读来源、音效与独占（v3.41.0）

### YouTube：播放改由 yt-dlp 解析，新增下载

- 症状：多数视频打开就报「这个视频没有可直接播放的带声音格式」。ANDROID InnerTube
  响应里不再稳定带 muxed format 18（实测 `jNQXAC9IVRw`、`9bZkp7q19f0`、`kJQP7kiw5Fk`
  全部没有），dQw4w9WgXcQ 只是碰巧还有。
- 改动：`YouTubeClient.video()` 改调 `_extract_info()`（yt-dlp）拿标题、作者、时长、
  播放数、格式表；播放仍挑带声音的 muxed MP4（排除 HLS manifest，只认 https），
  本地媒体服务器代理 `url_for_youtube()` 不变；`qualities` 列出所有有画面的清晰度给下载下拉用。限流仍按
  5 分钟 4 次（一次 video() 算一次）。
- 下载：新增 `src/core/youtube_download.py` 的 `YouTubeDownloader`：有 ffmpeg 时
  `bestvideo[...][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]` 合并成 mp4；`find_ffmpeg()`
  （imageio-ffmpeg 或 PATH）找不到就退回单一带声音格式。进度沿 `on_progress` 回调
  推给桥接层，`_call_js('onYoutubeDownloadProgress')` 到前端（app.js 里的入口转给
  `YouTubeUI.onDownloadProgress`），弹窗里有清晰度下拉、下载、取消和进度条。单任务：
  已有下载在跑时再点返回 `busy`。
- 依赖：`requirements.txt` 加 `yt-dlp>=2025.1.1`。
- 验证：live 打 `jNQXAC9IVRw` 拿到 240p 直链；`YouTubeDownloader` 真下了一遍
  「Me at the zoo」到临时目录，合并出带 av1 视频 + aac 音频的 mp4（ffprobe 确认两种
  流）。测试 `tests/test_youtube.py` 用固定的 yt-dlp info 字典替换 `_extract_info`，
  不碰网络。

### AO3：只读来源、本地收藏、镜像清单

- 新增 `src/core/ao3.py`（`Ao3Client`：搜索、作品、章节、镜像回退、DokiNet PoW）、
  `src/core/ao3_store.py`（`ao3.json`，上限 1000，导入按 id 去重）、
  `src/gui/ao3_bridge.py`、`src/gui/assets/ao3.js` 与页面（搜索 / 本地收藏 / 镜像站三个
  标签，详情面板、内嵌阅读器、上一章/下一章），首页卡片、顶部标签、`state.settings.ao3`。
- **不登录**。搜索 URL `/works?work_search[query]=…`，详情 `/works/{id}?view_adult=true`，
  章节 `/works/{id}/chapters/{cid}?view_adult=true`。
- 根因记录：官方站和 DokiNet 镜像都按 TLS 指纹放行。venv 的 OpenSSL 3.x + requests /
  urllib3 打官方站回 429 bot 页、打 go3-cn 一系回 `400 {"ok":false,"error":"invalid"}`；
  用 `curl_cffi.Session(impersonate="chrome")`（`ao3.make_session()`）两个都正常。
  已实测官方站搜索 20 条、作品、章节正文（5549 字符），以及 go3-cn.online 过 PoW 后
  搜索 20 条。`requirements.txt` 加 `curl-cffi>=0.11.0`。
- 默认镜像（`DEFAULT_MIRRORS`）：`archiveofourown.org`、`archiveofourown.gay`、
  `go3-cn.online`、`go3-cn.xyz`、`ao3-agent.org`、`ao3-agent.co`、`sbxz.org`。
  用户可在镜像页签增删（`ao3_set_mirrors` 写 `settings.ao3.mirrors`，空列表 = 默认）。
- 没做：聚合搜索里没加 AO3；备份 `.ncmbk` 不含 AO3（YouTube 也不在）；AO3 没有登录、
  评论、收藏到账号这些写操作。

### 音效（均衡器 / 3D 环绕）与独占

- 新增 `src/gui/assets/audio-fx.js`：Web Audio 链，`source → preamp → 10 段 peaking
  (32 Hz–16 kHz) → dry → destination`，外加一路延迟 12 ms、反相 -0.6 的左右声道交叉
  增益做 3D 展宽（wet 增益 = 强度/100 × 0.85）；前级在多段提升时按峰值降 0.6 dB/dB
  避免削波。**效果全关时不建 AudioContext、不把 `<audio>` 接进图里**（接上之后上下文
  被挂起会静音），`playAudio()` 里 `AudioFx.sync(audio, …)` + `resume()`，crossfade 的
  第二个 `<audio>` 也接。
- 设置存 `settings.playback`：`eq_enabled`、`eq_preset`（flat/pop/rock/jazz/classical/
  bass/vocal/electronic/custom）、`eq_bands`（10 个 -12..12 dB，缺位补零、越界 clamp）、
  `surround_level`（0–100）。`bridge._clean_playback` 白名单加上了这几项，顺手补回
  一直没在白名单里的 `exclusive_mode` / `crossfade_duration` / `sleep_timer_minutes`
  （以前在设置弹窗里改了存不下来），`get_settings()["playback"]` 也补全了。
- 独占：浏览器内核（WebView2 / WKWebView）拿不到 WASAPI / CoreAudio 设备独占，原来
  下拉里的 wasapi/coreaudio 选项是空头支票。现在下拉只留「关闭（共享模式）」和
  「独占（播放时暂停其它播放器）」：document 上捕获 `play` 事件，任何一个媒体元素
  开始播放就暂停其它媒体元素（音乐、B 站、YouTube、本地视频同时只响一个）；旧值
  wasapi/coreaudio 归一化时映射成 auto。提示文案改成如实描述。
- 验证：`scripts/check-audio-fx.mjs`（假 AudioContext 跑真 audio-fx.js：滤波器频点、
  增益、干湿路由、交叉延迟、关闭时零副作用、重复 attach 不重建）；`tests/test_audio_fx.py`
  （设置归一化、YAML 往返、白名单、控件与文案、旧独占值迁移）；`check-settings-form.mjs`
  与 `test_frontend_assets.py` 登记新函数/全局。
- 未验证：WebKit/WebView2 里真播放时听感（需要星手动听一下）；rAF 无关，纯音频图。

## 2026-12-24 · AO3 / YouTube 本地收藏接入 .ncmbk（v3.42.0）

- 备份节新增 `youtube.favorites`、`ao3.favorites`（`backup.py` 的 `SECTIONS` /
  `export_youtube_data` / `export_ao3_data` / `_youtube_plan` / `_ao3_plan`，
  `apply_import` 多了 `youtube=` / `ao3=` 两个参数，按 id 合并、上限 1000 不变）。
  两边都没有账号，导出导入都不发请求。
- 导出闸门：以前一个账号都没登录就拒绝导出，现在本机 Bangumi / 晋江 / AO3 /
  YouTube 里有任何数据也放行（`GuiBridge._has_local_backup_data()`）。导入闸门同理：
  文件里只有本地节、没有账号节时不需要登录（原来只认 bangumi 一节，现在四节都认）。
- 前端：导出结果里加上两边收藏的数量，只有本地数据时状态栏和提示也会写出文件路径；
  导入冲突弹窗的摘要多一行本地收藏条数，导入完成后把写回的数量接在提示末尾。
  备份节勾选器是后端 `get_backup_sections()` 动态生成的，只补了 i18n 的
  `backup.group_youtube` / `backup.group_ao3` / `backup.section.youtube.favorites` /
  `backup.section.ao3.favorites` 和 `backup.phase_youtube` / `backup.phase_ao3`、
  `backup.export_ao3` / `export_youtube` / `export_local(_short)`、`backup.import_ao3` /
  `import_youtube`。
- 测试：`tests/test_media_backup.py`（15 个用例：字段保留、坏行丢弃、节过滤、进度、
  节表、文件往返、导入计划、写回两个真 store、重复导入不重复、没有 store 不报错，
  以及 GuiBridge 无登录导出/导入、空数据仍拒绝导出）。
- 未做：AO3 尚未接入聚合搜索（以后接）。AO3 与 YouTube 的「导出为 JSON」入口
  保持不变，`.ncmbk` 与它并存。

## 2026-12-24 · AO3 章节正文解析收回到作品区域（v3.42.1）

- 症状：读 AO3 章节时正文变成整站公告「AO3 is now up! / No data has been
  deleted…」。原因是 AO3 的公告放在页头
  `<div class="alert announcement group" id="admin-banner"><div class="userstuff">`，
  而旧的 `parse_chapter` 在章节节点里找不到正文时，会退到
  `//div[contains(@class,'userstuff')]` 搜整页；没有 `div.chapter` 的页面
  （登录墙、受限作品、没有公开正文的作品、external work）会先命中公告那一个。
- 修复：正文只在作品区域里找，先看 `#chapters`，没有再看 `#workskin`；
  两处都没有就抛「未找到章节正文」，不再退回整页搜索。`container`
  也不再退成 `doc`。标题同理只在容器 / 根节点里找。
- 回归测试（`tests/test_ao3.py`）：带页头公告的整页壳子、受限页只有公告、
  `#workskin` 里只有 preface 摘要、`#chapters` 前面有别的 userstuff、
  以及 client 层返回「未找到章节正文」且不含公告字句。

## 2026-12-25 · Micro Xueyuan 接入星空学园（v3.43.0）

- 新增 `src/core/xueyuan.py`（站点地址规范化、登录串/深链接解析、HTTP 客户端、离线库、同步队列、本地判分、插件离线页面重写与 fetch 垫片、Windows 协议注册、macOS Apple Event、实例文件转发）与 `src/gui/xueyuan_bridge.py`（hub 窗口、站点窗口、插件离线窗口、悬浮按钮注入、设置、登录、下载、离线操作、同步、自动同步线程）。
- 流程：主窗口首页「Micro Xueyuan」卡片打开 hub（`xueyuan.html`）；未配置时填站点（可一键官方主站，可选忽略 SSL 证书问题，保存前可测试连接）；未登录时在浏览器打开 `/account/skycmedia` 验证身份，或粘贴 `xysky1.…` 登录串 / `skycmedia://…` 链接；登录后「进入学院」每次领新票据开站点窗口（60 天，退出/踢下线/关开关后失效）。站点窗口右下角注入「离线资料库」悬浮按钮调 `xueyuan_open_hub` 回到 hub。
- 深链接：`skycmedia://xueyuan/login?code=…&site=…`。macOS 走 `NSAppleEventManager` 的 `handleGetURLEvent:withReplyEvent:`（`main.spec` 的 `CFBundleURLTypes` 注册 `skycmedia`）；Windows 在启动时写 `HKCU\Software\Classes\skycmedia`；客户端已运行时第二个进程用 `xueyuan_instance.json` 里的端口与令牌把链接经 `/m/<token>/link` 转给已开着的实例后退出。
- 离线库：`xueyuan_offline.json` 保存目录、下载的课程/题库/资料/插件、笔记、待办、打卡、进度、练习与游戏记录、待发操作队列；`xueyuan/` 下保存资料文件与插件页面（`/plugin-asset?plugin=…&path=…` 重写成相对路径 `../assets/…`，注入 fetch 垫片把 `/plugins/<id>/*` 与 `/api/library/items*` 转到 `xueyuan_plugin_offline_api`）；MediaServer 增加 `/m/<token>/xy/…` 与 `/m/<token>/link` 两条路由，离线插件窗口直接加载本地缓存页面。
- 同步：队列逐条上传（先建后改的临时 id 由 `_rewrite_ids()` 换成服务端 id）。踩坑：原先 `_enqueue()` 用 `op["id"]` 存操作编号，覆盖了 `todo_toggle` 等操作要改的记录 id，服务端回「这条待办不存在」；现在操作编号放 `op_id`，`id` 留给实体，服务端用 `op_id` 关联回执。
- 游戏与判分对齐站点：填字用本地词库在 JS 里组盘（`buildCrossword`），单词连线 6 对；成绩记为本地记录入队 `game_result`。本地判分逻辑与站点 `Question::grade` 一致，交卷后上传服务端重判。
- 未验证与边界：hub 界面只做了语法与静态接线测试，没有在真实窗口里点过；macOS/Windows 的 `skycmedia://` 真机拉起、忽略 SSL 访问自签站点未实测；离线几何画板保存的画板只存在本地不上传；离线插件只覆盖绘制、保存、读取等不需要站点的部分。`tests/test_xueyuan.py` 16 条用例与全量 pytest 通过，ruff 干净，联调脚本对本地 PHP 测试站 30 项全过。


## 2026-12-25 · 歌单整单下载与 AO3 分区（v3.44.0）

- 网易云歌单列表：`renderPlaylists()` 的每一行操作区新增下载按钮（`player.playlist_download`），点击调 `download_playlist(playlist.id)`；`GuiBridge.download_playlist()` 用 `_extract_playlist_id()` 解析 id，取 `api.get_playlist_songs()` 后交给 `_launch_download()`，不依赖先 `fetch_playlist()`。下载设置沿用全局 `settings.download`。
- AO3 分区：`Ao3Client.search(keyword, page, sort, fandom)` 增加 `work_search[fandom_names]`；新增 `Ao3Client.browse(fandom, page, sort)` 请求 `/tags/<tag>/works?work_search[sort_column]=revised_at&work_search[sort_direction]=desc`，标签页 404 时退回 `/works/search?work_search[fandom_names]=<tag>`。`sort` 映射 `updated/revised_at → revised_at`、`posted → posted`、`kudos → kudos_count`、`hits → hits_count`。
- `Ao3Store` 的 `ao3.json` 增加 `fandoms` 数组（最多 200 个），提供 `fandoms()/is_favorite_fandom()/set_favorite_fandom()/merge_fandoms()`；`exportable_state()` 带上 fandoms，收藏 JSON 的导出/导入也带上分区。
- 桥接：`Ao3Bridge.search(..., fandom, sort)`、`browse()`、`fandoms()`、`set_fandom_favorite()`；`GuiBridge` 暴露 `ao3_browse`、`ao3_fandoms`、`ao3_set_fandom_favorite`，`ao3_search` 增加 fandom/sort 参数。
- 前端：AO3 页新增「分区」页签（`ao3-fandom-input`、`ao3-fandom-sort`、`ao3-fandom-favorites`、`ao3-fandom-results` 等），收藏分区可点击浏览、可取消；搜索页签增加分区筛选输入框（关键词为空且填了分区时走 browse）；详情面板里的 fandom 标签改成可点击按钮跳到分区页。
- 验证：`tests/test_ao3.py` 新增分区搜索、分区浏览路径/排序/404 回退用例，`tests/test_ao3_bridge.py` 新增分区收藏持久化与导出导入用例，`tests/test_ao3_frontend.py` 新增分区控件与桥方法接线检查，`tests/test_bridge.py` 新增 `download_playlist` 用例；相关 pytest 与 i18n 检查通过。真实网络抽查 `browse("原神 | Genshin Impact (Video Game)")` 与 `browse("鸣潮 | Wuthering Waves (Video Game)")` 各返回 20 条且 fandoms 对得上。未在真实窗口点击 UI；网易云歌单按钮只做了桥接层单元测试，没有用真实账号打网络。

## 2026-12-25 · Micro Xueyuan 下载后回退连接页与 Markdown 引擎对齐（v3.45.0）

- 下载完成回退连接页：`XueYuanBridge.download()` 返回 `{success, item, state}`，完整状态在 `state` 里；`xueyuan.js` 的 `courseDownload()` / `bankDownload()` / `libraryDownload()` / `pluginDownload()` 之前直接 `applyPayload(payload)`，把外层包装当成 `S.state`，`configured` / `logged_in` 丢失，`renderContent()` 看到 `!state.configured` 就把视图切到 `setup`。改为 `if (payload.state) applyPayload(payload.state)` 后 `await reloadOffline()`；`courseRemove()` 同样只应用 `payload.state` 并重新拉离线快照。
- Markdown 引擎：从学园站点 `public/vendor/` 复制同一套 `markdown-it.min.js`、`katex/`（css、js、auto-render、fonts）与 `mermaid.min.js` 到 `src/gui/assets/vendor/`（4.2 MB，随 assets 目录进包）。`xueyuan.html` 直接加载 markdown-it、KaTeX、auto-render 与 `vendor/katex/katex.min.css`；mermaid 3.2 MB 在首次遇到 `.mermaid` 时由 `loadScriptOnce('vendor/mermaid.min.js')` 懒加载。
- `xueyuan.js` 用 `getMarkdownRenderer()`（`html:true, linkify:true, breaks:true`，fence 里 `mermaid` 输出 `<pre class="mermaid">`）、`renderMarkdown()`、`renderMarkdownInline()` 替换原来的手写 `mdInline`/`renderMarkdown`。块级公式 `$$...$$` 在 markdown-it 前先换成占位 div，渲染后用函数形式的 `String.replace` 还原（字符串替换会把 `$$` 当特殊记号，还原成单个 `$`，已用函数返回值避免）。`enhanceMarkdown(root)` 在每次 `renderContent()` 之后执行：KaTeX auto-render（与站点相同的四组分隔符与忽略规则）、mermaid.run、图片外链、外链 target、表格横向滚动。题目选项内容也走 `renderMarkdownInline()`，和学园 practice 页一致。
- 样式：`xueyuan.html` 的 `.md` 规则按学园 `.markdown-body` 补齐标题、引用、代码块、表格、图片、`svg`、`.katex-display`、`.math-block`、`.mermaid`，变量换成 hub 自己的 `--text/--muted/--chip/--stroke/--accent`。
- 验证：新增 `scripts/check-xueyuan-hub.mjs`（vm 取真实函数跑：四个下载处理与 `courseRemove` 只应用 `payload.state` 并 reload；markdown-it 保留原始 SVG、还原 `$$` 公式、生成 mermaid 块与表格；inline 选项渲染；vendor 文件存在），已加入 `tests/test_node_checks.py` 与 CI 的 node 检查列表；`test_i18n.py` 的键字面量扫描跳过 `vendor/`（第三方库字符串不是界面文案）。相关 pytest 与全量 pytest、ruff 通过；用 Playwright headless Chromium 打开本地页面验证了 vendor 栈：KaTeX 渲染 2 处、原始 SVG 与 Mermaid 流程图各生成 1 个 SVG 且 `.mermaid` 标为 data-processed。没有在真实 pywebview 窗口里点过下载按钮与阅读器，WebView 内的实际排版未实测。

## 2026-12-26 · Micro Xueyuan 根号公式、单窗口融合与客户端在线状态（v3.46.0）

- 根号不显示：`xueyuan.html` 里通用的 `.md svg { max-width: 100%; height: auto; }` 把 KaTeX 用内联 SVG 画的根号高度从 18.28px 压成了 0px，所以 `\sqrt` 只剩下一条横线或完全看不见。改成只约束 `.md > svg, .md p > svg` 与 `.md .mermaid svg`，不再碰 `.katex` 内部的 SVG。Playwright 实测 `\sqrt` 的 SVG 高度恢复为 18.28px，`\frac`、平方、积分等不受影响；`scripts/check-xueyuan-hub.mjs` 加了静态守卫，禁止通用 `.md svg` 高度规则回来。
- 单窗口融合：去掉独立的站点窗口、悬浮按钮与注入线程（`_SITE_FAB_JS` / `_SITE_FAB_REMOVE_JS` / `_site_window` / `open_site_window`），改为 `XueYuanBridge.site_enter_url()` 只返回一次性票据地址；`xueyuan.html` 在 `.main` 下加 `#xy-site-host` 与 `#xy-site-frame`，进入 `site` 视图时隐藏 hub 顶栏与离线内容区，iframe 铺满右侧主区域，左侧导航（进入学院、概览、课程、题库等）保持不变。停在学院页面时再点一次侧栏「进入学院」用新票据刷新，从离线页切回来复用已加载的 iframe；`window.XueYuan` 暴露 `refresh()` 与 `openSite()` 供桥接在深链接登录后切换。深链接登录会在 hub 未开时打开 hub 并自动进入学院页；`open_site_window` 的旧测试改为断言 `site_enter_url` 不再创建站点窗口、`handle_deep_link` 只打开 hub 窗口并带 `IGNORE_SSL_ERRORS`（需要忽略证书的站点，iframe 才能加载）。
- 客户端在线状态（跨 ncm 与 xueyuan）：ncm 的 `XueYuanClient.presence()` 打 `GET /api/skycmedia/v1/presence`，`_auto_sync_loop` 每轮在同步之后发心跳（60 秒一次），`exchange_code` 上报带系统的设备名（`SkyCMedia · macOS` / `Windows`）。xueyuan 侧 `SkyCMedia::markPresence()` 强制刷新 `last_used_at`，`isOnline()` 以 3 分钟窗口判断在线（`ONLINE_SECONDS = 180`），`listDevices` 按最近活动排序；网页新增 `GET /api/skycmedia/devices`（设备列表、在线数）、`POST /api/skycmedia/devices/revoke`（作废设备并踢掉它绑定的网页会话），登录页 `/account/skycmedia` 增加「已登录的 SkyCMedia 客户端」卡片（在线状态、最近活动、登录时间、有效期、退出按钮，每 20 秒刷新），站内顶栏在开关启用时显示 `SkyCMedia 在线` / `SkyCMedia 已登录` 入口（`public/assets/js/skycmedia-presence.js`，30 秒刷新，未登录或没有设备时隐藏）。
- 验证：ncm 定向 pytest（`test_xueyuan.py`、`test_node_checks.py`）通过；`scripts/check-xueyuan-hub.mjs` 通过；Playwright headless Chromium 实测合并后的布局：侧栏 212px、iframe 占满剩余 988×760，进入学院时 hub 顶栏与离线内容 `display:none`，切到概览再切回不重复领票据，停在学院页再点「进入学院」票据调用从 1 变 2，控制台无错误。xueyuan 的 `scripts/verify-skycmedia.php` 新增心跳、网页端设备列表、顶栏标记、登录页卡片、网页端踢客户端 4 组检查均通过（共 58 项通过；剩余 4 项验证器账号失败是旧副本/PHP 8.6 的 `SODIUM_CRYPTO_SECRETBOX_NONCEBYTES` 未定义导致的既有环境问题，与本次改动无关）。没有在真实 pywebview 窗口里验证跨域 iframe 的站点会话 cookie（WebView 对第三方 iframe cookie 的处理可能因平台不同），也没有实际部署到学园生产。

## 2026-12-26 · 离线专用代码注入与学园界面统一（v3.47.0）

- 改为服务器下发专用代码：登录后 `XueYuanBridge.ensure_bundle()` 对比 `GET /api/skycmedia/v1/bundle/manifest` 的 `hash`，本地缺失或不一致时下载 `GET /api/skycmedia/v1/bundle`，由 `XueYuanBundle` 校验 sha256 后原子替换 `xueyuan/bundle/` 并写入 `bundle.json`；`_auto_sync_loop` 每 300 秒检查一次，登录完成的 `_complete_login()` 也会立刻拉一次。`bundle.json` 记录 `version/hash/files/updated_at`，切换站点时会清掉旧元数据。
- 窗口与注入：`open_window()` 不再让 hub 页面内嵌 iframe。hub 页面登录后调用新桥接方法 `portal_target()`：在线时换一次性票据跳到站点登录地址，离线且本地有专用代码时返回 `${media.base_url}/xy/bundle/index.html?v=<version>`；`open_site_page()` / `open_offline_page()` 用窗口 `load_url()`（没有该方法就 evaluate JS 改 `location.href`）。窗口创建后启动 `_inject_loop()`，每秒探测 `location.href`：当主机是配置的站点、页面有 `.rail-nav` 且还没有 `window.__skycOfflineInjected` 时，调用 `_inject_bundle()` 把本地 `offline.css` 以内联 `<style id="skyc-offline-style">` 注入，再把 `offline.js` 与 `inject.js` 包成函数执行；`_notify_hub()` 同时通知 `window.SkycOffline.refresh()` 与旧的 `window.XueYuan.refresh()`。hub 页面只保留连接/登录/过渡卡片（`#app.portal-mode` 隐藏旧侧栏，错误时给「重试」和「站点设置」），登录成功直接窗口跳转到站点。
- 界面融合：不再有客户端自己的侧栏或 iframe。站点页面里 `inject.js` 只往站点 `.rail-nav` 加一个 `.rail-item`「离线资料库」；点开时隐藏站点 `.site-main`，在它旁边插入 `.skyc-offline-root`（站点 `app.css`/`rail.css` 照常生效，顶栏、侧栏、页脚保留），离线资料库各页在站点 `.wrap.section` 里渲染，顶部用胶囊页签切换；「进入学院」和侧栏其他入口会把站点主内容恢复。离线时 `index.html` 复刻同一套 `.app-shell` / `.rail` / `.site-header` / `.site-main` 结构与样式表，用站点同款侧栏导航。
- 离线专用代码在 xueyuan 仓库 `resources/skycmedia/offline/`：`offline.js` 从原 hub 的离线视图与动作逻辑迁移（去掉 hub 自己的顶栏/侧栏与 iframe 启动，改为 `window.SkycOffline.mount(root, options)`；Markdown 库按环境从 `/vendor/`（站点注入）或 `/ui/vendor/`（离线页）加载）。根号问题沿用上一版的 `.md` 只约束 `.md > svg` 与 `.md .mermaid svg` 的修复。
- 验证：ncm 新增 4 条测试（专用代码安装校验哈希并拒绝坏包、`ensure_bundle()` 同版本不重复下载、`portal_target()` 在线走站点离线回落本地专用代码、`_inject_bundle()` 内联样式与脚本），`tests/test_xueyuan.py` 与 `tests/test_node_checks.py` 通过，`scripts/check-xueyuan-hub.mjs` 改为断言 hub 不再有 iframe、改用 `portal_target` 与 `openPortal`。本地临时站点上用 Playwright headless Chromium 实际验证：离线页 `/index.html` 用站点样式渲染（侧栏 232px、站点字体与背景、课程正文 KaTeX 公式含根号正常 18.9px）；登录真实站点 `/learn` 后注入 `offline.css + offline.js + inject.js`，左侧导航出现「离线资料库」，点击后站点 `.site-main` 隐藏、离线内容占同一主区域（顶栏与侧栏保持站点原生），切「课程」页签有数据，「进入学院」恢复站点内容，控制台 0 报错。没有在真实 pywebview 窗口里验证注入循环时序、跨页重注入与本地专用代码页的 pywebview 桥接；需要星实机确认。

## 2026-12-30 · 去掉旧 hub 页面并修复打开卡住（v3.47.1）

- 症状与根因：v3.47.0 的 `xueyuan.html/xueyuan.js` 仍然完整保留旧版离线资料库的侧栏、各视图和 Markdown 渲染，只在登录后把视图切到 `portal`；经「站点设置 -> 保存」会回到 `overview`，返回历史里也能翻出这个旧页面。打开时 `portal_target()` 先同步检查专用代码清单再换票，遇到超时会在「正在打开星空学园…」停很久。另发现 `SkyCMediaBundle` 的 auth 错误走了 `_handle_error()`，会清掉刚登录拿到的凭据；断网并且本地已有专用代码时，即使 `site_enter_url()` 返回 `need_login` 也会回落到离线页面。
- 改法：`xueyuan.html` 与 `xueyuan.js` 改成只含连接设置、登录、过渡页的最小页面，不再引用 markdown/katex 与旧视图；`portal_target()` 先换票进站，只有网络错误才回落本地专用代码，登录失效直接返回 `need_login`；`navigate_portal()` 在 Python 侧用 `window.load_url()` 延迟 0.25 秒加载（让 JS API 的 promise 先在旧页面上正常 resolve，避免 pywebview 日志报 callback 丢失），失败时由页面 45 秒超时兜底；`ensure_bundle()` 的认证错误不再清除已有 token。离线专用代码的 vendor 基准由 `/ui/vendor/` 改为相对路径 `../../ui/vendor/`，本地媒体服务器前缀 `/m/<token>/ui/vendor/` 才能加载 markdown-it/katex。
- 验证：`tests/test_xueyuan.py` 新增 `ensure_bundle` 401 不清 token、`portal_target` 401 不回落离线页两条用例；`scripts/check-xueyuan-hub.mjs` 改为断言 hub 不再包含 `viewOverview`/`viewCourses`/`xy-nav`/markdown vendor 等旧页面痕迹，且 `portal_target` 先站后离线。用临时媒体服务器 + 真实 pywebview（`hidden=True`）跑完整链路：打开 hub、换票跳到线上 `/learn`、注入成功后左侧出现「离线资料库」、点击后渲染离线资料库（约 4 秒到站点、6 秒出现入口，无 callback 丢失异常）；Playwright 验了离线独立页在 `/m/tok/xy/bundle/index.html` 下加载 `/m/tok/ui/vendor/`，KaTeX 根号高度 18.9px，0 报错；Hub 页 mock API 验了登录前只显示登录表单、失败重试会跳转。未在用户正式安装的 App 里手动点过，需要安装 v3.47.1 实测。

## 2026-12-30 · 单曲最高可用音质与 Apple Music 导入、自动写入元数据（v3.48.0）

- 需求：网易云单曲一键下载最高可用音质并导入 Apple Music 资料库；下载的音乐自动补齐专辑、封面、歌手等元数据。
- 音质：`api.py` 新增 `BEST_QUALITY_ORDER = (jymaster, hires, lossless, exhigh, higher, standard)`，`quality_fallbacks("best")` 按这个顺序请求；`crypto.py` 给 `jymaster` 补上 `encodeType = flac`。`get_song_url_info()` 返回的 `level` 改成接口实际交付的等级（新增 `requested_level` 记录请求档位），因为接口对没有授权的档位会回 `code 200` + 较低音质，之前按请求档位写 `level` 会显示错。
- 元数据：新增 `src/core/tagwriter.py`，不依赖 mutagen（项目仍是 MIT）：MP3 写 ID3v2.3（UTF-16 文本、APIC 封面、USLT 歌词、TRCK/TPOS/TYER/TDAT 等），FLAC 重建 VORBIS_COMMENT + PICTURE 块，M4A/MP4 写 `moov/udta/meta/ilst`（`©nam/©ART/aART/©alb/©day/©gen/©cmt/©lyr/trkn/disk/covr`），`moov` 变大时同步调整 `stco/co64` 偏移；三种容器都用临时文件 + `os.replace` 原子替换，音频负载原样复制，未知容器或无效文件不会损坏原文件。`localmusic.py` 补了 M4A 的 `covr` 封面读出与 `aart/©day/©gen` 字段映射。
- 下载器：`DownloadTask` 增加 `metadata/metadata_status/metadata_error/lyrics_text`，`extract_metadata()` 从 NetEase 歌曲字段取标题、歌手（`ar`）、专辑（`al`）、专辑艺人、年份、音轨/碟号、封面 URL；下载完成（以及跳过已有文件时）下载封面并写标签，封面写入失败记为 `partial`，不支持/失败不影响音频文件；`build_task()` 统一建任务，`batch_download()` 改用它。
- 桥接与界面：`GuiBridge.apple_music_available()` 判断平台；`download_song_to_apple_music(song)` 用 `quality="best"` 在后台线程下载，再交给 `src/core/apple_music.py` 导入，进度和结果通过 `onAppleMusicImportStatus` / `onAppleMusicImportResult` 发给界面。`apple_music.py` 用 `/usr/bin/osascript` 调 `Music.app` 的 `add ... to library playlist 1`，权限错误 `-1743` 单独归类，FLAC 用 `/usr/bin/afconvert -f m4af -d alac` 转成 ALAC 临时文件并补写标签，导入后删除临时文件。`main.spec` 加 `NSAppleEventsUsageDescription`。前端在歌曲行、搜索结果/队列行和播放栏加 Apple Music 按钮（仅在 macOS 可用时显示），i18n 新增 `apple_music` 一组键与 `download.level_best`。
- 测试：`tests/test_audio_tags.py` 12 条（MP3/FLAC/M4A 标签读写、封面、歌词、音频原样、stco 偏移、无效文件、Apple Music 模拟 osascript/权限/FLAC 转换清理、下载器真实 HTTP 写标签、桥接队列与回调、音质顺序）；`scripts/check-apple-music.mjs` 校验前端按钮、平台显示守卫、桥接方法与结果提示，已加入 `tests/test_node_checks.py`。
- 未验证：没有在真实 `Music.app` 里执行导入（避免修改星的资料库），AppleScript 只做了 `osacompile` 语法校验与模拟调用；没有在真实 pywebview 窗口里点过新按钮，需要在 macOS 上由星实际点一次并允许「音乐」控制权限。Windows 不支持 Apple Music 导入，按钮会隐藏。


## 离线资料库更新检查与插件单一入口（2026-12-30，v3.49.0）

- 学园下发的离线资料库在课程、题库、资料、插件更新后没有提示；插件按 manifest 页面生成多个打开按钮，与网页端一个入口不一致；离线资料库副标题还显示内部文案「离线专用代码」。
- `XueYuanOffline` 保存每项下载的 `revision` 与 `updated_at`，插件额外保存 `entry {label, page}`。新增 `updates()` / `_compute_updates()` 将本地 revision 与当前目录比对，state 返回 `updates`；旧下载没有 revision 时首次检查标为可更新，更新一次后按修订号判断。新增桥接方法 `check_updates()` 刷新 overview 后返回 `updates` 与离线状态；未登录返回 `need_login`。
- 离线资料库前端加入「发现 N 项可更新」卡片、检查更新按钮与每项更新按钮，只有用户点击才调用 `download`，不自动覆盖本地内容；插件只保留一个打开按钮，使用离线状态里的 `entry.page`；hub 页面去掉「离线专用代码」文案。
- 测试：`tests/test_xueyuan.py` 新增修订号比对、旧下载首次提示、桥接 `check_updates` 三项；`scripts/check-xueyuan-hub.mjs` 增加文案检查；全量 `pytest -q` 与 node 检查全过。

## 2026-12-31 · 首页分区隐藏、新图标与 YouTube 改为下载（v3.50.0）

- 首页分区隐藏：`UISettings` 新增 `hidden_sections` 与 `HOME_SECTION_KEYS`（网易云、本地视频、B 站、Pixiv、YouTube、AO3、晋江、聚合搜索、星空学园）；`_normalize()` 过滤未知项并按原顺序去重；`GuiBridge.get_settings()` 与 `update_settings` 白名单都加入 `hidden_sections`。设置「常规」页加入九个复选框；`fillSettingsForm()` 回填并调用 `applyHomeSectionVisibility()`，保存时 `readHiddenSectionsFromForm()` 收集未勾选项。`applyHomeSectionVisibility()` 只处理可隐藏卡片，`bangumi`（暂时下线）不会被重新显示，`settings` 卡片始终保留。`scripts/check-home-sections.mjs` 用真函数验证回填、读取、显隐与保留规则，已登记到 `tests/test_node_checks.py`；`tests/test_settings.py` 与 `tests/test_bridge.py` 覆盖默认值、过滤、持久化与桥接。
- 图标：`scripts/make_icon.py` 重写为超椭圆 squircle 底、极光蓝紫渐变、圆角播放三角和右上星芒，2x 超采样后用 Pillow 生成 1024 PNG、多尺寸 ICO 与 ICNS；三个资产重新生成。
- YouTube 下载模式：`index.html` 删除 `youtube-player-modal`（播放器、清晰度下拉、评论列表、评论翻页）；`youtube.js` 只保留搜索、本地收藏、直接链接下载、进度与取消。结果卡片显示封面、标题、作者、时长（有播放数时一并显示），点卡片或「下载」按钮调用 `youtube_download(video_id, 0, {title}, "")`；`youtube-url-input` / `btn-youtube-url-download` 调用 `youtube_download("", 0, {title:""}, url)`。`YouTubeBridge.download()` 与 `GuiBridge.youtube_download()` 增加 `url` 参数；核心 `YouTubeDownloader.download()` 接受 `url=` 或直接传入链接，`https://youtu.be/...`、`youtube.com/watch?v=...`、`youtube.com/shorts/...` 与 11 位视频编号都能解析。
- yt-dlp 独立更新：新增 `src/core/ytdlp_runtime.py`。内置 `yt_dlp` Python 模块始终保留；`YtDlpRuntime` 在配置目录的 `yt-dlp/` 下管理独立可执行文件（macOS `yt-dlp`、Windows `yt-dlp.exe`），更新时读取 GitHub `releases/latest`，按平台选 `yt-dlp_macos` / `yt-dlp.exe`，用 `SHA2-256SUMS` 校验、试跑 `--version` 后 `os.replace` 原子替换并写 `version.json`。`resolve()` 只在独立版本不低于内置版本时优先使用它，应用升级后内置版本更新也不会被旧独立版本挡住。
- 下载路径：存在有效的独立 yt-dlp 时走 CLI（`--no-simulate`、`--print before_dl:skyctitle:` / `after_move:skycfile:`、自定义 `--progress-template` 的 `skycprog|` 行、`--newline`），用后台线程读输出并按 `cancel` 终止进程；否则走内置 `yt_dlp` 模块。两条路径都优先 H.264 + AAC 合并 mp4，没有 ffmpeg 时退回单文件格式。
- 桥接与界面：`YouTubeBridge` 新增 `ytdlp_status()` / `update_ytdlp()`，`GuiBridge` 暴露 `youtube_ytdlp_status` / `youtube_ytdlp_update`，更新进度经 `onYoutubeYtdlpProgress` 推送；YouTube 页顶部显示「yt-dlp 版本（内置/独立更新）」与「更新 yt-dlp」按钮。`main.spec` 加入 `yt_dlp` hidden import，自检新增「yt-dlp bundled」项。
- 测试：`tests/test_ytdlp_runtime.py`（内置版本、Release 资产/校验和解析、校验和通过后安装并优先、版本相同不下载、校验和不匹配保留旧状态、旧独立版本不遮挡新内置版本）；`tests/test_youtube.py` 新增直接链接、非法输入、独立 CLI 解析/取消、桥接状态与更新、桥接直接链接下载；`scripts/check-youtube-js.mjs` 重写为无播放器检查（卡片字段、卡片/按钮下载、直接链接、空链接拒绝、yt-dlp 更新、收藏与导出导入）。实机验证：以真实 yt-dlp 模块和独立 `yt-dlp_macos` 对本地 HTTP 小视频跑通 `_cli_args` 的打印/进度标记与落盘；在临时目录实际下载官方 `yt-dlp_macos`（37.9 MB）并通过 SHA-256 校验后启用。未在真实 pywebview 窗口里点击新界面，需要安装后由星确认。

## 2026-12-31 · 修复打包版缺 ffmpeg 导致 YouTube 下载失败（v3.50.1）

- 症状：下载任意 YouTube 视频提示 `[youtube] kEHDmOgNRFM: Requested format is not available. Use --list-formats for a list of available formats`。
- 根因：本地 arm64 构建所用的 `.venv` 缺少 `imageio-ffmpeg`，打包后的应用 `find_ffmpeg()` 只能查 PATH；从 Finder 启动时 PATH 里没有 Homebrew，应用找不到 ffmpeg，退回 `best[ext=mp4]/best`。yt-dlp 当前对 YouTube 返回的格式里没有音视频合一的 MP4（无 JS 运行时或部分客户端下连 format 18 都没有），于是格式选择直接失败。用 `PATH=/usr/bin:/bin` 下 `yt-dlp --skip-download -f` 复现了同样的报错。
- 改动：`find_ffmpeg()` 先找 `imageio_ffmpeg` 的静态二进制并确认文件存在，再查 PATH，最后查 `/opt/homebrew/bin/ffmpeg`、`/usr/local/bin/ffmpeg`、`/usr/bin/ffmpeg` 与 Windows 常见路径；无 ffmpeg 时的格式选择器只挑同时带 `acodec` 与 `vcodec` 的格式；`_download_error()` 把「Requested format is not available」在缺 ffmpeg 时翻成中文说明，有 ffmpeg 时提示更新 yt-dlp；CLI 增加 `--ignore-config`。`main.py` 自检增加 `ffmpeg` 项（打包版必须能找到 ffmpeg 文件）。
- 验证：安装 `imageio-ffmpeg 0.8.2` 后重跑本地 arm64 构建，自检 `ffmpeg` 指向应用包内 `imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0`；在 `PATH=/usr/bin:/bin`（无 deno/node/系统 ffmpeg）下用真实 yt-dlp 模块下载 `kEHDmOgNRFM` 到临时目录成功（480p，5.9 MB，含合并阶段与最终 MP4）；`tests/test_youtube.py` 新增无 ffmpeg 格式选择器与错误文案用例，全量 pytest 与 ruff 通过。
