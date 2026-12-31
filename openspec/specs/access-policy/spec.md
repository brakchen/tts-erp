# 访问控制与页面权限

## Purpose

规定 tts-erp 如何判定 HTTP 请求的角色档位、凭据优先级、会话与 API 密钥生命周期、密码策略以及页面权限门，并明确哪些情况下必须拒绝请求。行为以代码与 docs/design 现行文档为准。

## Requirements

### Requirement: 路径规范化与部署前缀

请求 MUST 先经部署层 `canonicalize_path` 规范化为应用相对路径，再匹配角色与页面规则；生产入口保留 `/tts` 前缀，业务路由与角色表使用去掉前缀后的路径；`/static/` 前缀资源不做鉴权。（来源：docs/design/access-policy-module.md「请求经过哪些检查」、tts_erp_v2/access/_deployment.py、tts_erp_v2/access/_policy.py）

#### Scenario: 生产前缀请求命中同一规则
- **WHEN** 带 `/tts` 前缀的请求到达生产入口
- **THEN** 部署层去掉前缀后按应用相对路径匹配到同一条角色与页面规则

#### Scenario: 静态资源放行
- **WHEN** 未携带凭据的请求访问 `/static/` 下的资源
- **THEN** 路由层不要求角色

### Requirement: 路由最低角色档位

路由层角色 MUST 按 `readonly < readwrite < admin` 给出最低档位；豁免路径（如 `/healthz`、`/openapi.json`、`/v2/auth/login`、`/v2/auth/me`）不需要角色，其余未列入规则的路径默认 `readwrite`；鉴权与页面授权固定启用，没有关停开关。（来源：tts_erp_v2/access/_policy.py `required_role`、docs/design/access-policy-module.md）

#### Scenario: 未列入规则的路径默认 readwrite
- **WHEN** 请求命中 `_policy.py` 未列出的新路径
- **THEN** 路由层按 `readwrite` 判定，只有 `readonly` 档凭据被拒绝

#### Scenario: 豁免路径不要求角色
- **WHEN** 匿名请求 `GET /healthz`
- **THEN** 路由层不要求角色，请求交给处理器继续判定

### Requirement: 凭据优先级与不升级

访问判定 MUST 优先使用有效浏览器会话，其次尝试 Bearer 或 `X-API-Key`；同时携带低权限有效会话与更高权限 API 密钥时，不得因密钥提升权限；无凭据或凭据无效的请求不得被当作匿名放行。（来源：docs/design/access-policy-module.md「请求经过哪些检查」、tts_erp_v2/access/_access.py）

#### Scenario: 低权限会话不会被高权限密钥升级
- **WHEN** 请求同时带有效 readonly 会话 cookie 与 admin API 密钥
- **THEN** 访问判定按 readonly 会话执行

#### Scenario: 无凭据访问受保护接口
- **WHEN** 请求没有会话 cookie、Bearer 或 `X-API-Key`
- **THEN** API 返回 401

### Requirement: 浏览器写入请求需带标识头

使用 cookie 会话的写入型请求 MUST 携带 `X-Requested-With: tts-erp`；缺失时返回 403，不得仅凭会话 cookie 完成写操作；API 密钥调用保持原有非 cookie 行为。（来源：tts_erp_v2/api/deps.py `require_cookie_csrf`、docs/design/access-policy-module.md）

#### Scenario: 缺标识头的 cookie 写入被拒
- **WHEN** 带有效会话 cookie 的 POST/PUT/PATCH/DELETE 请求缺少 `X-Requested-With: tts-erp`
- **THEN** 请求返回 403，不执行写操作

#### Scenario: 带标识头的 cookie 写入放行
- **WHEN** 上述请求带 `X-Requested-With: tts-erp`
- **THEN** CSRF 校验通过，请求进入后续权限与业务检查

### Requirement: 会话签发与失效

登录成功后服务端 MUST 签发不透明随机会话令牌并写入 `tts_erp_session` cookie，仅保存令牌的 SHA-256 哈希与过期时间；默认有效期 12 小时（`TTS_ERP_SESSION_TTL` 秒，默认 43200）；登出、账号禁用和改密会吊销会话，已吊销或过期的令牌不得通过认证；生产 Cookie 使用 Secure、HttpOnly、SameSite=Lax 并跟随服务前缀。（来源：tts_erp_v2/accounts/sessions.py、tts_erp_v2/middleware/session_auth.py、docs/design/user-account-authz-design.md）

#### Scenario: 过期令牌被拒绝
- **WHEN** 请求携带已过期的 `tts_erp_session` 令牌
- **THEN** 认证失败，请求不被视为已登录

#### Scenario: 改密后旧会话失效
- **WHEN** 用户改密后仍用旧令牌请求
- **THEN** 旧会话已吊销，认证失败

### Requirement: 密码策略与哈希存储

站点用户密码 MUST 为 6 至 128 个字符，且同时包含 ASCII 大写字母、小写字母和数字；服务端必须使用 argon2id 存储密码哈希，不得把明文密码写入日志、命令行或文档。（来源：tts_erp_v2/accounts/passwords.py、docs/design/user-account-authz-design.md §8）

#### Scenario: 弱密码被拒绝
- **WHEN** 设置的新密码缺少大写字母、小写字母或数字，或长度不足 6
- **THEN** 密码校验失败，不保存该密码

#### Scenario: 合规密码以哈希保存
- **WHEN** 设置符合策略的新密码
- **THEN** 数据库只保存 argon2id PHC 哈希

### Requirement: 多角色聚合

一个用户 MAY 关联多个角色；会话 API 档位 MUST 取所有角色中的最高档，页面权限 MUST 取并集；实际检查还包括路由依赖与处理器内的额外限制。（来源：docs/design/user-account-authz-design.md 第 2 节）

