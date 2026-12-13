# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    修复「UTF-8 文件名被当成 GBK(936) 解码」产生的乱码文件名。

.DESCRIPTION
    典型症状：文件名看着像「璁稿彲璇佷笌璐︽埛绠＄悊鎵嬪唽.md」，实际是
    「许可证与账户管理手册.md」的 UTF-8 字节被按 GBK 逐字节解码的结果。

    修复原理：把乱码名按 GBK 取回字节，再按 UTF-8 解码，即得原名。
    脚本会做往返校验（还原后重新编码回 GBK 必须等于原乱码名），校验不过的
    一律不碰，所以不会把真正的日文/韩文文件名误改。

.PARAMETER Root
    扫描根目录，默认当前仓库根（脚本所在目录的上一级）。

.PARAMETER Apply
    不带此开关时只列出将要改什么（DryRun），确认无误再加 -Apply 真正改名。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\fix_mojibake_names.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File tools\fix_mojibake_names.ps1 -Apply
#>
[CmdletBinding()]
param(
    [string]$Root,
    [switch]$Apply
)

$ErrorActionPreference = 'Stop'

# $PSScriptRoot 在 param 默认值里取不到（Windows PowerShell 5.1 会拿到空串），
# 所以放到函数体里算。脚本约定放在 <仓库根>\tools\ 下。
if (-not $Root) {
    $Root = Split-Path -Parent $PSScriptRoot
}

# 必须显式取 936 / UTF8，不能用 [Text.Encoding]::Default —— 那个跟随系统代码页，
# 在中文 Windows 上就是 GBK，等于把 Bug 本身又用了一遍。
$Gbk  = [System.Text.Encoding]::GetEncoding(936)
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function ConvertFrom-Mojibake {
    param([string]$Name)

    try {
        $fixed = $Utf8.GetString($Gbk.GetBytes($Name))
    } catch {
        return $null
    }

    # 往返校验：如果这不是「UTF-8 被当 GBK 读」，回编就对不上，直接放弃。
    try {
        $back = $Gbk.GetString($Utf8.GetBytes($fixed))
    } catch {
        return $null
    }
    if ($back -ne $Name) { return $null }

    # 含有替换字符说明还原失败（说明原名里本来就有非法字节）
    foreach ($ch in $fixed.ToCharArray()) {
        if ([int]$ch -eq 0xFFFD) { return $null }
    }
    return $fixed
}

if (-not (Test-Path -LiteralPath $Root)) {
    throw "根目录不存在：$Root"
}

$Skip = '\\(dist|node_modules|\.git|\.tmp|build)\\|\\__pycache__\\'

$items = Get-ChildItem -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue |
         Where-Object { $_.FullName -notmatch $Skip }

$plan = @()
foreach ($it in $items) {
    $leaf = $it.Name
    if ($leaf -notmatch '[\u4e00-\u9fff]') { continue }   # 纯 ASCII 名字不可能是这种乱码

    $fixed = ConvertFrom-Mojibake -Name $leaf
    if ($null -eq $fixed -or $fixed -eq $leaf) { continue }

    $dest = Join-Path $it.DirectoryName $fixed
    $conflict = Test-Path -LiteralPath $dest
    $plan += [pscustomobject]@{
        Kind     = if ($it.PSIsContainer) { 'DIR' } else { 'FILE' }
        Old      = $it.FullName
        New      = $dest
        Conflict = $conflict
    }
}

if ($plan.Count -eq 0) {
    Write-Host "没有发现乱码文件名，无需修复。" -ForegroundColor Green
    return
}

Write-Host ("发现 {0} 个乱码名条目：`n" -f $plan.Count) -ForegroundColor Yellow
foreach ($p in $plan) {
    Write-Host ("  [{0}] {1}" -f $p.Kind, (Split-Path $p.Old -Leaf))
    Write-Host ("     → {0}" -f (Split-Path $p.New -Leaf)) -ForegroundColor Cyan
    if ($p.Conflict) {
        Write-Host "     !! 目标名已存在，将跳过（请先人工确认哪个是正本）" -ForegroundColor Red
    }
}

if (-not $Apply) {
    Write-Host "`n以上为预演。确认无误后加 -Apply 执行改名。" -ForegroundColor Yellow
    return
}

$done = 0; $skipped = 0
foreach ($p in $plan) {
    if ($p.Conflict) { $skipped++; continue }
    try {
        Rename-Item -LiteralPath $p.Old -NewName (Split-Path $p.New -Leaf) -ErrorAction Stop
        $done++
        Write-Host ("已改名：" + (Split-Path $p.New -Leaf)) -ForegroundColor Green
    } catch {
        $skipped++
        Write-Host ("改名失败：" + (Split-Path $p.Old -Leaf) + " —— " + $_.Exception.Message) -ForegroundColor Red
    }
}
Write-Host ("`n完成：成功 {0}，跳过 {1}" -f $done, $skipped) -ForegroundColor Green
