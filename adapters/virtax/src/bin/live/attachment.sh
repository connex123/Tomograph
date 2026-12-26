#!/bin/sh
# Dedicated, quiescent inspector guest only. No hotplug or mount changes.
# name serial sectors mounts writes sectors-written ext4-magic-bytes
set -eu
export LC_ALL=C
stage=devices
trap 'printf "blocked %s\n" "$stage"; exit 0' EXIT
exec 2>/dev/null

decimal() {
    case "$1" in ''|*[!0-9]*) exit 1 ;; esac
    [ "${#1}" -le 20 ]
}

# Mountinfo field 3 is the device number, even for aliases and bind mounts.
# Include all partitions and refuse stacked devices with unknown consumers.
mounts() {
    members=
    for member in "$1" "$1"/vd*[0-9]; do
        [ -d "$member" ] || continue
        [ -d "$member/holders" ] || exit 1
        for holder in "$member"/holders/*; do
            [ ! -e "$holder" ] || exit 1
        done
        number=$(cat "$member/dev") || exit 1
        members="$members $number"
    done
    awk -v members="$members" '
        BEGIN { n=split(members,ids," "); for(i=1;i<=n;i++) dev[ids[i]]=1 }
        $3 in dev { count++ }
        END { if (!NR) exit 1; print count+0 }
    ' /proc/self/mountinfo
}

check_node() {
    [ -b "$2" ] && [ ! -L "$2" ] || exit 1
    number=$(cat "$1/dev") || exit 1
    major=${number%:*}
    minor=${number#*:}
    decimal "$major" && decimal "$minor" || exit 1
    [ "$(stat -c '%t:%T' "$2")" = "$(printf '%x:%x' "$major" "$minor")" ] || exit 1
}

set -- /sys/block/vd*
[ "$#" -eq 3 ] || exit 1
if [ -e /proc/swaps ]; then
    awk 'END { if (NR != 1) exit 1 }' /proc/swaps
fi
boot=
left=
right=
for disk in "$@"; do
    name=${disk##*/}
    case "$name" in vd[a-z]) ;; *) exit 1 ;; esac
    stage=identity
    check_node "$disk" "/dev/$name"
    serial=$(cat "$disk/serial")
    stage=mounts
    count=$(mounts "$disk")
    if [ "$serial" = boot ]; then
        [ -z "$boot" ] && [ "$count" -gt 0 ] || exit 1
        boot=$name
    else
        [ "$count" -eq 0 ] || exit 1
        stage=identity
        case "$serial" in
            left) left=$name ;;
            right) right=$name ;;
            *) exit 1 ;;
        esac
        stage=mounts
        # Attached fixtures are whole filesystems, never partitioned images.
        for partition in "$disk"/vd*[0-9]; do
            [ ! -e "$partition" ] || exit 1
        done
    fi
done
stage=identity
[ -n "$boot" ] && [ -n "$left" ] && [ -n "$right" ] || exit 1

rows=
for disk in "$@"; do
    name=${disk##*/}
    dev=/dev/$name
    serial=$(cat "$disk/serial")
    case "$serial:$name" in "boot:$boot"|"left:$left"|"right:$right") ;; *) exit 1 ;; esac
    stage=stats
    size=$(cat "$disk/size")
    read -r r rm rs rt writes wm sectors rest <"$disk/stat"
    decimal "$size" && decimal "$writes" && decimal "$sectors" || exit 1
    stage=identity
    check_node "$disk" "$dev"
    stage=mounts
    count=$(mounts "$disk")
    magic=-
    if [ "$name" = "$boot" ]; then
        [ "$count" -gt 0 ] || exit 1
    else
        [ "$count" -eq 0 ] && [ "$size" -ge 3 ] || exit 1
        stage=magic
        # ext4 s_magic is little-endian at 1024 + 56 bytes.
        magic=$(dd if="$dev" bs=2 skip=540 count=1 2>/dev/null | od -An -tx1 | tr -d '[:space:]')
        case "$magic" in [0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;; *) exit 1 ;; esac
    fi
    rows="$rows$name $serial $size $count $writes $sectors $magic
"
done
trap - EXIT
printf '%s' "$rows"
