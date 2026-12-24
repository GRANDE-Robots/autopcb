#!/bin/bash
out=$1; mkdir -p "$out"; log="$out/walk.txt"
say() { echo "$(date +%H:%M:%S) $*" | tee -a "$log"; }
shot() { screencapture -x "$out/walk-$1.png"; }
press() {
  say "click $1: $(osascript - "$1" 2>&1 <<'A'
on run argv
  set wanted to item 1 of argv
  tell application "System Events" to tell process "AutoPCB"
    set frontmost to true
    repeat with e in (entire contents of window 1)
      try
        if (name of e is wanted) or (title of e is wanted) or (description of e is wanted) then
          set p to position of e
          set s to size of e
          return ((item 1 of p) + (item 1 of s) div 2 as text) & "," & ((item 2 of p) + (item 2 of s) div 2 as text) & " enabled=" & (enabled of e as text) & " role=" & (role of e)
        end if
      end try
    end repeat
  end tell
  return "MISSING"
end run
A
)"
  at=$(tail -1 "$log" | grep -oE '[0-9]+,[0-9]+' | tail -1)
  [ -n "$at" ] && cliclick "c:$at"
}
keys() { osascript -e "tell application \"System Events\" to keystroke \"$1\"" 2>&1 | tee -a "$log"; }
enter() { osascript -e 'tell application "System Events" to key code 36' 2>&1 | tee -a "$log"; }
brew install cliclick >/dev/null 2>&1
open /Applications/AutoPCB.app; sleep 15
osascript -e 'tell application "System Events" to tell process "AutoPCB" to get {role, name, title, description} of entire contents of window 1' 2>&1 | head -c 6000 | tee -a "$log"
read -r w h <<<"$(python3 -c "import struct,subprocess;subprocess.run(['screencapture','-x','/tmp/s.png']);d=open('/tmp/s.png','rb').read(24);print(*struct.unpack('>II',d[16:24]))")"
say "screen $w x $h"; cliclick "c:$((w/2)),$((h/2))"; sleep 1
keys "Temperature sensor with an I2C header, 3.3 V, 2 layers"; sleep 1
press "Propose design"; sleep 20; shot 1
press "Approve and create KiCad project"; sleep 3; shot 2
keys "Walk"; enter; sleep 90; shot 3
press "Preview routing"; sleep 8; shot 4; sleep 150; shot 5
press "Apply preview"; sleep 3; shot 6; enter; sleep 60; shot 7
press "Verify"; sleep 1; press "Run independent verification"; sleep 60; shot 8
press "Export"; sleep 1; press "Export draft package"; sleep 90; shot 9
find "$HOME/Library/Application Support/AutoPCB" "$HOME/AutoPCB" "$HOME/.local/share/autopcb" -type f 2>/dev/null | head -60 >> "$log"
pkill -TERM -f "Resources/AutoPCB/AutoPCB desktop"; true
