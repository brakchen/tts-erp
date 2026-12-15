# `security.api_keys.role` — API key 角色

> API key 鉴权的三级角色（`docs/design/access-policy-module.md`）。

## 来源
- DB column: `security.api_keys.role` (Text, NOT NULL)
- 类型: **text**（项目内部定义）
- 文档锚点: `tts_erp_v2/db/models/security.py:12-14`（注释）、`docs/design/access-policy-module.md`

## 取值（✅ 固化，3 级）

| 等级 |  值 | 含义 | 权限 |
| :---: | --- | --- | --- |
| ✅ |  `readonly` | 只读 | 放行满足只读档位的请求，部分 GET 另需更高权限 |
| ✅ |  `readwrite` | 读写 | 满足读写档位，仍需检查接口范围 |
| ✅ |  `admin` | 管理员 | 最高角色档位，不能替代用户会话、业务授权或破坏性操作保护 |

## 引用
- 代码: `tts_erp_v2/db/models/security.py:12-14`、`tts_erp_v2/middleware/auth.py`
- 文档: `docs/design/access-policy-module.md`、`docs/api/external-api.md` 角色矩阵
