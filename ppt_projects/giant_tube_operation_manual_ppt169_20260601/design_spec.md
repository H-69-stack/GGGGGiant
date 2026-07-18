# giant_tube_operation_manual - Design Spec

> Human-readable design narrative for a concise software operation manual deck.
> Machine-readable execution contract: `spec_lock.md`.

## I. Project Information

| Item | Value |
| ---- | ----- |
| **Project Name** | giant_tube_operation_manual |
| **Canvas Format** | PPT 16:9 (1280x720) |
| **Page Count** | 14 pages |
| **Design Style** | 软件操作手册 + 简约工业风 |
| **Target Audience** | 毕业设计答辩评委、项目演示观众、软件交付使用者 |
| **Use Case** | 演示“捷安特抽管软件”的登录、导航、上传分析、工艺优化、模具计算、硬模成型、工具与管理操作流程 |
| **Created Date** | 2026-06-01 |

---

## II. Canvas Specification

| Property | Value |
| -------- | ----- |
| **Format** | PPT 16:9 |
| **Dimensions** | 1280x720 |
| **viewBox** | `0 0 1280 720` |
| **Margins** | left/right 54px, top 44px, bottom 36px |
| **Content Area** | 1172x640 |

---

## III. Visual Theme

### Theme Style

- **Style**: 软件操作手册 + 简约工业风
- **Theme**: Light technical manual theme with dark graphite header accents
- **Tone**: 工程化、清晰、克制、可信

### Color Scheme

| Role | HEX | Purpose |
| ---- | --- | ------- |
| **Background** | `#F6F7F9` | Page background |
| **Surface** | `#FFFFFF` | Screenshot card and content cards |
| **Graphite** | `#1F2933` | Main industrial header, titles |
| **Steel** | `#5B6472` | Secondary text and rules |
| **Line** | `#D8DEE6` | Card borders and dividers |
| **Soft fill** | `#E9EDF2` | Step chips and neutral blocks |
| **GIANT red** | `#D71920` | GIANT brand accent, key step number |
| **Tongji blue** | `#005BAC` | Tongji brand accent |
| **Success green** | `#2E7D32` | Completion and verification markers |
| **Warning orange** | `#C77700` | Caution or important notes |

---

## IV. Typography System

### Font Plan

**Typography direction**: modern CJK sans, technical manual hierarchy.

| Role | Chinese | English | Fallback tail |
| ---- | ------- | ------- | ------------- |
| **Title** | `"Microsoft YaHei", "PingFang SC"` | Arial | sans-serif |
| **Body** | `"Microsoft YaHei", "PingFang SC"` | Arial | sans-serif |
| **Emphasis** | `"Microsoft YaHei", "PingFang SC"` | Arial | sans-serif |
| **Code** | — | `Consolas, "Courier New"` | monospace |

**Per-role font stacks**

- Title: `"Microsoft YaHei", "PingFang SC", Arial, sans-serif`
- Body: `"Microsoft YaHei", "PingFang SC", Arial, sans-serif`
- Emphasis: `"Microsoft YaHei", "PingFang SC", Arial, sans-serif`
- Code: `Consolas, "Courier New", monospace`

### Font Size Hierarchy

**Baseline**: Body font size = 18px.

| Purpose | Ratio to body | Current Project | Weight |
| ------- | ------------- | --------------- | ------ |
| Cover title | 3.8x | 68px | Bold |
| Page title | 1.8x | 32px | Bold |
| Subtitle | 1.2x | 22px | Medium |
| Body content | 1x | 18px | Regular |
| Annotation / caption | 0.72x | 13px | Regular |
| Page number / footnote | 0.62x | 11px | Regular |

---

## V. Layout Principles

### Page Structure

- **Header area**: 44-94px. Contains page number, section label, and title.
- **Content area**: Screenshot card plus instruction panel. Most pages use a 62/38 image-text split.
- **Footer area**: 28-36px. Contains brand strip, module label, and software manual wording.

### Layout Pattern Library

