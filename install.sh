#!/usr/bin/env bash
set -euo pipefail
if (( EUID == 0 )); then
  echo "Запускайте установку без sudo" >&2
  exit 1
fi
cd "$(dirname "$0")"
umask 077
base="$HOME/.local/share/share-l"
bin="$HOME/.local/bin/share-l"
mkdir -p "$base" "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.config/systemd/user"
release="$(mktemp -d "$base/release.XXXXXXXX")"
python3 -m pip install --disable-pip-version-check --no-index --no-build-isolation --no-deps --target "$release" .
cat > "$bin" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 -I -c 'import sys; sys.path.insert(0,sys.argv.pop(1)); from share_l.main import main; main()' "$HOME/.local/share/share-l/current" "$@"
EOF
chmod 700 "$bin"
ln -s "$release" "$release.next"
mv -Tf "$release.next" "$base/current"
cat > "$HOME/.local/share/applications/share-l.desktop" <<EOF
[Desktop Entry]
Name=Share-L
Exec="$bin"
Icon=applets-screenshooter
Terminal=false
Type=Application
Categories=Utility;Graphics;
EOF
cat > "$HOME/.config/systemd/user/share-l.service" <<'EOF'
[Unit]
Description=Share-L
After=graphical-session.target
[Service]
ExecStart="%h/.local/bin/share-l" --daemon
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
UMask=0077
[Install]
WantedBy=graphical-session.target
EOF
echo "Установлено в $bin. Для автозапуска выполните systemctl --user daemon-reload и systemctl --user enable --now share-l.service"
