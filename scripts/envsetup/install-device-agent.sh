#!/usr/bin/env bash
set -euo pipefail
name=tts-device-agent
state=/var/lib/$name
bin=/usr/local/lib/$name
ctl=/usr/local/bin/agentctl
unit=/etc/systemd/system/$name.service
src=$(cd "$(dirname "$0")/../../tools/device_bridge/deploy" && pwd)
mode=${1:-check}
dist=${2:-$src}
check_usb() {
    local node count=0
    for node in /dev/bus/usb/*/*; do
        [[ -c $node ]] || continue
        if runuser -u "$name" -- test -r "$node" && runuser -u "$name" -- test -w "$node"; then
            ((count+=1))
        fi
    done
    echo "USB_RW_NODES=$count (verify Android authorization separately with agentctl devices)"
}
case "$mode" in
    dry-run)
        echo "Install agent and agentctl from $dist, system account $name, state $state 0700, unit $unit. Preserve identity. Enable and restart."
        exit ;;
    check)
        result=0
        id "$name" >/dev/null 2>&1 || { echo ACCOUNT_MISSING; result=1; }
        [[ -x $bin/agent && -x $ctl && -f $unit ]] || { echo INSTALL_INCOMPLETE; result=1; }
        [[ $(stat -c '%U:%a' "$state" 2>/dev/null) == "$name:700" ]] || { echo STATE_INVALID; result=1; }
        systemctl is-active --quiet "$name" || { echo SERVICE_INACTIVE; result=1; }
        if (( EUID == 0 && result == 0 )); then check_usb; else echo USB_UNCHECKED; fi
        exit "$result" ;;
    apply|uninstall) [[ $EUID == 0 ]] || { echo ROOT_REQUIRED; exit 1; } ;;
    *) echo "usage: $0 check|dry-run|apply|uninstall [binary-directory]" >&2; exit 2 ;;
esac
if [[ $mode == uninstall ]]; then
    if [[ -f $unit ]]; then
        grep -Fxq "ExecStart=$bin/agent" "$unit" || exit 1
        systemctl disable --now "$name"
        rm -f -- "$unit" "$bin/agent" "$ctl"
        systemctl daemon-reload
    fi
    echo "Retained $state and service identity"
    exit
fi
[[ -s $dist/agent && -s $dist/agentctl && -f $src/$name.service ]] || { echo PACKAGE_INCOMPLETE; exit 1; }
if [[ -e $unit ]]; then
    grep -Fxq "ExecStart=$bin/agent" "$unit" || exit 1
elif [[ -e $ctl || -e $bin/agent ]]; then
    echo PATH_CONFLICT; exit 1
fi
getent group "$name" >/dev/null || groupadd --system "$name"
id "$name" >/dev/null 2>&1 || useradd --system -g "$name" -d "$state" -M -s /usr/sbin/nologin "$name"
[[ $(id -u "$name") != 0 && $(id -gn "$name") == "$name" && ! -L $state ]] || exit 1
install -d -o "$name" -g "$name" -m 0700 "$state"
install -d -m 0755 "$bin" /usr/local/bin
install -m 0755 "$dist/agent" "$bin/agent.new"
install -m 0755 "$dist/agentctl" "$ctl.new"
mv -f "$bin/agent.new" "$bin/agent"
mv -f "$ctl.new" "$ctl"
install -m 0644 "$src/$name.service" "$unit"
systemctl daemon-reload
systemctl enable "$name"
systemctl restart "$name"
check_usb
