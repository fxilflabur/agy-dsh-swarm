param(
  [string]$PluginDest = "$env:USERPROFILE\.gemini\config\plugins\agy-dsh-swarm",
  [string]$PythonExe = "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe",
  [string]$NodeExe = "C:\Program Files\nodejs\node.exe"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path $PSScriptRoot).Path

if (-not (Test-Path $PythonExe)) {
  $pyCmd = Get-Command python -ErrorAction SilentlyContinue
  if (-not $pyCmd) { throw "Python executable not found." }
  $PythonExe = $pyCmd.Source
}
if (-not (Test-Path $NodeExe)) {
  $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
  if (-not $nodeCmd) { throw "Node.js executable not found." }
  $NodeExe = $nodeCmd.Source
}

New-Item -ItemType Directory -Force -Path $PluginDest | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $PluginDest "assets") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $PluginDest "skills\dsh-swarm") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $PluginDest "sidecars\dsh_swarm_board") | Out-Null

Copy-Item -Force (Join-Path $RepoRoot "agy_plugin\plugin.json") (Join-Path $PluginDest "plugin.json")
Copy-Item -Force (Join-Path $RepoRoot "assets\logo.svg") (Join-Path $PluginDest "assets\logo.svg")
Copy-Item -Force (Join-Path $RepoRoot "agy_plugin\skills\dsh-swarm\SKILL.md") (Join-Path $PluginDest "skills\dsh-swarm\SKILL.md")
Copy-Item -Force (Join-Path $RepoRoot "README.md") (Join-Path $PluginDest "README.md")

# Sync Sidecar UI assets
Copy-Item -Recurse -Force (Join-Path $RepoRoot "sidecar_ui\*") (Join-Path $PluginDest "sidecars\dsh_swarm_board\")
$sidecarJsonPath = Join-Path $PluginDest "sidecars\dsh_swarm_board\sidecar.json"
$sidecarCfg = Get-Content $sidecarJsonPath -Raw | ConvertFrom-Json
$sidecarCfg.command = $NodeExe
$sidecarCfg | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 $sidecarJsonPath

# Generate mcp_config.json pointing PYTHONPATH directly at this repository
$mcpCfg = [ordered]@{
  mcpServers = [ordered]@{
    "agy-dsh-swarm" = [ordered]@{
      command = $PythonExe
      args    = @("-m", "pt_swarm.agy_server")
      env     = [ordered]@{
        PYTHONPATH        = $RepoRoot
        DSH_SWARM_ENABLED = "1"
        DSH_PROFILE       = "acp-opencode"
      }
    }
  }
}
$mcpCfg | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 (Join-Path $PluginDest "mcp_config.json")

Write-Output "Installed agy-dsh-swarm plugin to: $PluginDest (linked to repo: $RepoRoot)"
