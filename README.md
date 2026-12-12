# 魔之谷客服助手

面向 Windows 的游戏客服工作台。把悬浮球拖到个人微信群即可跟进屏幕上的提问；再拖到同一群停止。助手展示可复制的答复草稿，并把问题、答复状态、时间、版本和局部截图写入 Excel。客服确认后通过微信发送。

## 下载与更新

首次安装请到 [Releases](https://github.com/leovyy/vom-support/releases) 下载最新的 Windows x64 安装包；没有对应安装包时，下载 `VoMSupport-Windows-x64.zip` 解压运行。安装目录可选择，安装后自动创建桌面和开始菜单快捷方式。悬浮球不在当前屏幕时，再打开桌面快捷方式即可找回。

便携使用可下载 `VoMSupport-Windows-x64.zip`，完整解压到可写目录后运行 `魔之谷客服.exe`。

应用启动后自动对照 GitHub 正式版版本号，并在后台验证 SHA-256、下载更新。下载完成后，下次正常退出会在原目录替换程序，也可以通过悬浮球右键菜单选择「应用更新 → 更新并重启」。用户数据默认保存在 `%LOCALAPPDATA%\VoMSupport`，由游戏源码工作区启动时沿用该工作区的本地数据目录。程序目录应仅放发行包文件。

## 模型和项目资料

- 悬浮球右键「设置 → 模型连接」支持兼容 API、已登录的 Codex、MCP 回填和仅提示。「读取模型」加载候选列表，「验证连接」用当前选择完成一条短对话或 MCP 测试回填，成功后显示验证时间。「保存设置」应用于下一条玩家反馈，API 密钥使用 Windows DPAPI 保存。
- 应用使用 Windows 窗口捕获和离线 OCR。已绑定的微信群窗口被其他应用遮住时，仍可读取它提供的画面。群窗口最小化或隐藏后保留绑定并提示等待，恢复或重新打开原群后自动继续。
- 在悬浮球右键菜单点「设置 → 项目根目录 → 选择文件夹」，选中包含 `PoooMu_C` 和 `PoooMu_Server` 的游戏源码根目录。路径保存在 `%LOCALAPPDATA%\VoMSupport\project-settings.json`，选择成功后下一条问题立即使用该目录。应用可解压到任意可写目录；新的台账、截图和运行目录由助手在同一个 Windows 本机数据目录自动创建。
- 助手读取项目玩家包和已签名的 Windows、安卓正式渠道。发现版本变化后提示客服，并隔离待复查知识；只有能核对当前版本的证据才恢复缓存命中。项目的人工验收知识可保存在 `.build/vom-support/knowledge/verified-player-faq.json`，本机知识和玩家记录独立存储。
- 需要按玩家版本实测时，使用选定项目现有的玩家包配置和 `tools/Start-AgentBridge.ps1` 接口。独立运行应用所需的文件由发布包提供。
- 线上版本不再用工作区 HEAD 代替：助手读取 `Latest/Online/Windows` 和 `Latest/Online/Server` 的 `.mu-latest.json`，结合发布提交说明确定客户端与服务端各自的 SVN revision，并将检索固定到 `D:\VoMSupport-Data\source-revisions\r<客户端>-s<服务端>` 的只读副本。Windows 玩家包和 Server 包可能不是同一批次，必须分别引用。
- 目前可自动回退并执行的专项是 `PlayerBuffDuration`；它会在线上源码副本上运行 `Tests/BuffDurationClientRegression`。这只是源码版本专项，不等于线上进程实测；没有签名玩家包回执时，`canClaimOnline` 仍为 false。
- 企业微信侧栏需要企业自建应用、可信 HTTPS 域名及单独的 `support.example.json` 配置。模型设置不会代替管理员开通企业微信权限。

## 源码构建

准备 Windows x64、PowerShell 7、Python 3.12、.NET 10 SDK、Node.js 与 ripgrep。在仓库根目录执行 `pwsh -File ./Build-VoMSupportApp.ps1`，输出到 `.build`。构建所需 Python 包见 `requirements-release.txt`，Node 依赖由 `AgentHost/package-lock.json` 固定。

有完整的正式 ZIP 后，使用 NSIS 3 编译器运行 `Build-VoMSupportInstaller.ps1`，并传入 `-PayloadZip` 和 `-NsisCompiler`。两个构建入口均从 Visual Studio 的可再发行目录获取 x64 VC++ 运行库，也可通过 `-CrtDirectory` 指定该目录。

运行结构由 C# 本地服务和启动器、Python 桌面、Pi API Agent 与 MCP 桥组成。发布版本的后端工作在本机回环地址。构建、运行与更新使用不同的路径，更新只处理 Windows 发行包中的程序文件。

- [Pi Agent Core](https://github.com/earendil-works/pi/tree/main/packages/agent)
- [RapidOCR](https://github.com/RapidAI/RapidOCR)
- [WGCapture](https://github.com/spartan3661/WGCapture)
- [SKIT 企业微信 SDK](https://github.com/fudiwei/DotNetCore.SKIT.FlurlHttpClient.Wechat)
