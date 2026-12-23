#!/data/data/com.termux/files/usr/bin/sh
# Behind the home screen buttons: tap.sh start | stop | restart
D=$(dirname "$0")
say() { echo "$1"; timeout 10 termux-notification --id 8 --title SportyBot --content "$1" >/dev/null 2>&1; }
case "$1" in
  stop|restart)
    if pgrep -f bot.py >/dev/null; then say "A bot run is active. Press Stop in the dashboard first."; exit 1; fi
    sh "$D/sporty-stop.sh" ;;
  start) ;;
  *) echo "Use: tap.sh start|stop|restart"; exit 1 ;;
esac
if [ "$1" = stop ]; then say "Stopped"; exit 0; fi
say "Starting, please wait..."
sh "$D/sporty-start.sh"
n=0
until curl -s -m 5 -o /dev/null http://127.0.0.1:8765/; do
  n=$((n+1))
  if [ "$n" -ge 40 ]; then say "Did not start. In Termux run: tail -20 ~/dashboard.out"; exit 1; fi
  sleep 3
done
say "Running. Open http://127.0.0.1:8765"
