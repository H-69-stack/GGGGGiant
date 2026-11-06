"""服务器硬件指纹采集，用于把许可证绑定到具体机器（防止软件被整体拷走盗用）。

策略：采集多个相对稳定的硬件/系统标识（主板/产品 UUID、机器 ID、
首选网卡 MAC、CPU 标识），组合后做 SHA-256 哈希，得到一个稳定的指纹。
单一 MAC 容易伪造，因此采用多因子组合，并提供降级兜底，
保证在容器/虚拟机/受限环境下仍能产出一个稳定值。

注意：在 Docker 容器中，部分宿主信息不可见，会自动回退到容器内可见的
稳定标识（如 /etc/machine-id、网卡 MAC）。正式部署时建议把
license.dat 绑定到"宿主机"指纹（通过环境变量 GTAPP_HOST_FINGERPRINT
注入，见下方 _from_env）。
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import uuid


def _run(cmd: list[str], timeout: int = 5) -> str:
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        return (out.stdout or '').strip()
    except Exception:
        return ''


def _from_env() -> str:
    """允许通过环境变量显式注入指纹（用于容器场景注入宿主机指纹）。"""
    return (os.environ.get('GTAPP_HOST_FINGERPRINT') or '').strip()


def _mac_address() -> str:
    node = uuid.getnode()
    # 当 getnode 无法取得真实 MAC 时会返回带多播位的随机值，做个标记。
    if (node >> 40) & 0x1:
        return ''
    return ':'.join(f'{(node >> ele) & 0xff:02x}' for ele in range(40, -1, -8))


def _windows_machine_guid() -> str:
    """读取注册表 MachineGuid（系统安装时生成，重装系统前不变，最稳定）。"""
    try:
        import winreg
    except ImportError:
        return ''
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r'SOFTWARE\Microsoft\Cryptography',
            0,
            winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0),
        )
        with key:
            value, _ = winreg.QueryValueEx(key, 'MachineGuid')
        return str(value).strip()
    except OSError:
        return ''


def _windows_cim_ids() -> list[str]:
    """用 PowerShell CIM 取硬件标识（新系统已弃用 wmic，需这条兜底）。"""
    script = (
        '$ErrorActionPreference="SilentlyContinue";'
        '(Get-CimInstance Win32_ComputerSystemProduct).UUID;'
        '(Get-CimInstance Win32_BaseBoard).SerialNumber;'
        '(Get-CimInstance Win32_Processor).ProcessorId'
    )
    out = _run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script], timeout=15)
    ids = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.lower() in ('uuid', 'serialnumber', 'processorid', 'none', 'to be filled by o.e.m.'):
            continue
        ids.append(line)
    return ids


def _windows_ids() -> list[str]:
    ids = []
    uuid_out = _run(['wmic', 'csproduct', 'get', 'uuid'])
    for line in uuid_out.splitlines():
        line = line.strip()
        if line and line.lower() != 'uuid':
            ids.append(line)
    cpu_out = _run(['wmic', 'cpu', 'get', 'ProcessorId'])
    for line in cpu_out.splitlines():
        line = line.strip()
        if line and line.lower() != 'processorid':
            ids.append(line)
    board_out = _run(['wmic', 'baseboard', 'get', 'SerialNumber'])
    for line in board_out.splitlines():
        line = line.strip()
        if line and line.lower() != 'serialnumber':
            ids.append(line)
    return ids


def _linux_ids() -> list[str]:
    ids = []
    for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
        try:
            with open(path, 'r') as f:
                val = f.read().strip()
                if val:
                    ids.append(val)
                    break
        except OSError:
            pass
    try:
        with open('/sys/class/dmi/id/product_uuid', 'r') as f:
            val = f.read().strip()
            if val:
                ids.append(val)
    except OSError:
        pass
    try:
        with open('/sys/class/dmi/id/board_serial', 'r') as f:
            val = f.read().strip()
            if val and val.lower() not in ('none', ''):
                ids.append(val)
    except OSError:
        pass
    return ids


def _macos_ids() -> list[str]:
    ids = []
    out = _run(['ioreg', '-rd1', '-c', 'IOPlatformExpertDevice'])
    m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
    if m:
        ids.append(m.group(1))
    serial = _run(['ioreg', '-l'])
    m2 = re.search(r'"IOPlatformSerialNumber"\s*=\s*"([^"]+)"', serial)
    if m2:
        ids.append(m2.group(1))
    return ids


def _collect_raw_ids() -> list[str]:
    system = platform.system()
    ids: list[str] = []
    if system == 'Windows':
        # 优先用系统级稳定标识：MachineGuid（重装系统前不变）+ 主板/整机 UUID。
        stable: list[str] = []
        guid = _windows_machine_guid()
        if guid:
            stable.append('machine-guid:' + guid)
        hw_ids = _windows_ids() or _windows_cim_ids()
        stable.extend('hw:' + value for value in hw_ids)
        if stable:
            # 注意：有稳定标识时**不掺网卡 MAC 与主机名**。
            # 无线/有线/VPN/Tailscale/Hyper-V 虚拟网卡会随网络状态增减，
            # uuid.getnode() 取到的哪块网卡不确定，机器码会因此漂移。
            return stable
        ids.extend(hw_ids)
    elif system == 'Linux':
        ids.extend(_linux_ids())
    elif system == 'Darwin':
        ids.extend(_macos_ids())

    mac = _mac_address()
    if mac:
        ids.append(mac)

    # 兜底：保证即使上面都取不到，也有一个稳定（同机不变）的标识。
    ids.append(platform.node())
    # 过滤空值与明显无效值
    cleaned = [i.strip() for i in ids if i and i.strip()]
    return cleaned


_CACHED_FINGERPRINT: str = ''


def get_machine_fingerprint() -> str:
    """返回该机器的稳定指纹（64 位十六进制 SHA-256）。"""
    global _CACHED_FINGERPRINT
    injected = _from_env()
    if injected:
        return injected

    # 采集过程（PowerShell CIM）约 3 秒，进程内缓存，避免每次请求重算。
    if _CACHED_FINGERPRINT:
        return _CACHED_FINGERPRINT

    raw_ids = _collect_raw_ids()
    unique_sorted = sorted(set(raw_ids))
    joined = '|'.join(unique_sorted)
    digest = hashlib.sha256(joined.encode('utf-8')).hexdigest()
    _CACHED_FINGERPRINT = digest
    return digest


def format_machine_code(fingerprint: str) -> str:
    """把完整指纹格式化为用户可见的机器码（前 20 位 hex，5 位一组大写）。

    示例：6ecf1d9f4ab33313f00a... → 6ECF1-D9F4A-B3331-3F00A
    """
    raw = fingerprint.replace('-', '').strip().lower()
    prefix = raw[:20].upper()
    return '-'.join(prefix[i:i + 5] for i in range(0, len(prefix), 5))
