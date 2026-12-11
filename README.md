# 魔之谷客服助手

面向 Windows 的游戏客服工作台。把悬浮球拖到个人微信群即可跟进屏幕上的提问；再拖到同一群停止。助手展示可复制的答复草稿，并把问题、答复状态、时间、版本和局部截图写入 Excel。客服确认后通过微信发送。

## 下载与更新

从 [GitHub Releases](https://github.com/leovyy/vom-support/releases/latest) 下载 `VoMSupport-Windows-x64.zip`，解压到独立的可写目录，双击 `魔之谷客服.exe`。包内包含所需的 .NET、Python、OCR 与 Node 运行组件。

应用启动后自动对照 GitHub 正式版版本号，并在后台验证 SHA-256、下载更新。下载完成后，下次正常退出会在原目录替换程序，也可以通过悬浮球右键菜单选择「应用更新 → 更新并重启」。用户数据默认保存在 `%LOCALAPPDATA%\VoMSupport`，由游戏源码工作区启动时沿用该工作区的本地数据目录。程序目录应仅放发行包文件。

## 模型和项目资料

- 右键菜单「模型设置」支持兼容 API、已登录的 Codex、MCP 回填和仅提示。Codex 模式使用机器上可运行的 Codex CLI。API 密钥使用 Windows DPAPI 保存。
- 应用使用本地截图和离线 OCR，支持已打开的独立微信群窗口。等待同一群重新打开时会恢复已保存的绑定。
- 可通过环境变量 `VOM_PROJECT_ROOT` 指定配套游戏源码目录。在相应版本的源码、配置及本地测试管线可用时，助手可记录查证及实测依据。独立包依照本机配置使用项目资料。
- 企业微信侧栏需要企业自建应用、可信 HTTPS 域名及单独的 `support.example.json` 配置。模型设置不会代替管理员开通企业微信权限。

## 源码构建

准备 Windows x64、PowerShell 7、Python 3.12、.NET 10 SDK、Node.js 与 ripgrep。在仓库根目录执行 `pwsh -File ./Build-VoMSupportApp.ps1`，输出到 `.build`。构建所需 Python 包见 `requirements-release.txt`，Node 依赖由 `AgentHost/package-lock.json` 固定。

运行结构由 C# 本地服务和启动器、Python 桌面、Pi API Agent 与 MCP 桥组成。发布版本的后端工作在本机回环地址。构建、运行与更新使用不同的路径，更新只处理 Windows 发行包中的程序文件。

- [Pi Agent Core](https://github.com/earendil-works/pi/tree/main/packages/agent)
- [RapidOCR](https://github.com/RapidAI/RapidOCR)
- [SKIT 企业微信 SDK](https://github.com/fudiwei/DotNetCore.SKIT.FlurlHttpClient.Wechat)
