$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ArchiveName = "ga-kiosk.tar.gz"
$ArchivePath = Join-Path $ScriptDir $ArchiveName
$ChecksumPath = Join-Path $ScriptDir "$ArchiveName.sha256"
$StagingDir = Join-Path ([IO.Path]::GetTempPath()) ("ga-kiosk-package-" + [guid]::NewGuid().ToString('N'))

$PackageItems = @(
    "groupalarm_webinterface.py",
    "groupalarm-maintenance.py",
    "groupalarm-health.service",
    "groupalarm-health.timer",
    "groupalarm-manual-update.service",
    "groupalarm-kiosk.sh",
    "groupalarm-auto-update.sh",
    "groupalarm-apply-update-schedule.sh",
    "groupalarm-wifi-setup.sh",
    "groupalarm-network-watchdog.sh",
    "groupalarm-heartbeat.sh",
    "openbox-autostart",
    "10-groupalarm-powersave.conf",
    "groupalarm-webinterface.service",
    "groupalarm-monitor.service",
    "groupalarm-network-watchdog.service",
    "groupalarm-heartbeat.service",
    "groupalarm-heartbeat.timer",
    "groupalarm-auto-update.service",
    "groupalarm-auto-update.timer",
    "systemd_services.conf",
    "templates/dashboard.html",
    "templates/login.html"
)

Push-Location $ScriptDir
try {
    foreach ($Item in $PackageItems) {
        if (-not (Test-Path $Item)) {
            throw "Paketdatei fehlt: $Item"
        }
    }

    if (Test-Path $ArchivePath) {
        Remove-Item -LiteralPath $ArchivePath
    }

    # Runtime payload consists of text files. Ensure Linux line endings even
    # when this checkout was created with core.autocrlf on Windows.
    New-Item -ItemType Directory -Path $StagingDir | Out-Null
    foreach ($Item in $PackageItems) {
        $Target = Join-Path $StagingDir $Item
        New-Item -ItemType Directory -Force -Path (Split-Path $Target) | Out-Null
        $Content = [IO.File]::ReadAllText((Join-Path $ScriptDir $Item)).Replace("`r`n", "`n")
        [IO.File]::WriteAllText($Target, $Content, [Text.UTF8Encoding]::new($false))
    }
    & tar -czf $ArchivePath -C $StagingDir @PackageItems
    if ($LASTEXITCODE -ne 0) { throw "tar fehlgeschlagen: Exit $LASTEXITCODE" }

    $Hash = Get-FileHash -Algorithm SHA256 -Path $ArchivePath
    "$($Hash.Hash.ToLower())  $ArchiveName" | Set-Content -Path $ChecksumPath -Encoding ascii

    Write-Host "Paket erstellt: $ArchivePath"
    Write-Host "Checksumme erstellt: $ChecksumPath"
}
finally {
    $TempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    $ResolvedStaging = [IO.Path]::GetFullPath($StagingDir)
    if (-not $ResolvedStaging.StartsWith($TempRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Unerwarteter temporaerer Paketpfad; Aufraeumen abgebrochen.'
    }
    if (Test-Path -LiteralPath $ResolvedStaging) {
        Remove-Item -LiteralPath $ResolvedStaging -Recurse -Force
    }
    Pop-Location
}
