#!/data/data/com.termux/files/usr/bin/sh
# Creates the home screen buttons (Termux:Widget) and start-after-reboot (Termux:Boot).
# Each does nothing until that app is installed. Safe to run again.
APP=$(cd "$(dirname "$0")/.." && pwd)
T="$HOME/.shortcuts/tasks"
mkdir -p "$T" "$HOME/.termux/boot"
chmod 700 "$HOME/.shortcuts" "$T"
for a in Start Stop Restart; do
  word=$(echo "$a" | tr A-Z a-z)
  printf '#!/data/data/com.termux/files/usr/bin/sh\nsh "%s/termux/tap.sh" %s\n' "$APP" "$word" > "$T/$a SportyBot"
  chmod 700 "$T/$a SportyBot"
done
# the wait gives the network (and Tailscale) time to connect
printf '#!/data/data/com.termux/files/usr/bin/sh\ntermux-wake-lock\nsleep 60\nsh "%s/termux/tap.sh" start\n' "$APP" > "$HOME/.termux/boot/sporty-start"
chmod 700 "$HOME/.termux/boot/sporty-start"
echo "Buttons and start-after-reboot are ready."
