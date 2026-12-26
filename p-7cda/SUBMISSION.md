# Catchment Link｜流域多源监测表关联、质量排查与统计推断

## 好任务

水文流域调查常把站点采样日志、实验室水质化验库与备份表分散存放在多个 CSV、TSV 或只读 SQLite 文件中。直接拼接极易出现一对多/多对多连接导致的样本量虚增、前导零站号（如 `007`）被转成整数丢失、备份表重复计数以及未区分主分析与极端值敏感性分析的问题。

本 Skill 面向水文与环境监测多源表格的**主键关联核验、备份镜像比对、排除台账追踪、预设统计检验与可复现图表输出**。输入为 `/input` 下的只读监测表、`task.md`、`case.json` 与数据字典；输出为清洗结果 `cleaned.csv`、溯源排除台账 `exclusions.json`、统计结果 `statistics.json`（及按契约别名映射的 `summary.json`）、成员清单 `members.json`、对比图与 `/app/output/result.json`。不处理缺少采样单元定义时的无依据因果推断或任意空间插值建模。

## 好作品

入口 [SKILL.md](SKILL.md) 驱动 `scripts/` 下的两命令全链路（`map_feeds.py --inspect` → 编写 `/app/work/linkage.json` → `map_feeds.py --build`），内部串联 5 个带摘要锁的阶段：

- **只读盘点与镜像识别（`map_feeds.py`、`trace_keys.py`）**：兼容空目录盘点，自动读取 CSV/TSV/只读 SQLite 表结构并保护前导零主键；在执行连接前预估笛卡尔膨胀行数并拒绝无声明的 `m:m` 连接，比对镜像备份表差异而不将其计入分母。
- **逐行清洗与排除台账（`weave_samples.py`、`safe_data.py`）**：严格按主键对齐有效样本，把缺键、单位冲突、`qc_flag=FAIL` 等逐行写入可回溯源表行号的 `exclusions.json`，并在安全副本上执行派生变量运算。
- **预设推断与独立重算终验（`basin_plan.py`、`compare_tails.py`）**：按题面预设运行组间比较、配对检验、相关分析、二分类或 OLS（含 HC3/Cook's D/RESET-2），同步输出含全量样本与组内 IQR 栅栏敏感性对比的双面板图表；终审阶段在独立沙箱中从只读原表完整重放清洗、统计、SVG/PNG（≥300 DPI）与报告字节。
- **三形态输出契约与补值（`delivery_contract.py`）**：统一支持平铺映射、嵌套 `{type, required, value}` 描述符与 JSON Schema，按目标扩展名智能绑定 `.json`/`.md`/`.csv` 角色别名，开放自定义字段通过 `--stage 5 --finalize-values` 原子补齐并校验 `contract_valid`。

## 好效果

以下均为本机离线真实测试与端到端实测结果（不含任何未执行的检查或隐藏集分数）：

- **单元测试**：`python3 -B -m unittest discover -s tests -v` 共 **55 项全通过、0 跳过**（覆盖多对多膨胀拦截、镜像表差异识别、前导零保护、主/敏感性分析一致性、缺失值分母隔离与独立重放校验）。
- **6 项对抗探针**：`python3 -B qa/stage_probes.py` 全绿通过（验证篡改排除原因、篡改均值、改写清洗值、改写报告文字、数据库重复键与失效上游门禁均被准确拦截）。
- **模拟容器 E2E 验证**：使用真实 TSV + SQLite 联合表、嵌套 `summary.json`/`report.md` 契约与开放自定义字段完成 `inspect → build → --stage 5 --finalize-values` 全程闭环，空目录盘点返回 0，最终 `status=completed`、`contract_valid=true`、`all_present=true`。
- **已知边界**：统计方法的科学适用性（如重复采样是否代表空间重复还是实验室平行样）仍依赖输入研究方案明确说明；缺失 `matplotlib` 时自动降级为标准库纯矢量 SVG 并如实写入告警。
