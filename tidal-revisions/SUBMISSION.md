# Tidal Revisions｜潮汐监测演示稿定点修订、图表工作簿同步与零破坏审计

## 好任务

对既有科研汇报 PPTX 做局部修订（修正某个站名或化学名称、更新某张表里的监测读数、同步修改原生图表系列与内嵌工作簿、重排或删减幻灯片）时，粗暴重建整份 PPT 往往会破坏未改动页面的版式与字体样式、把带样式的拆段文本改丢格式，或者只改图表缓存却忘了同步内嵌 Excel 工作簿导致右键“编辑数据”时数值穿帮。

本 Skill 面向既有演示稿的**按原始页号与形状 ID 定点修订、跨样式 Run 文本替换、表格与图表工作簿双向同步、页序重排/删页及未改动页 XML 零破坏锁**（也兼容按 `pages` 新建简报）。输入为 `/input` 下的原 PPTX、`task.md`、`case.json` 与可选配套数据表；输出为修订版 PPTX、`content_map.json`、`evidence_map.json`、`change_log.md`、重放脚本与 `/app/output/result.json`。不处理跨多个图表共享同一外部链接工作簿或未获授权擅改公式单元格的修订。

## 好作品

入口 [SKILL.md](SKILL.md) 统一采用 `$ROOT=/skills/weekly-skill` 挂载路径，以 `inventory_deck.py --inspect` → 编写 `/app/work/revision.json` → `inventory_deck.py --build` 两步驱动 5 阶段流水线：

- **原始对象盘点与快照冻结（`inventory_deck.py`）** 保存不可变 `v0.pptx` 与每页原始 XML 摘要，编目编组形状、表格、图表缓存、工作簿及跨页跳转。在 `material_sources` 记录监测日志行号、JSON 字段路径和工单摘要。空修改且页序不变时，须显式设置 `allow_no_op: true`。
- **精准修订执行（`apply_changes.py`）**：按原始页号和 `shape_id` 执行 `replace`（支持跨样式 Run 精确匹配并保留周围样式）、`cell`（保留前导零站号与末尾有效零）、`chart`（同步更新图表 XML 缓存与绑定 Excel 工作簿）以及 `order` 删页重排，未授权页面与文本框保持原 XML 不变。
- **渲染投影与联系表（`tile_previews.py`）**：输出按最终页序排列的 `overview.png` 与单页预览，支持 `SOFFICE_TIMEOUT` 控制与自动线框降级。
- **独立回读与三形态契约交付（`audit_revision.py`、`delivery_contract.py`）**：重新解包修订后 PPTX，分别校验未改页 XML、动态页码字段、图表公式范围/缓存/工作簿一致性及 WCAG 4.5:1 对比度；支持平铺/嵌套/JSON Schema 三形态契约与 `--stage 5 --finalize-values` 补值，输出 `contract_valid` 与 `output_contract_check`。

讲稿按原页号用 `"op":"notes"` 修订。系统锁定未授权讲稿 XML，回查同页及汇总页的旧读数，写入 `stale_value_findings`。新建简报可通过 `template` 继承 PPTX 或 POTX 的母版、主题、字体和画布，删除样例页，按版式占位符写入内容并核查边界。

可选的 `claims` 将站点、采样期、指标、数值、单位、比较方向与分母对应到原文片段及成稿。指标串用等明确冲突阻断发布，缺少依据的条目单列待复核。工单条款以 `workorder_checks` 记录实测结果。`editable_source` 和 `export_artifact` 分别绑定可编辑稿和实际导出的 PDF。`compliance_checks` 与 `exceptions` 汇总文件完整性、事实核查状态、降级与异常。

## 好效果

以下均为本机离线验证与端到端实测结果（不代表平台隐藏案例分数）：

- **单元测试** `python -B -m unittest discover -s tests -v` 共 **108 项**，含既有 82 项与新增 26 项。新增项覆盖定量证据、讲稿同步、4:3 模板继承、边界、公开契约及包卫生。可用 `python -B -m unittest discover -s tests -p "test_tidal_*.py" -v` 单独复跑。
- **6 项对抗探针** `python -B qa/stage_probes.py` 输出 `STAGE PROBES: 6/6 passed`。这 6 项已计入上述 108 项，分别验证篡改动态页码字段、未授权挪动站名、缓存与工作簿数值不一致、图表公式漂移、缓存点序重复、工作簿静默漂移均被拦截。
- **离线复现** `python -B walkthrough/verify_demo.py` 由 5 页原稿生成 4 页修订稿，复核 10 个文件。另用本机 LibreOffice 核对 4:3 PPTX、POTX 生成的 3 页 PDF 和首尾标题，清空测试进程 PATH 验证无渲染器时的回执。
- **已知边界** 图表修订支持带独立内嵌工作簿的平面分类图表。无 LibreOffice 时自动模式仅做几何线框、XML 与工作簿审计，必需 PDF 缺失时交付状态为 `partial`。跨句推断、同值异义和依靠标题关键词识别的汇总页需人工复核。
