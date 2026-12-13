<#
  Run Career Companion on this computer with Docker.

    .\run-local.ps1            dev version   -> http://localhost:5173/coach  (code changes reload live)
    .\run-local.ps1 prod       production    -> http://localhost:8080/coach  (the same images Cloud Run runs)
    .\run-local.ps1 stop       stop everything, keep your data
    .\run-local.ps1 clean      stop this project, remove its Docker images, and stop any other app
                               holding its ports 5433/8000/5173/8080 (deletes no data)
    .\run-local.ps1 reset      stop everything and DELETE the local databases
    .\run-local.ps1 test       run the backend tests in a container (offline model, no key needed)

  If Windows blocks the script:  powershell -ExecutionPolicy Bypass -File .\run-local.ps1
  Needs Docker Desktop, running. Press Ctrl+C to stop the logs; the app keeps running until "stop".
#>
param([ValidateSet("dev", "prod", "stop", "clean", "reset", "test")][string]$Mode = "dev")
$ErrorActionPreference = "Continue"   # docker writes progress to stderr; failures are checked below
Set-Location $PSScriptRoot

function Assert-Docker {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker is not installed. Install Docker Desktop: https://www.docker.com/products/docker-desktop/"
  }
  docker info *> $null
  if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it, wait for 'Engine running', then try again." }
}

# Running containers whose host side is this port (Ports column looks like 127.0.0.1:5433->5432/tcp).
function Get-PortHolders([int]$Port) {
  docker ps --format "{{.ID}}|{{.Names}}|{{.Ports}}" 2>$null |
    Where-Object { $_ -match ":$Port->" } |
    ForEach-Object { $p = $_.Split("|"); [pscustomobject]@{ Id = $p[0]; Name = $p[1] } }
}

function Test-PortFree([int]$Port) {
  try { $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port); $l.Start(); $l.Stop(); return $true }
  catch { return $false }
}

# Pick free ports. Another copy of this app (for example the class repo) often holds 5433/8000/5173.
function Set-FreePort([string]$Var, [int]$Default) {
  $current = [Environment]::GetEnvironmentVariable($Var)
  $port = if ($current) { [int]$current } else { $Default }
  if (Test-PortFree $port) { Set-Item "env:$Var" $port; return }
  $who = (Get-PortHolders $port | ForEach-Object Name) -join ", "
  $start = $port
  while (-not (Test-PortFree $port)) { $port++ }
  $by = if ($who) { " (used by container: $who)" } else { "" }
  Write-Host "Port $start is busy$by, using $port for $Var." -ForegroundColor Yellow
  Set-Item "env:$Var" $port
}

function Show-KeyNote {
  Write-Host "OpenRouter API key: the coach asks for it in the browser and keeps it in that tab's memory only." -ForegroundColor Cyan
  Write-Host "No key is saved on disk. No key? Choose 'Offline demo' in the app." -ForegroundColor Cyan
}

function Wait-AndOpen([string]$HealthUrl, [string]$AppUrl) {
  Write-Host "Waiting for the app (the first build takes a few minutes)..."
  for ($i = 0; $i -lt 120; $i++) {
    try {
      $h = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 3
      Write-Host "Ready. db=$($h.db) checkpointer=$($h.checkpointer) llm=$($h.llm)" -ForegroundColor Green
      Write-Host "Opening $AppUrl"
      Start-Process $AppUrl
      return
    } catch { Start-Sleep -Seconds 5 }
  }
  Write-Warning "No answer from $HealthUrl after 10 minutes. Check the logs below."
}

$prod = @("-f", "docker-compose.prod.yml")
switch ($Mode) {
  "dev" {
    Assert-Docker
    docker compose @prod down 2>$null   # the two versions share nothing, but free the ports anyway
    docker compose down 2>$null          # this project's own old containers, so their ports count as free
    Show-KeyNote
    Set-FreePort "DB_PORT" 5433
    Set-FreePort "BACKEND_PORT" 8000
    Set-FreePort "FRONTEND_PORT" 5173
    docker compose up --build -d
    if ($LASTEXITCODE -ne 0) { throw "docker compose up failed (see above)." }
    $fe = if ($env:FRONTEND_PORT) { $env:FRONTEND_PORT } else { "5173" }
    Wait-AndOpen "http://localhost:$fe/api/health" "http://localhost:$fe/coach"
    docker compose logs -f
  }
  "prod" {
    Assert-Docker
    docker compose down 2>$null
    docker compose @prod down 2>$null
    Show-KeyNote
    Set-FreePort "PROD_PORT" 8080
    docker compose @prod up --build -d
    if ($LASTEXITCODE -ne 0) { throw "docker compose up failed (see above)." }
    $port = if ($env:PROD_PORT) { $env:PROD_PORT } else { "8080" }
    Wait-AndOpen "http://localhost:$port/api/health" "http://localhost:$port/coach"
    docker compose @prod logs -f
  }
  "stop" {
    docker compose down
    docker compose @prod down
    Write-Host "Stopped. Your data is kept."
  }
  "clean" {
    Assert-Docker
    # --rmi local removes only the images this project built (backend, frontend), not shared ones like postgres.
    docker compose down --rmi local --remove-orphans
    docker compose @prod down --rmi local --remove-orphans
    # Another app holding this app's ports (e.g. the class copy cse642-agentic-app): stop that whole
    # Compose project, not just one container, so it is not left half-running. Nothing is deleted.
    $done = @()
    foreach ($port in 5433, 8000, 5173, 8080) {
      foreach ($id in (Get-PortHolders $port | ForEach-Object Id)) {
        $proj = docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' $id
        if ($proj -and $proj -notin $done) {
          Write-Host "Stopping project '$proj' (it was using port $port)"
          docker stop (docker ps -q --filter "label=com.docker.compose.project=$proj") *> $null
          $done += $proj
        } elseif (-not $proj) {
          Write-Host "Stopping container $id (it was using port $port)"
          docker stop $id *> $null
        }
      }
    }
    docker image prune -f --filter "label=com.docker.compose.project=$((Split-Path -Leaf $PSScriptRoot).ToLower())" *> $null
    Write-Host "Stopped and removed this project's images. Your data is kept (use 'reset' to delete it)."
    Write-Host "Next '.\run-local.ps1' rebuilds the images from scratch."
  }
  "reset" {
    $answer = Read-Host "This deletes the local databases (saved profiles and jobs). Type yes to continue"
    if ($answer -ne "yes") { Write-Host "Cancelled."; return }
    docker compose down -v
    docker compose @prod down -v
    Write-Host "Stopped and deleted the local databases."
  }
  "test" {
    Assert-Docker
    # data/jobs holds the demo postings the matching tests use, mounted where JOBS_DIR points (as in docker-compose.yml)
    docker run --rm -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e JOBS_DIR=/data/jobs -v "${PWD}\backend:/src" -v "${PWD}\data:/data:ro" -w /src python:3.12-slim `
      sh -c "pip install -q uv && uv sync --frozen -q && uv run pytest -q"
  }
}
