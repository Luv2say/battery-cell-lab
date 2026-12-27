# solute-ledger 运行说明

需要 Python 3.9+ 标准库、可用的 `sqlite3` 和 UTF-8 终端。整个过程在本地执行。不要把源目录用作工作目录或输出目录。

## 路径与五阶段

在包根目录运行。默认目录是 `/input`、`/app/work`、`/app/output`。所有命令可追加 `--sandbox CASE`，也可通过 `--input`、`--work`、`--output` 分别改写路径。三个目录必须互不嵌套、没有路径重定向。

```sh
python3 -B scripts/index_batches.py --inspect
# 审查后将工作目录中的 assay.starter.json 保存为 assay.json。
python3 -B scripts/index_batches.py
python3 -B scripts/mend_cells.py
python3 -B scripts/align_measures.py
python3 -B scripts/balance_rows.py --stage 4
python3 -B scripts/balance_rows.py --stage 5
```

- `--inspect` 只更新勘探摘要与草稿，不改已有门控或交付。默认最多预览五行，每个长单元格截到 100 个字符。`--redact-preview` 显示三行类型，仍保留文件名、列名、单位等结构信息。脱敏草稿可能需要补全指标名。
- `index_batches.py --build` 按顺序运行五关。工作目录的正式计划优先。改动计划后，单独运行后续阶段可触发前置重算。输入变化后重新勘探并完整构建。
- 入口报错可能以退出码 0 返回失败的第一关。以 `gate-1.json` 的 `passed` 和 `reason` 为准。后续阶段失败退出 2。省略 `--stage` 时 `balance_rows.py` 连续运行第 4、5 关。
- 第 5 关支持 `--register-artifacts` 和 `--finalize-values`。前者登记额外文件，后者填入可验证的独立计算结果。详见 [交付说明](handbook/contracts.md)。

## 读取限制

| 来源 | 约束与恢复方式 |
|---|---|
| CSV / TSV | 使用单一明确分隔符，支持逗号、制表符、分号和竖线。逗号分隔文件中把含千分位、区间或换行的值正确加引号。无法可靠切分的破损引号需要重新导出。 |
| SQLite | 只读、已合并的物理表快照。拒绝活动 WAL、回滚日志和二进制字段。多表用 `feeds.table` 区分。 |
| XLSX | 多页用 `feeds.sheet` 区分。上限为 10,000 个 ZIP 成员、解压后 256 MiB、单页补齐后 800 万个单元格。包内跳转、外部工作簿关系和危险 XML 声明会被拒绝。 |
| 公式与样式 | 默认拒绝公式。显式开启 `allow_cached_formulas` 只取缓存，缺缓存留空并告警。不会刷新公式或渲染 Excel 数字、日期样式。标识符请以文本存储。 |

自动编码、表头位置、候选单位和键都是依据文件内容推断的。表头含数字、复合标题、非标准单位、跨行说明或短表时需人工确认。`REVIEW_UNIT` 表示没有足够的单位证据。控制字符、错误单位、空键、冲突、物理越界与统计提示应分别复核。所有有效数据和审计记录在内存中处理，大型工作簿和完整重放会增加内存及存储需求。

## 本地复核

测试只用临时合成样例，退出后清理。Windows 下若要求所有临时数据留在本包，先将 `TEMP`、`TMP` 和 `TMPDIR` 均设为包根目录的绝对路径。

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
python3 -B tests/test_v2_delivery.py --ablation
```

本地离线验收共 116 项单测（原有 62 项、Round-1 26 项、V2 新增 28 项），全部通过。6 个故障探针已计入单测，五阶段演示与独立重放通过。
