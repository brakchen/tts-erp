# 重点关注与 SPU ROI

单一导航、单店双视图，沿用 reporting.focused_spus 的 (shop_pk, spu_id) 关系和 active 软移除。只读快照内从授权目录分别读取汇总范围和明细候选。模型仍读取整单证据。空名单先校验店铺后跳过金额查询。关注数和星标由 overview 提供，管理抽屉按需读取完整名单。页面不合计商品行。

变更以事务内 RETURNING 为准。重复添加或移除不会改变时间戳。单项撤销锁行后同时校验状态和原精度时间戳。失败后重读，禁止自动重发。无需新迁移。回退时成套回退前后端，保留共享名单与仅关注用户的整店访问限制。

参见[交互](../../prd/pages/focused-spus.md)、[收益公式](../business/spu-profitability.md)和[接口](../api/external-api.md)。
