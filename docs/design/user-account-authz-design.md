# 用户账号、会话与页面权限

## 1. 授权范围

浏览器用户在站点登录，脚本和扩展使用各自支持的凭据。页面权限定用户可见功能，角色档位约束操作。两者不能推导出按店铺隔离的承诺。例如财务中心覆盖仍有平台授权的 TikTok 店铺。详见[访问判定](access-policy-module.md)。

## 2. 角色与权限点

用户可关联多个角色。会话的 API 档位取最高档，页面权限取并集。实际检查还包括处理器内的限制。新增路由时须覆盖有权限、缺页面权限、有页面权限但档位不足的请求。

## 3. 浏览器凭据

登录后使用 `tts_erp_session`。生产 Cookie 使用 Secure、HttpOnly 和 SameSite=Lax，路径跟随服务前缀。仅本地回环 HTTP 可按[调试指引](../guides/agent-testing.md#62-跑回环实例页面与接口手动验证)设置本地例外。旧的 API key 浏览器登录已停用。

## 4. 数据模型

`security.users` 和 `roles` 通过 `user_roles` 关联，`permissions` 和 `role_permissions` 保存授权。`user_sessions` 仅保存会话令牌哈希和生命周期信息。`api_keys` 单独管理。物理结构见[数据库索引](../schema/README.md)。

## 5. 认证流程

`POST /v2/auth/login` 校验用户名和密码，签发不透明随机会话令牌。默认有效期 12 小时，由 `TTS_ERP_SESSION_TTL` 控制。[会话实现](../../tts_erp_v2/accounts/sessions.py)校验令牌哈希、吊销和过期时间。账号停用或凭据失效时不得继续沿用旧权限。

## 6. 登出与失效

登出、禁用和改密涉及会话吊销。客户端要处理会话到期和重新登录。403 表示权限或其他访问条件不满足，重复登录不能补足缺失授权。

## 7. 权限控制

### 7.1 API 档位

角色策略先于处理器的附加校验，见[实际检查示例](access-policy-module.md#路由角色与有效权限)。

### 7.2 数据访问

[route_pages.py](../../tts_erp_v2/accounts/route_pages.py)将接口映射到权限点。共享接口标为任一满足时，持有其中一个消费页面的权限即可通过页面门。用户和角色管理还需要 `page:users` 与 readwrite。

### 7.3 导航与权限点

[pages.py](../../tts_erp_v2/accounts/pages.py)中的 `PAGES` 是权限目录。`navigation_pages` 负责聚合和过滤入口。

- SPU ROI 与重点关注合并为 `spu-roi`。仅有 `page:focused-spus` 的会话可读 V2 单店关注视图。全店和跨店报表要求 `page:spu-roi`，见[范围与权限](../api/external-api.md#spu-roi-报表-v2)。
- 运行配置与拦截配置共用 `runtime-configs`，拦截统计与请求共用 `intercept-stats`。分区权限各自保留。
- `buy-assistant-suppliers` 只对应供应商接口。枚举映射通过运行配置进入。旧地址可跳转不代表独立菜单。
- 新增页面同步核对权限种子、角色、路由映射、导航、React 加载器与[入口索引](../guides/current-pages.md)。历史权限行不能作为功能仍在运行的依据。

## 8. 密码策略

[密码校验](../../tts_erp_v2/accounts/passwords.py)要求 6 至 128 个字符，至少包含 ASCII 大写字母、小写字母和数字，使用 Argon2id 存储哈希。不要把密码写入命令行、日志或文档。

## 9. 用户管理

通过用户管理页或 `python -m tts_erp_v2.accounts.cli --help` 查看账号管理方式。调试账号只建在本地开发库。账号与权限测试见 [tests/accounts](../../tests/accounts/)。

[原始设计](../archive/2026-12-15/design/user-account-authz-design.md)保留迁移和测试背景。发布遵循[当前运维手册](../ops/tts-erp.md)。
