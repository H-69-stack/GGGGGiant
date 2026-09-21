# STP 修复验证复现说明

日期：2026-09-21。所有计算均在本机完成，未上传用户模型。

## 交付内容

- `index.html`：图文报告；每个案例的 HTML 可旋转真实三维网格、切换截面，并查看周长、等效直径和壁厚。支持离线打开，无需 WebGL。
- `STP修复报告.pdf`：可打印的中文报告。
- `csv/`：逐站真实测量，世界 XYZ、法向、累计弧长、周长、等效直径、壁厚中位数/范围及质量指标。
- `measured/`：最终测量数据；`before/`：旧算法输出；数据内有原文件 SHA-256。
- `audit.json`：每个模型三个截面的独立 CAD 面积积分质心对照、精细轮廓复切，以及所有截面的平面/坐标变换一致性检查。
- `screenshots/`：实际 Vue 导入组件 + 原 PP API 的运行截图，加载隔离测试数据库中的本次实测结果。浏览器禁用 WebGL，因此使用新增 SVG 备用渲染。不是合成截图。
- `drawings/`：用户提供 PDF 的第一页渲染。`24TK-2052-1` 无对应 STP；`1324-31` 与图纸 `1324-3` 的对应尚需工程确认。
- `experiments/`：中间诊断过程，**不是最终结果**；`ui_runtime/`：临时独立数据库。二者不包含在便携交付包内。

## 计算口径与未通过项

中心线定义为局部法向截面外轮廓的面积质心轨迹；不等同于未知的原 CAD 扫掠路径。周长沿原生 CAD 交线积分。非圆形外径用周长等效直径 P/π 表示。壁厚是在截面内，从外轮廓均匀取 192 个弧长采样点到内壁线段的最短距离；保留中位数、均值与周向范围。它不等于陡峭锥段的三维表面法向壁厚，采样最小值也不是连续曲面全局极小值的证明。

轮廓离散弦差 0.003 mm，必要时改为 0.0005 mm。CAD 接缝微边允许用 0.0001 mm 布尔公差重切，发生时逐站记录；微小自交只允许最大位移不超过 0.01 mm 的修补，绝不以凸包取代凹形内壁。还保留有界移平面重切位置。

有效段之外的斜切/开口端部没有外推数值。因此有效中心线长度不能直接替代图纸下料全长。缺测和局部法向偏差超过 2°、残差超过 0.2 mm、最小壁厚异常的截面均记录，存在内区缺测或待复核截面的结果不能自动进入工艺优化。具体未通过位置见各案例 JSON 的 `analysis_quality` 及 CSV 的质量列。

完整实测真值未由 PDF 给出；解析测试与 CAD 自洽性对照不构成六个样件的生产公差验收。原始模型自身顶点容差另见 `assets/*_metadata.json`。

## 环境

Windows，Python 3.12.3；独立环境 `.venv-stp-validation`，未替换用户全局 Python。
NumPy 1.26.4、SciPy 1.14.1、Shapely 2.0.7、cadquery-ocp 7.7.2、trimesh 4.6.3。
新版测量、预览转换及解析测试只使用 OCP，不导入 CadQuery 高层包。本机原 conda `giant` 环境有 NumPy/CAD DLL 异常；直接 OCP 的新流程与测试退出码均为 0。正式部署应使用兼容的 CAD Python 环境。

## 从项目根目录运行（PowerShell）

```powershell
$python = '.\.venv-stp-validation\Scripts\python.exe'
$fixtures = 'C:\Users\gelbc\Desktop\GIANT相关\测试管件stp和pdf\测试管件stp和pdf'
$report = 'reports/stp_validation_20260921'
$env:PYTHONIOENCODING = 'utf-8'
& $python -m unittest discover -s backend/tests -p test_brep_tube.py -v
& $python backend/tests/test_pp_step_upload.py
# 使用新的输出目录，已有结果文件会跳过，防止覆盖留证数据。
& $python -u tools/stp_validation/run_cases.py $fixtures reports/stp_rerun/measured
& $python tools/stp_validation/audit_results.py $fixtures $report
& $python tools/stp_validation/make_report.py $report
# 图表/PDF 依赖 matplotlib、plotly、reportlab；PDF 字体使用系统 SimHei。
# 前端编译：在 frontend 目录执行 npm run build。
```

本次长任务中分阶段加入了交线修复，因此最终 JSON 又执行了 `recheck_results.py`：调用与生产引擎相同的 `recover_missing_sections` 对缺测处实际重新切割，并重新进行法向校核；没有对周长和壁厚插值补值。复切耗时未并入初次运行的 `validation.seconds`。全流程为每约 1 mm 的密集 CAD 测量，复杂样件耗时明显长于旧网格流程，当前优先修复准确性，尚未完成性能优化。

软件截图入口：`serve_validation.py $fixtures $report` 在 127.0.0.1:5057 启动原 PP API 的隔离测试服务；前端在 frontend 目录执行 `npx vite --config vite.stp-validation.config.js`，访问 `http://127.0.0.1:3017/stp-validation.html`。此入口不使用生产数据库，不应作为部署服务。

## 源码生效

重启项目后端和前端，重新导入 STP。历史数据库结果不会自动重算。本次没有重新打包、替换已安装 EXE，也没有发布生产版本。保留了工作区中用户原先的其他未提交修改。

当前路由 ModelUpload 主界面也已实测，隔离入口为 `http://127.0.0.1:3017/model-validation.html`；截图为 `screenshots/current_ModelUpload_*.png`。六案例逐一复测截图使用项目保留的 Tab1ModelLoader；两套组件调用同一个实际 PP API。修复的 `sectionsVisual` 和字段不匹配问题属于保留组件，主入口另外修复了自动分段默认壁厚覆盖读取显示的问题。

便携报告 ZIP 包含 PDF、交互 HTML、图表、截图、图纸预览和 CSV。体积较大的 measured/before 原始 JSON 仍保留在本工程报告目录中，不打入便携包。
