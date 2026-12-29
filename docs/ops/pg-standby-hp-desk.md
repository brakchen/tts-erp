# 生产 PostgreSQL → HP desk 物理热备

> 创建日期: 2026-12-18
> 目的：把云上生产 PostgreSQL 整库持续同步到 HP desk，作为数据备份（HP desk 不承载线上流量）；HP desk 偶发断网后能自动追赶。

## 拓扑

    tts-erp-prod（生产机）──► 云 PostgreSQL 容器 tts-erp-postgres（主库，wal_level=replica）
                                    ▲
                            SSH 隧道（HP desk 主动拨出，经 tts-erp-prod 跳板）
                            HP desk 127.0.0.1:15432 ──► 云 PG 主机 127.0.0.1:5432
                                    ▲
    HP desk 容器 tts-erp-pg-standby（tts-erp-postgres:18.6-pgvector-0.8.7，--network host，监听 127.0.0.1:5433）

- 物理流复制（hot standby）：pg_basebackup 做一次性全量，之后持续流式重放 WAL（增量），不是逻辑复制。
- HP desk 上原有的 postgres 容器（端口 5432，含旧 5.9GB tts_erp）未改动；备份备库是独立容器、独立卷、独立端口 5433。
- 云 PG 直连地址按部署手册约定不写在文档里，地址记录在 HP desk 的隧道/重建脚本与 tts-erp-db SSH 别名中。

## 已落地配置（2026-12-18）

### 云 PostgreSQL（主库）

| 项 | 值 |
| --- | --- |
| 版本 / 容器 | PostgreSQL 18.6，容器 tts-erp-postgres |
| max_slot_wal_keep_size | 24GB（ALTER SYSTEM 写入 postgresql.auto.conf，pg_reload_conf() 生效，无需重启） |
| 物理复制槽 | hp_desk_prod_backup（pg_create_physical_replication_slot(..., true)） |
| 复制角色 | backup_replicator：LOGIN REPLICATION，授予 pg_monitor；密码只存 HP desk ~/pg-standby/repl.pw（0600）和备库 postgresql.auto.conf（0600） |
| pg_hba.conf 追加 | host replication backup_replicator 172.18.0.1/32 scram-sha-256（隧道经 Docker 端口发布进入容器时源地址是网桥网关 172.18.0.1） |
| /root/.ssh/authorized_keys | 追加 HP desk 的 id_ed25519.pub（隧道登录用）和 tts-erp-prod-pg-relay（生产机中继密钥）；改前有 authorized_keys.bak-* 备份 |

> 注意：源库 postgresql.auto.conf 里原有历史遗留的 primary_conninfo / primary_slot_name = 'vps203'，与本方案无关，未修改。备库 basebackup 后已重写备库自身的 postgresql.auto.conf，只保留本方案连接配置。

### HP desk

| 项 | 值 |
| --- | --- |
| 备库容器 | tts-erp-pg-standby，重建镜像 tts-erp-postgres:18.6-pgvector-0.8.7，--network host，--memory 3g，--restart unless-stopped；启动参数 -c port=5433 -c listen_addresses=127.0.0.1 等 |
| 数据卷 | tts-erp-pg-standby-data → /var/lib/postgresql（PGDATA /var/lib/postgresql/18/docker） |
| 只读入口 | 127.0.0.1:5433，库 tts_erp，用户 postgres（只允许本机连接） |
| 隧道服务 | 用户级 systemd tts-erp-pg-tunnel.service（schan，linger 已开）：ssh -N -L 127.0.0.1:15432:127.0.0.1:5432 -i ~/.ssh/id_ed25519 -J tts-erp-prod root@<云PG主机>，Restart=always、ServerAliveInterval=15 |
| 看门狗 | ~/pg-standby/status.sh + 用户级 tts-erp-pg-watchdog.timer/service，每 5 分钟一次，日志 ~/pg-standby/status.log、状态 ~/pg-standby/status.json |
| 重建脚本 | ~/pg-standby/resync.sh --yes、~/pg-standby/start-standby.sh |