| Pattern | Suitable Pages |
| ------- | -------------- |
| Cover identity wall | P01 |
| Timeline / operation map | P02 |
| Screenshot + step rail | P03-P05, P07-P13 |
| Stage divider | P06 |
| Summary checklist | P14 |

### Spacing Specification

| Element | Current Project |
| ------- | --------------- |
| Safe margin from canvas edge | 54px |
| Content block gap | 28px |
| Card gap | 22px |
| Card padding | 22px |
| Card border radius | 16px |

---

## VI. Icon Usage Specification

No external SVG icon files are required. The deck uses native SVG geometry: numbered circles, status dots, thin dividers, and industrial rails. Brand marks are represented as text lockups because no official logo image files were found in the project.

---

## VII. Visualization Reference List

No data visualization templates are used. The only structured visualization is a hand-authored operation flow on P02 and P06 using native SVG geometry.

---

## VIII. Image Resource List

All screenshots are user-provided source images, ordered by filename timestamp. They must be displayed as software screenshots with no crop unless a page explicitly uses a smaller thumbnail.

| Filename | Dimensions | Ratio | Purpose | Type | Layout pattern | Acquire Via | Status | Reference | text_policy | page_role |
| -------- | ---------- | ----- | ------- | ---- | -------------- | ----------- | ------ | --------- | ----------- | --------- |
| 截屏2026-06-01 00.50.12.png | 3024x1964 | 1.54 | 登录/起始界面 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 01 | none | local |
| 截屏2026-06-01 00.50.23.png | 3024x1964 | 1.54 | 账号/登录流程补充 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 02 | none | local |
| 截屏2026-06-01 00.50.29.png | 3024x1964 | 1.54 | 进入系统后的初始状态 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 03 | none | local |
| 截屏2026-06-01 00.50.40.png | 3024x1964 | 1.54 | 首页/导航状态 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 04 | none | local |
| 截屏2026-06-01 00.51.50.png | 3024x1964 | 1.54 | 个人信息/权限状态 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 05 | none | local |
| 截屏2026-06-01 00.52.18.png | 3024x1964 | 1.54 | 上传分析模块 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 06 | none | local |
| 截屏2026-06-01 00.53.26.png | 3024x1964 | 1.54 | 模型文件上传 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 07 | none | local |
| 截屏2026-06-01 00.53.29.png | 3024x1964 | 1.54 | 工艺优化模块入口 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 08 | none | local |
| 截屏2026-06-01 00.53.59.png | 3024x1964 | 1.54 | 工艺参数优化 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 09 | none | local |
| 截屏2026-06-01 00.54.21.png | 3024x1964 | 1.54 | 普通抽模块介绍 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 10 | none | local |
| 截屏2026-06-01 00.54.39.png | 3024x1964 | 1.54 | 普通抽计算 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 11 | none | local |
| 截屏2026-06-01 00.54.44.png | 3024x1964 | 1.54 | 普通抽数据查找 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 12 | none | local |
| 截屏2026-06-01 00.55.15.png | 3024x1964 | 1.54 | TP抽模块介绍 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 13 | none | local |
| 截屏2026-06-01 00.55.22.png | 3024x1964 | 1.54 | TP抽计算/查找 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 14 | none | local |
| 截屏2026-06-01 00.55.46.png | 3024x1964 | 1.54 | Taper模块 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 15 | none | local |
| 截屏2026-06-01 00.56.26.png | 3024x1964 | 1.54 | 硬模成型模块介绍 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 16 | none | local |
| 截屏2026-06-01 00.56.33.png | 3024x1964 | 1.54 | 加载数据 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 17 | none | local |
| 截屏2026-06-01 00.56.50.png | 3024x1964 | 1.54 | 压扁步骤 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 18 | none | local |
| 截屏2026-06-01 00.57.00.png | 3024x1964 | 1.54 | 压弯步骤 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 19 | none | local |
| 截屏2026-06-01 00.57.03.png | 3024x1964 | 1.54 | 扩口/成型步骤 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 20 | none | local |
| 截屏2026-06-01 00.57.49.png | 1346x650 | 2.07 | 宽屏结果视图 | Screenshot | screenshot strip | user | Existing | timestamp order 21 | none | local |
| 截屏2026-06-01 00.57.56.png | 376x286 | 1.31 | 小结果视图 | Screenshot | inset thumbnail | user | Existing | timestamp order 22 | none | local |
| 截屏2026-06-01 00.58.05.png | 3024x1964 | 1.54 | 成型结果/后续操作 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 23 | none | local |
| 截屏2026-06-01 00.58.23.png | 3024x1964 | 1.54 | 模型旋转工具入口 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 24 | none | local |
| 截屏2026-06-01 00.58.31.png | 3024x1964 | 1.54 | 模型旋转参数 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 25 | none | local |
| 截屏2026-06-01 00.58.39.png | 3024x1964 | 1.54 | 模型旋转执行 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 26 | none | local |
| 截屏2026-06-01 00.58.46.png | 3024x1964 | 1.54 | 管理/用户入口 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 27 | none | local |
| 截屏2026-06-01 00.58.50.png | 3024x1964 | 1.54 | 注册用户 | Screenshot | side-by-side screenshot | user | Existing | timestamp order 28 | none | local |
| 截屏2026-06-01 00.58.59.png | 3024x1964 | 1.54 | 收尾界面 1 | Screenshot | thumbnail | user | Existing | timestamp order 29 | none | local |
| 截屏2026-06-01 00.59.02.png | 3024x1964 | 1.54 | 收尾界面 2 | Screenshot | thumbnail | user | Existing | timestamp order 30 | none | local |
| 截屏2026-06-01 00.59.04.png | 3024x1964 | 1.54 | 收尾界面 3 | Screenshot | thumbnail | user | Existing | timestamp order 31 | none | local |

