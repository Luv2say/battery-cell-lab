# Isotope Lettering｜水文科研图标签校改与双语排版

## 好任务

水文与水环境科研图（如硝酸盐传感器示意图、流域水文过程线、采样断面图与算法流程图）常包含站号代码、离子化学式、浓度单位、上下标以及中英双语标注。哪怕单个字符或上下标出错（如 `MAPs` 与 `MMPs`、`CO₂` 与 `CO2`、`μg/L` 与 `mg/L`），都会改变科学语义；而把短标签扩展为长标题、双语版本或按要求删除过时阈值时，又容易遮挡水文曲线或残留浅色墨迹。

本 Skill 面向既有水文科研图的**定点文字修正、确认词表翻译、公式符号保真、长标题双行排布与授权删除**。输入为只读 `/input` 目录下的原图（PNG/JPEG/可编辑 SVG）、`task.md`、`case.json`、`capability_scope.json`、`font_rules.json` 与可选 `terms.json`/`terms.csv`；输出为符合案例语言锁和 `output_contract` 的成品图、`labels_check.json` 与 `/app/output/result.json`。不处理无原图从零绘制新水文图、自行编造未确认术语译名或擅自改变指定语言版本的任务。

## 好作品

本包由入口 [SKILL.md](SKILL.md) 协调 `scripts/` 下的 6 个确定性模块完成五阶段流水线（`--inspect` → `lock_phrases.py` → `place_type.py` → `patch_pixels.py` → `readback_labels.py`），并支持 `--build` 一键贯通：

- **只读盘点与词表治理（`survey_art.py`）**：零盒入包兼容空输入，脱敏展示 `resources.yaml` 中的 `EDIT`/`VISION` 能力标识而不泄漏凭据；解析多段 `terms.json`/`terms.csv` 中的 `confirmed_translations`、`keep_as_english` 与 `not_in_figure` 缺席列表。
- **语义锁与公式保真（`lock_phrases.py`）**：强制校验限定语、单位、站号与科学符号，在 `formula_fix` 场景下允许标准 ASCII 向 Unicode 上下标与 `uM → μM` 等价升级，拦截数值篡改；按原子测量跨度自动平衡长标题双行换行。
- **原生全画幅直改 + 清底精排兜底（`place_type.py`、`patch_pixels.py`）**：默认走全画幅原生图像编辑；当 `capability_scope.json` 未禁用合成且非词表全译、变化面积 `≤ 45%` 时自动做平滑对齐与 3 px 羽化局部融合，禁用合成（`allow_composite: false` / `model_only: true`）或词表全译时完整保留候选图；支持 `--clean` 清底板逐字形精排与可编辑 SVG 节点原位更新。
- **独立回读与三形态契约交付（`readback_labels.py`）**：核验 3 倍对比条与 VLM/OCR 实读记录，支持平铺字段、嵌套描述符与 JSON Schema 三形态契约及 `--finalize-values` 补值，输出含 `contract_valid` 与 `output_contract_check` 的完整回执。

## 好效果

本机离线验证覆盖以下真实可复现检查（均为本机离线工程与合成样例结果，不代表平台隐藏评测得分）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **126 项全通过、0 跳过**（覆盖词表多段解析、公式符号、清底排字、SVG 节点修改、羽化回贴与失败回滚）。
- **6 项对抗探针**：`python3 -B qa/stage_probes.py` 输出 `STAGE PROBES: 6/6 passed`（验证重复站号与外链 SVG 拒收、限定语丢失与 `CO₂` 扁平化拦截、水文曲线篡改检出、2 px 边墨告警、越界修补与过期切片拦截、缺键与虚假视觉声明拒收）。
- **端到端与合规预检**：覆盖定点错字、多段词表转中文、宽幅公式修正、长标题双行+阈值删除及 `allow_composite: false` 禁合成共 5 类场景（含 `--clean` 清底通道）全部 `status=completed`、`contract_valid=true`；`preflight` 14 项门禁全绿、0 `.pyc` 残留。
- **已知边界**：本包脚本不内置云端生图模型与视觉模型，图像生成质量与最终视觉读回仍取决于宿主环境实际挂载的编辑与看图能力；极复杂二维多行方程需结合人工复核。
