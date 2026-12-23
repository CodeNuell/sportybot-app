# SportyBot on Android

Needs Android 7+, a 64-bit (aarch64) device, about 4 GB free storage and stable internet.
Allow 30 to 60 minutes, mostly downloading. Keep the device charging.

## Install
1. Install F-Droid from https://f-droid.org, then **Termux** and **Termux:API** from it (not the Play Store).
2. Open Termux:API once and allow notifications.
3. Put `sportyBot.zip` in Downloads.
4. In Termux, run `termux-setup-storage` and tap Allow.
5. Run this one line:

```
pkg install -y unzip && unzip -o ~/storage/downloads/sportyBot.zip -d ~/sportyBot && sh ~/sportyBot/termux/install.sh
```

If it stops, run the same line again.

6. Open http://127.0.0.1:8765, check that **Dry run is ON**, then sign in under Run, Account.

With Dry run off, the bot places real bets with real money. Check the betting site's rules on bots.

## Stop Android from closing it
- Battery: **Unrestricted** for Termux and Termux:API.
- Allow Termux:API notifications.
- Lock Termux in the recent apps screen and allow auto-start.
- Turn off power saving and scheduled airplane mode.
- Android 12+: Developer options, **Disable child process restrictions**.

## Buttons and reboot (optional)
- **Termux:Widget** (F-Droid): add its widget for Start, Stop and Restart.
- **Termux:Boot** (F-Droid): open it once. The dashboard starts about a minute after a reboot. Automated mode stays off.

## View from another phone (optional)
Install Tailscale on both devices with the same account. Then, with this device's Tailscale IP:

```
sh ~/sportyBot/termux/phone.sh 100.x.x.x
```

Open `http://100.x.x.x:8765` on the other phone. Turn off with `phone.sh off`.
Anyone on your Tailscale network can control the bot. For viewing after a reboot, turn on Always-on VPN for Tailscale.

## Update
Tap Stop, put the new `sportyBot.zip` in Downloads (delete the old one first), then run the install line again.
Your login, settings and logs are kept.

## Share with someone
```
sh ~/sportyBot/termux/share.sh
```
This saves a clean `sportyBot.zip` in Downloads, replacing one with the same name.

## If something goes wrong
- Dashboard does not open: `tail -20 ~/dashboard.out`
- No notifications: check Termux:API permission, then `tail -20 ~/notifier.out`
- Other phone cannot connect: turn Tailscale on, then run `phone.sh` again. Details in `~/phone.out`
