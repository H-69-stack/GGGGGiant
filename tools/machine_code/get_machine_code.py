"""巨管软件 - 机器码采集工具（客户服务器侧）。

在 Windows 服务器上运行，读取本机硬件指纹并展示格式化机器码。
若已部署（存在 .env 中的 GTAPP_HOST_FINGERPRINT），优先使用该值，
与登录页 / Docker 容器内展示保持一致。

用法：
  python tools/machine_code/get_machine_code.py
  或 dist/tools/gt-machine-code.exe（在部署目录下运行）
"""
import os
import sys

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_BACKEND = os.path.join(_ROOT, 'backend')
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from core.common.licensing.fingerprint import (  # noqa: E402
    get_machine_fingerprint,
    format_machine_code,
)


def _read_deployed_fingerprint() -> str:
    """读取 install.ps1 写入的宿主机指纹（与容器内 GTAPP_HOST_FINGERPRINT 一致）。"""
    candidates = []
    cwd = os.getcwd()
    candidates.append(os.path.join(cwd, '.env'))
    candidates.append(os.path.join(os.path.dirname(sys.executable), '.env'))
    candidates.append(os.path.join(os.path.dirname(sys.executable), '..', '.env'))
    if getattr(sys, 'frozen', False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), '..', '..', '.env'))
    for path in candidates:
        path = os.path.normpath(path)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('GTAPP_HOST_FINGERPRINT='):
                        val = line.split('=', 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
        except OSError:
            pass
    return ''


def resolve_fingerprint() -> str:
    deployed = _read_deployed_fingerprint()
    if deployed:
        return deployed
    return get_machine_fingerprint()


def main():
    fp = resolve_fingerprint()
    code = format_machine_code(fp)
    deployed = bool(_read_deployed_fingerprint())
    print('=' * 48)
    print(' 巨管软件 - 本机机器码')
    print('=' * 48)
    print(f'  机器码   : {code}')
    if not deployed:
        print(f'  完整指纹 : {fp}')
        print()
        print('  提示：若已运行 deploy.bat 部署，请在部署目录下运行本工具，')
        print('        以确保与登录页机器码一致。')
    print()
    print('  请把「机器码」发送给软件供应商以申请许可证。')
    print('=' * 48)
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            '巨管软件 · 本机机器码',
            f'机器码：{code}\n\n请复制后发送给软件供应商申请许可证。',
        )
        root.destroy()
    except Exception:
        pass


if __name__ == '__main__':
    main()
