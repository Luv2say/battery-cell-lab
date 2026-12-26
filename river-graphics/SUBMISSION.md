# River Graphics 提交说明

## 好任务
流域水文与水质监测数据的科研成图，需要在确认原始量纲、缺测码与重复观测口径后，依站点类别、时间序列、连续变量或分布形态选择合理图型，并同时满足高分辨率像素稿、矢量可读文本、误差棒定义合规与无边墨截断等出版要求。

## 好作品
- 五阶段水文成图引擎由 [read_series.py](scripts/read_series.py)、[choose_marks.py](scripts/choose_marks.py)、[draw_panels.py](scripts/draw_panels.py) 与 [test_legibility.py](scripts/test_legibility.py) 构成，支持 `ROOT=/skills/weekly-skill` 路径自适应及两步 `--inspect` / `--build` 执行。
- 内置单位混用剔除、单点免误画误差棒、SD/SEM/95% CI 显式选择、320 DPI PNG/SVG/PDF 同步输出以及重开文件独立复核。
- 通过 [delivery_contract.py](scripts/delivery_contract.py) 自动识别三形态 `output_contract`、语义扩展名映射（如 `summary.json`、`figure_png`）及 `--finalize-values` 补值闭环，产出 `contract_valid` 与 `output_contract_check`。

## 好效果
- 全量 `54/54` 洁净室单元测试与 `6/6` 水文阶段探针通过，覆盖自定义图名契约、缺可选依赖安全降级及独立 `reproduce.py` 重放。
- 端到端实测在容器 `/app` 工作目录顺利生成出版级 PNG/SVG/PDF、图注、明细表与 `completed` 标准回执。
