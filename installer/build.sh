#!/bin/bash
# Builds the Kuraboshi installer image. Run as root on Ubuntu 24.04:
#   apt install debootstrap squashfs-tools xorriso mtools dosfstools grub-pc-bin grub-efi-amd64-bin
#   ./installer/build.sh /path/to/work-folder
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); code=$(dirname "$here")
work=${1:?give a work folder}; root=$work/root; iso=$work/iso
version=${KURA_VERSION:-$(tr -d '[:space:]' < "$code/VERSION").0}
mirror=http://archive.ubuntu.com/ubuntu
mkdir -p "$work"
undo() { for m in dev/pts dev proc sys; do mountpoint -q "$root/$m" && umount -l "$root/$m"; done; true; }
trap undo EXIT

if [ ! -e "$work/base.done" ]; then
	rm -rf "$root"
	debootstrap --variant=minbase --components=main,universe noble "$root" "$mirror"
	touch "$work/base.done"
fi
mkdir -p "$work/release"; rm -f "$work/release/"*
cat > "$root/etc/apt/sources.list" <<S
deb $mirror noble main universe
deb $mirror noble-updates main universe
deb http://security.ubuntu.com/ubuntu noble-security main universe
S
rm -f "$root/etc/apt/sources.list.d/"*
mount -t proc proc "$root/proc"; mount -t sysfs sys "$root/sys"; mount --bind /dev "$root/dev"; mount --bind /dev/pts "$root/dev/pts"
cp /etc/resolv.conf "$root/etc/resolv.conf.build"; rm -f "$root/etc/resolv.conf"; mv "$root/etc/resolv.conf.build" "$root/etc/resolv.conf"
[ -z "${http_proxy:-}" ] || echo "Acquire::http::Proxy \"$http_proxy\";" > "$root/etc/apt/apt.conf.d/99build"
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"; chmod +x "$root/usr/sbin/policy-rc.d"
inside() { chroot "$root" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C DEBIAN_FRONTEND=noninteractive http_proxy="${http_proxy:-}" "$@"; }

mkdir -p "$root/etc/kernel"
printf 'do_symlinks=no\n' > "$root/etc/kernel-img.conf"
inside apt-get update -q
inside apt-get dist-upgrade -y -q
inside apt-get install -y -q --no-install-recommends linux-image-generic-hwe-24.04 linux-firmware-minimal linux-firmware-realtek initramfs-tools busybox-initramfs zstd \
	systemd-sysv systemd-resolved systemd-timesyncd udev dbus libpam-systemd grub-pc grub-efi-amd64-bin zfsutils-linux zfs-zed smartmontools \
	python3 python3-fastapi python3-uvicorn openssl ca-certificates sudo iproute2 iputils-ping nano less kbd console-setup avahi-daemon libnss-mdns \
	unattended-upgrades dosfstools fdisk gdisk parted e2fsprogs util-linux pciutils usbutils curl cron logrotate tzdata samba samba-vfs-modules smbclient gpg

# Kuraboshi itself
"$here/package.sh" "$version" "$work/release" "${NOTES:-}"
v=$root/opt/kuraboshi/versions/$version
rm -rf "$root/opt/kuraboshi"; mkdir -p "$v"
tar -C "$v" -xzf "$work/release/kuraboshi-$version.tar.gz" --no-same-owner
chmod -R u=rwX,go=rX "$root/opt/kuraboshi"
ln -s "versions/$version" "$root/opt/kuraboshi/current"
inside python3 -m compileall -q /opt/kuraboshi
install -m 755 "$v/system/bin/"* "$here/files/kuraboshi-install" "$root/usr/local/sbin/"
rm -f "$root/etc/systemd/system/"kura-install* "$root/etc/systemd/system/multi-user.target.wants/"kura-install*
install -m 644 "$here/files/"*.service "$here/files/"*.timer "$root/etc/systemd/system/"
install -m 644 "$here/files/kura-boot" "$root/usr/share/initramfs-tools/scripts/kura"
install -m 755 "$here/files/kura-hook" "$root/usr/share/initramfs-tools/hooks/kura"
inside id kuraboshi >/dev/null 2>&1 || inside useradd --system --home-dir /var/lib/kuraboshi --shell /usr/sbin/nologin kuraboshi
echo 'kuraboshi ALL=(root) NOPASSWD: /usr/local/sbin/kuraboshi-helper' > "$root/etc/sudoers.d/kuraboshi"; chmod 440 "$root/etc/sudoers.d/kuraboshi"
inside visudo -cq

