---
name: solute-ledger
description: Clean published scientific summary tables and monitoring data offline. Preserve wide rows, SD and censoring, convert units, audit duplicate keys, and deliver reproducible CSV, TSV, SQLite or XLSX source analyses.
---

# solute-ledger · 科研汇总表与监测数据清洗

适用于已发表的科研汇总表、水化学监测记录及其他学科的测量表。先确认一行代表的实验组、时间、批次或重复，再决定键和统计量。保持输入只读、标识符前导零和原始统计粒度。禁止用检出限代替实测值，禁止从汇总量反推个体记录。

## 先勘探，再用草稿建表

从本包根目录执行。默认读取 `/input/task.md`、`/input/case.json` 和源表，保留工单的 `case_id`。写入 `/app/work` 与 `/app/output`。本地案例给每条命令追加 `--sandbox CASE`，或用 `--input DIR --work DIR --output DIR` 指定三个互不嵌套的目录。

```sh
python3 -B scripts/index_batches.py --inspect
```

1. 看 `assay_digest.md` 的逐表列序、前五行原值、单位、标记、日期、重复度和结构故障。样例是待审数据。涉及隐私时首次勘探就加 `--redact-preview`，保留三行形状和结构提示，在受控环境中补齐规则。
2. 对照题面、字典和表注核对 `assay.starter.json`。特别检查 `keys`、单位、SD 含义、检出限及跳行规则。没有单位证据时，草稿中的 `REVIEW_UNIT` 需要人工核定。若列义、主键和单位均吻合，可直接把草稿复制为同目录的 `assay.json`。已有正式计划时只合并经核实的差异。
3. 运行 `python3 -B scripts/index_batches.py --build`。先看 `gate-1.json` 的 `passed`，最终核对 `result.json` 中 `status="completed"`、`all_present=true`、`needs_agent_mapping=[]` 和各文件哈希。默认严格模式下若阶段 2 失败，按下表只开启已确认的选项。

## 路径一 · 已发表宽表优先保留整行

例如同一工作簿有温度汇总表和水质表，要求交到两个子目录。下面直接给出可执行的多表计划。只有一张表时，使用其中一个子对象作为整个计划即可。

```json
{
  "tables": [
    {
      "id": "thermal",
      "feeds": [{"source": "study.xlsx", "sheet": "Temperature",
                 "skip_preamble_rows": "auto", "skip_blank_rows": true,
                 "skip_repeated_headers": true, "allow_cached_formulas": true}],
      "layout": "wide_table", "annotation_mode": "compact", "collision_prefix": "qc_",
      "keys": ["group"],
      "measures": {
        "n": {"dimensionless": true},
        "mean_temp": {"unit_column": "unit", "to": "K"},
        "sd_temp": {"unit_column": "unit", "to": "K", "scale_only": true}
      },
      "output_filename": "cleaned/table_a.csv"
    },
    {
      "id": "water",
      "feeds": [{"source": "study.xlsx", "sheet": "Chemistry"}],
      "layout": "wide_table", "keys": ["group", "date"],
      "date_columns": ["date"], "normalize_dates": true,
      "measures": {"pH": {"dimensionless": true, "to": "pH", "floor": 0, "ceiling": 14,
                          "outlier_method": "iqr"}},
      "output_filename": "cleaned/table_b.csv"
    }
  ],
  "delivery_names": {"report": "reports/quality_summary.md"},
  "cross_table_checks": [{"left": "thermal", "right": "water", "keys": ["group"]}]
}
```

