# SPU 管理 重点关注视图 V2

统一入口和完整交互见 [SPU 管理](../../prd/pages/spu-roi.md)，金额口径见[计算契约](../business/spu-profitability.md)，兼容参数见[接口文档](../api/external-api.md)。

- 侧栏使用 SPU 管理 一个入口。持有 `page:spu-roi` 或 `page:focused-spus` 即可查看关注视图。全店和无版本的报表需要 `page:spu-roi`。名单修改另需 readwrite、有效的店铺授权及会话写入所需的 CSRF 头。
- 首屏一次 overview，响应自带名单数和星标。管理关注按需分页读名单。经营范围切换保留日期，丢弃旧请求结果。个人偏好按部署前缀和用户标识隔离。
- 沿用 `reporting.focused_spus` 的唯一键和软移除。增删通过 `RETURNING` 记录真实变化，撤销先锁行并校验 `updated_at` 和方向。
- 发布和回退均使用匹配的前后端。本次合并入口未新增迁移，保留授权、关注清单和已确认的编辑。回退时需验证仅有关注权限的角色无法读取整店数据。

## 范围、日期与权限

旧书签 `/v2/pages/focused-spus` 通过 307 重定向到 `/v2/pages/spu-roi?scope=focused`，保留部署前缀和指定店铺、日期等受支持参数。未指定日期且没有已保存偏好时默认越南今天。明确的关注链接优先于个人全店偏好。仅有 `page:focused-spus` 的会话只可读 V2 单店关注报表。持有 `page:spu-roi` 的会话可以在全部店铺下切换经营和关注视图。跨店经营请求传 `scope=all&focus=include`，跨店关注传 `scope=all&focus=only`。服务端按授权店铺和商品匹配名单，在同一快照中统计，无需浏览器逐店读取。

[前端请求](../../frontend/src/pages/spu-profitability/query.ts)在两个视图中均传 `report_version=2&view=overview&profit_basis=model`。单店关注再传 `shop_pk` 和 `scope=focused`。大盘取当前完整关注名单，按所选日期回看，保留当期无活动商品。空名单返回空明细与空大盘。搜索、排序和分页不改变汇总。

## 管理关注

1. [管理抽屉](../../frontend/src/pages/spu-profitability/FocusManager.tsx)按需分页读取 `GET /v2/reporting/focused-spus/{shop_pk}`。全部店铺直接分页读取 `GET /v2/reporting/focused-spus/all`，默认列出已授权店铺的关注商品。添加关注时用 `catalog=true` 搜索全部商品。主表和抽屉跨店勾选均以 `spuPk` 区分同 ID 商品，提交一次 `PATCH /all`，服务端按所属店铺分组，在同一事务内写入。粘贴的 ID 只添加能唯一匹配的商品，多店匹配项由用户在列表勾选。行星标和撤销使用该行的 `shopPk`，不改变报表店铺选择。商品 ID 保持字符串。
2. 星标和批量编辑提交 `PATCH` 差量，每次最多 500 个 ID。普通添加保留其他已关注商品。关注范围的名单发生变化后，重读大盘与明细。全店视图的星标变化不改变全店指标。
3. 仅根据 `changes` 中实际发生的变化提供撤销，单项撤销携带原始 `updatedAt` 作为 `undoIfUpdatedAt`。遇到 409 或结果不明先重新读取，避免覆盖其他成员的更新。

[验证记录](../validation/spu-roi-v2/README.md)包含权限、双范围、交互与性能检查。[历史方案](../archive/2026-12-15/design/focused-spus.md)保留独立菜单时期的设计。
