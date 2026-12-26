[CmdletBinding()]
param(
    [string]$UserHome = $env:USERPROFILE,
    [string]$ArchiveRoot,
    [switch]$Quiet
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\setup-common.ps1"
Invoke-HandoffSetup 'install' $UserHome $ArchiveRoot -Quiet:$Quiet
