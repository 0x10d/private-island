# 私人群岛 · Android 手机版

用 **Capacitor 8** 包的简易安卓前端，运行在 `android` 分支。手机上是可点按的网页界面；原来的 Python 后端（`island.service`、生成器、调度器、提示词、契约、RSS、数据库）几乎原样复用，通过 **Chaquopy 17.2** 的嵌入式 Python 3.13 在 App 进程内运行。

<img src="screenshots/home.png" width="250" alt="首页"> <img src="screenshots/thread.png" width="250" alt="串页"> <img src="screenshots/reports.png" width="250" alt="周报">

> 截图来自 390×844 的桌面 Chromium 预览，使用假模型与演示数据；真实手机上的视觉细节可能因系统字体/缩放略有差别。

```
Android App (com.x10d.privateisland)
├─ Capacitor WebView  ── mobile/www (原生 HTML/CSS/JS，点按按钮代替终端快捷键)
└─ Chaquopy Python 3.13
   └─ island.mobile.server  ── 127.0.0.1:8765 的本地 loopback JSON API
      ├─ 复用 island.service / generation / activity / prompts / rss / db
      ├─ MobileWorker：调度 tick + 队列里的生成任务（与 TUI 后台同一套逻辑）
      └─ 数据：App 私有 files 目录（island.db、config.toml、images/、api_key.txt）
```

- **没有远程后端**：手机离线也能打开界面、读已有数据；AI 生成/RSS 抓取在 App 有网络时进行。
- **不需要安装 Termux**：Python 运行时、数据库和前端都在同一个 APK 里。
- **不携带任何用户数据**：`data/`、数据库、API Key 都不在 Git 中。

## 手机上的功能

- 版块列表 → 串列表（标题 / 一楼概览 / 串号）→ 串页逐楼阅读。
- 每楼都有「回复」「更多」：更多里可编辑发言、查看岛民档案、留住临时岛民、删除发言。
- 发新串 / 回复都支持选一张本地图片（PNG / JPEG / GIF / WebP，≤8MB），图片会以多模态内容发给模型（需模型支持识图）。
- 串页底部：**叫岛民**、**楼主开始写**、**本串文风**、**更多**（重试、岛民列表、复制串号、删除整串）。
- 首页底部：**新版块**、**周报**、**文风**、**我**、**设置**。
- 版块页底部：**发新串**、**岛民起头**、**本版周报**、**版块操作**（设定、RSS、AI 重写版块提示词、合并、删除）。
- 周报页：手动生成、查看历史、点击正文里的 `>>串号` / `>>串号/No.楼` 跳转。
- 文风方案：新建/编辑/删除/设全局默认；串页可给当前串选方案并追加文风要求。
- 我的主页：发串、回复、浏览历史。
- 设置：API Key、Base URL、模型、我的简介，以及自动回复 / 自动补草稿 / 随机预热 / RSS 轮询等节奏。
- Android 返回键接入了 `@capacitor/app`：先关弹层，再返回上一页，最后在首页退出。

### 与原 TUI 的对应

| 原 TUI 快捷键 | 手机版 |
|---|---|
| `r` 回复选中楼、`o` 编辑/删除 | 每楼卡片上的「回复」「更多」 |
| `l` 楼主开始写 | 串页底部「楼主开始写」 |
| `g` 叫岛民、`t` 重试、`p` 岛民 | 串页底部「叫岛民」「更多」里的重试 / 岛民列表 |
| `w` 本串文风 | 串页底部「本串文风」 |
| 首页 `b` `y` `r` `m` `h` `s` | 首页底部按钮 / 我的主页 / 设置 |
| 版块页 `n` `i` `e` `f` `o` `r` | 版块页底部按钮和「版块操作」 |
| 点击 `>>串号` | 正文高亮引用，直接点按跳转 |

## 构建

### 前置

- Windows / macOS / Linux，**Node.js 22+**、**JDK 21**、**Android SDK**（platform 36、build-tools 36.0.0、platform-tools）。
- **Python 3.13**（带 pip），与 App 内嵌 Python 的 minor 版本一致。Chaquopy 用它给 Android 安装纯 Python 包。
- 网络（第一次构建会下载 Gradle / Maven / PyPI 依赖）。

首次构建：

```bash
cd mobile
npm install
python scripts/fetch_android_wheels.py     # 下载 cp313 Android 的 pydantic-core 轮子到 mobile/wheels
npx cap sync android                       # 把 www 同步进 android/app/src/main/assets/public
cd android

# Windows 示例（按自己的安装位置改路径）
set JAVA_HOME=D:\AndroidBuild\jdk21\jdk-21.0.13.1+2
set ANDROID_HOME=D:\AndroidBuild\sdk
gradlew.bat assembleDebug

# macOS / Linux
# export JAVA_HOME=... ANDROID_HOME=...
# ./gradlew assembleDebug
```

