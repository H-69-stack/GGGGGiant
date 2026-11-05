<#
  采集 Windows 宿主机硬件指纹（与 backend/core/common/licensing/fingerprint.py 算法一致）。
  使用 wmic + uuid.getnode 等价 MAC + 计算机名，与 gt-machine-code.exe / 容器内逻辑对齐。

  用法：
    . deploy\windows\get_host_fingerprint.ps1
    $fp = Get-GtHostFingerprint
    $code = Format-GtMachineCode $fp
#>
function Get-WmicFieldValues {
  param([string]$Alias, [string]$Field)
  $vals = @()
  try {
    $raw = & wmic.exe $Alias get $Field 2>$null
    if (-not $raw) { return $vals }
    $skip = $Field.ToLower()
    foreach ($line in ($raw -split "`r?`n")) {
      $line = $line.Trim()
      if ($line -and $line.ToLower() -ne $skip) {
        $vals += $line
      }
    }
  } catch {}
  return $vals
}

function Get-UuidGetnodeMacColon {
  # 等价 Python uuid.getnode()：Windows 上取枚举顺序中最后一个有效 MAC
  $last = ''
  try {
    foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
      $bytes = @($nic.GetPhysicalAddress().GetAddressBytes())
      if ($bytes.Count -ne 6) { continue }
      [long]$n = 0
      foreach ($b in $bytes) { $n = ($n -shl 8) -bor [long]$b }
      if (($n -band [long]0x1000000000000) -ne 0) { continue }
      $parts = for ($ele = 40; $ele -ge 0; $ele -= 8) {
        '{0:x2}' -f ((($n -shr $ele) -band 0xff))
      }
      $last = ($parts -join ':')
    }
  } catch {}
  return $last
}

function Get-GtHostFingerprint {
  $ids = @()
  $ids += Get-WmicFieldValues 'csproduct' 'uuid'
  $ids += Get-WmicFieldValues 'cpu' 'ProcessorId'
  $ids += Get-WmicFieldValues 'baseboard' 'SerialNumber'

  $mac = Get-UuidGetnodeMacColon
  if ($mac) { $ids += $mac }

  $hostName = [System.Net.Dns]::GetHostName()
  if ($hostName) { $ids += $hostName.Trim() }

  $set = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
  foreach ($id in $ids) {
    if ($id -and $id.Trim()) { [void]$set.Add($id.Trim()) }
  }
  $sorted = New-Object string[] $set.Count
  $set.CopyTo($sorted)
  [void][System.Array]::Sort($sorted, [System.StringComparer]::Ordinal)
  $joined = ($sorted -join '|')

  $sha = [System.Security.Cryptography.SHA256]::Create()
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($joined)
  $hash = $sha.ComputeHash($bytes)
  return ([BitConverter]::ToString($hash) -replace '-', '').ToLower()
}

function Format-GtMachineCode([string]$Fingerprint) {
  $raw = ($Fingerprint -replace '-', '').Trim().ToLower()
  $prefix = $raw.Substring(0, [Math]::Min(20, $raw.Length)).ToUpper()
  $parts = @()
  for ($i = 0; $i -lt $prefix.Length; $i += 5) {
    $len = [Math]::Min(5, $prefix.Length - $i)
    $parts += $prefix.Substring($i, $len)
  }
  return ($parts -join '-')
}
