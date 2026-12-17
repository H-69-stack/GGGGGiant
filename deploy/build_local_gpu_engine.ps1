<#
  Build the local-GPU native engine DLL for Windows delivery.

  Produces:
    <OutDir>\liuyu_gpu_engine.dll   (CUDA B-spline section engine, C API)
    <OutDir>\cudart64_12.dll        (CUDA 12 runtime, copied from the Toolkit)

  OutDir defaults to <repo>\backend\native, which the native/portable packaging
  scripts include as-is, so the customer machine needs no CUDA install.

  Prerequisites on this build machine only (not on customer machines):
    - Visual Studio Build Tools (MSVC cl.exe / link.exe)
    - CUDA Toolkit 12.6 (provides nvcc.exe + bin\cudart64_12.dll)
  With those installed, just run from the repo root:
    powershell -ExecutionPolicy Bypass -File deploy\build_local_gpu_engine.ps1

  Optional overrides:
    -NvccPath <nvcc.exe>   explicit nvcc executable
    -CudaRoot <dir>        CUDA Toolkit root (contains bin\nvcc.exe)
    -OutDir <dir>          output directory (default: backend\native)
    -GpuSource <file>      gpu_engine.cu path (default: sibling liuyu-gpu repo)
    -CudaBin <dir>         directory holding cudart64_12.dll (default: <CudaRoot>\bin)

  Exit codes: 0 = DLL built (warnings allowed), 1 = failure.
#>
param(
  [string]$NvccPath = "",
  [string]$CudaRoot = "",
  [string]$OutDir = "",
  [string]$GpuSource = "",
  [string]$CudaBin = ""
)

$ErrorActionPreference = "Stop"

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $OutDir) { $OutDir = Join-Path $Root "backend\native" }
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }
$OutDir = (Resolve-Path $OutDir).Path

function Fail([string]$msg) {
  Write-Host "[ERROR] $msg" -ForegroundColor Red
  exit 1
}

function Find-Nvcc {
  # 1) explicit -NvccPath
  if ($NvccPath) {
    if (Test-Path $NvccPath -PathType Leaf) { return (Resolve-Path $NvccPath).Path }
    Fail "指定的 -NvccPath 不存在: $NvccPath"
  }
  # 2) explicit -CudaRoot
  if ($CudaRoot) {
    $candidate = Join-Path $CudaRoot "bin\nvcc.exe"
    if (Test-Path $candidate -PathType Leaf) { return (Resolve-Path $candidate).Path }
    Fail "在指定的 -CudaRoot 下找不到 bin\nvcc.exe: $CudaRoot"
  }
  # 3) nvcc on PATH
  $cmd = Get-Command nvcc.exe -ErrorAction SilentlyContinue
  if (-not $cmd) { $cmd = Get-Command nvcc -ErrorAction SilentlyContinue }
  if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source -PathType Leaf)) {
    return $cmd.Source
  }
  # 4) common CUDA Toolkit install locations (newest version first)
  $roots = @()
  $cudaPath = $env:CUDA_PATH
  if ($cudaPath) { $roots += $cudaPath }
  $candidates = @()
  if (Test-Path "$env:ProgramFiles\NVIDIA GPU Computing Toolkit\CUDA") {
    $candidates = Get-ChildItem "$env:ProgramFiles\NVIDIA GPU Computing Toolkit\CUDA" -Directory -ErrorAction SilentlyContinue |
      Sort-Object Name -Descending
  }
  foreach ($d in $candidates) {
    $p = Join-Path $d.FullName "bin\nvcc.exe"
    if (Test-Path $p -PathType Leaf) { return $p }
  }
  foreach ($r in $roots) {
    $p = Join-Path $r "bin\nvcc.exe"
    if (Test-Path $p -PathType Leaf) { return $p }
  }
  return $null
}

$Nvcc = Find-Nvcc
if (-not $Nvcc) {
  Fail @"
未找到 nvcc.exe，无法编译 liuyu_gpu_engine.dll。
请在本机安装 Visual Studio Build Tools + CUDA 12.6 Toolkit，然后任选其一：
  - 重新运行本脚本（会自动搜索 C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v*\bin\nvcc.exe）
  - 或显式传入 -NvccPath "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.6\bin\nvcc.exe"
  - 或传入 -CudaRoot "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12.6"
"@
}
$NvccDir = Split-Path -Parent $Nvcc
Write-Host "==> nvcc: $Nvcc" -ForegroundColor Cyan

# Resolve ToolKit root / bin for cudart copy.
if (-not $CudaRoot) {
  $parent = Split-Path -Parent $NvccDir   # <root>\bin -> <root>
  if ($parent -and (Test-Path (Join-Path $parent "bin\nvcc.exe"))) { $CudaRoot = $parent }
}
if (-not $CudaBin) {
  if ($CudaRoot) { $CudaBin = Join-Path $CudaRoot "bin" }
  else { $CudaBin = $NvccDir }
}

