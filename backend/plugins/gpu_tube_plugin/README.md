# gpu_tube_plugin

主程序侧的 GPU 切管插件。纯标准库 Python，无第三方依赖。

它调用独立的 C++ 服务（默认 `http://127.0.0.1:5888`），把
`liuyu_slice` 的原生测量结果转换成 `core.pp.tube.analyze_tube` 的 payload。
服务端见仓库 `liuyu/gpu/service/`。

## 安装

1. 把本目录放到 `backend/plugins/gpu_tube_plugin/`。
2. 确保 `backend/plugins/__init__.py` 存在（空文件）。
3. 主程序 `core/pp/tube/__init__.py` 加入可选 hook（见
   `liuyu/gpu/service/HOST_INTEGRATION.md`）。
4. 启动服务，设置：

```powershell
$env:GTAPP_GPU_TUBE='1'
$env:GTAPP_GPU_TUBE_URL='http://127.0.0.1:5888'
```

## 配置

`config.json`（环境变量优先）：

```json
{
  "url": "http://127.0.0.1:5888",
  "token": "",
  "timeout_s": 1800,
  "health_timeout_s": 3,
  "poll_s": 0.4,
  "step_mode": "base64",
  "fallback": true
}
```

| 环境变量 | 说明 |
|---|---|
| `GTAPP_GPU_TUBE` | 总开关（1/true/yes/on） |
| `GTAPP_GPU_TUBE_URL` | 服务地址；设置后也会启用 |
| `GTAPP_GPU_TUBE_TOKEN` | 服务 `X-API-Key` |
| `GTAPP_GPU_TUBE_TIMEOUT` | 端到端超时（秒） |
| `GTAPP_GPU_TUBE_HEALTH_TIMEOUT` | 健康探测超时 |
| `GTAPP_GPU_TUBE_POLL` | 轮询间隔 |
| `GTAPP_GPU_TUBE_STEP_MODE` | `base64`（默认）或 `path`（同机共享文件系统） |
| `GTAPP_GPU_TUBE_FALLBACK` | 失败回退 OCP（默认开） |
| `GTAPP_GPU_TUBE_PLUGIN` | 插件所在目录（含 `gpu_tube_plugin/`） |

## API

```python
from gpu_tube_plugin import analyze_stp, available

if available():
    result = analyze_stp(
        "part.stp",
        algorithm="A",
        sparse_step_mm=25.0,
        end_treatment={"shape_extrapolation": "c1"},
        progress_callback=lambda pct, msg: print(pct, msg),
    )
```

返回与 `analyze_stp_tube` 相同的 dict（`sections_full`、`sections`、
`analysis_quality`、`wall_thickness_stats` 等）。2052-2 / H0A2Z3 喇叭口
少数站位的 GPU 拼环会把端盖弦段串进轮廓；插件用精确周长校验后按凸包修复
（`gpu_contour_repair` 留痕，周长/壁厚字段不变），并在
`analysis_quality.warnings` 中提示。异常：

- `GpuTubeUnsupported`：STL、非默认端部 trim/window、未知算法；
  算法 B 已支持（固定 +Z，要求模型主轴已沿 Z）；
- `GpuTubeError`：服务不可达、任务失败、超时。

## 测量选项

插件默认读取主程序的环境变量：`GTAPP_STATION_MM`（默认 1）、
`GTAPP_COARSE_STEP_MM`（默认 5）、`GTAPP_CORRECTION_ROUNDS`（默认 3），
端部策略来自 `end_treatment.shape_extrapolation`（c1/v1）。
`algorithm="A"` 走 PCA 长轴；`algorithm="B"` 固定 +Z（要求模型主轴已沿 Z）。

默认请求紧凑结果：服务不传 `outline_3d`/`inner_outline_3d`，插件用
`outer_2d`/`inner_2d` + `position`/`basis` 精确重建 3D；同时启用 gzip。
2052-2 1 mm 从 91 MB 降到约 17.7 MB 传输。需要原生完整几何时设
`GTAPP_GPU_TUBE_OMIT_3D=0`。

## 回退

`GTAPP_GPU_TUBE_FALLBACK=1`（默认）时，上述异常由主程序 hook 捕获并回退
原生 OCP 引擎；设为 `0` 则直接抛出，便于生产环境定位服务问题。
