param(
    [Parameter(Mandatory=$true)][ValidateSet('check','start','disable','remove','secure')][string]$Operation,
    [Parameter(Mandatory=$true)][string]$RuntimeDir,
    [string]$PythonExecutable,
    [string]$PythonArguments
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$taskName = 'codex-feishu-notify-' + $sid
$resolved = [System.IO.Path]::GetFullPath($RuntimeDir).TrimEnd('\')
$description = 'codex-feishu-notify runtime=' + $resolved
if ($Operation -eq 'secure') {
    & "$env:SystemRoot\System32\icacls.exe" $resolved /inheritance:r /grant:r "*${sid}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Failed to secure runtime directory ACL' }
    @{ secured = $true } | ConvertTo-Json -Compress
    exit 0
}
# Enumerating first distinguishes an absent task from an access/Task Scheduler error.
$task = Get-ScheduledTask | Where-Object { $_.TaskName -eq $taskName -and $_.TaskPath -eq '\' }
if ($task -and $task.Description -ne $description) {
    throw 'Existing notification task belongs to a different runtime directory; refusing to modify it.'
}
switch ($Operation) {
    'start' {
        if (-not (Test-Path -LiteralPath $PythonExecutable -PathType Leaf)) { throw 'Python executable is missing' }
        $action = New-ScheduledTaskAction -Execute $PythonExecutable -Argument $PythonArguments -WorkingDirectory $resolved
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
        $principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $description -Force | Out-Null
        Start-ScheduledTask -TaskName $taskName
    }
    'disable' { if ($task) { Disable-ScheduledTask -TaskName $taskName | Out-Null } }
    'remove' { if ($task) { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false } }
}
@{ task = $taskName; existed = [bool]$task; operation = $Operation } | ConvertTo-Json -Compress