# Locate gpu_engine.cu: default is the sibling delivery repo next to this repo.
if (-not $GpuSource) {
  $defaultSrc = Join-Path $Root "..\..\liuyu-gpu-交付\liuyu-gpu-交付\src\engine\gpu\gpu_engine.cu"
  if (Test-Path $defaultSrc -PathType Leaf) {
    $GpuSource = (Resolve-Path $defaultSrc).Path
  } else {
    # Sibling next to Giant-Unified parent (alternate layout)
    $altSrc = Join-Path $Root "..\liuyu-gpu-交付\liuyu-gpu-交付\src\engine\gpu\gpu_engine.cu"
    if (Test-Path $altSrc -PathType Leaf) {
      $GpuSource = (Resolve-Path $altSrc).Path
    }
  }
} elseif (Test-Path $GpuSource -PathType Leaf) {
  $GpuSource = (Resolve-Path $GpuSource).Path
}

if (-not $GpuSource -or -not (Test-Path $GpuSource -PathType Leaf)) {
  Fail @"
找不到 gpu_engine.cu。
请用 -GpuSource 指定，例如：
  -GpuSource "D:\AAAGNT-7-压弯压扁修改\liuyu-gpu-交付\liuyu-gpu-交付\src\engine\gpu\gpu_engine.cu"
"@
}
$GpuDir = Split-Path -Parent $GpuSource
$GpuHeader = Join-Path $GpuDir "gpu_engine.h"
if (-not (Test-Path $GpuHeader -PathType Leaf)) {
  Fail "gpu_engine.cu 同目录下缺少 gpu_engine.h: $GpuHeader"
}
Write-Host "==> 源文件: $GpuSource" -ForegroundColor Cyan

$DllName = "liuyu_gpu_engine.dll"
$DllPath = Join-Path $OutDir $DllName

$nvccArgs = @(
  "-O3",
  "-std=c++17",
  "--shared",
  "-Xcompiler", "/MD",
  "-DLIUYU_GPU_ENGINE_EXPORTS",
  "-gencode", "arch=compute_75,code=sm_75",
  "-gencode", "arch=compute_80,code=sm_80",
  "-gencode", "arch=compute_86,code=sm_86",
  "-gencode", "arch=compute_89,code=sm_89",
  "-gencode", "arch=compute_90,code=sm_90",
  "-gencode", "arch=compute_89,code=compute_89",
  "-I", $GpuDir,
  $GpuSource,
  "-o", $DllPath
)

Write-Host "==> 正在编译 $DllName (sm_75/80/86/89/90 + compute_89 PTX)..." -ForegroundColor Cyan
$compileOut = & $Nvcc @nvccArgs 2>&1 | Out-String
$compileExit = $LASTEXITCODE
if ($compileOut.Trim()) { Write-Host $compileOut.TrimEnd() }
if ($compileExit -ne 0 -or -not (Test-Path $DllPath -PathType Leaf)) {
  Fail "nvcc 编译失败 (exit=$compileExit)，未生成 $DllPath。请确认已安装 VS Build Tools 与 CUDA 12.6 Toolkit。"
}
Write-Host "==> 编译成功: $DllPath ($([math]::Round((Get-Item $DllPath).Length / 1MB, 2)) MB)" -ForegroundColor Green

# Copy the CUDA runtime DLL next to our DLL so customer machines need no CUDA install.
$cudartSrc = Join-Path $CudaBin "cudart64_12.dll"
if (-not (Test-Path $cudartSrc -PathType Leaf)) {
  # Fallback: any cudart64_*.dll in the bin dir (e.g. slightly different CUDA 12 minor).
  $alt = Get-ChildItem $CudaBin -Filter "cudart64_*.dll" -File -ErrorAction SilentlyContinue |
    Sort-Object Name | Select-Object -First 1
  if ($alt) {
    Write-Host "[WARN] 未找到 cudart64_12.dll，改用 $($alt.Name)（CUDA 12.x 运行时）" -ForegroundColor Yellow
    $cudartSrc = $alt.FullName
  }
}
if (Test-Path $cudartSrc -PathType Leaf) {
  $cudartDst = Join-Path $OutDir (Split-Path -Leaf $cudartSrc)
  Copy-Item -Path $cudartSrc -Destination $cudartDst -Force
  Write-Host "==> 已复制 CUDA 运行时: $cudartDst" -ForegroundColor Green
} else {
  Write-Host "[WARN] 未在 $CudaBin 找到 cudart64_12.dll，请手动将 CUDA 12 的 cudart64_12.dll 复制到 $OutDir。" -ForegroundColor Yellow
  Write-Host "       已生成的 $DllName 保留不动。" -ForegroundColor Yellow
}

# Copy VC++ 14.x runtime DLLs next to liuyu_gpu_engine.dll (built with /MD)
# so bare customer Windows machines without VC++ Redistributable never hit WinError 126.
foreach ($vcName in @("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
  $vcSrc = Join-Path "$env:SystemRoot\System32" $vcName
  if (Test-Path $vcSrc -PathType Leaf) {
    Copy-Item -Path $vcSrc -Destination (Join-Path $OutDir $vcName) -Force
    Write-Host "==> 已复制 VC++ 运行时: $vcName" -ForegroundColor Green
  }
}

Write-Host ""
Write-Host "完成: $OutDir 已包含 $DllName" -ForegroundColor Green
Write-Host "下一步: 运行 deploy\make_native_windows_setup.ps1 或 deploy\make_portable_package.py 打包（会自动带入 backend\native）。" -ForegroundColor Green
exit 0