#### Scenario: 多角色取最高档与页面并集
- **WHEN** 用户同时关联 readonly 与 admin 角色，两个角色的页面权限不同
- **THEN** API 档位为 admin，页面权限为两个角色的并集

### Requirement: 页面权限门

数据接口 MUST 按 `tts_erp_v2/accounts/route_pages.py` 的规则要求至少一个页面权限点（any-of），并与路由层档位门同时通过；共享接口持有任一消费页面权限即可通过；用户与角色管理还要求 `page:users` 且 readwrite；未映射的 `/v2/*` 接口不做运行时拒绝，由 `tests/access/test_route_page_coverage.py` 在 CI 阻断新增缺口。（来源：route_pages.py 模块说明、docs/design/user-account-authz-design.md §7.2）

#### Scenario: 缺页面权限被拒
- **WHEN** 已登录用户的档位足够，但没有接口要求的任一页面权限点
- **THEN** 请求返回 403，不返回业务数据

#### Scenario: 档位不足被拒
- **WHEN** 用户有对应页面权限，但 API 档位低于路由要求
- **THEN** 请求返回 403

#### Scenario: 共享接口持有任一权限即通过
- **WHEN** 用户只持有 `page:spu-roi`，请求 any-of 集合为 spu-roi 与 focused-spus 的共享接口
- **THEN** 页面门通过，继续做档位与处理器校验

### Requirement: SPU ROI 的页面权限区分

仅有 `page:focused-spus` 的会话 MAY 读取 V2 单店关注视图；全店与跨店报表 MUST 要求 `page:spu-roi`；两类请求都必须同时满足路由档位与处理器内校验。（来源：docs/design/user-account-authz-design.md §7.3、route_pages.py `_SPU_ROI_PAGES`）

#### Scenario: 只有关注页权限的会话读取关注视图
- **WHEN** 会话只有 `page:focused-spus`，请求 `report_version=2&scope=focused` 且带 `shop_pk`
- **THEN** 单店关注视图可读取

#### Scenario: 只有关注页权限的会话请求全店或跨店
- **WHEN** 会话只有 `page:focused-spus`，请求全店视图或 `scope=all`
- **THEN** 请求返回 403

### Requirement: API 密钥生命周期

`security.api_keys` MUST 只保存密钥的 SHA-256 哈希、16 字符前缀、名称、角色与状态，明文仅在创建或轮换时显示一次；角色取 `readonly`、`readwrite` 或 `admin`；`revoke` 按前缀把状态改为 `disabled`，`rotate` 生成同名同角色新密钥后停用旧密钥；密钥不保存 `scopes` 或自动到期时间，不提供单店隔离。（来源：docs/design/api-key-auth-design.md「存储与生效」）

#### Scenario: 明文只在创建时可见
- **WHEN** 创建 API 密钥后再次执行列表或查询
- **THEN** 只显示前缀、角色与状态等信息，无法取回明文

#### Scenario: 轮换停用旧密钥
- **WHEN** 对有效密钥执行 rotate
- **THEN** 生成同名同角色的新密钥，旧密钥状态被停用

### Requirement: 凭据查询缓存与记录

服务端凭据查询 MUST 使用进程内缓存：成功查询缓存 60 秒，失败查询缓存 20 秒；`last_used_at` 采用至少间隔 1 小时的限频更新，不能当作每次调用的完整审计记录；密钥状态变更最迟在缓存过期后生效。（来源：tts_erp_v2/access/_credentials.py、docs/design/api-key-auth-design.md）

#### Scenario: 停用后的密钥超过缓存期被拒
- **WHEN** 密钥被停用且超过 60 秒缓存期后再次请求
- **THEN** 凭据查询返回停用状态，请求认证失败

### Requirement: 要求站点会话的接口不接受 API 密钥

财务中心、1688 退款核对等要求站点用户的页面与接口 MUST 要求有效登录会话和页面权限；仅持 API 密钥而无会话用户时返回 403（如 `GET /v2/finance/` 的 `require_finance` 检查 `grant.user` 与 `page:finance`）。（来源：tts_erp_v2/api/v2/finance.py `require_finance`、docs/design/finance-direct.md「财务中心」、docs/design/api-key-auth-design.md）

#### Scenario: 仅持 API 密钥访问财务接口被拒
- **WHEN** 请求只带 admin API 密钥，没有站点会话
- **THEN** `GET /v2/finance/` 返回 403「无财务权限」

#### Scenario: 有页面权限的会话用户通过
- **WHEN** 已登录会话用户拥有 `page:finance`
- **THEN** 财务只读接口通过权限检查

### Requirement: 处理器附加校验

路由角色只是最低档位，处理器 MAY 追加要求登录用户、指定角色、插件范围或设备授权，这些附加校验 MUST 被执行；前端隐藏入口只影响展示，不得作为授权依据。（来源：docs/design/access-policy-module.md「路由角色与有效权限」）

#### Scenario: 路由档位低于处理器要求
- **WHEN** 只持 `readonly` 的用户请求 `GET /v2/oauth/tiktok/authorize`
- **THEN** 路由层为 `readonly`，但处理器要求 `readwrite` 与目标店铺参数，请求被拒绝

### Requirement: 鉴权依赖不可用时拒绝

鉴权所需存储或凭据查询不可用时，系统 MUST 拒绝请求，不得当作匿名放行；API 返回 401 先查凭据，403 再查角色、页面权限、CSRF 与业务范围，429 按服务端限流提示等待。（来源：docs/design/access-policy-module.md「故障定位与变更」）

#### Scenario: 鉴权存储不可用
- **WHEN** 鉴权存储查询失败
- **THEN** 请求以错误结束，不返回业务数据，也不被记为匿名放行
