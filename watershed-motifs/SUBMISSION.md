# Watershed Motifs 离线验收说明

## 适用任务

统一流域径流、污染物迁移与湿地过程系列图。对已有 SVG 使用 `figures`，对新增可编辑拓扑使用 `compose`，对缺失图稿使用 `generated_svg` 或 `generated_image` 登记回填文件。

## 实现与核验

- [阶段 1](scripts/catalog_symbols.py) 冻结原始文字、计量值、上下标与流向证据。[素材和拓扑](scripts/network_design.py) 按逻辑资产键绑定图标，隔离 SVG ID，并核验图内实际引用与源图形。[路径边界](scripts/symbol_bounds.py) 用于原位替换占位图形。
- [阶段 2](scripts/bind_terms.py) 跨文本分段按最长词匹配，保留化学式和嵌套标注。[阶段 3](scripts/tune_roles.py) 按对象身份跨图配色，分别处理填色、描边、连线、标记与复合透明度。默认保留五类水文语义角色，支持有序色板和自定义键。
- [阶段 4 和 5](scripts/settle_bounds.py) 在位移预算内调整文字，重建允许的样式修改，回读交付 SVG 并核验计量值、方向、虚实、素材指纹和逐图数量。保留门禁哈希链、交付失败回滚及[独立重放](scripts/watershed_hydro_evidence.py)。
- 常规交付与 `inherit: true` 增补会导出有效样式和已用素材的矢量快照。`inherit_config: true` 保留原配置文件字节，可从 `result.json` 的 `portable_config` 取出补全版本。操作见[洁净目录交接](handbook/contracts.md)。

## 离线验收记录

本地使用 Python 3.14.3、Pillow 12.3.0 和 resvg-py 0.5.0。所有验收数据在测试期间合成并清理。

| 验收项 | 实测结果 |
| --- | --- |
| 单元测试 | 95/95 通过。原有 68 项，包含设计 17 项、网络 44 项、回执 7 项。[系列图对抗测试](tests/test_series_unification.py) 新增 27 项。 |
| [阶段探针](qa/stage_probes.py) | 6/6 通过，均从原有单测中选取，未重复计入单测总数。 |
| [端到端演示](walkthrough/verify_demo.py) | 通过。交付 2 张可编辑矢量图、3 个图标实例和 1 次术语替换，独立重放摘要一致。 |

双图实测覆盖子目录交付、同名 ID、占位替换和带标记的虚线。洁净目录增补 C 图时，有原图标和仅有快照两种路径都保留了 `14 mg`。仅用导出配置继续增补 D 图也通过。删除或污染快照且缺少本地源文件时返回 `partial`。改动单位、角标、嵌套标注、端点、线宽、样式账本或图标内容会触发拒签。

## 使用边界

测量结果依赖本机字体及渲染器。缺少渲染器或超出逐对象渲染预算时，回执会标注结构检查和相应警告。交付前应按成品尺寸并排检查遮挡、裁切、箭头可见性和标注归属。没有稳定标识且绘制顺序不同的对象应补充 `data-slot` 或显式映射。
