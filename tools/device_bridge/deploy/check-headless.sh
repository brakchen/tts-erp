#!/usr/bin/env bash
# Run as root in a throwaway Linux environment with two Linux binaries as arguments.
set -euo pipefail
if [[ ${1:-} != --isolated ]]; then
    exec unshare --mount --propagation private bash "$0" --isolated "$@"
fi
shift
[[ $(readlink /proc/self/ns/mnt) != "$(readlink /proc/1/ns/mnt)" ]] || exit 1
unset DISPLAY WAYLAND_DISPLAY
mount -t tmpfs tmpfs /var/lib
mount -t tmpfs tmpfs /run
mount -t tmpfs tmpfs /usr/local
mkdir -p /usr/local/lib/tts-device-agent
install "$1" /usr/local/lib/tts-device-agent/agent
install "$2" /usr/local/agentctl
install -d -m 0700 -o nobody /var/lib/tts-device-agent
install -d -m 0750 -o nobody /run/tts-device-agent
start_agent() {
    setpriv --reuid=nobody --regid=nogroup --clear-groups /usr/local/lib/tts-device-agent/agent &
    pid=$!
    for i in {1..50}; do
        if /usr/local/agentctl status 2>/dev/null | grep -q localVersion; then return; fi
        sleep .1
    done
    exit 1
}
start_agent
if setpriv --reuid=daemon --regid=daemon --clear-groups /usr/local/agentctl status; then exit 1; fi
/usr/local/agentctl pause
kill -KILL "$pid"
wait "$pid" || [[ $? == 137 ]]
start_agent
/usr/local/agentctl status | grep -q '"paused":true'
kill -TERM "$pid"
wait "$pid"
echo HEADLESS_RESTART_OK
# Exercise packaging without touching host accounts or connecting to PID 1.
mount -t tmpfs tmpfs /etc/systemd/system
mkdir /run/dist
mv /usr/local/lib/tts-device-agent/agent /run/dist/
cp /usr/local/agentctl /run/dist/
cp /etc/passwd /run/passwd
cp /etc/group /run/group
echo 'tts-device-agent:x:65531:65531::/var/lib/tts-device-agent:/usr/sbin/nologin' >> /run/passwd
echo 'tts-device-agent:x:65531:' >> /run/group
mount --bind /run/passwd /etc/passwd
mount --bind /run/group /etc/group
systemctl() {
    echo "mock systemctl $*"
    if [[ $1 == restart && -e /run/fail-once ]]; then
        rm /run/fail-once
        return 1
    fi
}
useradd() { exit 1; }
groupadd() { exit 1; }
export -f systemctl useradd groupadd
installer=scripts/envsetup/install-device-agent.sh
bash "$installer" apply /run/dist
echo TEST > /var/lib/tts-device-agent/identity
bash "$installer" apply /run/dist
bash "$installer" check
active=$(readlink /usr/local/lib/tts-device-agent/agent)
touch /run/fail-once
if bash "$installer" apply /run/dist; then exit 1; fi
[[ $(readlink /usr/local/lib/tts-device-agent/agent) == "$active" ]]
echo MOCK_RECOVERY_OK
bash "$installer" uninstall
[[ ! -e /usr/local/bin/agentctl && ! -e /etc/systemd/system/tts-device-agent.service ]]
grep -qx TEST /var/lib/tts-device-agent/identity
echo MOCK_INSTALL_OK
