# Linux 无头助手

在仓库根目录执行 bash scripts/envsetup/install-device-agent.sh dry-run /path/to/dist。
使用完整的已校验发行包，包含 agent、agentctl、platform-tools、assets/scrcpy-server-v3.3.3、服务单元和校验清单。仅复制两个二进制文件无法投屏，安装程序会拒绝不完整的目录。管理员核对来源后用 sudo 将 dry-run 改为 apply，然后执行 sudo bash scripts/envsetup/install-device-agent.sh check。
用 journalctl -u tts-device-agent 查看启动日志。uninstall 停用并移除程序，保留账户和 /var/lib/tts-device-agent，重新安装会复用身份。

服务通过本机 ADB 服务访问设备。先确认 ADB 服务账户能读写相应 USB 节点并已获设备授权。
USB_RW_NODES 只统计助手账户可读写的节点，不能证明设备已授权。
仅给可信用户授予 tts-device-agent 组成员资格，重新登录后可用 agentctl status、devices、config.show、logs、pause、disconnect。
管理员可用 sudo agentctl resume、config.sync、diagnose、device.set、settings.set、enroll。

注册使用 root 所有、0600 的临时文件，单行 JSON 含 base、code 和 confirm（核对地址后设为 true）。
在 root shell 执行 agentctl enroll < /run/受限文件，提交后销毁临时文件，不把注册码写进命令行。
用 status 确认注册。settings.set 从标准输入读取如 {"wifi":["192.168.1.10"]}。
device.set 需要 serial、alias、managed 和 remoteAllowed。disconnect 需要 sid。写操作失败后先重新查看状态。
