#!/bin/sh
# Adds the service that connects Kuraboshi's drives for one account, or takes it away again.
# The app runs this as administrator:  setup.sh add|remove ACCOUNT-NUMBER
set -eu
what=$1; account=$2
case $account in ''|*[!0-9]*) echo "That isn't an account." >&2; exit 1;; esac
[ "$(id -u)" = 0 ] || { echo "This needs an administrator." >&2; exit 1; }
program=/usr/local/libexec/kuraboshi-drives units=/etc/systemd/system who=/etc/kuraboshi-drives.json
umask 022

who() {        # the accounts that may use it, with one added or taken out
	/usr/bin/python3 -I - "$who" "$what" "$account" <<'P'
import json, os, sys
file, what, account = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    accounts = set(json.load(open(file))["accounts"])
except (OSError, ValueError, KeyError):
    accounts = set()
accounts = accounts | {account} if what == "add" else accounts - {account}
with open(file + ".new", "w") as f:
    json.dump({"accounts": sorted(accounts)}, f)
os.replace(file + ".new", file)
print(len(accounts))
P
}

if [ "$what" = remove ]; then
	[ -x /usr/bin/python3 ] && left=$(who) || left=0
	for place in /run/kuraboshi-drives/"$account"/*; do umount -l "$place" 2>/dev/null || true; done
	[ "$left" = 0 ] || exit 0
	systemctl disable --now kuraboshi-drives.socket kuraboshi-drives.service 2>/dev/null || true
	rm -f "$program" "$units/kuraboshi-drives.socket" "$units/kuraboshi-drives.service" "$who"
	systemctl daemon-reload
	exit 0
fi
[ "$what" = add ] || exit 1
[ -x /usr/bin/python3 ] || { echo "Python 3 is missing. Install python3 and try again." >&2; exit 1; }
[ -d /run/systemd/system ] || { echo "This Linux system doesn't use systemd." >&2; exit 1; }
mkdir -p /usr/local/libexec
cat > "$program.new" <<'END_OF_SERVICE'
@SERVICE@
END_OF_SERVICE
chmod 755 "$program.new"
mv -f "$program.new" "$program"
cat > "$units/kuraboshi-drives.socket" <<'U'
[Unit]
Description=Kuraboshi's network drives

[Socket]
ListenStream=/run/kuraboshi-drives.sock
SocketMode=0666

[Install]
WantedBy=sockets.target
U
cat > "$units/kuraboshi-drives.service" <<'U'
[Unit]
Description=Connects Kuraboshi's network drives
Requires=kuraboshi-drives.socket

[Service]
ExecStart=/usr/bin/python3 -I /usr/local/libexec/kuraboshi-drives
CapabilityBoundingSet=CAP_SYS_ADMIN CAP_DAC_OVERRIDE
NoNewPrivileges=yes
RestrictAddressFamilies=AF_UNIX
# It must not get a view of its own: what it connects has to show up for everyone.
KillMode=process
U
who > /dev/null
if command -v restorecon > /dev/null 2>&1; then restorecon "$program" "$units/kuraboshi-drives.socket" "$units/kuraboshi-drives.service" "$who" 2>/dev/null || true; fi
systemctl daemon-reload
systemctl enable kuraboshi-drives.socket
systemctl stop kuraboshi-drives.service 2>/dev/null || true
systemctl restart kuraboshi-drives.socket
