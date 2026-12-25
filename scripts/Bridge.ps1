[CmdletBinding()]
param(
  [Parameter(Mandatory)][ValidateSet('Prepare','Install','Check','Uninstall')][string]$Action,
  [ValidatePattern('^[a-p]{32}$')][string]$ExtensionId,
  [string]$Downloads,
  [string]$Workspace,
  [string]$HostExe,
  [string]$FFprobe = 'ffprobe.exe',
  [string]$Python
)
$ErrorActionPreference = 'Stop'
if (!$Python) { $Python = Join-Path $PSScriptRoot '..\.venv-lean\Scripts\python.exe' }
$root = "$env:USERPROFILE\.yueying-bridge"
$stage = "$root\extension"
$config = "$root\config.json"
$manifest = "$root\com.yueying.bridge.json"
$key = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.yueying.bridge'
$utf = [Text.UTF8Encoding]::new($false)
function Write-BridgeJson($File,$Value) {
  [IO.File]::WriteAllText($File,($Value | ConvertTo-Json -Depth 6),$utf)
}
function Get-BridgeRegistration {
  if (Test-Path -LiteralPath $key) { (Get-Item -LiteralPath $key).GetValue('') }
}
if ($Action -eq 'Prepare') {
  New-Item -ItemType Directory -Path $stage -Force | Out-Null
  Copy-Item "$PSScriptRoot\..\extension\*" -Destination $stage -Recurse -Force
  # Remove only the obsolete generated module from earlier installations.
  $legacy = Join-Path $stage 'config.mjs'
  if (Test-Path -LiteralPath $legacy -PathType Leaf) { Remove-Item -LiteralPath $legacy }
  Write-Host "Load unpacked in edge://extensions and copy its actual ID: $stage"
  return
}
if ($Action -eq 'Install') {
  if (!$ExtensionId -or !$Downloads -or !(Test-Path -LiteralPath $Downloads -PathType Container)) {
    throw 'Supply -ExtensionId from Edge and -Downloads matching the actual local download directory.'
  }
  if (Test-Path -LiteralPath $key) {
    if ((Get-BridgeRegistration) -ne $manifest) { throw 'Another registration exists. Refusing to replace it.' }
  }
  $Python = (Resolve-Path -LiteralPath $Python).Path
  $exe = Join-Path (Split-Path $Python) 'yueying-host.exe'
  if ($HostExe) { $exe = (Resolve-Path -LiteralPath $HostExe).Path }
  if (!(Test-Path -LiteralPath $exe)) { throw 'Install this checkout with pip install -e ".[bridge]" first.' }
  if (!$PSBoundParameters.ContainsKey('FFprobe') -and (Test-Path -LiteralPath $config)) {
    $saved = Get-Content -Raw -Encoding UTF8 -LiteralPath $config | ConvertFrom-Json
    if ($saved.ffprobe) { $FFprobe = $saved.ffprobe }
  }
  $probe = (Get-Command $FFprobe -CommandType Application).Source
  $options = @('--downloads', (Resolve-Path -LiteralPath $Downloads).Path, '--extension', $ExtensionId, '--ffprobe', $probe)
  if ($PSBoundParameters.ContainsKey('Workspace')) { $options += @('--workspace', $Workspace) }
  & $Python -m yueying config install @options
  if ($LASTEXITCODE) { throw 'Invalid bridge configuration. Existing settings were not overwritten.' }
  Write-BridgeJson $manifest @{name='com.yueying.bridge'; description='Yueying Edge bridge'; type='stdio';
    path=$exe; allowed_origins=@("chrome-extension://$ExtensionId/")}
  New-Item -Path $key -Force | Out-Null
  Set-Item -LiteralPath $key -Value $manifest
  Write-Host 'Registered for current user. Run Check with the extension loaded and browser MCP stopped.'
  return
}
if ($Action -eq 'Uninstall') {
  if ((Get-BridgeRegistration) -eq $manifest) {
    $registered = Get-Item -LiteralPath $key
    if ($registered.SubKeyCount -ne 0 -or $registered.ValueCount -gt 1) { throw 'Unexpected extra registry contents.' }
    Remove-Item -LiteralPath $key
    if (Test-Path -LiteralPath $manifest) { Remove-Item -LiteralPath $manifest }
  }
  Write-Host 'Project registration removed if owned. Configuration, cache and unpacked extension retained. Remove the extension from Edge separately.'
  return
}
$missing = @()
if ((Get-BridgeRegistration) -ne $manifest) { $missing += 'HKCU registration' }
if (!(Test-Path -LiteralPath $manifest)) { $missing += 'host manifest' }
if (!(Test-Path -LiteralPath $config)) { $missing += 'config.json' }
else {
  $c = Get-Content -Raw -Encoding UTF8 -LiteralPath $config | ConvertFrom-Json
  if (!$c.downloads -or !(Test-Path -LiteralPath $c.downloads -PathType Container)) { $missing += 'download directory' }
  if (!$c.ffprobe -or !(Test-Path -LiteralPath $c.ffprobe -PathType Leaf)) { $missing += 'ffprobe' }
  if (Test-Path -LiteralPath $manifest) {
    $m = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifest | ConvertFrom-Json
    if (!(Test-Path -LiteralPath $m.path) -or $m.type -ne 'stdio' -or $m.allowed_origins.Count -ne 1 -or
      $m.allowed_origins[0] -ne "chrome-extension://$($c.extension)/") { $missing += 'host executable / origin' }
  }
}
if (!(Test-Path -LiteralPath "$stage\sniffer.mjs" -PathType Leaf)) { $missing += 'updated extension (run Prepare)' }
& $Python -c "from yueying import ffm; import subprocess; subprocess.run([ffm.ffmpeg_exe(),'-version'],stdout=subprocess.DEVNULL,check=True)"
if ($LASTEXITCODE) { $missing += 'FFmpeg' }
& $Python -c "from yueying.vulkan.backend import is_ready; import os,sys; sys.exit(not is_ready(os.getenv('YUEYING_MODEL','large-v3-turbo')))"
if ($LASTEXITCODE) { $missing += 'whisper-cli / GGML model' }
& $Python -m yueying.mcp_server --browser --check
if ($LASTEXITCODE) { $missing += 'Edge handshake' }
if ($missing.Count) { throw ('Missing: ' + ($missing -join ', ')) }
& $Python -m yueying config show
if ($LASTEXITCODE) { throw 'Invalid preferences.' }
Write-Host 'All checks passed.'
if (!$c.setup_prompted -and !$c.setup_complete) {
  Write-Host 'Agent: run yueying config offer and follow the installed Yueying skill for first-run preferences.'
}
