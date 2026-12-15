#!/usr/bin/env bash
set -euo pipefail
name=tts-device-agent
state=/var/lib/$name
bin=/usr/local/lib/$name
ctl=/usr/local/bin/agentctl
unit=/etc/systemd/system/$name.service
here=$(cd "$(dirname "$0")" && pwd)
if [[ -f $here/$name.service ]]; then src=$here; else src=$(cd "$here/../../tools/device_bridge/deploy" && pwd); fi
mode=${1:-check}
dist=${2:-$src}
verify_package(){
    local folder=$1
    (cd "$folder"
    if [[ -f DEVELOPMENT && ${ALLOW_DEVELOPMENT:-0} == 1 ]]; then
        echo "UNSIGNED DEVELOPMENT BUILD"
    else
        gpgv --keyring /etc/tts-device-agent-publisher.gpg SHA256SUMS.sig SHA256SUMS
    fi
    sha256sum --strict --quiet -c SHA256SUMS
    for f in agent agentctl platform-tools/adb platform-tools/lib64/libc++.so assets/scrcpy-server-v3.3.3 tts-device-agent.service VERSION install-device-agent.sh; do
        [[ -f $f && ! -L $f ]] && grep -Fqx "$(sha256sum "$f")" SHA256SUMS || exit 1
    done
    [[ -z $(find . -type l -print -quit) ]]
    )
}
if [[ $src == "$here" ]]; then verify_package "$here"; fi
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
    apply|repair|rollback|uninstall) [[ $EUID == 0 ]] || { echo ROOT_REQUIRED; exit 1; } ;;
    *) echo "usage: $0 check|dry-run|apply|repair|rollback|uninstall [binary-directory]" >&2; exit 2 ;;
esac
if [[ $mode == uninstall ]]; then
    if [[ -f $unit ]]; then
        grep -Fxq "ExecStart=$bin/agent" "$unit" || exit 1
        systemctl disable --now "$name"
        rm -f -- "$unit" "$bin/agent" "$ctl"
        if [[ -d $bin/versions && ! -L $bin/versions && $(realpath "$bin/versions") == /usr/local/lib/tts-device-agent/versions ]]; then
            rm -rf -- "$bin/versions"
            rm -f -- "$bin/previous"
        fi
        systemctl daemon-reload
    fi
    echo "Retained $state and service identity"
    exit
fi
previous=$(readlink "$bin/agent" || true)
if [[ $mode == rollback ]]; then
    dist=$(cat "$bin/previous")
    [[ $(dirname "$(realpath "$dist")") == "$bin/versions" ]] || exit 1
fi
if [[ $src == "$here" || $mode == rollback || -f $dist/SHA256SUMS ]]; then verify_package "$dist"; fi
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
install -d -m 0755 "$bin/versions"
if [[ $mode != rollback ]]; then
    version=dev
    if [[ -s $dist/VERSION ]]; then version=$(cat "$dist/VERSION"); fi
    [[ $version =~ ^[0-9A-Za-z.-]+$ ]] || exit 1
    next=$(mktemp -d "$bin/versions/$version.XXXXXXXX")
    chmod 0755 "$next"
    if [[ -f $dist/SHA256SUMS ]]; then
        cp -R "$dist/." "$next/"
        verify_package "$next"
        chmod 0755 "$next" "$next/assets" "$next/platform-tools" "$next/platform-tools/lib64" "$next/platform-tools/adb"
        chmod 0644 "$next/SHA256SUMS" "$next/assets/scrcpy-server-v3.3.3" "$next/platform-tools/lib64/libc++.so"
    else
        install -m 0755 "$dist/agent" "$dist/agentctl" "$next/"
        install -m 0644 "$src/$name.service" "$next/"
    fi
    chmod 0755 "$next/agent" "$next/agentctl"
else
    next=$dist
fi
activate(){
    local target=$1
    ln -sfn "$target/agent" "$bin/agent.new" && mv -Tf "$bin/agent.new" "$bin/agent" &&
    ln -sfn "$target/agentctl" "$ctl.new" && mv -Tf "$ctl.new" "$ctl" &&
    install -m 0644 "$target/$name.service" "$unit" &&
    systemctl daemon-reload && systemctl enable "$name" && systemctl restart "$name" || return 1
    if [[ -f $target/SHA256SUMS ]]; then
        for i in {1..15}; do
            if systemctl is-active --quiet "$name" && "$ctl" status >/dev/null 2>&1; then return 0; fi
            sleep 1
        done
        return 1
    fi
}
if ! activate "$next"; then
    if [[ $previous == "$bin/versions/"*/agent ]]; then
        old=$(dirname "$previous")
        [[ $(dirname "$(realpath "$old")") == "$bin/versions" ]] || exit 1
        if [[ $src == "$here" || -f $old/SHA256SUMS ]]; then verify_package "$old"; fi
        activate "$old" || { echo RECOVERY_FAILED; exit 1; }
        echo PREVIOUS_RESTORED
    else
        systemctl disable --now "$name"
    fi
    exit 1
fi
if [[ $previous == "$bin/versions/"*/agent ]]; then dirname "$previous" > "$bin/previous"; fi
check_usb
