# 安卓测试机 ADB Wi-Fi 开机自启

本工具位于仓库 scripts/envsetup/adb_wifi.py，供管理员在隔离测试网络使用。需要 Python 3.10+、PATH 中可用的 adb、已授权 USB 调试和已获 Magisk 授权的 Shell。设备助手不自动提权，工具独立运行，未打入 T33 离线包。一次只处理一台，示例中的 TESTPHONE1 和地址须替换为实际值。

## 检查

~~~powershell
adb devices -l
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --check
~~~

只有 USB 状态 device 且 ro.serialno 匹配时才会读取 root 环境。offline 表示传输未就绪，先排查数据线、USB 口和占用该设备的其他 ADB 进程。unauthorized 时仅在手机上核准可信电脑。不重启共享 ADB 服务。Magisk 可能要求确认 Shell 的 root 权限。

检查 /data/adb/service.d/adb-wifi.sh。absent 表示此路径不存在，仍应排除其他模块已管理该端口。managed 表示与当前模板 SHA-256 完全一致。foreign 表示已有其他版本或链接，禁止覆盖和删除。旧版日志路径为 /data/adb/adb-wifi.log，本工具使用 /data/adb/tts-adb-wifi.log。检查结果只输出状态，不显示启动标识。

## 安装与验证

经典 ADB TCP 5555 可能在所有网卡监听，包含 IPv6。只在隔离且限制入站访问的测试网络启用，勿将端口暴露到公网。认证开启不代表链路加密。不能保证网络隔离时保持 USB 模式。

~~~powershell
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --install --dry-run
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --install
~~~

dry-run 仅预览，不访问手机。安装要求 ro.adb.secure=1，固定脚本权限 0700，按相同内容重复安装不会覆盖。不修改持久化属性，不立即重启手机或 adbd。安装结果见最后一行，前面的状态是操作前快照。安排维护窗口重启手机，等待系统启动完成后至少 10 秒。脚本等待系统就绪最多约 5 分钟，检查认证，目标端口尚未设置时切换端口并重启 adbd，期间 USB 连接可能短暂中断。

~~~powershell
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --post-boot
adb -s TESTPHONE1 shell ip -o addr show wlan0
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --verify 192.168.1.7
~~~

post-boot 通过需脚本可执行、本次开机日志匹配、认证为 1、端口属性为 5555、adbd 运行且有监听。它只验证当前启动周期。verify 通过指定的无线地址连接并复核硬件序列号，支持私网 IPv4、ULA 和带本机数字接口索引的链路本地 IPv6（例如 fe80::1234%14）。不探测其他地址。通过后在助手配置该地址，验证 USB 与无线并存只显示一条记录、拔掉 USB 后仍能上报。DHCP 地址变化后需要更新配置。

## 卸载与回退

~~~powershell
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --uninstall
python scripts/envsetup/adb_wifi.py --serial TESTPHONE1 --check
~~~

卸载仅移除与当前模板一致的脚本，保留日志，重复卸载安全。已生效的 TCP 监听不会立刻关闭。维持网络隔离，在维护窗口重启并复查端口。若仍监听，检查其他模块和原有配置。foreign 由原配置维护者处理。

## 本地回归

运行 python -B scripts/smoke_adb_wifi.py。Windows 测试依赖 Git Bash，Linux 使用 sh。测试在临时目录模拟系统命令及启动，不会修改手机。
