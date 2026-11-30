#!/bin/bash
# Runs as root (mt4-power.service) when the touch screen asks to restart or shut down.
# The request is one word; anything else is ignored.
REQ=/run/mt4-monitor/power
[ -f "$REQ" ] && [ ! -L "$REQ" ] || { rm -f "$REQ"; exit 0; }
WORD="$(head -c 16 "$REQ" | tr -cd 'a-z')"
rm -f "$REQ"
case "$WORD" in
  poweroff) logger -t mt4-power "shut down from the touch screen"; systemctl poweroff ;;
  reboot)   logger -t mt4-power "restart from the touch screen";   systemctl reboot ;;
  *)        logger -t mt4-power "ignored an unknown request" ;;
esac
