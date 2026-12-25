[CmdletBinding()]
param(
  [Parameter(Mandatory)][ValidateSet('Prepare','Install','Check','Uninstall')][string]$Action,
  [ValidatePattern('^[a-p]{32}$')][string]$ExtensionId,
  [string]$Downloads,
  [string]$Workspace,
  [string]$HostExe,
  [string]$FFprobe,
  [string]$Python,
  [ValidateSet('Edge','Chrome')][string]$Browser = 'Edge'
)
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'The Edge/Chrome bridge requires Windows. Use kinolens mcp for files or URLs.' }
$root = "$env:USERPROFILE\.kinolens-bridge"
$stage = "$root\extension"
$legacyManifest = "$root\com.kinolens.bridge.json"
$hostName = 'kinolens-host.exe'
if ($Browser -eq 'Chrome') {
  $root = "$root\chrome"
  $hostName = 'kinolens-host-chrome.exe'
}
$config = "$root\config.json"
$manifest = "$root\com.kinolens.bridge.json"
$edgeKey = 'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts\com.kinolens.bridge'
$chromeKey = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.kinolens.bridge'
if ($Browser -eq 'Chrome') {
  $key = $chromeKey
  $otherKey = $edgeKey
  $extensionsUrl = 'chrome://extensions'
} else {
  $key = $edgeKey
  $otherKey = $chromeKey
  $extensionsUrl = 'edge://extensions'
}
$utf = [Text.UTF8Encoding]::new($false)
function Write-BridgeJson($File,$Value) {
  [IO.File]::WriteAllText($File,($Value | ConvertTo-Json -Depth 6),$utf)
}
function Get-BridgeRegistration($Path) {
  if (Test-Path -LiteralPath $Path) { (Get-Item -LiteralPath $Path).GetValue('') }
}
function Find-BridgePython {
  $candidates = @()
  if ($env:VIRTUAL_ENV) {
    $candidates += "$env:VIRTUAL_ENV\Scripts\python.exe"
    $candidates += "$env:VIRTUAL_ENV\python.exe"
  }
  $candidates += @("$PSScriptRoot\..\.venv\Scripts\python.exe",
                   "$env:LOCALAPPDATA\kinolens\venv\Scripts\python.exe",
                   "$PSScriptRoot\..\.venv-lean\Scripts\python.exe")
  $cmd = Get-Command kinolens-mcp.exe -CommandType Application -ErrorAction SilentlyContinue
  if ($cmd) {
    $cmdDir = Split-Path $cmd.Source
    $candidates += (Join-Path $cmdDir 'python.exe')
    $candidates += (Join-Path (Split-Path $cmdDir) 'python.exe')
  }
  foreach ($candidate in $candidates) {
    if (!(Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
    $candDir = Split-Path $candidate
    if ((Test-Path -LiteralPath (Join-Path $candDir $hostName) -PathType Leaf) -or
        (Test-Path -LiteralPath (Join-Path $candDir "Scripts\$hostName") -PathType Leaf)) { return $candidate }
  }
  throw 'Install KinoLens first (install.cmd or python -m pip install .), or supply -Python.'
}
function Get-BridgeExtensionId {
  $file = Join-Path $stage 'manifest.json'
  if (!(Test-Path -LiteralPath $file)) { throw 'Run Prepare and load the unpacked extension first.' }
  $publicKey = (Get-Content -Raw -Encoding UTF8 -LiteralPath $file | ConvertFrom-Json).key
  if (!$publicKey) { throw 'Run Prepare to update the extension, or specify -ExtensionId.' }
  $sha = [Security.Cryptography.SHA256]::Create()
  try { $hash = $sha.ComputeHash([Convert]::FromBase64String($publicKey)) }
  finally { $sha.Dispose() }
  $letters = 'abcdefghijklmnop'
  return -join $(foreach ($byte in $hash[0..15]) { $letters[$byte -shr 4]; $letters[$byte -band 15] })
}
function Find-BridgeDownloads {
  $product = if ($Browser -eq 'Chrome') { 'Google\Chrome' } else { 'Microsoft\Edge' }
  $data = "$env:LOCALAPPDATA\$product\User Data"
  $profile = 'Default'
  try {
    if (Test-Path -LiteralPath "$data\Local State") {
      $last = (Get-Content -Raw -Encoding UTF8 -LiteralPath "$data\Local State" | ConvertFrom-Json).profile.last_used
      if ($last -match '^(Default|Profile [0-9]+)$') { $profile = $last }
    }
    $prefs = "$data\$profile\Preferences"
    if (Test-Path -LiteralPath $prefs) {
      $dir = (Get-Content -Raw -Encoding UTF8 -LiteralPath $prefs | ConvertFrom-Json).download.default_directory
      if ($dir) { return $dir }
    }
  } catch { throw "Cannot read $Browser settings. Specify -Downloads explicitly." }
  $folders = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue
  $dir = $folders.'{374DE290-123F-4565-9164-39C4925E467B}'
  if ($dir) { return [Environment]::ExpandEnvironmentVariables($dir) }
  return "$env:USERPROFILE\Downloads"
}
if ($Action -eq 'Prepare') {
  New-Item -ItemType Directory -Path $stage -Force | Out-Null
  Copy-Item "$PSScriptRoot\..\extension\*" -Destination $stage -Recurse -Force
  # Remove only the obsolete generated module from earlier installations.
  $legacy = Join-Path $stage 'config.mjs'
  if (Test-Path -LiteralPath $legacy -PathType Leaf) { Remove-Item -LiteralPath $legacy }
  Write-Host "Load unpacked in $extensionsUrl (reload after updates): $stage"
  return
}
if ($Action -in @('Install','Check')) {
  if (!$Python) { $Python = Find-BridgePython }
  $Python = (Resolve-Path -LiteralPath $Python).Path
}
$savedBrowser = $env:KINOLENS_BRIDGE_BROWSER
try {
  $env:KINOLENS_BRIDGE_BROWSER = $Browser
  if ($Action -eq 'Install') {
    if (!$ExtensionId) { $ExtensionId = Get-BridgeExtensionId }
    if (!$Downloads) { $Downloads = Find-BridgeDownloads }
    if (!(Test-Path -LiteralPath $Downloads -PathType Container)) {
      throw "Supply -Downloads matching the actual local download directory for $Browser."
    }
    if (Test-Path -LiteralPath $key) {
      if ((Get-BridgeRegistration $key) -notin @($manifest,$legacyManifest)) { throw 'Another registration exists. Refusing to replace it.' }
    }
    $exe = Join-Path (Split-Path $Python) $hostName
    if (!(Test-Path -LiteralPath $exe)) {
      $exe = Join-Path (Split-Path $Python) "Scripts\$hostName"
    }
    if ($HostExe) { $exe = (Resolve-Path -LiteralPath $HostExe).Path }
    if (!(Test-Path -LiteralPath $exe)) { throw 'Reinstall this checkout with python -m pip install . first.' }
    if ($FFprobe) { Write-Warning 'FFprobe is no longer needed. PyAV is included.' }
    Write-Host "$Browser downloads: $Downloads | extension: $ExtensionId"
    $options = @('--downloads', (Resolve-Path -LiteralPath $Downloads).Path, '--extension', $ExtensionId)
    if ($PSBoundParameters.ContainsKey('Workspace')) { $options += @('--workspace', $Workspace) }
    & $Python -m kinolens config install @options
    if ($LASTEXITCODE) { throw 'Invalid bridge configuration. Existing settings were not overwritten.' }
    Write-BridgeJson $manifest @{name='com.kinolens.bridge'; description="KinoLens $Browser bridge"; type='stdio';
      path=$exe; allowed_origins=@("chrome-extension://$ExtensionId/")}
    New-Item -Path $key -Force | Out-Null
    Set-Item -LiteralPath $key -Value $manifest
    Write-Host 'Registered for current user. Run Check with the extension loaded and browser MCP stopped.'
    return
  }
  if ($Action -eq 'Uninstall') {
    $registeredManifest = Get-BridgeRegistration $key
    if ($registeredManifest -in @($manifest,$legacyManifest)) {
      $registered = Get-Item -LiteralPath $key
      if ($registered.SubKeyCount -ne 0 -or $registered.ValueCount -gt 1) { throw 'Unexpected extra registry contents.' }
      Remove-Item -LiteralPath $key
      if ((Test-Path -LiteralPath $registeredManifest) -and (Get-BridgeRegistration $otherKey) -ne $registeredManifest) {
        Remove-Item -LiteralPath $registeredManifest
      }
    }
    Write-Host "Project $Browser registration removed if owned. Configuration, cache and unpacked extension retained. Remove the extension from $Browser separately."
    return
  }
  $missing = @()
  if ((Get-BridgeRegistration $key) -ne $manifest) { $missing += 'HKCU registration' }
  if (!(Test-Path -LiteralPath $manifest)) { $missing += 'host manifest' }
  if (!(Test-Path -LiteralPath $config)) { $missing += 'config.json' }
  else {
    $c = Get-Content -Raw -Encoding UTF8 -LiteralPath $config | ConvertFrom-Json
    if (!$c.downloads -or !(Test-Path -LiteralPath $c.downloads -PathType Container)) { $missing += 'download directory' }
    if (Test-Path -LiteralPath $manifest) {
      $m = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifest | ConvertFrom-Json
      if (!(Test-Path -LiteralPath $m.path) -or $m.type -ne 'stdio' -or $m.allowed_origins.Count -ne 1 -or
        $m.allowed_origins[0] -ne "chrome-extension://$($c.extension)/") { $missing += 'host executable / origin' }
    }
  }
  if (!(Test-Path -LiteralPath "$stage\sniffer.mjs" -PathType Leaf)) { $missing += 'updated extension (run Prepare)' }
  & $Python -c "from kinolens import ffm; import av, subprocess; subprocess.run([ffm.ffmpeg_exe(),'-version'],stdout=subprocess.DEVNULL,check=True)"
  if ($LASTEXITCODE) { $missing += 'FFmpeg / PyAV' }
  & $Python -c "import importlib.util,os,sys; from kinolens.vulkan.backend import is_ready; d=os.getenv('KINOLENS_DEVICE') or 'auto'; ready=(d in ('auto','vulkan') and is_ready(os.getenv('KINOLENS_MODEL','auto'))) or (d in ('auto','cpu','cuda') and importlib.util.find_spec('faster_whisper') is not None); sys.exit(not ready)"
  if ($LASTEXITCODE) { $missing += 'ASR backend (whisper-cli/GGML or faster-whisper)' }
  Write-Host "Checking $Browser shared Broker & browser bridge..."
  & $Python -m kinolens.mcp_server --browser --check
  $handshakeCode = $LASTEXITCODE
  if ($handshakeCode) { $missing += "$Browser handshake" }
  if ($missing.Count) { throw ('Missing: ' + ($missing -join ', ')) }
  & $Python -m kinolens config show
  if ($LASTEXITCODE) { throw 'Invalid preferences.' }
  Write-Host 'All checks passed.'
  if (!$c.setup_prompted -and !$c.setup_complete) {
    Write-Host 'Agent: run kinolens config offer and follow the installed KinoLens skill for first-run preferences.'
  }
} finally {
  if ($null -eq $savedBrowser) { Remove-Item Env:KINOLENS_BRIDGE_BROWSER -ErrorAction SilentlyContinue }
  else { $env:KINOLENS_BRIDGE_BROWSER = $savedBrowser }
}

