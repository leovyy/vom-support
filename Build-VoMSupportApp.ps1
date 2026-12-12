[CmdletBinding()]
param(
    [string]$PythonExe = "$env:LOCALAPPDATA/Programs/Python/Python312/python.exe",
    [string]$PythonPackages,
    [string]$OutputDirectory,
    [string]$CrtDirectory,
    [string]$Version = '1.0.0'
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$inWorkspace = Test-Path -LiteralPath (Join-Path $project 'Environment/Development/Tools/dotnet/dotnet.exe')
$runtime = if ($inWorkspace) { Join-Path $project '.build/vom-support/floating' } else { Join-Path $PSScriptRoot '.build' }
$build = Join-Path $runtime 'application-build'
if (!$OutputDirectory) { $OutputDirectory = Join-Path $runtime ('application-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
$workspacePath = [IO.Path]::GetFullPath($OutputDirectory)
if (!$workspacePath.StartsWith($runtime + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Windows 应用请构建到项目 .build/vom-support/floating 目录内。'
}
$dotnet = if ($inWorkspace) { Join-Path $project 'Environment/Development/Tools/dotnet/dotnet.exe' } else { (Get-Command dotnet.exe).Source }
# 本机仓库可能不在游戏工作区内，仍优先使用项目固定的 .NET 10 SDK，避免误用只有运行时的全局 dotnet。
$projectDotnet = 'D:\QiJiMU\Environment\Development\Tools\dotnet\dotnet.exe'
if (Test-Path -LiteralPath $projectDotnet) { $dotnet = $projectDotnet }
$node = (Get-Command node.exe).Source
$npm = (Get-Command npm.cmd).Source
$rg = (Get-Command rg.exe).Source
# npm 脚本会再调用 node；把当前工具链目录放进子进程 PATH，避免只在 PowerShell 里可见。
$env:PATH = (Split-Path -Parent $node) + [IO.Path]::PathSeparator + $env:PATH
$agent = Join-Path $runtime 'harness/pi'
$requirements = Join-Path $PSScriptRoot 'requirements-release.txt'

function Check-Exit([string]$stage) {
    if ($LASTEXITCODE -ne 0) { throw "$stage 失败（$LASTEXITCODE）。" }
}

if ((Test-Path -LiteralPath $workspacePath) -and (Get-ChildItem -LiteralPath $workspacePath -Force | Select-Object -First 1)) {
    throw '请为发行包指定新的空目录。'
}
foreach ($directory in $agent, $workspacePath) {
    New-Item -ItemType Directory -Path $directory -Force | Out-Null
}
# 构建仅使用固定版本的开源依赖。运行时不安装 npm 或 pip 包。
Copy-Item -Path (Join-Path $PSScriptRoot 'AgentHost/*') -Destination $agent
if (!(Test-Path -LiteralPath (Join-Path $agent 'node_modules/@earendil-works/pi-agent-core'))) {
    & $npm ci --prefix $agent --cache (Join-Path $runtime 'harness/npm-cache') --no-audit --no-fund --ignore-scripts
    Check-Exit 'Pi 依赖安装'
}
Push-Location $agent
try { & $node build.mjs }
finally { Pop-Location }
Check-Exit '内嵌 Agent 构建'
if (!$PythonPackages) {
    $PythonPackages = Join-Path $build ('python-deps-' + [Guid]::NewGuid().ToString('N'))
    & $PythonExe -m pip install --disable-pip-version-check --target $PythonPackages --cache-dir (Join-Path $build 'pip-cache') -r $requirements
    Check-Exit '下载公开 OCR 与桌面依赖'
}
$ui = Join-Path $workspacePath 'ui'
$null = New-Item -ItemType Directory -Force -Path (Join-Path $ui 'visuals')
# 自包含应用直接使用随包 Python/Tk，MCP 桥复用同一解释器。
& $PythonExe -B (Join-Path $PSScriptRoot 'package_python.py') (Join-Path $ui 'python') $PythonPackages $requirements
Check-Exit 'Windows 前端和 MCP 桥打包'
# 应用内更新会替换新的程序目录，所以更新包也要带齐 Python 原生扩展需要的 x64 CRT。
$crt = & (Join-Path $PSScriptRoot 'Find-VoMSupportVcRuntime.ps1') -Directory $CrtDirectory
foreach ($name in 'msvcp140.dll', 'msvcp140_1.dll', 'vcruntime140.dll', 'vcruntime140_1.dll') {
    Copy-Item -LiteralPath (Join-Path $crt $name) -Destination (Join-Path $ui 'python') -Force
}
# 安装包和应用内更新共用唤回悬浮球的桌面模块。
$uiSource = @('desktop_activation.py','desktop_alpha.py','floating_capture.py','floating_motion.py','floating_support.py',
    'knowledge_release.py','model_connection.py','model_settings.py','model_settings_panel.py','ocr_probe.py',
    'player_knowledge.py','portable_capture.py','support_archive.py','support_dock.py',
    'support_harness.py','support_panel.py','support_visual.py','support_workbook.py',
    'chat_panel.py','agent_learning.py','agent_library.py','agent_router.py','faq_cache.py','tray_icon.py',
    'release_catalog.py','source_revision.py')
foreach ($source in $uiSource) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot $source) -Destination $ui }
$library = Join-Path $PSScriptRoot 'agent-library'
if (Test-Path -LiteralPath $library) {
    Copy-Item -LiteralPath $library -Destination (Join-Path $workspacePath 'agent-library') -Recurse -Force
}
foreach ($variant in 'jade', 'amber') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "visuals/orb-$variant.png") -Destination (Join-Path $ui 'visuals')
}

$backend = Join-Path $workspacePath 'backend'
$hostProject = Join-Path $PSScriptRoot 'DesktopHost/DesktopHost.csproj'
$serviceProject = Join-Path $PSScriptRoot 'VoMSupport.csproj'
& $dotnet publish $serviceProject -c Release -r win-x64 --self-contained true -o $backend -p:PublicVoMSupport=true "-p:BaseIntermediateOutputPath=$build/backend/obj/" "-p:BaseOutputPath=$build/backend/bin/"
Check-Exit '客服数据服务构建'
& $dotnet publish $hostProject -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:DebugType=None "-p:BaseIntermediateOutputPath=$build/host/obj/" "-p:BaseOutputPath=$build/host/bin/" -o $workspacePath
Check-Exit 'Windows 启动程序构建'
$agentOut = Join-Path $workspacePath 'agent'
$toolOut = Join-Path $workspacePath 'tools'
New-Item -ItemType Directory -Path $agentOut, $toolOut -Force | Out-Null
Copy-Item -LiteralPath (Join-Path $agent 'dist/support-agent.mjs'), (Join-Path $agent 'package.json'), (Join-Path $agent 'package-lock.json'), $node -Destination $agentOut
& $npm ci --prefix $agentOut --omit=dev --cache (Join-Path $runtime 'harness/npm-cache') --no-audit --no-fund --ignore-scripts
Check-Exit 'Agent 运行时依赖安装'
Copy-Item -LiteralPath $rg -Destination $toolOut
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'LICENSE') -Destination $workspacePath
@{ repository = 'leovyy/vom-support'; version = $Version } | ConvertTo-Json -Compress | Set-Content -LiteralPath (Join-Path $workspacePath 'release.json') -Encoding utf8NoBOM
Write-Output (Join-Path $workspacePath '魔之谷客服.exe')
