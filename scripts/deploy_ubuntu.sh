#!/usr/bin/env bash
# Cài gpt_signup_hybrid lên Ubuntu 24.04 (chạy bằng root). Idempotent; KHÔNG ghi đè data.db/.env đã có.
#
#   bash deploy_ubuntu.sh app      # code + venv Python 3.13 (uv) + SDK + browser + migrate
#   bash deploy_ubuntu.sh systemd  # unit Xvfb + Multilogin agent + web
#   bash deploy_ubuntu.sh nginx    # vhost $DOMAIN + basic auth + certbot
#
# Đầu vào ở $SRC: app.tar (git archive), mlsdk.tar, gmail94.tar, data.db, env.
set -euo pipefail

SRC="${SRC:-/root/gsh_deploy}"
BASE="${BASE:-/opt/gpt-signup-hybrid}"
APP="$BASE/gpt_signup_hybrid"          # tên thư mục = tên package (PYTHONPATH=$BASE)
SDK="$BASE/sdk"
SVC_USER="gsh"
PORT="${PORT:-8083}"
DOMAIN="${DOMAIN:-gpt.chinnstd.tech}"
UV_PY_DIR="/opt/uv-python"
PW_BROWSERS="$BASE/.cache/ms-playwright"

log() { echo "[deploy] $*"; }

phase_app() {
  log "apt packages"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q xvfb xauth nodejs curl ca-certificates >/dev/null

  id "$SVC_USER" >/dev/null 2>&1 || useradd --system --home-dir "$BASE" --shell /usr/sbin/nologin "$SVC_USER"
  install -d -o "$SVC_USER" -g "$SVC_USER" -m 750 "$BASE" "$APP" "$SDK"

  log "code + SDK"
  tar -xf "$SRC/app.tar" -C "$APP"
  rm -rf "$SDK/MultiloginSDK" "$SDK/Gmail94"
  tar -xf "$SRC/mlsdk.tar" -C "$SDK"
  tar -xf "$SRC/gmail94.tar" -C "$SDK"

  install -d -m 750 "$APP/runtime"
  for d in profiles/template profiles/camoufox_template sessions outlook_state outlook_pool har_hybrid; do
    install -d -m 750 "$APP/runtime/$d"
  done
  chown -R "$SVC_USER:$SVC_USER" "$APP/runtime"  # install -d tạo thư mục cha bằng root
  if [ ! -f "$APP/runtime/data.db" ]; then install -m 600 "$SRC/data.db" "$APP/runtime/data.db"; log "data.db copied"; else log "data.db exists, keep"; fi
  if [ ! -f "$APP/.env" ]; then install -m 600 "$SRC/env" "$APP/.env"; log ".env copied"; else log ".env exists, keep"; fi

  if ! command -v uv >/dev/null 2>&1; then
    log "install uv"
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh >/dev/null
  fi
  export UV_PYTHON_INSTALL_DIR="$UV_PY_DIR"
  uv python install 3.13 >/dev/null
  if [ ! -x "$APP/.venv/bin/python" ]; then uv venv --python 3.13 "$APP/.venv" >/dev/null; fi
  PY="$APP/.venv/bin/python"

  log "pip install"
  grep -ivE '^(pyobjc-core|pyobjc-framework-Cocoa)==' "$APP/requirements.txt" > "$APP/requirements.linux.txt"
  uv pip install -q --python "$PY" -r "$APP/requirements.linux.txt"
  uv pip install -q --python "$PY" "$SDK/MultiloginSDK" "$SDK/Gmail94"
  "$PY" "$APP/scripts/check_multilogin_sdk.py"
  "$PY" "$APP/scripts/check_gmail94_sdk.py"

  log "browser deps"
  "$APP/.venv/bin/playwright" install-deps firefox >/dev/null
  chown -R "$SVC_USER:$SVC_USER" "$BASE"
  runuser -u "$SVC_USER" -- env HOME="$BASE" PLAYWRIGHT_BROWSERS_PATH="$PW_BROWSERS" "$APP/.venv/bin/playwright" install firefox >/dev/null
  runuser -u "$SVC_USER" -- env HOME="$BASE" PLAYWRIGHT_BROWSERS_PATH="$PW_BROWSERS" "$PY" -m camoufox fetch >/dev/null

  log "migrate"
  runuser -u "$SVC_USER" -- env HOME="$BASE" PYTHONPATH="$BASE" sh -c "cd '$APP' && '$PY' -m gpt_signup_hybrid migrate"
  chmod 600 "$APP/runtime/data.db" "$APP/.env"
  log "app OK"
}

phase_systemd() {
  cat > /etc/systemd/system/mlx-xvfb.service <<EOF
[Unit]
Description=Xvfb :99 cho Multilogin agent
After=network.target

[Service]
ExecStart=/usr/bin/Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp
Restart=always

[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/mlx-agent.service <<EOF
[Unit]
Description=Multilogin agent (launcher.mlx.yt:45001)
Requires=mlx-xvfb.service
After=mlx-xvfb.service network-online.target

[Service]
User=root
Environment=DISPLAY=:99
Environment=HOME=/root
ExecStart=/opt/mlx/agent.bin
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
  cat > /etc/systemd/system/gsh-web.service <<EOF
[Unit]
Description=gpt_signup_hybrid web UI (127.0.0.1:$PORT)
Wants=mlx-agent.service
After=network-online.target mlx-agent.service

[Service]
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$APP
Environment=HOME=$BASE
Environment=PYTHONPATH=$BASE
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONUTF8=1
Environment=PLAYWRIGHT_BROWSERS_PATH=$PW_BROWSERS
ExecStartPre=$APP/.venv/bin/python -m gpt_signup_hybrid migrate
ExecStart=/usr/bin/xvfb-run -a $APP/.venv/bin/python -m gpt_signup_hybrid web --host 127.0.0.1 --port $PORT
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  log "systemd units written"
}

phase_nginx() {
  local htpasswd=/etc/nginx/gsh.htpasswd
  if [ ! -f "$htpasswd" ]; then
    local pass; pass="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
    printf 'admin:%s\n' "$(openssl passwd -apr1 "$pass")" > "$htpasswd"
    chown root:www-data "$htpasswd"; chmod 640 "$htpasswd"
    echo "BASIC_AUTH user=admin password=$pass"
  else
    log "htpasswd exists, keep"
  fi
  cat > /etc/nginx/sites-available/gpt-signup-hybrid <<EOF
# Không ghi query string (?token=...) vào access log.
log_format gsh_noargs '\$remote_addr - \$remote_user [\$time_local] "\$request_method \$uri" \$status \$body_bytes_sent';

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;

    access_log /var/log/nginx/gsh.access.log gsh_noargs;
    error_log  /var/log/nginx/gsh.error.log;

    location /.well-known/acme-challenge/ {
        auth_basic off;
        root /var/www/html;
    }

    location / {
        auth_basic "gpt_signup_hybrid";
        auth_basic_user_file $htpasswd;
        client_max_body_size 50m;
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
    }
}
EOF
  ln -sf /etc/nginx/sites-available/gpt-signup-hybrid /etc/nginx/sites-enabled/gpt-signup-hybrid
  nginx -t
  systemctl reload nginx
  log "nginx vhost OK (http). Chạy certbot riêng."
}

case "${1:-}" in
  app) phase_app ;;
  systemd) phase_systemd ;;
  nginx) phase_nginx ;;
  *) echo "usage: $0 app|systemd|nginx" >&2; exit 2 ;;
esac
