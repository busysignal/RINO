<#
RINO 3.0: makes the release keys, and signs releases. For Windows 10 and 11, which have ssh-keygen.
docs/SIGNING.md explains every step.

  powershell -ExecutionPolicy Bypass -File sign-release.ps1 -NewKeys
  powershell -ExecutionPolicy Bypass -File sign-release.ps1 -Version 3.0.1

The private keys never leave this computer. This script sends nothing anywhere.
#>
param(
    [switch]$NewKeys,
    [string]$Version = "",
    [string]$Folder = (Join-Path $HOME "rino-keys"),
    [string]$Key = "rino-release",
    [string]$Source = "https://raw.githubusercontent.com/busysignal/RINO/main/MANIFEST"
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Stop-Here([string]$Text) {
    Write-Host ""
    Write-Host "STOPPED: $Text" -ForegroundColor Red
    exit 1
}
if (-not (Get-Command ssh-keygen -ErrorAction SilentlyContinue)) {
    Stop-Here "ssh-keygen is missing. In Windows: Settings, Apps, Optional features, add 'OpenSSH Client'."
}

if ($NewKeys) {
    New-Item -ItemType Directory -Force -Path $Folder | Out-Null
    foreach ($Name in "rino-release", "rino-spare") {
        $File = Join-Path $Folder $Name
        if (Test-Path $File) { Stop-Here "$File exists already. Keys are never replaced by this script." }
        Write-Host ""
        Write-Host "Choose a passphrase for $Name. You need it for every signature."
        ssh-keygen -t ed25519 -f $File -C $Name
        if ($LASTEXITCODE -ne 0) { Stop-Here "ssh-keygen could not make $Name." }
    }
    Write-Host ""
    Write-Host "These two lines go into the file release-keys. They are public, so you can send them:"
    Write-Host ""
    foreach ($Name in "rino-release", "rino-spare") {
        $Parts = (Get-Content (Join-Path $Folder "$Name.pub") -Raw).Trim().Split(" ")
        Write-Output "rino-release $($Parts[0]) $($Parts[1])"
    }
    Write-Host ""
    Write-Host "Now move rino-spare (without .pub) from $Folder to a USB stick, and keep that in another place."
    Write-Host "Never send anybody a file without .pub."
    exit 0
}

if ($Version -notmatch '^\d+\.\d+\.\d+$') { Stop-Here "Give the version, for example: -Version 3.0.1" }
$KeyFile = Join-Path $Folder $Key
if (-not (Test-Path $KeyFile)) { Stop-Here "There is no key $KeyFile. Make the keys first: -NewKeys" }
$Out = Join-Path $Folder "MANIFEST"
Remove-Item -Force -ErrorAction SilentlyContinue $Out, "$Out.sig"
if (Test-Path $Source) { Copy-Item $Source $Out } else { Invoke-WebRequest -UseBasicParsing -Uri $Source -OutFile $Out }
$First = Get-Content $Out -TotalCount 1
if ($First -ne "RINO v$Version") { Stop-Here "This list is for '$First', not for v$Version." }
$Sum = (Get-FileHash -Algorithm SHA256 $Out).Hash.ToLower()
Write-Host ""
Write-Host "Release:   $First"
Write-Host "Files:     $((Get-Content $Out).Count - 1)"
Write-Host "Checksum:  $Sum"
Write-Host ""
Write-Host "Compare the checksum with the one in the change report of this version."
if ((Read-Host "Are they the same? Type yes") -ne "yes") { Stop-Here "Not signed." }
ssh-keygen -Y sign -f $KeyFile -n rino-release $Out
if ($LASTEXITCODE -ne 0 -or -not (Test-Path "$Out.sig")) { Stop-Here "Not signed." }
Write-Host ""
Write-Host "Signed: $Out.sig"
Write-Host "Upload this one file to https://github.com/busysignal/RINO/upload/main and click 'Commit changes'."
Write-Host "Then publish the release as always."
