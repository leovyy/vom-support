[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$PayloadZip,
    [Parameter(Mandatory)][string]$NsisCompiler,
    [string]$CrtDirectory,
    [string]$OutputDirectory,
    [ValidateRange(1,65535)][int]$SetupRevision = 2
)

$ErrorActionPreference = 'Stop'
$payload = (Resolve-Path -LiteralPath $PayloadZip).Path
$compiler = (Resolve-Path -LiteralPath $NsisCompiler).Path
$archive = [IO.Compression.ZipFile]::OpenRead($payload)
try {
    foreach ($file in 'release.json', '魔之谷客服.exe', 'backend/VoMSupport.exe', 'ui/python/python.exe', 'ui/python/pythonw.exe', 'agent/node.exe') {
        if (!$archive.GetEntry($file)) { throw "发行 ZIP 缺少 $file。" }
    }
    $reader = [IO.StreamReader]::new($archive.GetEntry('release.json').Open())
    try { $release = $reader.ReadToEnd() | ConvertFrom-Json }
    finally { $reader.Dispose() }
    if ($release.repository -ne 'leovyy/vom-support' -or $release.version -notmatch '^\d+\.\d+\.\d+$') {
        throw '请选择包含 release.json 的客服助手正式 ZIP。'
    }
}
finally { $archive.Dispose() }
$crt = & (Join-Path $PSScriptRoot 'Find-VoMSupportVcRuntime.ps1') -Directory $CrtDirectory
if (!$OutputDirectory) {
    $game = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
    $base = if (Test-Path -LiteralPath (Join-Path $game 'PoooMu_Server')) { $game } else { $PSScriptRoot }
    $OutputDirectory = Join-Path $base '.build/vom-support/installer'
}
$null = New-Item -ItemType Directory -Path $OutputDirectory -Force
# 安装向导修订独立于应用版本，保留同版本已发布的原下载文件。
$name = if ($SetupRevision -eq 1) { 'VoMSupport-Setup-Windows-x64.exe' } else { "VoMSupport-Setup-Windows-x64-r$SetupRevision.exe" }
$target = Join-Path (Resolve-Path -LiteralPath $OutputDirectory).Path $name
# 仅将经过校验的发行目录作为安装输入；本机客服设置与运行数据均不在安装源内。
& $compiler /INPUTCHARSET UTF8 "/DVERSION=$($release.version)" "/DSETUP_REVISION=$SetupRevision" "/DPACKAGE=$payload" "/DCRT=$crt" "/DOUTPUT=$target" (Join-Path $PSScriptRoot 'VoMSupportInstaller.nsi')
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $target -PathType Leaf)) { throw 'Windows 安装程序构建失败。' }
Get-Item -LiteralPath $target
