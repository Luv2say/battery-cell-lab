# Estuary Talk 提交说明

## 好任务
把河口水文论文、观测表格与 PDF 插图整理为学术汇报 PPTX，最易失分于张冠李戴站点数值、丢失负号或单位、图件裁切切掉坐标轴、讲稿与页面脱节及未留存原文页码锚点。本技能要求每页结论、每条数据与每幅插图均强绑定到物理页码与原句摘录。

## 好作品
- 五阶段流水线由 [mine_pages.py](scripts/mine_pages.py)、[measure_canvas.py](scripts/measure_canvas.py)、[stage_claims.py](scripts/stage_claims.py) 与 [project_pages.py](scripts/project_pages.py) 构成，支持 `ROOT=/skills/weekly-skill` 两步 `--inspect` / `--build`。
- 原生构建含三线表、可编辑图表（保留正负号与单位）、高 DPI PDF 裁切插图与计时讲稿的 PPTX，并通过 [estuary_hydro_evidence.py](scripts/estuary_hydro_evidence.py) 重开文件复核 WCAG 4.5:1 对比度、站点归属与页码溯源。
- 完整支持嵌套路径描述符 `output_contract`、语义 PPTX/报告别名绑定、`--finalize-values` 补值与标准 `contract_valid` 回执。

## 好效果
- 全量 `74/74` 洁净室单元测试与 `6/6` 水文阶段探针通过，覆盖源引文漂移拒签、对比度底线拦截与受限交付白名单。
- 端到端实测输出完整 `seminar.pptx`、`speaker_notes.md`、`evidence_map.json`、`reproduce.py` 与 `completed` 签收单。
