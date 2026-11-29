param(
    [switch]$RegisterUserHooks,
    [string]$RegisterProjectHooks = "",
    [string]$UnregisterProjectHooks = "",
    [string]$CodexHome = "",
    [switch]$Uninstall,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Cli = Join-Path $RepoRoot "plugins\codex-enhanced\scripts\ce_cli.py"

$ArgsList = @($Cli)
if ($Uninstall) {
    $ArgsList += "uninstall"
    if ($UnregisterProjectHooks) { $ArgsList += @("--unregister-project-hooks", $UnregisterProjectHooks) }
} else {
    $ArgsList += "install"
    if ($RegisterUserHooks) { $ArgsList += "--register-user-hooks" }
    if ($RegisterProjectHooks) { $ArgsList += @("--register-project-hooks", $RegisterProjectHooks) }
}
if ($CodexHome) { $ArgsList += @("--codex-home", $CodexHome) }
if ($DryRun) { $ArgsList += "--dry-run" }

& python @ArgsList
exit $LASTEXITCODE