- APK：`mobile/android/app/build/outputs/apk/debug/app-debug.apk`
- 安装到已开启 USB 调式的手机：`adb install -r mobile/android/app/build/outputs/apk/debug/app-debug.apk`；或者把 APK 发到手机上点安装（需允许安装未知来源应用）。
- 若 `python` 不是 3.13，给 Gradle 进程设置 `ISLAND_BUILD_PYTHON` 指向 3.13 解释器。
- `mobile/wheels/` 被 gitignore；其他人克隆后运行一次上面的脚本即可。
- 为了在较慢的网络上完成构建，本分支默认让 Gradle 优先走阿里云 Maven 镜像、Chaquopy pip 走清华 PyPI 镜像，Gradle wrapper 走腾讯镜像并固定官方 SHA-256。网络条件合适时可把 `mobile/android/build.gradle`、`app/build.gradle` 的镜像改回 `google()` / `mavenCentral()` / 默认 PyPI。

### 为什么需要那个轮子脚本

`pydantic-core` 是 Rust 原生扩展，PyPI 没有 `android_24_arm64_v8a` 的 cp313 轮子，Chaquopy 官方索引也没有。脚本从社区仓库 [Kohaku-Lab/android-dep-collection](https://github.com/Kohaku-Lab/android-dep-collection/releases) 下载：

- `pydantic_core-2.41.1-cp313-cp313-android_24_arm64_v8a.whl`
- `pydantic_core-2.41.1-cp313-cp313-android_24_x86_64.whl`

对应 `pydantic==2.12.0`。其他 Python 依赖（httpx、feedparser、pydantic 纯 Python 部分）由 Chaquopy 从 PyPI 装入。没有引入 FastAPI/uvicorn 这类额外 Web 框架，API 用标准库 `http.server`。

## 运行时结构

- `IslandApplication`（`PyApplication`）在 `onCreate` 里启动 Chaquopy Python，并调用 `island.mobile.server.start_android(filesDir)`，在 `127.0.0.1:8765` 启动本地 API 和后台 worker。
- `MainActivity` 是标准 Capacitor `BridgeActivity`；WebView 从内置 `www/` 载入 UI（`androidScheme: http`），JS 用 `fetch('http://127.0.0.1:8765/api/...')` 调后端。CORS 只允许本机/ Capacitor origin。
- `src/island/mobile/server.py` 把原 service 包装成 JSON 路由；`worker.py` 复用 `activity.scheduler_tick` 与 `GenerationRunner`。
- `FileSecretStore` 把 API Key 存在 App 私有 `files/api_key.txt`（权限 600）；不会把 Key 返回给前端或写进 DB。
- 数据都在 App 私有的 `getFilesDir()`：`island.db`、`config.toml`、`images/`、`api_key.txt`。卸载 App 会一并删除；`android:allowBackup="false"`。

## 已知边界

- **后台只在 App 进程存活时工作**。锁屏久了、系统回收进程或划掉 App 后，自动回复不会按时发生；再次打开会继续排队任务。没有前台 Service、通知、开机自启或推送。
- 安装 Linux/Windows 旧的 `island` 数据不会自动出现在手机上；当前手机版从全新的岛开始。需要迁移时可在有 root/调试能力时把 `island.db`、`config.toml`、`images/` 放到 App 的 files 目录（未提供导入界面）。
- Debug APK 是调试签名的，不适合直接上架；正式发布需要自备 release keystore 并配置签名。
- 本地 API 只绑定 loopback，且检查浏览器 Origin；但同一设备上的其他 App 理论上也能请求 loopback，未加额外令牌认证（个人使用）。
- 图片仅在模型支持视觉时可用；没有做链接阅读、图片生成或逐字流式生成。
- 未在真机上完整跑过一轮真实 API；构建自动化 + 桌面 Chromium 390×844 视口端到端预览通过，真实手机上的 Android WebView、文件选择器、软键盘与后台回收行为需实机验证。

## 改写/验证位置

- 后端路由与事件测试：`tests/test_mobile_api.py`（httpx 走真实 HTTP，fake LLM 驱动 worker）。
- 前端静态文件：`mobile/www/index.html`、`styles.css`、`app.js`。
- 构建集成：`mobile/android/app/build.gradle` 的 `chaquopy` 块、`IslandApplication.java`、`AndroidManifest.xml`。
