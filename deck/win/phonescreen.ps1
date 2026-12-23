param([string]$action = "status", [long]$w = 0, [int]$h = 0)
function DriverOn { (Get-PnpDevice -FriendlyName "Virtual Display Driver" -ErrorAction SilentlyContinue).Status -eq "OK" }
function Toggle([string]$state) {
  if (-not (Get-ScheduledTask -TaskName "Deck VDD $state" -ErrorAction SilentlyContinue)) { return $false }
  Start-ScheduledTask -TaskName "Deck VDD $state"
  for ($i = 0; $i -lt 40 -and (DriverOn) -ne ($state -eq "on"); $i++) { Start-Sleep -Milliseconds 250 }
  return $true
}
function OffStatus {
  $modes = ([xml](Get-Content "C:\VirtualDisplayDriver\vdd_settings.xml")).vdd_settings.resolutions.resolution |
    ForEach-Object { "`"$($_.width)x$($_.height)`"" }
  "{`"on`":false,`"ox`":0,`"oy`":0,`"x`":0,`"y`":0,`"w`":0,`"h`":0,`"modes`":[" + ($modes -join ",") + "]}"
}
if ($action -eq "on" -and -not (DriverOn)) {
  if (-not (Toggle "on")) { throw "Virtual Display Driver is disabled (run phonescreen-setup.ps1 as admin once)" }
  Start-Sleep -Milliseconds 1000
}
if (-not (DriverOn)) { if ($action -in "status", "off") { OffStatus; exit } }
$cs = Join-Path $PSScriptRoot "DeckDisplay.cs"
$hash = (Get-FileHash $cs -Algorithm SHA256).Hash.Substring(0, 12)
$cacheDir = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "deck" } else { Join-Path $env:TEMP "deck" }
$dll = Join-Path $cacheDir "DeckDisplay-$hash.dll"
if (-not (Test-Path $dll)) {
  try {
    New-Item -ItemType Directory -Path $cacheDir -Force | Out-Null
    $tmpDll = "$dll.$PID.tmp"
    Add-Type -Path $cs -ReferencedAssemblies System.Linq, System.Core -OutputAssembly $tmpDll
    Move-Item -Force $tmpDll $dll
  } catch {
    Add-Type -Path $cs -ReferencedAssemblies System.Linq, System.Core
  }
}
if (Test-Path $dll) { Add-Type -Path $dll }
[DeckDisplay]::SetProcessDpiAwarenessContext([IntPtr]-4) | Out-Null
if ($action -eq "on") {
  if (-not ([DeckDisplay]::Status() | ConvertFrom-Json).on) {
    $rc = [DeckDisplay]::Set($true); if ($rc -ne 0) { throw "SetDisplayConfig on: $rc" }; Start-Sleep -Milliseconds 500 }
  $rc = [DeckDisplay]::Size($w, $h); if ($rc -ne 0) { throw "ChangeDisplaySettingsEx: $rc" }
  Start-Sleep -Milliseconds 300; $rc = [DeckDisplay]::Scale(250); if ($rc -ne 0) { Write-Warning "scale: $rc" }
} elseif ($action -eq "windows") { [DeckDisplay]::Windows(); exit
} elseif ($action -eq "move") { [DeckDisplay]::Move($w, $h -ne 0); Start-Sleep -Milliseconds 200; [DeckDisplay]::Windows(); exit
} elseif ($action -eq "off") {
  $rc = [DeckDisplay]::Set($false); if ($rc -ne 0) { throw "SetDisplayConfig off: $rc" }
  if (Toggle "off") { Start-Sleep -Milliseconds 300; OffStatus; exit }
}
Start-Sleep -Milliseconds 300
[DeckDisplay]::Status()
