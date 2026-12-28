# One-command Windows installer for Deck (iroh-first, no Tailscale required).
$ErrorActionPreference = "Stop"

$InstallDir = Join-Path $env:LOCALAPPDATA "Deck"
$ServerDir = Join-Path $InstallDir "server"
$DataDir = if ($env:DECK_DATA) { $env:DECK_DATA } else { Join-Path $env:USERPROFILE ".config\deck" }
$RelBase = "https://github.com/Ancorro/deck/releases/latest/download"

function Write-Step([string]$Msg) {
    Write-Host "`n== $Msg" -ForegroundColor Cyan
}

function Invoke-Checked([string]$Exe, [string[]]$CommandArgs) {
    & $Exe @CommandArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed ($LASTEXITCODE): $Exe $($CommandArgs -join ' ')"
    }
}

Write-Step "Checking Git for Windows"
$GitExe = Join-Path ${env:ProgramFiles} "Git\cmd\git.exe"
if (-not (Get-Command git -ErrorAction SilentlyContinue) -and -not (Test-Path $GitExe)) {
    Write-Host "Installing Git for Windows via winget..."
    winget install --id Git.Git -e --silent --accept-source-agreements --accept-package-agreements
}
$Git = if (Get-Command git -ErrorAction SilentlyContinue) { (Get-Command git).Source } else { $GitExe }
if (-not (Test-Path $Git)) {
    throw "Git for Windows not found. Install it from https://git-scm.com and run this again."
}

Write-Step "Fetching Deck server code"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
if (Test-Path (Join-Path $ServerDir ".git")) {
    Invoke-Checked $Git @("-C", $ServerDir, "pull", "--ff-only", "-q")
} else {
    Invoke-Checked $Git @("clone", "-q", "https://github.com/Ancorro/deck", $ServerDir)
}

Write-Step "Downloading latest Windows release bundle"
$Tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("deck-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null
try {
    $SumsPath = Join-Path $Tmp "SHA256SUMS"
    Invoke-WebRequest -UseBasicParsing -Uri "$RelBase/SHA256SUMS" -OutFile $SumsPath
    $SumsText = Get-Content -Raw -Path $SumsPath
    $ZipMatch = [regex]::Match($SumsText, '(?m)^([0-9a-fA-F]{64})\s+\*?(deck-v[^/\s]+-windows\.zip)\s*$')
    if (-not $ZipMatch.Success) {
        throw "Could not find deck-v*-windows.zip checksum in SHA256SUMS."
    }
    $WantHash = $ZipMatch.Groups[1].Value.ToLowerInvariant()
    $ZipName = $ZipMatch.Groups[2].Value
    $ZipPath = Join-Path $Tmp $ZipName
    Write-Host "Downloading $ZipName..."
    Invoke-WebRequest -UseBasicParsing -Uri "$RelBase/$ZipName" -OutFile $ZipPath
    $GotHash = (Get-FileHash -Algorithm SHA256 -Path $ZipPath).Hash.ToLowerInvariant()
    if ($GotHash -ne $WantHash) {
        throw "SHA-256 mismatch for $ZipName (expected $WantHash, got $GotHash)."
    }

    Write-Step "Installing Deck binaries into $InstallDir"
    $IrohExe = Join-Path $InstallDir "deck-iroh.exe"
    $DeckExe = Join-Path $InstallDir "deck.exe"
    if (Get-ScheduledTask -TaskName "Deck Iroh" -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName "Deck Iroh" -ErrorAction SilentlyContinue
        for ($i = 0; $i -lt 20; $i++) {
            if ((Get-ScheduledTask -TaskName "Deck Iroh").State -ne "Running") { break }
            Start-Sleep -Milliseconds 250
        }
    }
    if (Test-Path $DeckExe) {
        Start-Process -FilePath $DeckExe -ArgumentList "stop" -NoNewWindow -Wait | Out-Null
    }
    Get-ChildItem -Path $InstallDir -Filter "deck-iroh.exe*.old" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    if (Test-Path $IrohExe) {
        try {
            Move-Item -Force -Path $IrohExe -Destination ($IrohExe + "." + $PID + ".old") -ErrorAction Stop
        } catch {
        }
    }
    Expand-Archive -Path $ZipPath -DestinationPath $InstallDir -Force
} finally {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue -Path $Tmp
}

Write-Step "Registering Deck and Deck Iroh"
Invoke-Checked (Join-Path $InstallDir "deck.exe") @("install")
Invoke-Checked (Join-Path $InstallDir "deck.exe") @("shortcut")
if (Get-ScheduledTask -TaskName "Deck Iroh" -ErrorAction SilentlyContinue) {
    Start-ScheduledTask -TaskName "Deck Iroh"
}
$IrohId = Join-Path $DataDir "iroh.id"
for ($i = 0; $i -lt 10; $i++) {
    if ((Test-Path $IrohId) -and ((Get-Item $IrohId).Length -gt 0)) { break }
    Start-Sleep -Milliseconds 500
}

Write-Step "Starting Deck"
Start-Process -FilePath (Join-Path $InstallDir "deck-app.exe")
Write-Host "Deck is starting. Open Settings → General → More → Devices to pair your phone, or use deck.exe serve to share local sites over iroh." -ForegroundColor Green
