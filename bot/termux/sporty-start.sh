#!/data/data/com.termux/files/usr/bin/sh
# Starts the dashboard (inside Debian) and the notifier in the background.
# Needs the repo cloned at ~/sportyBot (or run with APP=/other/folder). On every start the code is copied into
# /root/SportyBotNwab-main inside Debian; your login, settings and logs live there, so git never touches them.
APP="${APP:-$HOME/sportyBot}"
[ -f "$APP/dashboard.py" ] || { echo "Can't find $APP/dashboard.py. Clone the repo there first."; exit 1; }
termux-wake-lock
cd "$HOME"
IP=$(cat "$HOME/.sporty-phone" 2>/dev/null)   # set by termux/phone.sh
HOSTS_ADD=${IP:+$IP:8765}
# a frozen dashboard would otherwise count as running (never restarted during a bot run)
if pgrep -f dashboard.py >/dev/null && ! pgrep -f bot.py >/dev/null && ! curl -s -m 15 -o /dev/null http://127.0.0.1:8765/; then
  echo "dashboard not answering: restarting it"; pkill -f dashboard.py; sleep 2
fi
if pgrep -f dashboard.py >/dev/null; then
  echo "dashboard already running"
else
  nohup proot-distro login debian --bind /data/data/com.termux/files/usr:/data/data/com.termux/files/usr --bind "$APP:/root/src" -- env DASH_HOSTS="$HOSTS_ADD" bash -c 'export BOT_SCALE=1 BOT_LOAD_MS=240000 BOT_ACTION_MS=15000 BOT_SLOW=6 BOT_LIGHT=1 DASH_FRAME_S=0.7 DASH_JPEG_Q=60; mkdir -p /root/SportyBotNwab-main && cp -f /root/src/*.py /root/src/index.html /root/src/config.default.json /root/SportyBotNwab-main/ && source /root/.venv/bin/activate && cd /root/SportyBotNwab-main && exec python dashboard.py' > "$HOME/dashboard.out" 2>&1 &
  echo "dashboard started"
fi
pkill -f notifier.py 2>/dev/null
command -v termux-notification >/dev/null && nohup python "$APP/termux/notifier.py" > "$HOME/notifier.out" 2>&1 &
echo "notifier started. Open http://127.0.0.1:8765"
if [ -n "$IP" ]; then
  pkill -f TCP-LISTEN:8765 2>/dev/null
  nohup socat "TCP-LISTEN:8765,bind=$IP,fork,reuseaddr" TCP:127.0.0.1:8765 > "$HOME/phone.out" 2>&1 &
  sleep 1
  if pgrep -f TCP-LISTEN:8765 >/dev/null; then echo "Other phone: http://$IP:8765"
  else echo "Phone view failed. Turn Tailscale on, then run this again. Details: ~/phone.out"; fi
fi
