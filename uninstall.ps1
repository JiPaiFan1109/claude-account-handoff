[CmdletBinding()]
param(
    [string]$UserHome = $env:USERPROFILE,
    [string]$ArchiveRoot,
    [switch]$Quiet
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\setup-common.ps1"
Invoke-HandoffSetup 'uninstall' $UserHome $ArchiveRoot -Quiet:$Quiet
