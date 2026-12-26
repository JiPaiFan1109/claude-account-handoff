function Invoke-HandoffSetup {
    param([string]$Action, [string]$UserHome, [string]$ArchiveRoot, [switch]$Quiet)
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    if ([string]::IsNullOrWhiteSpace($UserHome)) { throw '找不到用户主目录。请指定 -UserHome。' }
    $arguments = @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'setup_handoff.py'), $Action, $UserHome)
    if ($ArchiveRoot) { $arguments += @('--archive-root', $ArchiveRoot) }
    if ($Quiet) { $arguments += '--quiet' }

    # 只运行已经安装的解释器，跳过可能打开商店的应用执行别名。
    $env:PYLAUNCHER_ALLOW_INSTALL = $null
    $env:PYLAUNCHER_ALWAYS_INSTALL = $null
    $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = 'false'
    foreach ($name in 'python.exe', 'py.exe') {
        foreach ($program in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
            if ($program.Source -like '*\Microsoft\WindowsApps\*.exe') { continue }
            $prefix = @()
            if ($name -eq 'py.exe') { $prefix = @('-3') }
            try {
                & $program.Source @prefix -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
                if ($LASTEXITCODE -ne 0) { continue }
            } catch { continue }
            & $program.Source @prefix @arguments
            exit $LASTEXITCODE
        }
    }
    throw '找不到 Python 3.11 或更高版本。请从 https://www.python.org/downloads/windows/ 安装并勾选 Add Python to PATH，重新打开窗口后再试。'
}
