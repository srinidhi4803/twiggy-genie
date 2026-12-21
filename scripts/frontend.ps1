param(
    [Parameter(Mandatory=$true, Position=0, ValueFromRemainingArguments=$true)]
    [string[]]$NpmArguments
)

$ErrorActionPreference = "Stop"

$root = Split-Path $PSScriptRoot -Parent
$node = Join-Path $root "data\generated\frontend-node\node_modules\node\bin\node.exe"
$npmDirectory = Split-Path (Get-Command npm.cmd).Source -Parent
$npmCli = Join-Path $npmDirectory "node_modules\npm\bin\npm-cli.js"

if (!(Test-Path $node)) {
    throw "Isolated frontend Node runtime is missing."
}

$env:Path = "$(Split-Path $node -Parent);$env:Path"

Push-Location (Join-Path $root "frontend")

try {
    & $node $npmCli @NpmArguments

    if ($LASTEXITCODE -ne 0) {
        throw "Frontend command failed: $NpmArguments"
    }
}
finally {
    Pop-Location
}