**为什么隧道要经生产机跳板**：HP desk 直连云 PG 的 5432 被云侧白名单挡住；HP desk 直连该主机 SSH 只有约 30KB/s，经 tts-erp-prod 跳板实测约 6–10MB/s（全量 11.8GB 约 20 分钟）。隧道流量只是 WAL 流，量很小。

## pgvector（2026-12-29）

- 主库 `tts_erp` 已启用 `vector 0.8.7`，PostgreSQL 保持 18.6。备库通过物理 WAL 重放获得同一扩展，不在备库单独执行 `CREATE EXTENSION`。
- 两端固定镜像均为 `tts-erp-postgres:18.6-pgvector-0.8.7`：以原 `postgres:18.6` 摘要为基座，从官方 `pgvector/pgvector:0.8.7-pg18-trixie` 摘要复制 `vector.so`、控制文件和 SQL 迁移文件。当时 APT 候选包会连带升级 PostgreSQL 18.7，因此采用该方式保持数据库小版本不变。
- 主库 Dockerfile 在云 PG 主机 `/root/pgvector/Dockerfile`，`/opt/tts-erp-storage/docker-compose.yml` 已引用固定镜像；HP desk Dockerfile 在 `~/pg-standby/pgvector/Dockerfile`，`start-standby.sh` 与 `resync.sh` 均已引用固定镜像。容器重建前必须保留这些引用，避免重放 vector WAL 时缺少动态库。
- 当前运行容器已直接装入相同扩展文件，普通重启不会丢失；后续用 compose 或备库脚本重建时使用固定镜像。

只读验证：

    docker exec tts-erp-postgres psql -U postgres -d tts_erp -At -F '|' -c \
      "select extversion from pg_extension where extname = 'vector'; select vector_dims('[1,2,3]'::vector)"
    docker exec tts-erp-pg-standby psql -p 5433 -U postgres -d tts_erp -At -F '|' -c \
      "select extversion from pg_extension where extname = 'vector'; select vector_dims('[1,2,3]'::vector)"

### 2026-12-29 SSH 主机密钥变更恢复

云 PG 主机 ED25519 指纹变化导致 HP desk 隧道反复退出、复制进入 `source_unreachable`。经负责人带外确认新指纹后，已更新本机、生产 API 机与 HP desk 的旧 `known_hosts` 条目并重启隧道；恢复时复制槽仍为 `extended`，备库从断点继续追赶。主机密钥再次变化时必须先带外核验，不能直接关闭严格检查。

08:28 UTC 最终核验：主备均为 `vector 0.8.7`，`vector_dims('[1,2,3]'::vector) = 3`；备库 `streaming`、`lag_bytes=0`，看门狗 `level=ok`，生产 API 本机和公网健康检查均通过。

## 日常检查

在 HP desk（ssh chen.daqiangplatform.com，用户 schan）执行：

    bash ~/pg-standby/status.sh; echo $?      # 0 ok / 1 warn / 2 critical
    tail -1 ~/pg-standby/status.log
    cat ~/pg-standby/status.json
    export XDG_RUNTIME_DIR=/run/user/1000
    systemctl --user list-timers --all | grep pg-watchdog
    systemctl --user is-active tts-erp-pg-tunnel.service tts-erp-pg-watchdog.timer

备库本地状态：

    docker exec tts-erp-pg-standby psql -p 5433 -U postgres -d postgres -At -F '|' -c \
      "select pg_is_in_recovery(), pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn(), (select status from pg_stat_wal_receiver limit 1)"

主库复制状态（经生产机跳板）：

    ssh -J tts-erp-prod root@<云PG主机> "docker exec tts-erp-postgres psql -U postgres -At -F '|' -c \
      \"select slot_name,active,wal_status,pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(),restart_lsn)) from pg_replication_slots; \
        select application_name,state,sync_state from pg_stat_replication\""

看门狗判级：容器未运行 / psql 失败 / 不在 recovery → critical；槽 missing 或 lost / lag > 10GB → critical；lag > 5GB 或 wal receiver 非 streaming → warn；源不可达（隧道断）→ warn。

## 断网与追赶机制

