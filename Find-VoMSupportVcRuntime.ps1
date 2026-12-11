param([string]$Directory)

$ErrorActionPreference = 'Stop'
if (!$Directory) {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
    if (Test-Path -LiteralPath $vswhere) {
        $install = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if ($install) {
            $versions = Join-Path $install 'VC/Redist/MSVC'
            $folder = Get-ChildItem -LiteralPath $versions -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -match '^\d+\.\d+\.\d+$' } | Sort-Object { [version]$_.Name } -Descending |
                ForEach-Object { Get-ChildItem -LiteralPath (Join-Path $_.FullName 'x64') -Filter 'Microsoft.VC*.CRT' -Directory -ErrorAction SilentlyContinue } |
                Select-Object -First 1
            if ($folder) { $Directory = $folder.FullName }
        }
    }
}
if (!$Directory) { throw '未找到 Visual Studio 的可再发行 x64 CRT。请指定官方 VC/Redist/MSVC/<版本>/x64/Microsoft.VC*.CRT 目录。' }
$resolved = (Resolve-Path -LiteralPath $Directory).Path
$required = 'msvcp140.dll', 'msvcp140_1.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'
foreach ($name in $required) {
    $file = Join-Path $resolved $name
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "可再发行 x64 CRT 缺少 $name。" }
    # 只从 Visual Studio 的可再发行目录取库，并检查 PE 机器类型，避免把 x86 库放进 x64 Python。
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($file))
    try {
        $reader.BaseStream.Position = 0x3c
        $reader.BaseStream.Position = $reader.ReadInt32() + 4
        if ($reader.ReadUInt16() -ne 0x8664) { throw "运行库 $name 为非 x64 架构。" }
    }
    finally { $reader.Dispose() }
}
$resolved
