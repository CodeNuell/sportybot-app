#!/data/data/com.termux/files/usr/bin/sh
# Stops everything. Press Stop in the dashboard first if a bot run is active.
pkill -f TCP-LISTEN:8765
pkill -f notifier.py
pkill -f bot.py
pkill -f dashboard.py
pkill -f chromium-browser
timeout 5 termux-notification-remove 1
timeout 5 termux-wake-unlock
echo "stopped"
