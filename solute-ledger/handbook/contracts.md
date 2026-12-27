# 交付契约与重放

## 验收条件

每个阶段的 `gate-N.json` 绑定输入、计划、前一关及中间文件摘要。中途 `result.json` 显示 `partial`。最终检查五关 `passed`、`status="completed"`、`all_present=true`、`needs_agent_mapping=[]` 和 `artifact_checks`。单独阅读 `warnings`。无可用记录或必需文件缺失时查看 `uncertainty`。

以下为只读 `case.json` 的交付片段，省略了另存于工作目录的清洗计划。

```json
{
  "case_id": "study-07",
  "delivery_names": {
    "report": "reports/quality_summary.md",
    "conflicts": "review/disputes.csv",
    "skipped_rows": "review/omissions.csv"
  },
  "output_contract": {
    "output_filename": "cleaned/table_a.csv",
    "required": ["case_id", "n_rows", "report_path", "all_present"],
    "required_files": ["reports/quality_summary.md", "review/disputes.csv", "extra/counts.json"]
  }
}
```

`delivery_names` 也可放在工作计划。文件名是相对输出目录的路径，使用正斜线。拒绝绝对路径、空路径段、`.`、`..`、反斜线、冒号、链接、重名和目录与文件的冲突。自动建父目录。保留各角色的实际格式，报告为 Markdown、修复日志为 JSONL、表格为 CSV。`result.json` 与 `reproduce.py` 为保留文件名。

## 多表和额外产物

`tables` 按声明顺序处理。每个子表可用 `output_filename` 指定清洗表，默认 `cleaned_<id>.csv`，其余表级证据位于 `audit/<id>/`。首表承担主清洗表路径，需与 `output_contract.output_filename` 一致。顶层 `delivery_names.report` 命名共享报告，其他顶层角色应用于首表。其他子表可在本表的 `delivery_names` 中指定审计文件名。

`result.json` 的 `table_reports` 按表 ID 索引。每项含 `tables`、`rules`、`raw_balance`、`row_balance`、`metric_summary`、`warnings` 和检查结果。`cross_table_checks` 接受形如 `[{"left":"a","right":"b","keys":["site"]}]` 的声明。按修复后、判重与 QC 前的非空唯一键精确求交，列出两侧覆盖率以及只出现于单侧的键。空分母返回 null。该检查不执行跨表合并。

额外文件必须先生成在输出目录内。可用 `extra_artifacts` 字符串数组，或在构建、单独发布时指定目录内的文件。

```sh
python3 -B scripts/index_batches.py --build --register-artifacts extra/counts.json
python3 -B scripts/balance_rows.py --stage 5 --register-artifacts extra/counts.json --finalize-values /app/work/values.json
```

文件应为非空普通文件，不能遮蔽任一流水线产物。登记后进入 `registered_artifacts`、`artifacts` 及 `published_sha256`。按原始字节嵌入重放脚本，外部计算方法需另行保留。再次发布时应重申 CLI 登记项，或将它们写入正式计划。只有明确的 `allowed_files` 才筛选发布集。被排除的必需文件会阻断验收，登记的补充文件也必须位于允许列表内。

## 文件与统计口径

| 角色和默认名称 | 含义 |
|---|---|
| `cleaned` · `cleaned.csv` | 长表交付可用测量。宽表保留源列顺序，换算值及单位列使用目标单位。`full` 生成状态、宽度、单位、界限、符号及 QC 列。`compact` 只添加用到的标记及 `dedup_flag`，没有独立单位列时须查字典及台账。 |
| `ledger` · `ledger.csv` | 每个测量占一行。`raw_reading` 和 `raw_unit` 是修复后的源串。`source_unit`、`inline_unit` 保存换算依据，`measurement_qualifier` 在缺键时仍记录测量本身的状态。 |
| `conflicts` · `conflicts.csv` | 包括全部争议成员和已按优先规则解决的成员，可能与清洗表重叠。 |
| `isolated` · `isolated.csv` | 被隔离的测量项。一个坏单元格不一定导致整行被排除。 |
| `skipped_rows` · `skipped_rows.csv` | `source, source_table, raw_line, reason, raw_content`。文本源保留原记录内容，SQLite 和 XLSX 用 JSON 数组保留读到的单元格。 |
| `row_lineage` · `row_lineage.csv` | 文件、表、数据序号、原始位置和测量去向。宽表含 `destination`、`cleaned_row` 及重复项的 `kept_at`。 |
| `cell_lineage` · `cell_lineage.csv` | 每个数据单元格的原始内容、修复后内容、字段和位置。 |
| `repairs` · `repairs.jsonl` | 逐步修复日志。仅当复核为零次修复时允许该日志为空。 |
| `report` · `processing.md` | 分母、状态、异常分布、行守恒、冲突与使用建议。 |
| `result.json`、`reproduce.py` | 当前回执及自包含的重放程序。回执本身不参与自身摘要。 |

宽表重名时配置 `collision_prefix: "qc_"`，必要时重复加前缀。保留字键通过 `rules.ledger_keys` 与原始 `keys` 一一对应。长表需要显式 `safe_keys: true` 才允许自动避让。

`counts` 按测量项互斥分配。`metric_summary` 每一项比率以该指标处置前的所有观察数为分母，类别可重叠。宽表 `row_balance.cleaned_rows` 含保留的冲突成员。台账模式下 `ledger_row_balance` 按源行分配，若一行含多个指标则按保留、冲突、被优先规则取代、等价副本、隔离的顺序确定该行的首要去向。多表报告同时以 `row_balance` 提供此分配。`n_rows` 汇总交付表行数，混合粒度时不要解释为受试者人数。

`exact_reading`、`exact_spread`、`exact_bound` 储存未舍入的十进制或约分分数。`conversion_exact` 表示可有限十进制表示，`display_rounded` 表示显示值有数值变化，`recoverable_from_display` 表示按可逆规则可从显示值无损反推。没有可转换数值时标志留空。分布统计见 `distributions`，同时声明统计标签列时以编码后的 `[指标, 标签]` 为键。

## 字段补齐与恢复

`output_contract` 可声明 `required`、嵌套 `result_json`、类型及常量。`field_routes.json` 在工作目录内把工单字段映射到已测路径，例如 `{"table_a_rows":"table_reports.a.row_balance.cleaned_rows"}`。常用别名有 `cleaned_file`、`report_path`、`n_rows` 和 `conflict_count`。独立计算的补充字段使用 `--finalize-values`，不能覆盖已有证据、身份或状态。

若有上次已验收的文件，替换前会复查摘要并在暂存区验证新一轮交付。失败时查看 `retained_artifacts` 和 `candidate_checks`，不能将旧表当作本次成功。源变动需要刷新整条链。修改正式计划后重新构建。不要手工改写门控和中间表。

将完全相同的 `input` 树放入新的 `FRESH`，从已交付的目录执行 `python3 -B reproduce.py --sandbox FRESH`。也可传入三个独立的输入、工作和输出路径。核对两次回执中的 `published_sha256` 和实际文件。源表、计划或已有补充文件不匹配时会停止。

本地离线验收共 116 项单测（原有 62 项、Round-1 26 项、V2 新增 28 项），全部通过。6 个故障探针已计入单测，五阶段演示与独立重放通过。
