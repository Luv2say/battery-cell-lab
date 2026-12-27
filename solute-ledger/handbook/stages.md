# 科学规则与五阶段复核

## 1 · 登记观测粒度

先看 [执行指南](../SKILL.md)。勘探显示源格式、分隔符、工作表、逻辑记录总数、列序、样例、故障提示和逐列线索。每列的唯一数按非空原值计算，候选复合键只统计各分量齐全的组合。唯一性高不能证明键的业务含义。按需要纳入批次、深度、样本、时间和生物学重复。

每张表的 `feeds` 接受文件名或来源对象。来源对象的 `source` 相对只读输入目录，`sheet` 选择 XLSX 工作表，`table` 选择 SQLite 表。多份同构文件合在一个计划内。不同结构使用顶层 `tables`，每张表有独立 `id` 和规则。同一物理表不能重复登记。每阶段将子表工作文件分别固定到 `tables/<id>/`，总门控绑定源文件和全部子表产物。

## 2 · 读入、修复与原始行守恒

BOM 优先。没有 BOM 且 `codec="auto"` 时依次尝试 UTF-8、含可信汉字且可逆的 GB18030、cp1252、Latin-1。仅由 °C、µg 等西文单位字节造成的貌似汉字不单独作为中文证据。后两种回退记录 `encoding_fallback`。编码确知时显式设置 `codec`。矛盾 BOM、空或重复的修复后表头、空字节和无法解析的源格式仍会阻断流程。

字符修复包括可逆乱码、不可见字符、全角数字与标点、首尾空白。每个动作按顺序保留 `before`、`after`、`cause` 和来源位置。数据行序号 `line` 从 1 开始，修复事件中的表头为 `row=0`。`raw_line` 指向原文件的起始物理行或工作表行号。SQLite 以字段名为第一条逻辑记录，数据按读取顺序编号。

| feed 参数 | 默认 | 开启时的行为 |
|---|---|---|
| `skip_preamble_rows` | `0` | 非负整数指定前导记录数，`"auto"` 按候选列名和列宽定位表头。 |
| `skip_blank_rows` | `false` | 跳过空白行，兼容 XLSX 缺号行和单格前导标题。 |
| `skip_repeated_headers` | `false` | 全行修复后与表头相同才跳过。 |
| `skip_footer_prefixes` | `[]` | 首个非空字段以指定前缀开始时跳过。前缀要足够具体，避免误伤真实数据。 |
| `ragged_rows` | `"error"` | `"quarantine"` 隔离坏列宽行，`"pad"` 仅补缺少的尾列并记 `ragged_pad`。超宽行隔离，保留全部原文。 |
| `allow_replacement_char` | `false` | U+FFFD 进入 `encoding_corrupt` 审计。数值或单位损坏时隔离测量，备注保留原文。Latin-1 回退中的 C1 控制字符也会标记。 |
| `allow_cached_formulas` | `false` | 只读已存储缓存并记 `xlsx_cached_formula`，无缓存时留空并记 `xlsx_missing_formula_cache`。告警含工作表与坐标。 |

`normalize_dates: true` 作用于 `date_columns`，未列出时按常见日期、时间戳列名识别。支持年在前的斜线、点或横线日期、英文月份和明确的时区偏移。例如 `25-Mar-2026` 规范为 `2026-03-25`，`2026-03-25 14:30+08:00` 规范为 `2026-03-25T14:30+08:00`。非法日期原样保留。`03/04/2026` 之类歧义日期保留并记录 `ambiguous_date`。

仅对已声明的读数列去掉严格匹配三位分组的逗号。`1,250 ± 25` 和 `[1,000, 2,000]` 分别保留不确定度和区间结构。`1,25` 不会被当作 125。文本标识符和备注不做数值分组处理。

## 3 · 按精确值换算与判重

`to` 指定目标单位。源单位来自内嵌单位、单位列或 `from`。内嵌单位与任一声明矛盾时记录 `unit_conflict`，保留双方证据。`target_unit/source_unit` 映射为 `to/from`，`min/physical_min` 和 `max/physical_max` 分别映射为 `floor` 和 `ceiling`。冲突别名或未知规则会拒绝登记。可写 `note`、`notes`、`description`、`rule_id` 和 `source_note` 等元数据。

