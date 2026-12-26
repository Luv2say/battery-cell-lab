# Watershed Motifs 提交说明

## 好任务
流域径流、污染物迁移与湿地过程常以多张矢量机制图构成系列插图，容易出现色板不统一、CSS 变量未解析、矢量图标内部被误改、箭头方向颠倒或跨图术语不一致等问题。本技能面向已有 SVG 系列统一、新建流向拓扑图与外部素材回填校验。

## 好作品
- 管线由 [catalog_symbols.py](scripts/catalog_symbols.py)、[bind_terms.py](scripts/bind_terms.py)、[tune_roles.py](scripts/tune_roles.py)、[settle_bounds.py](scripts/settle_bounds.py) 与 [network_design.py](scripts/network_design.py) 组成，支持 `figures`、`compose` 与外部回填素材在同一方案中协同校验。
- 严格区分 `ink`/`water`/`land`/`activation`/`inhibition` 五类水文色彩语义，在最长词组优先匹配下保护化学式角标与既有规范术语，并独立重核节点拓扑、有向边与图标计数。
- 支持三形态及嵌套路径描述符 `output_contract`、`--finalize-values` 覆盖、`contract_valid` 签收及离线 `reproduce.py` 重放。

## 好效果
- 洁净室 `67/67` 单元测试与 `6/6` 阶段探针全部通过，涵盖拓扑反转拦截、缺失素材拒签与自定义 SVG 产物契约验证。
- 端到端实测无错误完成流向图组合、术语绑定、边界排版及 `status=completed` 与 `contract_valid=true` 收口。