---

## IX. Content Outline

| Page | Title | Objective | Screenshots |
| ---- | ----- | --------- | ----------- |
| P01 | 捷安特抽管软件操作手册 | Establish brand and manual scope | 00.50.12 |
| P02 | 演示流程总览 | Show the full operation path | none |
| P03 | 账号登录与系统进入 | Explain login/startup sequence | 00.50.12, 00.50.23, 00.50.29 |
| P04 | 首页导航与个人信息 | Explain sidebar and account/license context | 00.50.40, 00.51.50 |
| P05 | 上传分析：导入模型文件 | Show upload module and model import | 00.52.18, 00.53.26 |
| P06 | 工艺与模具模块路径 | Divide the operation into three work streams | none |
| P07 | 工艺优化：参数方案生成 | Show PP introduction and optimization | 00.53.29, 00.53.59 |
| P08 | 普通抽：计算与数据查找 | Show normal drawing workflow | 00.54.21, 00.54.39, 00.54.44 |
| P09 | TP抽与Taper：扩展模具计算 | Show extended calculation modules | 00.55.15, 00.55.22, 00.55.46 |
| P10 | 硬模成型：加载数据 | Show RFM entry and load-data session | 00.56.26, 00.56.33 |
| P11 | 硬模成型：压扁、压弯、扩口、成型 | Show process sequence | 00.56.50, 00.57.00, 00.57.03 |
| P12 | 结果查看与模型状态确认 | Show resulting model views | 00.57.49, 00.57.56, 00.58.05 |
| P13 | 工具与管理：旋转、用户注册 | Show utility and admin operations | 00.58.23, 00.58.31, 00.58.39, 00.58.46, 00.58.50 |
| P14 | 操作完成与演示要点 | Summarize the handover checklist | 00.58.59, 00.59.02, 00.59.04 |

---

## X. Speaker Notes

Speaker notes should be concise Chinese narration for a software demonstration. Each page explains what the operator does, what the audience should notice, and why the step matters.

---

## XI. Technical Constraints

- SVG files must use `viewBox="0 0 1280 720"` and avoid banned SVG features.
- Screenshots are referenced from `sources/` and displayed with `preserveAspectRatio="xMidYMid meet"` unless intentionally used as decorative thumbnails.
- Brand logo images are not available; text lockups are used instead.