- **WAL 保留**：主库靠物理槽 hp_desk_prod_backup 在 HP desk 掉线期间保留 WAL；上限由主库 max_slot_wal_keep_size=24GB 控制（源机设值时磁盘可用约 66GB）。按当前写入量，这个上限对应很长的掉线容忍窗口；需要时可 ALTER SYSTEM SET max_slot_wal_keep_size = '...' + SELECT pg_reload_conf() 调整，但不能超过源机剩余磁盘。
- **自动重连**：隧道由 systemd Restart=always（5 秒）拉起，SSH 有心跳；备库 walreceiver 连接失败会按默认 wal_retrieve_retry_interval（5 秒）重试。网络回来后备库从断点续传并自动追平，不需要重做全量。
- **断电/重启**：备库容器 --restart unless-stopped；schan 已开 linger，用户级隧道和看门狗 timer 开机自启；备库重启后从断点自动重连。
- **槽失效兜底**：若 HP desk 掉线太久，主库在 WAL 超过 24GB 上限后会主动作废槽（wal_status=lost）。此时看门狗报 critical（slot_lost），断点续传不再可能，需执行一次重建：bash ~/pg-standby/resync.sh --yes（重建槽 + 清空备库卷 + 重新 pg_basebackup + 启动备库，约 20 分钟）。看门狗**不会**自动触发重建。

### 2026-12-18 演练记录

- 停隧道 60 秒：备库 walreceiver 断开，看门狗报 warn source_unreachable；主库槽 active=f、wal_status=reserved、已保留 WAL 726KB。恢复隧道后约 10 秒内自动追平：lag_bytes=0、wr=streaming、槽 active=t。
- 重启备库容器（docker restart tts-erp-pg-standby）：约 10 秒后恢复 streaming，看门狗 exit 0。

## 重建备库

    export XDG_RUNTIME_DIR=/run/user/1000
    bash ~/pg-standby/resync.sh --yes

脚本流程：停备库容器 → 确保隧道 → 在主库终止旧槽连接、删除并重建物理槽 → 清空备库卷 → 重新 pg_basebackup -Fp -Xs -P -R -S hp_desk_prod_backup（经隧道）→ 写 .pgpass 并启动容器。期间经过 tts-erp-prod 跳板的流量约 11.8GB。

## 只读查询与灾难恢复提升

- 只读查备库：psql -h 127.0.0.1 -p 5433 -U postgres -d tts_erp（只允许本机连接，不暴露局域网）。
- 需要用备库接管（灾难恢复）：先停看门狗和隧道，再提升为可写库：

    systemctl --user stop tts-erp-pg-watchdog.timer tts-erp-pg-tunnel.service
    docker exec tts-erp-pg-standby psql -p 5433 -U postgres -d postgres -c "select pg_promote()"

  提升后备库不再跟随主库；恢复跟随前需执行 resync.sh --yes 重建。

## 回滚 / 拆除

HP desk：

    export XDG_RUNTIME_DIR=/run/user/1000
    systemctl --user disable --now tts-erp-pg-watchdog.timer tts-erp-pg-tunnel.service
    docker rm -f tts-erp-pg-standby
    # 确认丢弃备份后再删卷：
    # docker volume rm tts-erp-pg-standby-data

主库（若不再需要备份）：

1. SELECT pg_drop_replication_slot('hp_desk_prod_backup');
2. ALTER SYSTEM RESET max_slot_wal_keep_size; SELECT pg_reload_conf();
3. DROP ROLE backup_replicator;（先撤销 pg_monitor 授权可随 DROP 自动清理）
4. 删除 pg_hba.conf 末尾的 host replication backup_replicator 172.18.0.1/32 scram-sha-256 行并 reload。
5. 从 /root/.ssh/authorized_keys 移除 HP desk 的 pi-agent@schan 公钥和 tts-erp-prod-pg-relay（改动前有 authorized_keys.bak-* 备份）。

## 已知事项

- 源库所在主机磁盘只有 89GB（设值时已用 19GB、可用 66GB），max_slot_wal_keep_size=24GB 是保护上限；若长期断网要留意主库磁盘，必要时调小上限并接受重建。
- 备份流量经 tts-erp-prod 的 SSH 端口转发；重建时会占用约 20 分钟跳板链路带宽，建议避开业务高峰。
- 主库 postgresql.auto.conf 中与新方案无关的历史 primary_conninfo / vps203 配置未清理，属历史遗留，不影响主库运行。
