#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "BKU FAIL line $LINENO $BASH_COMMAND"' ERR
export LC_ALL=C TERM=dumb
source /etc/os-release
version=$(uname -r)
printf '\n'
echo "BKU BOOT $ID $version $(uname -m)"
test "$ID" = arch
test "$version" = 7.3.11-arch1-2
test "$(cat /proc/1/comm)" = systemd
systemctl is-active --quiet multi-user.target
systemctl is-active --quiet systemd-udevd.service
systemctl is-active --quiet systemd-journald.service
test "$(findmnt -rn -o FSTYPE /)" = ext4
test "$(findmnt -rn -o SOURCE /)" = /dev/vda
test "$(cat /sys/module/module/parameters/sig_enforce)" = Y
pacman --config <(printf '[options]\n') -Q bash pacman kmod systemd | cat
printf '\n'
echo 'BKU PASS systemd multi-user target on virtio ext4'
test -s "/usr/lib/modules/$version/modules.dep.bin"
test "$(wc -l <"/usr/lib/modules/$version/modules.dep")" -eq 6575
modprobe cordic
test -d /sys/module/cordic
modprobe -r cordic
test ! -d /sys/module/cordic
echo 'BKU PASS signed module via kmod'
test "$(stat -fc %T /sys/fs/cgroup)" = cgroup2fs
systemd-run --quiet --wait --pipe --collect --unit=bk-subject --property=User=nobody \
    --property=NoNewPrivileges=yes --property=MemoryMax=128M --property=PrivateTmp=yes \
    --property=CPUQuota=50% /usr/bin/bash -ec '
        test "$(id -u)" -gt 0
        grep -q bk-subject.service /proc/self/cgroup
        test "$(cat /sys/fs/cgroup/system.slice/bk-subject.service/memory.max)" -eq 134217728
        echo content >/tmp/inside
        test "$(cat /tmp/inside)" = content
    '
test ! -e /tmp/inside
echo 'BKU PASS cgroup v2 and private mount namespace'
ip netns add bkguest
ip link add vp0 type veth peer name vp1
ip link set vp1 netns bkguest
ip addr add 192.0.2.1/30 dev vp0
ip link set vp0 up
ip -n bkguest addr add 192.0.2.2/30 dev vp1
ip -n bkguest link set vp1 up
ping -q -n -c 3 -i 0.1 -W 2 192.0.2.2
nft add table inet bktest
nft 'add chain inet bktest sender { type filter hook output priority filter; policy accept; }'
nft add rule inet bktest sender ip daddr 192.0.2.2 icmp type echo-request counter
ping -q -n -c 2 -i 0.1 -W 2 192.0.2.2
nft list chain inet bktest sender | grep 'counter packets 2 '
nft delete table inet bktest
ip link del vp0
ip netns del bkguest
echo 'BKU PASS network namespaces veth and nftables counters'
mkdir /var/tmp/loop
truncate -s 32M /var/tmp/loop.ext4
mkfs.ext4 -q -F /var/tmp/loop.ext4
mount -o loop /var/tmp/loop.ext4 /var/tmp/loop
cd /var/tmp/loop
tar -C /etc -cf - os-release passwd group | zstd -q -o test.zst
sha256sum test.zst >/run/bk-hash
sync
cd /
umount /var/tmp/loop
mount -o loop,ro /var/tmp/loop.ext4 /var/tmp/loop
cd /var/tmp/loop
sha256sum -c /run/bk-hash
zstd -dc test.zst | tar -tf - | grep '^passwd$'
cd /
umount /var/tmp/loop
echo 'BKU PASS loop mount and compressed archive readback'
suite=/usr/local/lib/bloodkernel
if [[ -d "$suite" ]]; then
    (cd "$suite" && sha256sum -c --quiet checksums)
    while read -r name; do
        work=$(mktemp -d /var/tmp/bk-test.XXXXXXXX)
        printf '\nBKT RUN %s\n' "$name"
        limit=55s
        if [[ $name == filesystems/epoll/epoll_wakeup_test ]]; then limit=180s; fi
        if (cd "$work" && timeout -k 5s "$limit" "$suite/$name") </dev/null; then
            status=0
        else
            status=$?
        fi
        printf '\nBKT RESULT %s %d\n' "$name" "$status"
    done < "$suite/programs"
fi
systemctl --failed --no-legend --no-pager
test "$(systemctl --failed --no-legend --no-pager | wc -l)" -eq 0
echo 'BKU PASS no failed system services'
echo 'BKU COMPLETE'