# The system's own settings
echo kuraboshi > "$root/etc/hostname"
printf '127.0.0.1 localhost\n127.0.1.1 kuraboshi\n::1 localhost ip6-localhost\n' > "$root/etc/hosts"
printf '[Match]\nType=ether\n\n[Network]\nDHCP=yes\n' > "$root/etc/systemd/network/20-cable.network"
install -d "$root/etc/systemd/system/systemd-networkd-wait-online.service.d"
printf '[Service]\nExecStart=\nExecStart=/usr/lib/systemd/systemd-networkd-wait-online --any --timeout=30\n' > "$root/etc/systemd/system/systemd-networkd-wait-online.service.d/any.conf"
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > "$root/etc/apt/apt.conf.d/20auto-upgrades"
sed -i 's/^GRUB_TIMEOUT=.*/GRUB_TIMEOUT=3/; s/^GRUB_CMDLINE_LINUX_DEFAULT=.*/GRUB_CMDLINE_LINUX_DEFAULT="quiet"/; s/^#\?GRUB_DISTRIBUTOR=.*/GRUB_DISTRIBUTOR=Kuraboshi/' "$root/etc/default/grub"
grep -q GRUB_DISABLE_OS_PROBER "$root/etc/default/grub" || echo 'GRUB_DISABLE_OS_PROBER=true' >> "$root/etc/default/grub"
echo "Nokaze Kuraboshi $version, built on Ubuntu 24.04 LTS" > "$root/etc/kuraboshi-version"
printf '\nNokaze Kuraboshi %s. The storage is in /srv/kura.\n\n' "$version" > "$root/etc/motd"
rm -f "$root/etc/update-motd.d/"*
printf '' > "$root/etc/issue"
inside systemctl enable -q systemd-networkd systemd-resolved systemd-timesyncd avahi-daemon kuraboshi kuraboshi-screen.timer kuraboshi-update.timer
for off in smartmontools smbd nmbd samba-ad-dc; do inside systemctl disable -q $off 2>/dev/null || true; done
inside update-initramfs -u -k all

# Tidy up, so every installed server starts out unique
inside apt-get clean
rm -rf "$root/var/lib/apt/lists/"* "$root/tmp/"* "$root/var/log/"*.log "$root/var/cache/debconf/"*-old "$root/etc/ssh/ssh_host_"* "$root/usr/sbin/policy-rc.d" "$root/etc/apt/apt.conf.d/99build" "$root/var/lib/kuraboshi"
rm -rf "$root/usr/share/doc/"*/changelog* "$root/usr/share/man/"* "$root/usr/share/locale/"*
: > "$root/etc/machine-id"; rm -f "$root/var/lib/dbus/machine-id"
ln -sf /run/systemd/resolve/stub-resolv.conf "$root/etc/resolv.conf"
undo

# The stick
rm -rf "$iso"; mkdir -p "$iso/boot/grub" "$iso/kura"
cp "$(ls "$root"/boot/vmlinuz-* | sort -V | tail -1)" "$iso/boot/vmlinuz"
cp "$(ls "$root"/boot/initrd.img-* | sort -V | tail -1)" "$iso/boot/initrd"
rm -f "$iso/kura/system.squashfs"
mksquashfs "$root" "$iso/kura/system.squashfs" -comp "${COMP:-xz}" -noappend -quiet -no-progress -wildcards -e 'proc/*' 'sys/*' 'dev/*' 'run/*'
cat > "$iso/boot/grub/grub.cfg" <<G
set timeout=5
set default=0
insmod all_video
menuentry "Install Kuraboshi $version" {
	linux /boot/vmlinuz boot=kura quiet
	initrd /boot/initrd
}
menuentry "Install Kuraboshi (simple graphics, if the screen stays black)" {
	linux /boot/vmlinuz boot=kura nomodeset
	initrd /boot/initrd
}
G
out=$work/release/kuraboshi-$version-installer.iso
rm -f "$out"
grub-mkrescue -o "$out" "$iso" -- -volid KURABOSHI 2>&1 | tail -2
(cd "$work/release" && sha256sum "$(basename "$out")" | tee "$(basename "$out").sha256")
ls -la "$out"

# The apps for Linux and Mac
"$code/desktop/build-linux.sh" "$work/release"
"$code/desktop/build-mac.py" "$work/release"
