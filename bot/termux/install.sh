#!/data/data/com.termux/files/usr/bin/sh
# One-command SportyBot setup. Safe to run again if it stops halfway.
# Use: unzip the bot into ~/sportyBot, then: sh ~/sportyBot/termux/install.sh
set -e
APP=$(cd "$(dirname "$0")/.." && pwd)
KEEP="-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"

retry() {
  n=1
  until "$@" </dev/null; do
    if [ "$n" -ge 5 ]; then
      echo "FAILED: $*"
      echo "Check your internet (or run termux-change-repo), then run this script again."
      exit 1
    fi
    n=$((n+1)); echo "Retrying ($n of 5)..."; sleep 5
  done
}

[ -f "$APP/dashboard.py" ] || { echo "dashboard.py not found in $APP"; exit 1; }
[ "$APP" = "$HOME/sportyBot" ] || { echo "Put the bot in ~/sportyBot first (found it in $APP)"; exit 1; }
termux-wake-lock || true

echo "== 1/3 Termux packages"
retry pkg update -y
retry apt-get upgrade -y $KEEP
retry apt-get install -y $KEEP python procps curl socat proot-distro tur-repo x11-repo
retry pkg update -y
retry apt-get install -y $KEEP chromium

echo "== 2/3 Debian and Playwright"
proot-distro login debian -- true >/dev/null 2>&1 </dev/null || retry proot-distro install debian

proot-distro login debian --bind "$PREFIX:$PREFIX" -- bash -e <<'DEBIAN'
export DEBIAN_FRONTEND=noninteractive
apt update </dev/null
apt install -y python3 python3-venv python3-pip </dev/null
python3 -m venv /root/.venv </dev/null
/root/.venv/bin/pip install --resume-retries 20 --timeout 120 playwright </dev/null
CH=$(/root/.venv/bin/python -c "from playwright.sync_api import sync_playwright as s; p=s().start(); print(p.chromium.executable_path); p.stop()" </dev/null)
mkdir -p "$(dirname "$CH")"
printf '#!/bin/sh\nexec /data/data/com.termux/files/usr/bin/chromium-browser --no-sandbox --disable-gpu "$@"\n' > "$CH"
chmod +x "$CH"
/root/.venv/bin/python -c "from playwright.sync_api import sync_playwright as s; p=s().start(); b=p.chromium.launch(headless=False, args=['--headless=new']); b.new_page(); b.close(); p.stop(); print('Browser test passed')" </dev/null
DEBIAN

echo "== 3/3 Starting"
sh "$APP/termux/shortcuts.sh"
sh "$APP/termux/sporty-start.sh"
echo "Open http://127.0.0.1:8765 and check that Dry run is ON before anything else."
