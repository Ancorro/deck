#!/usr/bin/env bash
set -euo pipefail
OUT="$(realpath -m "${1:-$(dirname "$0")/../msys}")"
PKGS="msys2-runtime bash tmux coreutils grep sed gawk findutils less which ncurses diffutils"

pacman -S --noconfirm --needed $PKGS >/dev/null
rm -rf "$OUT"
mkdir -p "$OUT/usr/bin" "$OUT/etc" "$OUT/tmp"
touch "$OUT/tmp/keep"

exes=$(pacman -Ql $PKGS | awk '$2 ~ /^\/usr\/bin\/[^\/]+\.exe$/ {print $2}' | sort -u)
cp $exes "$OUT/usr/bin/"
install -D -t "$OUT/usr/libexec" /usr/libexec/getprocaddr64.exe
while :; do
  new=$(cd "$OUT/usr/bin" && ls | grep -E '\.(exe|dll)$' | sed 's|^|/usr/bin/|' | xargs ldd |
    awk '$1 ~ /^msys-.*\.dll$/ {print $1}' | sort -u | while read -r d; do [ -e "$OUT/usr/bin/$d" ] || echo "$d"; done)
  [ -n "$new" ] || break
  for d in $new; do cp "/usr/bin/$d" "$OUT/usr/bin/"; done
done

for t in xterm-256color xterm tmux-256color tmux screen-256color screen; do
  f=$(find /usr/share/terminfo -name "$t" -type f | head -1)
  install -D "$f" "$OUT${f}"
done

printf '%s\n' 'none / cygdrive binary,posix=0,noacl,user 0 0' 'none /tmp usertemp binary,posix=0,noacl 0 0' > "$OUT/etc/fstab"
cp /etc/nsswitch.conf "$OUT/etc/"
cat > "$OUT/etc/profile" <<'EOF'
export PATH="/usr/bin:$PATH"
PS1='\[\e[32m\]\u@\h \[\e[33m\]\w\[\e[0m\]\n\$ '
EOF
echo "kit: $OUT ($(du -sh "$OUT" | cut -f1), $(find "$OUT" -type f | wc -l) files)"
