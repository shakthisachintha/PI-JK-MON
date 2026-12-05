#!/usr/bin/env bash
# Put the dashboard on your private Tailscale network, so it works away from home without opening the router.
# Run on the Pi after deploying (safe to run again):
#
#   sudo ./deploy/tailscale.sh [port]        port of the Ray Vault service, default 8080
#
# It installs Tailscale if needed, asks you to log in once (it prints a link), and serves the dashboard at
# https://<pi-name>.<your-tailnet>.ts.net through `tailscale serve`. Only devices logged in to your Tailscale
# account can reach that address. It never uses Tailscale Funnel (which would make it public).
set -euo pipefail

PORT="${1:-8080}"
[[ $EUID -eq 0 ]] || exec sudo "$0" "$@"

if ! command -v tailscale >/dev/null; then
  echo "==> installing Tailscale from its official package repository"
  curl -fsSL https://tailscale.com/install.sh | sh
fi
systemctl enable --now tailscaled

if ! tailscale status >/dev/null 2>&1; then
  echo "==> log in: open the link below and sign in with your Tailscale account"
  tailscale up
fi

if tailscale serve status --json 2>/dev/null | grep -q '"AllowFunnel"'; then
  echo "!! Tailscale Funnel is on: the dashboard may be reachable from the public internet."
  echo "   Turn it off with: sudo tailscale funnel reset"
fi

echo "==> serving the dashboard on your tailnet (HTTPS)"
echo "   If this asks you to enable HTTPS certificates, open the link, enable them, and run this script again."
tailscale serve --bg "http://127.0.0.1:$PORT"

name="$(tailscale status --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
ip="$(tailscale ip -4 2>/dev/null | head -1)"
cat <<EOF

Done. On any device logged in to your Tailscale account:
  https://$name
  (or http://$ip:$PORT)

Next:
  - iPhone/Mac: install Tailscale and sign in with the same account. In the iPhone app, turn on
    VPN On Demand so it connects by itself when you leave home Wi-Fi.
  - Widgets: set the remote URL to https://$name (see the README, "Remote access").
  - In the Tailscale admin console: disable key expiry for this Pi, and turn on two-factor login for the account.
EOF
