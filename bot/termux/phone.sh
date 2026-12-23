#!/data/data/com.termux/files/usr/bin/sh
# View the dashboard from another phone over Tailscale.
# On:  sh ~/sportyBot/termux/phone.sh 100.x.x.x   (this device's Tailscale IP)
# Off: sh ~/sportyBot/termux/phone.sh off
IP="$1"
if pgrep -f bot.py >/dev/null; then echo "A bot run is active. Press Stop in the dashboard first."; exit 1; fi
if [ "$IP" = off ]; then
  rm -f "$HOME/.sporty-phone"
elif echo "$IP" | grep -qE '^100\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$'; then
  command -v socat >/dev/null || pkg install -y socat || exit 1
  echo "$IP" > "$HOME/.sporty-phone"
else
  echo "Give this device's Tailscale IP (starts with 100.), or: off"; exit 1
fi
D=$(dirname "$0")
sh "$D/sporty-stop.sh"
sh "$D/sporty-start.sh"
