# Delta Typeset｜水文演示稿受保护母版迁移与安全版心排版

## 好任务

将已有的流域/河口科研汇报 PPTX 迁移到单位或会议指定母版（PPTX/POTX）时，常见痛点包括：直接改写母版或主题 XML 破坏机构视觉规范、正文与图表压盖页眉页脚或角标、图片拉伸失真、原生图表脱离嵌入工作簿变成静态截图，以及演讲者备注与页序丢失。

本 Skill 面向科研演示文稿的**只读母版保护、安全版心几何求解、原生图表/可编辑表格/配图无损迁移与对比度审计**。输入为 `/input` 下的原演示稿、目标模板（POTX/PPTX）、`task.md`、`case.json` 与可选配套数据表；输出为符合 `output_contract` 的可编辑 PPTX、`speaker_notes.md`、`evidence_map.json`、`report.md`、可独立重放的 `reproduce.py` 与 `/app/output/result.json`。不处理复杂渐变/照片背景上未经确认的单值对比度估算，也不自动重绘未授权的原始图片。

## 好作品

入口 [SKILL.md](SKILL.md) 通过两命令入口（`map_frame.py --inspect` → 编写 `/app/work/fit.json` → `map_frame.py --build`）编排 4 个带文件指纹锁的阶段：

- **母版安全版心测算（`map_frame.py`）**：以 EMU 精度扫描母版页眉、页脚与角标坐标，避免把小角标误当全宽禁用带，逐字节冻结母版/版式/主题及关系部件，生成 `delta_digest.md` 与 `delta.starter.json`。
- **素材抽取与对比度配色（`lift_art.py`）**：无损提取原稿配图、原生图表工作簿、可编辑表格与备注，依据有效底色选择满足 WCAG 4.5:1 的高对比度文字配色。
- **安全区原生装载（`mount_content.py`）**：将标题、要点、三线表、原生图表（含绑定工作簿）与等比例图片装入安全版心，严格控制宽高比误差并支持整稿迁移或手动分镜。
- **独立回读与契约签收（`inspect_fit.py`、`delivery_contract.py`）**：重新解包交付 PPTX 核验母版字节零改动、图表缓存与工作簿单元格逐格一致、占位符几何未越界及备注页序对齐；LibreOffice 超时（默认 90 秒）或缺失时自动保留可编辑 PPTX 并写入清晰告警，完整支持三形态契约、扩展名兼容别名与 `--finalize-values` 补值。

## 好效果

以下为本机离线单测、对抗探针与模拟容器端到端实测结果（不代表平台隐藏集评分）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **72 项全通过、0 跳过**（覆盖整稿迁移、原生图表工作簿校验、母版字节保护、备注核对、超时降级与跨目录重放）。
- **6 项对抗探针**：`python3 -B qa/stage_probes.py` 输出 `STAGE PROBES: 6/6 passed`（验证仅改母版空白字符、内容越过页眉保护线、图片拉伸超限、表头单位从 `ug/L` 被篡改为 `mg/L`、暗底暗字低对比度、封面空占位符错配 6 类注入故障均被精准拒绝）。
- **模拟容器 E2E 验证**：用真实 3 页水文 PPTX（含文本、表格与原生柱状图）+ 独立模板 PPTX 及嵌套 `adapted_deck`/`report` 契约，在独立 `/app` 工作目录调用 `$ROOT/scripts/map_frame.py` 完整通过，交付 `status=completed`、`contract_valid=true`、`all_present=true`。
- **已知边界**：未安装 LibreOffice 或转换超时时仅在工作区保留线框几何检查，无法执行基于渲染 PDF 文本层的最终字形裁切核验；含复杂编组或任意角度旋转的图件建议先在核准副本中解组后再迁移。
