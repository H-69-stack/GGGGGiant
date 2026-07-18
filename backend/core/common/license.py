"""服务器级许可证校验入口（基于签名许可证 license.dat）。

新版许可证模型：
  - 一份由开发侧私钥签发的 license.dat，绑定本服务器硬件指纹，
    内含"允许注册的账户类型"与"到期日期"。
  - 客户端只用内置公钥验签，无法伪造。
  - 这里保留了旧的 license_check() 函数签名以兼容现有调用，但其实际
    校验的是"服务器级许可证"而非旧的每用户 key。
"""
from core.common.licensing import LicenseManager
from config import LICENSE_DAT_PATH

# 进程内单例。LicenseManager 内部按文件 mtime 做热加载，
# 维护人员替换 license.dat 后无需重启即可生效。
_manager = LicenseManager(LICENSE_DAT_PATH)


def get_license_manager() -> LicenseManager:
    return _manager


def license_check(license_key=None):
    """校验服务器级许可证是否有效。

    为兼容旧调用保留 license_key 参数，但新模型下该参数被忽略，
    始终以服务器签名许可证为准。

    返回 (is_valid, info_or_message)。
    """
    status = _manager.get_status()
    if status.valid:
        return True, {'start': status.issued_at, 'end': status.expires_at}
    return False, status.reason
