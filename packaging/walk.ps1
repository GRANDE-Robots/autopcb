param([string]$Evidence)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -Namespace W -Name U -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y); [DllImport("user32.dll")] public static extern void mouse_event(uint f,uint x,uint y,uint d,int e);'
New-Item -ItemType Directory -Force $Evidence | Out-Null
$A = [Windows.Automation.AutomationElement]; $root = $A::RootElement
$log = Join-Path $Evidence 'walk.txt'
function Say($t) { "$(Get-Date -Format HH:mm:ss) $t" | Tee-Object -FilePath $log -Append }
function Shot($n) {
    $s = [Windows.Forms.SystemInformation]::VirtualScreen
    $b = New-Object Drawing.Bitmap $s.Width, $s.Height
    [Drawing.Graphics]::FromImage($b).CopyFromScreen($s.Location, [Drawing.Point]::Empty, $s.Size)
    $b.Save((Join-Path $Evidence "walk-$n.png"))
}
function Named($n) { New-Object Windows.Automation.PropertyCondition($A::NameProperty, $n) }
function App { $root.FindFirst('Children', (Named 'AutoPCB')) }
function Click($n) {
    $e = (App).FindFirst('Descendants', (Named $n))
    if (-not $e) { Say "MISSING $n"; return }
    $r = $e.Current.BoundingRectangle
    Say "click $n enabled=$($e.Current.IsEnabled) at $([int]$r.X),$([int]$r.Y)"
    [W.U]::SetCursorPos([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2)) | Out-Null
    Start-Sleep -Milliseconds 200
    [W.U]::mouse_event(2, 0, 0, 0, 0); [W.U]::mouse_event(4, 0, 0, 0, 0)
}
$seen = @{}
function Watch($seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) {
        foreach ($w in $root.FindAll('Children', [Windows.Automation.Condition]::TrueCondition)) {
            $k = "$($w.Current.ClassName) | $($w.Current.Name)"
            if (-not $seen[$k]) { $seen[$k] = 1; Say "window: $k" }
        }
        Start-Sleep -Milliseconds 300
    }
}
Start-Process "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\AutoPCB.lnk"
Watch 12
foreach ($e in (App).FindAll('Descendants', [Windows.Automation.Condition]::TrueCondition)) {
    Say "element: $($e.Current.ControlType.ProgrammaticName) | $($e.Current.Name)"
}
$w = (App).Current.BoundingRectangle
[W.U]::SetCursorPos([int]($w.X + $w.Width / 2), [int]($w.Y + $w.Height / 2)) | Out-Null
[W.U]::mouse_event(2, 0, 0, 0, 0); [W.U]::mouse_event(4, 0, 0, 0, 0); Start-Sleep 1
[Windows.Forms.SendKeys]::SendWait('Temperature sensor with an I2C header, 3.3 V, 2 layers'); Start-Sleep 1
Click 'Propose design'; Watch 20; Shot 1
Click 'Approve and create KiCad project'; Start-Sleep 3; Shot 2
[Windows.Forms.SendKeys]::SendWait('Walk{ENTER}'); Watch 90; Shot 3
Click 'Preview routing'; Watch 8; Shot 4; Watch 150; Shot 5
Click 'Apply preview'; Start-Sleep 3; Shot 6; [Windows.Forms.SendKeys]::SendWait('{ENTER}'); Watch 60; Shot 7
Click 'Verify'; Start-Sleep 1; Click 'Run independent verification'; Watch 60; Shot 8
Click 'Export'; Start-Sleep 1; Click 'Export draft package'; Watch 90; Shot 9
Get-ChildItem "$env:LOCALAPPDATA\AutoPCB\Workspace" -Recurse -File | ForEach-Object { Say $_.FullName }
Get-Process AutoPCB* | Stop-Process -Force
