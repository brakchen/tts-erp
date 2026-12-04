# 枚举映射（独立页面已退役）

枚举映射由[运行配置](runtime-configs.md)的 `ui.enum_map.v1` 项管理，默认使用分类表格编辑，统一草稿、发布与历史恢复。原路径 `/v2/pages/enum-map` 以 303 跳转到配置深链接，按目的地运行配置页面权限授权。

旧逐条 CRUD 管理接口返回 410；业务只读映射接口继续提供当前已发布翻译。具体契约和一次性导入顺序见[运行配置运维说明](../../docs/ops/runtime-config-management.md#枚举映射-uienum_mapv1)。
