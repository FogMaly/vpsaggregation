#!/usr/bin/env bash
set -euo pipefail

mode=${1:-check}
case "$mode" in check|apply) ;; *) exit 2 ;; esac
test "$(id -u)" = 0
test "$(systemctl is-active fognas-provider.service)" = active
test "$(systemctl is-active fognas-provider-tls.service)" = active

device=$(ip -4 route get 1.1.1.1 | awk '{for (i=1;i<NF;i++) if ($i=="dev") {print $(i+1); exit}}')
test -n "$device"
keys=(net.ipv4.tcp_congestion_control net.core.default_qdisc net.ipv4.tcp_slow_start_after_idle)
values=(bbr fq 0)
printf 'device=%s\n' "$device"
sysctl "${keys[@]}"
tc qdisc show dev "$device"
if [ "$mode" = check ]; then
    exit 0
fi

cfg=/etc/sysctl.d/99-z-fognas-provider-tcp.conf
module=/etc/modules-load.d/fognas-provider-bbr.conf
if [ -e "$cfg" ] || [ -e "$module" ]; then
    for i in "${!keys[@]}"; do test "$(sysctl -n "${keys[i]}")" = "${values[i]}"; done
    tc qdisc show dev "$device" | awk '$2=="fq" {found=1} END {exit !found}'
    printf 'existing configuration verified\n'
    exit 0
fi
if ! sysctl -n net.ipv4.tcp_available_congestion_control | tr ' ' '\n' | grep -qx bbr; then
    modprobe tcp_bbr
fi
modprobe sch_fq
sysctl -n net.ipv4.tcp_available_congestion_control | tr ' ' '\n' | grep -qx bbr

qdiscs=$(tc qdisc show dev "$device")
root=$(awk '$4=="root" {print $2}' <<<"$qdiscs")
root_handle=$(awk '$4=="root" {print $3}' <<<"$qdiscs")
changes=()
case "$root" in
    mq)
        if awk '$4=="parent" && $2!="fq_codel" && $2!="fq_pie" && $2!="fq" {bad=1} END {exit !bad}' <<<"$qdiscs"; then
            echo 'custom mq child queue detected' >&2; exit 1
        fi
        mapfile -t changes < <(awk '($2=="fq_codel" || $2=="fq_pie") && $4=="parent" {print $5}' <<<"$qdiscs")
        ;;
    fq_codel|fq_pie) changes=(root) ;;
    fq) ;;
    *) printf 'unsupported active qdisc %s\n' "$root" >&2; exit 1 ;;
esac
declare -A original_kind
for item in "${changes[@]}"; do
    line=$(awk -v p="$item" '($4=="root" && p=="root") || ($4=="parent" && $5==p) {print; exit}' <<<"$qdiscs")
    original_kind[$item]=$(awk '{print $2}' <<<"$line")
    case "${original_kind[$item]}" in
        fq_codel) [[ "$line" =~ limit\ 10240p\ flows\ 1024\ .*target\ 5(\.0+)?ms\ interval\ 100(\.0+)?ms\  ]] ;;
        fq_pie) [[ "$line" =~ limit\ 10240p\ flows\ 1024\ target\ 15(\.0+)?ms\ tupdate\ (15|16)(\.0+)?ms\ alpha\ 2\ beta\ 20\  ]] ;;
    esac || { echo 'custom fair-queue parameters detected' >&2; exit 1; }
done

umask 077
backup=$(mktemp -d /var/backups/fognas-provider-tcp.XXXXXXXX)
sysctl "${keys[@]}" > "$backup/sysctl.before"
printf '%s\n' "$qdiscs" > "$backup/qdisc.before"
printf '%s\n' "$device" > "$backup/interface"
printf '%s\n' "${changes[@]}" > "$backup/changed-queues"
replaced_mq=0
restore() {
    rc=$?
    trap - EXIT
    if [ "$rc" -ne 0 ]; then
        sysctl -p "$backup/sysctl.before" >&2 || true
        if [ "$replaced_mq" = 1 ]; then
            tc qdisc del dev "$device" root || true
        elif [ "$root" != mq ] || [ "$root_handle" != '0:' ]; then
          for item in "${changes[@]}"; do
            if [ "$item" = root ]; then tc qdisc replace dev "$device" root "${original_kind[$item]}" || true
            else tc qdisc replace dev "$device" parent "$item" "${original_kind[$item]}" || true; fi
          done
        fi
        rm -f -- "$cfg" "$module"
        printf 'rollback baseline=%s\n' "$backup" >&2
    fi
    exit "$rc"
}
trap restore EXIT
if [ "$root" = mq ] && [ "$root_handle" = '0:' ] && [ "${#changes[@]}" -gt 0 ]; then
    # The kernel's implicit 0: mq root cannot be targeted by tc for child replacement.
    tc qdisc replace dev "$device" root handle 1: mq
    replaced_mq=1
fi
for item in "${changes[@]}"; do
    if [ "$item" = root ]; then tc qdisc replace dev "$device" root fq
    elif [ "$replaced_mq" = 1 ]; then tc qdisc replace dev "$device" parent "1$item" fq
    else tc qdisc replace dev "$device" parent "$item" fq; fi
done
for i in "${!keys[@]}"; do printf '%s = %s\n' "${keys[i]}" "${values[i]}"; done > "$cfg"
for mod in tcp_bbr sch_fq; do
    if [ -d "/sys/module/$mod" ] && modinfo "$mod" >/dev/null 2>&1; then printf '%s\n' "$mod"; fi
done > "$module"
chmod 0644 "$cfg" "$module"
sysctl -p "$cfg"
tc qdisc show dev "$device" | awk '$2=="fq" {found=1} END {exit !found}'
systemctl is-active fognas-provider.service fognas-provider-tls.service
printf 'backup=%s\n' "$backup"