| 量纲 | 换算边界 |
|---|---|
| 质量、体积和长度 | 支持 ng 至 kg 的内置质量单位，µL、mL、L、立方长度单位及常用长度前缀。保持面积、倒数幂和单位面积质量的量纲。 |
| 质量分数 | ng/kg、ug/kg、mg/kg、g/kg、ug/g、mg/g、kg/kg、ppm、ppb、%、‰。ppm 按 mg/kg、ppb 按 µg/kg 处理，不推断密度。 |
| 质量与物质的量浓度 | g/L、mol/L 及毫、微、纳前缀。M、mM、µM、nM 为摩尔浓度别名。跨两类浓度时需要正的 `mass`，单位为 g/mol。 |
| 时间、压力、能量、功率 | 支持 ms、s、min、h、d，Pa、hPa、kPa、MPa、bar、mbar，mJ 至 MJ，µW 至 MW 中的内置单位。大小写有意义。 |
| 温度 | °C、°F、K 使用仿射换算。点值、端点和检出限需要偏移，± 后的宽度只乘绝对比例。 |
| 无量纲 | `dimensionless: true` 可用于 pH、n 和自定义指数。未声明目标单位时取 `from` 或 `1`。 |

µ 和 μ 均可识别。自定义转换示例为 `"conversions":{"tick":{"factor":"-2","offset":"10"}}`。映射递减时反转区间端点和不等号。内置换算优先。独立 SD、SE、IQR 使用 `scale_only: true` 或 `role: "dispersion"`，按 `abs(gain)/divisor` 纯缩放。长表使用 `long.dispersion_column` 和 `long.dispersion_values`，也可写 `"dispersion":{"column":"stat","values":["SD","SE","IQR"]}`。标签列自动加入键，分组和统计均区分均值与离散度。

- 除常见空串和 NA 外，`-`、`—`、`--`、`NR`、`not reported` 为缺失。`ND`、`N.D.`、`not detected`、`undetected`、`BDL`、`BLQ`、`trace` 为未检出。`sentinels` 或 `missing_codes` 可覆盖指定标记，默认包括 -999。零值受保护，只有显式 `allow_zero_sentinel: true` 才允许把零当作哨兵。
- 检出与定量限支持 LOD、LOQ、ULOQ、DL、MDL、RL、MQL、ULOD，可用对应小写字段提供源单位界限。未知界限保留方向和状态。点值仍为空。物理上下界以目标单位比较，严格使用未舍入值。
- `dedup.normalize_key` 只改分组依据，合并连续空白，统一不间断空格、细空格和词内连字符。`case_insensitive_keys` 可独立忽略大小写。规范键以 JSON 数组存入 `match_key`，原串见谱系，前导零保留。
- 长表按键与指标组织测量。`equivalent` 只合并等价可用值。`keep_all` 保留有效冲突，`most_complete` 或 `authority` 只在最佳组无歧义时选择。后者需独立 `authority_column` 和有序 `priority`。未决组保留冲突证据。
- 宽表比较全行的精确值、界限、状态、不确定度和上下文。一个值不同即可保留全部冲突成员。缺键或 `reject` 命中时隔离整行。单个无效值可留空并隔离该测量，同行其余资料仍保留。

## 4 · 独立重算

从原始字节重建编码、原始行号、跳过原因和修复链，逐项检查跳行表、台账、导出和谱系。CSV 中加引号的跨行字段算一条逻辑记录，XLSX 缺号行计入结构账。原始记录满足 `raw_file_lines = header_lines + data_rows + skipped_rows`。宽表进一步满足 `source_rows = cleaned_rows + merged_rows + isolated_rows`。

阶段 3 以十进制精确计算，阶段 4 用独立的单位基准与有理数复核。`decimals` 与 `significant_digits` 二选一，展示时按半入舍入。无限循环小数需要指定显示精度并开启 `allow_rounded_nonterminating`，否则隔离。等价判断包含未舍入的点值、区间端点、宽度、界限符号及目标单位。`<500 ug/L` 与 `<0.50 mg/L` 等价，与 `<0.80 mg/L` 不同。

`outlier_method` 可选 `iqr` 或 `mad`。样本为去重前、键有效且通过 QC 和物理上下界检查的实测标量，含真实零，排除区间和截尾值。长表按统计标签分层。四分位数采用含端点的线性插值。有效 n 至少为 5 且对应离差大于零时，标记超出 Q1−1.5×IQR、Q3+1.5×IQR 的点，或距中位数超过 3.5×原始 MAD 的点。`statistical_outlier` 仅提示，`out_of_bounds` 表示物理越界。两者都不改写数值。

## 5 · 交付前解释

逐表检查有效样本数、中位数、IQR、MAD、范围和告警。画单序列图前先处理同一键的多条冲突记录，区间和截尾值用对应的边界表达。统计离群点须结合采样过程复核，必要时做含与不含该点的敏感性分析。详见 [交付契约](contracts.md)。

本地离线验收共 116 项单测（原有 62 项、Round-1 26 项、V2 新增 28 项），全部通过。6 个故障探针已计入单测，五阶段演示与独立重放通过。
