# 请求路径与访问判定

## 请求经过哪些检查

1. [部署路径](../../tts_erp_v2/access/_deployment.py)用 `canonicalize_path` 统一解释外部前缀和应用相对路径。生产入口保留 `/tts`。业务路由和角色表使用去掉前缀的路径。
2. [角色矩阵](../../tts_erp_v2/access/_policy.py)按方法和路径决定最低档位。顺序为 `readonly < readwrite < admin`，未列入规则的路径默认 readwrite。鉴权及页面授权均固定启用。豁免 API key 的文档入口仍可能受独立 Basic Auth 保护。
3. [访问判定](../../tts_erp_v2/access/_access.py)优先使用有效浏览器会话，其次尝试 Bearer 或 `X-API-Key`。低权限有效会话不会因同时发送更高权限的 key 而升级。写入型浏览器请求需带 `X-Requested-With: tts-erp`。
4. [账号与页面权限](user-account-authz-design.md)限制会话所能访问的页面与数据。随后处理器还可以要求登录用户、指定角色、插件范围或设备授权。前端隐藏入口只影响展示。

## 路由角色与有效权限

[生成清单](../api/_generated/endpoints.md)列出路由层角色。核对权限时还要看路由依赖和处理函数。

| 例子 | 实际检查 |
| --- | --- |
| `GET /v2/oauth/tiktok/authorize` | 路由为 readonly，[处理器](../../tts_erp_v2/api/v2/oauth.py)另要求 readwrite 和目标店铺参数 |
| `GET /v2/pages/sync-jobs` | [页面依赖](../../tts_erp_v2/api/v2/pages.py)要求 readwrite。中断批次的 review、resolve、replay 需 admin |
| 财务中心、1688 退款核对 | 必须有对应页面权限的登录用户。API key 无法单独使用 |
| 插件采集 | 依接口核对凭据、店铺范围和采集来源，见[接入契约](../api/dumps-data-contract.md) |

## 故障定位与变更

浏览器匿名访问页面可能跳转登录。API 返回 401 先查凭据，403 再查角色、页面权限、CSRF 与业务范围。遇 429 按服务端限流提示等待。不得把鉴权存储不可用当作匿名放行。

中间件注册顺序见[进程架构](../architecture/process-architecture.md)。变更时覆盖外部前缀、无凭据、失效会话、双凭据、最低角色、页面授权与业务范围。历史模式与方案取舍见[原设计](../archive/2026-12-15/design/access-policy-module.md)，其中的 off、shadow 和旧登录步骤已失效。
