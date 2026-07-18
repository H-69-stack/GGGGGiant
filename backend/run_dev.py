"""本机调试入口（仅开发态使用）。

特点：
  - 端口固定 5050，对齐前端 Vite 代理（frontend/vite.config.js 代理到 5050）。
  - 默认关闭许可证门禁（GTAPP_LICENSE_GATE=0），调试时不被许可证拦。
    注意：该开关只在 dev 通道生效；release 镜像里门禁恒开，本脚本不影响线上。

用法：
    conda activate giant
    cd backend
    python run_dev.py
然后前端另开一个终端： cd frontend && npm run dev  （打开 http://localhost:3000）
"""
import os

# 必须在导入 config / app 之前设置，使其在模块加载时生效。
os.environ.setdefault("GTAPP_LICENSE_GATE", "0")

from app import create_app, socketio  # noqa: E402

if __name__ == "__main__":
    app = create_app()
    socketio.run(
        app,
        host="127.0.0.1",
        port=5050,
        debug=False,
        allow_unsafe_werkzeug=True,
    )
