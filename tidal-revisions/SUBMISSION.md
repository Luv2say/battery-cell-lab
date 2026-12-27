# Tidal Revisions｜面向学术 PPT 生成、模板适配与零破坏定点修订的可验证工程套件

## 好任务

学术汇报场景下的 PPT 制作与改稿往往同时面临三类痛点：**从论文 PDF 与原图新建/适配到官方模板**（容易丢失母版页脚、压扁原图比例、因继承低对比度主题在审计阶段报错或文字裁切）、**对既有汇报稿做定点改数改图**（粗暴重建会破坏未改页版式与跨样式 Run，或只改图表缓存忘了同步内嵌工作簿与图表标题导致残留旧值）、以及**讲稿/时间预算与事实溯源脱节**（指标串用、中英文与无量纲指标无法核验）。

本 Skill（`tidal-revisions`）提供五阶段只读输入、可回滚、可复现的学术 PPT 生成、模板适配与定点修订流水线：输入 `/input` 下的原稿/模板（`.pptx`/`.potx`）、论文（`.pdf`/`.md`/`.txt`）、原图（`.png`/`.jpg`）、工单（`.json`）与数据表（`.xlsx`/`.csv`/`.tsv`/`.sqlite`）；输出可编辑 PPTX、实测导出的 PDF、`overview.png`、`slide_plan.json`、`speaker_notes.md`、`evidence_map.json`、`content_map.json`、`change_log.md`、审计报告、重放脚本及 `/app/output/result.json`。

## 好作品

入口 [SKILL.md](SKILL.md) 统一通过 `$ROOT=/skills/weekly-skill` 执行 `inventory_deck.py --inspect` → 编写 `/app/work/revision.json` → `inventory_deck.py --build` 驱动 5 阶段流水线：

- **全源只读盘点与快照冻结（`inventory_deck.py`、`slide_inputs.py`）**：只读编目 `.pdf` 页数/目录/分页摘录（`P1..PN`）、`.png`/`.jpg` 像素尺寸与自然宽高比、`.pptx`/`.potx` 全母版版式列表（`deck_layouts`）与内嵌图片资产（`deck_media`，支持 `deck.pptx!ppt/media/*` 无损跨稿复用）、编组形状路径、图表缓存与工作簿、以及嵌套工单元数据；锁定 `v0.pptx` 与原页 XML 摘要。
- **高视觉层级新建/模板适配与深度定点修订（`apply_changes.py`）**：
  - 新建与模板适配支持 `.pptx`/`.potx` 全母版继承、保留合法页脚/页码占位符、移除样板页与无关样例媒体、暗色/浅色模板背景自适应文字配色、`noAutofit` 下占位符自适应字号防裁切，以及 `subtitle`、`metrics` 指标卡、`columns` 双栏对比、`takeaway` 结论条、`source_note`、`**粗体引导词：**` 原生加粗 Run、`column`/`bar`/`line` 原生可编辑图表与等比 `image` 贴图（支持直接继承源稿内嵌图）。
  - 定点修订支持 `replace`（跨样式 Run 及编组子形状）、`set_text`、`cell`、`chart`（图表 XML 缓存 + 内嵌 XLSX 双向同步）、`chart_title`、`image`（原地替图或新插等比图）、`notes`（`before`/`after`、`set` 与 `replace_all`）、`order` 重排删页以及 `append_pages`（追加新页同时保持未改动原页 XML 100% 字节一致）。
- **真渲染投影与双通道审计（`tile_previews.py`、`audit_revision.py`、`tidal_hydro_evidence.py`）**：
  - LibreOffice 独立配置导出真实 PDF 并生成 `overview.png`，无渲染器或超时自动降级线框并显式记录限制；模板 `auto` 模式下非阻断记录继承母版墨迹告警。
  - 独立回读核查 OPC 完整性、未改页字节锁、图表公式与工作簿一致性、插图长宽比误差（`< 2.5%`）、WCAG 4.5:1 对比度（独立新建强阻断，既有稿与模板继承如实报告不误杀）、中英文/无量纲/PDF 分页定量声明核验（同句指标串用如 `recall` 冒充 `accuracy` 强阻断）、`stale_value_findings` 旧值扫描、`workorder_checks` 工单回读，以及 `slide_plan.json` 叙事结构与 `time_budget` 语速时长核算。
- **契约交付与一键复现（`delivery_contract.py`）**：支持平铺/嵌套/JSON Schema 契约、`editable_source`/`export_artifact`/`slide_plan`/`claim_source_map`/`change_log` 自动绑定、`allowed_files` 严控白名单清理与 `--stage 5 --finalize-values` 补值，并随包产出 `reproduce.sh` 与独立便携 `reproduce.py`。

## 好效果

以下均为本机离线实测结果（不代表平台隐藏案例分数）：

- **全量离线测试**：`python -B -m unittest discover -s tests -v` 共 **113 项全部通过**（含既有 108 项回归与新增 5 项端到端学术套件测试，覆盖低对比度/暗色 4:3 `.potx` 模板与页脚保留、PDF 分页与中英无量纲声明核验及指标串用阻断、外置图与源稿内嵌图等比适配、深度 `edit` 全操作 + `append_pages` 未改页字节锁、以及 `presentation.pptx`/`presentation.pdf`/`slide_plan.json`/`time_budget` 公开契约交付）。
- **6 项对抗探针**：`python -B qa/stage_probes.py` 输出 `STAGE PROBES: 6/6 passed`（0 skip）。
- **离线全流程演示**：`python -B walkthrough/verify_demo.py` 通过，无源目录变更、无残留临时目录。
- **包卫生校验**：全包仅含纯 UTF-8 `.py`/`.md`/`.txt` 文件，所有 `.py` 均启用 `sys.dont_write_bytecode = True`，零 `__pycache__`、零二进制文件、零软链接。
- **已知边界**：图表数据修订适用于带独立内嵌 XLSX 的平面分类图表；无 LibreOffice 时自动模式仅能完成 XML/工作簿/几何审计，若契约强制要求 PDF 则诚实返回 `status: "partial"` 并在 `exceptions` 说明。