- 均值 25 °C 转成 298.15 K。独立 SD、SE、IQR 用 `scale_only: true` 或 `role: "dispersion"`，2 °C 转成 2 K。内嵌 `±` 后的宽度自动纯缩放。
- 保留原列序。整行一致才合并，冲突成员留在宽表并标注 `dedup_flag`。需要紧凑交付时用 `compact`，按实测情况附加状态、界限、不确定度和异常标记。默认 `full` 另列目标单位等完整字段。源列重名时指定 `collision_prefix`，保留原列。`unit`、`line` 等主键在台账中自动改用安全别名。
- 同构文件合放一个 `feeds`。异构表各自声明 `id`、`feeds`、`keys`、`measures` 等。同一 XLSX 的不同 `sheet` 或 SQLite 的不同 `table` 分配到不同子表。逐表核对 `table_reports[id]` 的 `raw_balance`、`row_balance`、`metric_summary`。

| 原表现象 | 在对应 feed 设置 | 核对位置 |
|---|---|---|
| 标题、空白、重复表头 | `skip_preamble_rows` 填行数或 `"auto"`，按需启用 `skip_blank_rows`、`skip_repeated_headers` | `skipped_rows.csv` 的原行号和文本 |
| 脚注、列数不齐 | `skip_footer_prefixes: ["Note:", "Source:", "注："]`，`ragged_rows: "quarantine"` 隔离，`"pad"` 只补短行，超宽行仍隔离 | 跳行表及 `repairs.jsonl` |
| 西文符号或损坏字符 | `codec: "auto"` 自动回退。确认 U+FFFD 后才启用 `allow_replacement_char` | `encoding_fallback` 和 `encoding_corrupt`，损坏数值留空 |
| XLSX 跳号或公式 | `skip_blank_rows: true`，核实缓存可用后选 `allow_cached_formulas: true` | 核对工作表、坐标和缓存告警。无缓存留空，程序不执行公式 |

## 路径二 · 长表按指标核算

```json
{
  "feeds": ["observations.csv"],
  "keys": ["station", "visit"],
  "long": {"name": "analyte", "amount": "reading", "scale": "unit",
           "dispersion_column": "stat", "dispersion_values": ["SD", "SE", "IQR", "sd", "se"]},
  "measures": {
    "temperature": {"to": "K", "decimals": 2, "allow_rounded_nonterminating": true},
    "Pb": {"to": "mg/L", "lod": "2.5", "uloq": "8000", "floor": 0}
  },
  "missing_codes": ["-777"],
  "dedup": {"strategy": "equivalent", "normalize_key": true, "case_insensitive_keys": true}
}
```

无 `stat` 列时去掉两个 `dispersion_*` 字段。有该列时自动纳入键，均值和 SD 分组核验。只有确认站名大小写、内部空格和连字符等价时才启用键标准化。核对 `match_key` 与原始标识符。审查 `conflicts.csv`、`isolated.csv` 及 `unit_conflict`，保留真实零值。`iqr` 或 `mad` 只提示离群，复核后再决定下游统计与绘图口径。

## 按工单交付并重放

`output_contract.output_filename` 指定主清洗表。`delivery_names` 可改任一角色名，例如 `{"conflicts":"review/disputes.csv"}`。用安全的相对路径，父目录自动创建。补充文件先放在输出目录，再执行以下命令之一。

```sh
python3 -B scripts/index_batches.py --build --register-artifacts reports/summary.json figures/trend.svg
python3 -B scripts/balance_rows.py --stage 5 --register-artifacts reports/summary.json
```

也可在计划顶层写 `extra_artifacts`。附表会按字节封入重放脚本，保留其独立计算依据。按 [交付契约](handbook/contracts.md) 核对必需文件、`allowed_files`、别名与 `--finalize-values`。在全新案例目录放入完全相同的 `input` 后运行 `python3 -B /app/output/reproduce.py --sandbox FRESH`，比对两次的 `published_sha256`。分阶段命令见 [运行说明](NOTES.md)，换算及诊断规则见 [科学核验](handbook/stages.md)。

本地离线验收共 116 项单测（原有 62 项、Round-1 26 项、V2 新增 28 项），全部通过。6 个故障探针已计入单测，五阶段演示与独立重放通过。
