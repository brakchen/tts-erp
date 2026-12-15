# API 密钥的使用与生命周期

脚本和插件可以用 API 密钥访问支持该凭据的接口。浏览器登录使用[用户会话](user-account-authz-design.md)。财务中心、1688 退款核对等要求站点用户的接口仍须登录。角色、页面和处理器的检查顺序见[访问策略](access-policy-module.md)。

## 准备本地只读调用

1. [管理工具](../../api_keys.py)直接连接 `TTS_ERP_DB_URL`。进程已有变量优先，缺失时从仓库根目录的 `.env` 补充。先核实目标是自己的开发库，工具不会替你选择隔离测试库。
2. 若需要新密钥，在仓库根目录用项目虚拟环境运行 `.venv/bin/python api_keys.py create --role readonly --name local-reader`。完整密钥只在创建或轮换时显示一次。使用私密终端和密钥存储，避免进入截图、提交或日志。
3. 参照 [README 的请求示例](../../README.md#调用-api)在客户端传 Bearer 或 `X-API-Key`。示例中的 `TTS_ERP_KEY` 属于调用方。请勿用 API 密钥代替 TikTok 店铺授权或设备绑定。

## 存储与生效

- `security.api_keys` 存储 SHA-256 哈希、16 字符前缀、名称、角色与状态。`list` 展示前缀、角色、状态与使用时间等信息，无法找回明文。
- 角色为 `readonly`、`readwrite` 或 `admin`。旧命令行参数 `--scopes` 和 `--expires-days` 仅为兼容保留，当前表不保存这两项。不要据此假定自动到期或单店隔离。插件请求中的业务范围仍须遵守相应接口的校验。
- `revoke` 按前缀将状态改为 `disabled`。`rotate` 为有效密钥生成同名、同角色的新密钥，再停用旧密钥。操作前核对前缀、名称和使用方，完成后更新调用端并复查状态。
- [服务端凭据查询](../../tts_erp_v2/access/_credentials.py)有进程内缓存。成功查询缓存 60 秒，失败查询缓存 20 秒。最近使用时间为限频更新，不能当作每次调用的完整审计记录。

命令语法见[外部 API](../api/external-api.md#creating--managing-api-keys)。生产操作遵循[安全指南](../guides/agent-safety.md)。[最初设计](../archive/2026-12-15/design/api-key-auth-design.md)仅作历史参考。
