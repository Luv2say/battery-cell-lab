# solute-ledger V2

用 Python 3.9+ 标准库离线清洗科研发表汇总表和通用监测数据。支持 CSV、TSV、SQLite 与 XLSX。输出保留可定位的原始证据、单位换算、去重结果和质量诊断。

## 从一个案例开始

在 `CASE/input` 放入 `task.md`、至少包含 `case_id` 的 `case.json` 和原始数据。从包根目录运行以下命令。

```sh
python3 -B scripts/index_batches.py --sandbox CASE --inspect
# 核对 CASE/app/work/assay_digest.md，将确认后的 assay.starter.json 保存为同目录的 assay.json。
python3 -B scripts/index_batches.py --sandbox CASE --build
```

默认预览会展示真实数据。需要脱敏时加 `--redact-preview`。已发表的宽表推荐 `layout: "wide_table"`，独立 SD、SE 或 IQR 开启 `scale_only`，少增列时选 `annotation_mode: "compact"`。监测长表用 `long` 映射指标、读数与单位。异构表通过 `tables` 各自登记。

查看 `CASE/app/output/result.json` 和 `processing.md`。先核对 `raw_balance` 的结构记录去向，再按表看 `row_balance`、`metric_summary` 和异常证据。使用读数前核实单位和检出限，保留已标记的越界或统计离群值供复查。

- [执行指南与配置示例](SKILL.md)
- [阶段核验和科学规则](handbook/stages.md)
- [文件契约、补充产物与重放](handbook/contracts.md)
- [离线运行、输入边界和故障恢复](NOTES.md)
- [本地消融结果与适用范围](SUBMISSION.md)

## 离线验收

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
python3 -B tests/test_v2_delivery.py --ablation
```

本地离线验收共 116 项单测（原有 62 项、Round-1 26 项、V2 新增 28 项），全部通过。6 个故障探针已计入单测，五阶段演示与独立重放通过。
