# 回执与证据归档

journal 含 session secret、请求体与待回传事件，保留在本机私有目录。归档仅选定 evidence reference，不复制 journal、请求区或 session 区。命令无需 ERP 凭据、不会调用设备或网络。

```text
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> export-evidence --ref <urn:tts-daily:evidence:sha256:...>
<python> -m tts_erp_v2.publishing.daily.client_cli --journal <journal> archive-evidence --ref <reference1> --ref <reference2> --output <new-evidence.zip>
<python> -m tts_erp_v2.publishing.daily.client_cli verify-evidence --archive <evidence.zip>
```

完成标准：导出时回执 canonical JSON SHA256 与原 reference 一致；归档后 verify 返回 `ok:true`，收据和附件数量符合选择，交付 ZIP SHA256。同输入重复归档内容一致，已有不同 ZIP 拒绝覆盖。ZIP 有逐文件 SHA256/字节数，验证器不解压路径。哈希是完整性证明，不是平台真实性、业务成功或签名证明。

发现敏感字段、Bearer 值或已知 journal token 混入回执时命令拒绝导出，不静默删字段后保留旧哈希。应由原观察来源重新生成符合范围的回执；不修改既有 journal 来伪造证据。

当前 worker 回执未保证包含截图。没有截图就交付真实 JSON 回执，不以 runId 猜测路径。未来回执如提供 `facts.attachments:[{"path":"<absolute.png>","sha256":"<64hex>"}]`，archive 需要显式 `--evidence-root <approved-directory>` 才读取它。文件必须在该 root 内，解析符号链接后仍在范围内，实际 SHA256 相符且为 PNG/JPEG/WebP。

如需归档用户另行选取的截图，写一个明确的附件清单并加 `--attachments <file.json> --evidence-root <approved-directory>`：

```json
{"attachments":[{"reference":"urn:tts-daily:evidence:sha256:<receipt-hash>","path":"D:/approved-evidence/observed.png","sha256":"<actual-image-sha256>"}]}
```

reference 必须属于本次选择。该附件标记 `provenance:operator`，不会冒充原回执已声明的截图。文件哈希由实际文件生成，不能填写预期结果。仅选择与本 action 有关、已审阅可共享的截图；图片像素不会做自动隐私脱敏。

单文件上限 25 MiB，总原始附件及回执上限 100 MiB，最多 1000 个回执和 1000 个附件。超限分批归档，不削减原回执来凑成功。
