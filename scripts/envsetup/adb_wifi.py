"""USB-only Magisk setup for enrolled lab phones. No automatic reboot."""

import argparse
import ipaddress
import re
import subprocess
import sys

BOOT = """#!/system/bin/sh
# TTS ERP adb-wifi v1
umask 077
[ "$(getprop ro.adb.secure)" = 1 ] || exit 1
i=0
while [ "$(getprop sys.boot_completed)" != 1 ]; do
    [ "$i" -lt 150 ] || exit 1
    sleep 2
    i=$((i+1))
done
sleep 5
[ ! -L /data/adb/tts-adb-wifi.log ] || exit 1
exec > /data/adb/tts-adb-wifi.log 2>&1
echo "boot_id=$(cat /proc/sys/kernel/random/boot_id)"
if [ "$(getprop service.adb.tcp.port)" != 5555 ]; then
    setprop service.adb.tcp.port 5555 || exit 1
    stop adbd
    sleep 1
    start adbd
    sleep 2
fi
echo "tcp_port=$(getprop service.adb.tcp.port)"
echo "adbd_state=$(getprop init.svc.adbd)"
"""


def command(action):
    if action not in ("check", "install", "uninstall"):
        raise ValueError("invalid action")
    return (
        "action="
        + action
        + "\n"
        + r"""
[ "$(id -u)" = 0 ] || { echo ROOT_REQUIRED; exit 1; }
version=$(magisk -V 2>/dev/null) || { echo MAGISK_REQUIRED; exit 1; }
echo "magisk=$version"
dir=/data/adb/service.d
file=$dir/adb-wifi.sh
[ -d "$dir" ] && [ ! -L "$dir" ] || { echo NO_SERVICE_DIR; exit 1; }
secure=$(getprop ro.adb.secure)
echo "secure=$secure"
expected=$(sha256sum <<'TTS_END'
"""
        + BOOT
        + r"""TTS_END
)
expected=${expected%% *}
[ "${#expected}" = 64 ] || exit 1
state=absent
if [ -L "$file" ]; then
    state=foreign
elif [ -e "$file" ]; then
    state=foreign
    if [ -f "$file" ]; then
        actual=$(sha256sum "$file")
        [ "${actual%% *}" = "$expected" ] && state=managed
    fi
fi
echo "script=$state"
[ -x "$file" ] && echo executable=yes
echo "port=$(getprop service.adb.tcp.port)"
echo "adbd=$(getprop init.svc.adbd)"
if grep -qiE '^[[:space:]]*[0-9]+: [0-9A-F]+:15B3 [0-9A-F]+:[0-9A-F]+ 0A ' /proc/net/tcp /proc/net/tcp6; then
    echo listening=yes
else
    echo listening=unconfirmed
fi
boot=$(cat /proc/sys/kernel/random/boot_id)
log=/data/adb/adb-wifi.log
[ "$state" = managed ] && log=/data/adb/tts-adb-wifi.log
if [ -n "$boot" ] && grep -qx "boot_id=$boot" "$log" 2>/dev/null; then
    echo current_boot=yes
else
    echo current_boot=unconfirmed
fi
[ "$action" = check ] && exit 0
[ "$state" != foreign ] || { echo PRESERVE_EXISTING; exit 2; }
if [ "$action" = uninstall ]; then
    if [ "$state" = managed ]; then rm "$file" || exit 1; fi
    echo removed_or_absent
    exit 0
fi
[ "$secure" = 1 ] || { echo AUTH_REQUIRED; exit 1; }
if [ "$state" = managed ]; then
    [ -x "$file" ] || exit 1
    echo already_installed
    exit 0
fi
[ ! -L /data/adb/tts-adb-wifi.log ] || { echo PRESERVE_LOG; exit 2; }
umask 077
tmp=$(mktemp /data/adb/.tts-XXXXXX) || exit 1
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<'TTS_END'
"""
        + BOOT
        + r"""TTS_END
actual=$(sha256sum "$tmp")
[ "${actual%% *}" = "$expected" ] && chmod 700 "$tmp" && ln "$tmp" "$file" || exit 1
echo installed
"""
    )


def adb(*args, body=None):
    result = subprocess.run(
        ["adb", *args],
        input=body.encode() if body else None,
        capture_output=True,
        check=False,
        timeout=20,
    )
    output = result.stdout.decode(errors="replace").strip()
    if result.returncode:
        raise RuntimeError(output or result.stderr.decode(errors="replace").strip())
    return output


def verify(serial, ip):
    addr = ipaddress.ip_address(ip)
    if not any(
        addr in ipaddress.ip_network(net)
        for net in (
            "192.168.0.0/16",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "fc00::/7",
            "fe80::/10",
        )
    ):
        raise ValueError("private WLAN address required")
    if addr.version == 6 and (
        (addr.is_link_local and not (addr.scope_id or "").isdigit())
        or (not addr.is_link_local and addr.scope_id)
    ):
        raise ValueError("link-local IPv6 requires a numeric interface index")
    target = f"[{addr}]:5555" if addr.version == 6 else f"{addr}:5555"
    adb("connect", target)
    if (
        adb("-s", target, "get-state") != "device"
        or adb("-s", target, "shell", "getprop", "ro.serialno") != serial
    ):
        raise RuntimeError("wireless identity mismatch")
    print("wireless_identity=verified")


def check_boot(report):
    lines = set(report.splitlines())
    expected = {
        "secure=1",
        "executable=yes",
        "port=5555",
        "adbd=running",
        "listening=yes",
        "current_boot=yes",
    }
    if not expected.issubset(lines) or not lines.intersection(
        {"script=managed", "script=foreign"}
    ):
        raise RuntimeError("current boot evidence incomplete")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--serial", required=True)
    group = p.add_mutually_exclusive_group()
    for name in ("check", "install", "uninstall"):
        group.add_argument("--" + name, dest="action", action="store_const", const=name)
    group.add_argument("--post-boot", action="store_true")
    group.add_argument("--verify", metavar="WLAN_IP")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    if not re.fullmatch("[a-zA-Z0-9]{4,64}", args.serial):
        p.error("USB hardware serial required")
    action = args.action or "check"
    if args.dry_run:
        print("dry-run", "verify" if args.verify else action)
        return
    if args.verify:
        verify(args.serial, args.verify)
        return
    usb = ("-s", args.serial)
    if (
        adb(*usb, "get-state") != "device"
        or adb(*usb, "shell", "getprop", "ro.serialno") != args.serial
    ):
        raise RuntimeError("USB identity mismatch")
    report = adb(*usb, "shell", "su", "-c", "sh", body=command(action))
    print(report)
    if args.post_boot:
        check_boot(report)
        print("post_boot=verified")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
