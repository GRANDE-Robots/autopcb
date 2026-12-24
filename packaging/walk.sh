#!/bin/bash
out=$1; mkdir -p "$out"; log="$out/walk.txt"
say() { echo "$(date +%H:%M:%S) $*" | tee -a "$log"; }
shot() { screencapture -x "$out/walk-$1.png"; }
tell() { osascript -e "tell application \"System Events\" to tell process \"AutoPCB\" to $1" 2>&1; }
at() {
  read -r x y w h <<<"$(tell 'get {position, size} of window 1' | tr ',' ' ')"
  say "window $x $y $w $h: click $1 at $2 $3"
  [[ $1 == *-tab ]] && dx=$((w / 2 + $2 - 640)) || dx=$(($2 * w / 1280))
  cliclick "c:$((x + dx)),$((y + ($3 > 0 ? $3 : h + $3)))"
}
keys() { osascript -e "tell application \"System Events\" to keystroke \"$1\"" 2>&1 | tee -a "$log"; }
enter() { osascript -e 'tell application "System Events" to key code 36' 2>&1 | tee -a "$log"; }
brew install cliclick >/dev/null 2>&1
open /Applications/AutoPCB.app; sleep 15
for what in 'get entire contents of window 1' 'get {role, title, description} of UI elements of window 1' \
  'get {role, title, description} of UI elements of UI element 1 of window 1' \
  'get {role, title, description} of UI elements of UI elements of UI element 1 of window 1'; do
  say "$what: $(tell "$what" | head -c 3000)"
done
at text 640 400; sleep 1
keys "Temperature sensor with an I2C header, 3.3 V, 2 layers"; sleep 1
at propose 938 -85; sleep 20; shot 1
at approve 640 -85; sleep 3; shot 2
keys "Walk"; enter
for i in 1 2 3 4 5 6 7 8; do
  sleep 2; say "$(ps -axo pid,ppid,state,etime,time,%cpu,rss,command | grep -iE 'kicad|autopcb|syspolicy|tccd|xprotect' | grep -v grep | cut -c1-170)"
  pid=$(pgrep -f 'kicad-cli|import pcbnew' | head -1)
  [[ $i == 3 && $pid ]] && sudo sample "$pid" 2 -file "$out/sample.txt" >/dev/null 2>&1
done
say "$(uptime; vm_stat | head -8)"; sleep 90; shot 3
log show --last 4m --style compact --predicate 'process == "syspolicyd" OR process == "tccd" OR process == "kicad-cli"' 2>/dev/null | tail -400 > "$out/system-log.txt"
at preview 745 185; sleep 8; shot 4; sleep 150; shot 5
at apply 1097 185; sleep 3; shot 6
for w in 1 2; do say "yes in window $w: $(tell "click button \"Yes\" of window $w")"; done
sleep 60; shot 7
at verify-tab 725 105; sleep 1; at verify 640 185; sleep 60; shot 8
at export-tab 793 105; sleep 1; at draft 640 185; sleep 90; shot 9
find "$HOME/Library/Application Support/AutoPCB" -type f | head -60 >> "$log"
pkill -TERM -f "Resources/AutoPCB/AutoPCB desktop"; true
