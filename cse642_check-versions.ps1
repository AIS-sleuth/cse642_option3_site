# check-versions.ps1 — list installed dev tools and their versions as one clean table.
# Run with:  powershell -NoProfile -ExecutionPolicy Bypass -File .\check-versions.ps1
# Or paste the whole script into PowerShell: the & { } block runs it as one command,
# so you see only the results, not every line echoed back.

& {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $ErrorActionPreference = "SilentlyContinue"

    function Get-ToolVersion {
        param(
            [string]   $Label,
            [string]   $CommandName,
            [string[]] $Arguments = @("--version")
        )

        $command = Get-Command -Name $CommandName -CommandType Application | Select-Object -First 1
        if (-not $command) {
            return [pscustomobject]@{ Tool = $Label; Status = "Missing"; Version = "" }
        }

        $version = & $command.Source @Arguments 2>$null |
            Where-Object { "$_".Trim() } |
            Select-Object -First 1
        if (-not $version) { $version = "(version unavailable)" }

        [pscustomobject]@{ Tool = $Label; Status = "OK"; Version = "$version".Trim() }
    }

    $results = @(
        [pscustomobject]@{ Tool = "Homebrew"; Status = "N/A"; Version = "macOS only" }
        Get-ToolVersion "Git"                         "git"
        Get-ToolVersion "GitHub CLI"                  "gh"
        Get-ToolVersion "Docker"                      "docker"
        Get-ToolVersion "VS Code CLI"                 "code"
        Get-ToolVersion "Node.js"                     "node"
        Get-ToolVersion "npm"                         "npm"
        Get-ToolVersion "make"                        "make"
        Get-ToolVersion "jq"                          "jq"
        Get-ToolVersion "GitHub Copilot CLI"          "copilot" @("version")
        Get-ToolVersion "[Optional] Claude Code CLI"  "claude"
        Get-ToolVersion "[Optional] OpenAI Codex CLI" "codex"
        Get-ToolVersion "gcloud"                      "gcloud"
    )

    # Python: prefer the py launcher; skip the Microsoft Store "python" stub.
    $python = $null
    if (Get-Command py -CommandType Application) {
        $python = "py"
    } else {
        $candidate = Get-Command python -CommandType Application | Select-Object -First 1
        if ($candidate -and $candidate.Source -notlike "*WindowsApps*") { $python = "python" }
    }
    if ($python) {
        $results += Get-ToolVersion "Python" $python
        $results += Get-ToolVersion "pip"    $python @("-m", "pip", "--version")
    } else {
        $results += [pscustomobject]@{ Tool = "Python"; Status = "Missing"; Version = "" }
        $results += [pscustomobject]@{ Tool = "pip";    Status = "Missing"; Version = "" }
    }

    # Desktop apps, from the installed-programs list (not commands on PATH).
    $programs = @(Get-ItemProperty -Path @(
        "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    ))

    # GitHub Copilot app: match the exact name and publisher, so Microsoft Copilot does not count.
    $copilotApp = $programs | Where-Object { $_.DisplayName -eq "GitHub Copilot" -and $_.Publisher -like "GitHub*" } |
        Select-Object -First 1
    $results += [pscustomobject]@{
        Tool    = "GitHub Copilot app"
        Status  = $(if ($copilotApp) { "OK" } else { "Missing" })
        Version = "$($copilotApp.DisplayVersion)"
    }

    # Claude app (has Claude Code in its Code tab): installs as a Windows app package (MSIX).
    # The "Claude Code" program entry is the CLI, checked above, so it is not matched here.
    $claudeApp = Get-AppxPackage -Name "Claude" | Where-Object { $_.Publisher -like "*Anthropic*" } |
        Select-Object -First 1
    $claudeVersion = "$($claudeApp.Version)"
    if (-not $claudeApp) {
        $claudeApp = $programs | Where-Object { $_.DisplayName -eq "Claude" -and $_.Publisher -like "*Anthropic*" } |
            Select-Object -First 1
        $claudeVersion = "$($claudeApp.DisplayVersion)"
    }
    $results += [pscustomobject]@{
        Tool    = "Claude app (Claude Code)"
        Status  = $(if ($claudeApp) { "OK" } else { "Missing" })
        Version = $claudeVersion
    }

    $antigravity = $programs | Where-Object { $_.DisplayName -like "*Antigravity*" } |
        Select-Object -First 1 -ExpandProperty DisplayName
    $results += [pscustomobject]@{
        Tool    = "[Optional] Google Antigravity"
        Status  = $(if ($antigravity) { "OK" } else { "Missing" })
        Version = "$antigravity"
    }

    Write-Host ""
    Write-Host "Installed versions" -ForegroundColor Cyan
    $results | Format-Table -AutoSize | Out-String -Width 200 | Write-Host

    # Course readiness (Checkpoint 1): required tools, Docker running, memory, disk.
    $codes = @()
    if (-not (Get-Command git -CommandType Application)) { $codes += "GIT_MISSING" }
    if (-not (Get-Command gh  -CommandType Application)) { $codes += "GH_MISSING" }
    if (-not (Get-Command docker -CommandType Application)) {
        $codes += "DOCKER_MISSING"
    } else {
        & docker info *> $null
        if ($LASTEXITCODE -ne 0) {
            $codes += "DOCKER_DAEMON_DOWN"
            $cs = Get-CimInstance Win32_ComputerSystem
            $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
            if (-not $cs.HypervisorPresent -and -not $cpu.VirtualizationFirmwareEnabled) { $codes += "VIRTUALIZATION_OFF" }
        }
        & docker compose version *> $null
        if ($LASTEXITCODE -ne 0) { $codes += "COMPOSE_MISSING" }
    }
    $vscodeExe = Join-Path $env:LOCALAPPDATA "Programs\Microsoft VS Code\Code.exe"
    if (-not (Get-Command code -CommandType Application) -and -not (Test-Path $vscodeExe)) { $codes += "VSCODE_MISSING" }

    # Installed RAM. Windows reports less as usable (hardware reserves some), so 16 GB shows as ~15.
    $ramGb  = [math]::Round(((Get-CimInstance Win32_PhysicalMemory | Measure-Object -Property Capacity -Sum).Sum) / 1GB)
    $freeGb = [math]::Floor((Get-PSDrive -Name $env:SystemDrive.TrimEnd(":")).Free / 1GB)
    if ($ramGb  -lt 16) { $codes += "LOW_RAM" }
    if ($freeGb -lt 30) { $codes += "LOW_DISK" }

    Write-Host ""
    Write-Host "Course readiness (Checkpoint 1)" -ForegroundColor Cyan
    Write-Host "Memory: $ramGb GB (need 16) - Free disk: $freeGb GB (need 30)"
    if ($codes.Count -eq 0) {
        Write-Host "READY for Checkpoint 1" -ForegroundColor Green
    } else {
        Write-Host ("NOT READY: " + ($codes -join " ")) -ForegroundColor Yellow
    }
}