param([Parameter(ValueFromRemainingArguments=$true)][string[]]$ScriptArguments)
$ErrorActionPreference = 'Stop'
$entry = Join-Path $PSScriptRoot 'scripts\manage.py'
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python -E -s -X utf8 -B $entry setup @ScriptArguments
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 -E -s -X utf8 -B $entry setup @ScriptArguments
} else {
    throw 'Python 3.9+ is required. Install Python from https://www.python.org/downloads/windows/'
}
exit $LASTEXITCODE
