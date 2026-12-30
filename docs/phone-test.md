# Test on a real phone

This test shows what an emulator cannot: a camera, a real Wi-Fi network, a firewall, and a phone in a hand. Allow about 15 minutes for the Android phone and 5 for the iPhone, after about 10 minutes of preparation on the computer. You need no knowledge of programming or of circuit boards.

Nobody has done this test yet, so these times are estimates. The words of AutoPCB below were read from the running server and page, or from the texts of the Android app. The words of the phone's own system differ between makers and versions.

You need:

- a computer with KiCad 10 and AutoPCB, [installed](../README.md#installation) from the same release as the Android app
- an Android phone with Android 8 or later
- if you have one, any iPhone. There is no AutoPCB app to install on an iPhone, so it opens the page in Safari.

Connect the computer and the phones to the same Wi-Fi, not a guest network. Turn off any VPN on all of them.

## Prepare the computer

1. Open KiCad. Choose File > Open Demo Project, open the folder `complex_hierarchy` and then `complex_hierarchy.kicad_pro`.
2. Choose File > Save As, go to your Documents folder, type `phonetest` and save. KiCad makes a folder `phonetest` there. The test changes only this copy.
3. Open the PCB Editor. Choose Edit > Global Deletions, tick only "Tracks & vias" and press OK. Save, and close KiCad. The board now has 87 open connections for AutoPCB to draw.
4. Open a terminal: PowerShell on Windows, Terminal on macOS and Linux. Make its window as tall as the screen, because the QR code is 27 lines high. Paste the line for your system and press Enter.

Windows:

```powershell
& "$env:LOCALAPPDATA\Programs\AutoPCB\AutoPCB.exe" --project "$([Environment]::GetFolderPath('MyDocuments'))\phonetest\phonetest.kicad_pro" serve --host 0.0.0.0
```

macOS:

```bash
/Applications/AutoPCB.app/Contents/Resources/AutoPCB/AutoPCB --project ~/Documents/phonetest/phonetest.kicad_pro serve --host 0.0.0.0
```

Linux:

```bash
autopcb --project ~/Documents/phonetest/phonetest.kicad_pro serve --host 0.0.0.0
```

You should see "AutoPCB is serving", a link that starts with `https://`, and a QR code. If the system asks whether AutoPCB may accept connections, allow it. Write down whether it asked. macOS may also ask whether Terminal may open files in your Documents folder; allow that too. Leave the window open until the end of the test. Do not show the link or the code to others: whoever has them can run jobs on this computer.

## Android phone

Open the file that ends in `.apk` from the release on the phone. Android asks you to allow the installation of apps from this source.

The run of step 5 takes 27 to 66 seconds on our test computer, so it can end during step 6. The page then shows its result instead of the changing words. Do steps 6 to 9 all the same.

If you return to the app while the computer is out of reach, "Cannot reach the computer" fills the whole screen, with the buttons "Retry" and "Pair again". Tap "Retry" when the connection is back. That is not a failure.

| Step | Do this | You should see |
| --- | --- | --- |
| 1 | Open AutoPCB, tap "Scan QR code", allow the camera, and point it at the code. | "Checking the computer…", then a page with "Projects" and "phonetest", and at its bottom "Board", "Jobs" and "Problems". If it says "Cannot reach the computer", see [below](#if-the-phone-cannot-reach-the-computer). |
| 2 | Look at the top and the bottom edge of the screen. | The clock and the battery sign are readable, and nothing of the page lies under them or under the buttons of the phone. |
| 3 | Tap "phonetest". Hold the phone in one hand. | The list of projects folds away. A green board without lines, and "Verify", "Preview routing" and "Export draft", all in reach of your thumb. |
| 4 | Tap the board, zoom with two fingers, turn the phone sideways and back, then go back as you do in other apps. | The board fills the screen both ways. Going back closes the picture and stays in AutoPCB. |
| 5 | Tap "Preview routing", wait until it says "Running", and tap "Cancel". When it says "Cancelled", tap "Board" and "Preview routing", then "Board" and "Preview routing" once more. Then tap "Jobs". | The page goes to "Jobs" each time a job starts. "Cancelled" within a few seconds. After the last tap "A job is already running for this project". "Close" removes the message. |
| 6 | Lock the phone for half a minute, and unlock it. Then use another app for half a minute, and come back. | The job went on, and so did its time. Within a few seconds the words after "preview 87 open" change, for example to "Drawing tracks: net 22 of 49". |
| 7 | Without leaving AutoPCB, swipe down from the top of the screen and turn on airplane mode. If the Wi-Fi stays on, turn it off too. Wait 15 seconds, and turn everything back. | "Cannot reach the computer. Check that autopcb serve is running and that this phone is on the same network or Tailscale." Once the phone has Wi-Fi again, the jobs return without a tap. |
| 8 | In the phone's settings choose the dark theme and the largest text. Return to AutoPCB, tap "Board", "Projects" and "phonetest". Then open the menu at the top right, tap "About and licenses", scroll a little, and go back. | A dark page with large text. Nothing is cut off, and you need not scroll sideways. The licenses are dark and large too. |
| 9 | Set the phone's language to Spanish, Hindi and Simplified Chinese in turn, and return to AutoPCB each time. Then set your own language again. | "Placa", "बोर्ड" or "电路板" in place of "Board". |
| 10 | When the run has ended, tap "See the preview", and then "Apply this preview". Then tap "Undo apply". | "Preview: 0 open" and a board with colored lines. After about a minute "Saved, work in progress" with the name of the copy of the board before, and "Board" shows the lines too. After "Undo apply", "Undone", and "Board" shows no lines again. A few connections left open are not a fault of the phone. |
| 11 | Leave the page open and put the computer to sleep for half a minute. Wake it and sign in. | The message of step 7, and then the jobs again. |
| 12 | Walk away until the Wi-Fi is weak, and tap "Board" and "Verify". When the check has ended, tap "Problems", open the first "87 places" and tap one of them. | "Running", or the message of step 7. Never an empty page. The result is "Blocked" with "87 open, checks do not pass" and the numbers of errors and warnings. "Board" then shows that place with a white ring. |
| 13 | Open the `.apk` file again and choose to update. Open AutoPCB. | The page opens without a new pairing. |

If you also have the `.apk` of an older release, install that one first, pair it, and use the new one in step 13. Android refuses the update if the two were signed with different keys. In that case write that down, remove AutoPCB, install the new file and pair again.

## iPhone

| Step | Do this | You should see |
| --- | --- | --- |
| 14 | Point the Camera app at the QR code and tap the link. | Safari warns "This Connection Is Not Private", because the computer signs its own certificate. |
| 15 | Tap "Show Details", then "visit this website", then "Visit Website". | The page with "Projects" and "phonetest". If Safari does not let you through, that is the most important result of this part: write down its words and stop here. If the page says "Missing or wrong access token", scan the code again and write that down. |
| 16 | Tap "phonetest", tap the board, zoom, turn the phone sideways and back, and tap "Close". | The board fills the screen both ways, and "Close" is not under the clock or the camera. |
| 17 | Tap "Verify", lock the phone at once, and unlock it after a minute. | "Blocked" with "87 open, checks do not pass" and the numbers of errors and warnings, without a tap. |
| 18 | Repeat step 7, and switch the phone to dark mode. | The message, then the jobs again. The page is dark. |

Then press Ctrl+C in the terminal to stop the server.

## If the phone cannot reach the computer

1. On the phone, turn off mobile data and check that the Wi-Fi is the one of the computer. Guest networks often keep devices apart.
2. Open the link in a browser on the computer itself. If it does not open there either, the server is not running.
3. Check the firewall of the computer:
   - Windows: open Windows Security > Firewall & network protection > "Allow an app through firewall". Find AutoPCB and tick it for the kind of network you use. A new Wi-Fi is often "Public". Windows asks only once, and an answer of No stays.
   - macOS: open System Settings > Network > Firewall > Options and set AutoPCB to "Allow incoming connections".
   - Linux with `ufw`: run `sudo ufw allow 8765/tcp`.

If one of these helped, write down which one.

## Result

| Phone model | System version | AutoPCB version | Date | Passed or failed | Steps that failed, and notes |
| --- | --- | --- | --- | --- | --- |
| | | | | | |
| | | | | | |

The phone's settings show its model and system version under "About". Use `--version` in place of everything after the program's name to see the version of AutoPCB.

## If a step failed

Open an [issue](https://github.com/GRANDE-Robots/autopcb/issues) with the table and, for each step that failed:

1. A screenshot of the phone.
2. The lines in the terminal below the QR code. Copy neither the link nor the code. Lines with "Dropped a connection" are normal when a browser is used.
3. If a job says "Failed": the text below the job.
4. Only if the Android app closes by itself: its crash log. This needs a cable and Google's [platform tools](https://developer.android.com/tools/releases/platform-tools). In the phone's settings tap "Build number" seven times, turn on "USB debugging" in the developer options, connect the phone and allow the computer. In a terminal, go to the folder of the tools, run `./adb logcat -b crash -d > crash.txt`, and attach the part of `crash.txt` that names `autopcb`. Turn "USB debugging" off again.

Issues are public. If the link or the code was visible to anyone, start the server once with `serve --new-token` in place of `serve`; the old link then stops working.
