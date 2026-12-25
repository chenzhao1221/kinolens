/**
 * Cross-platform KinoLens MCP launcher for DeepSeek Harness (DSH).
 *
 * Reuses an already-installed KinoLens Python environment without copying
 * models, FFmpeg, browser caches, or user preferences into the DSH plugin.
 *
 * Resolution order:
 *   1. KINOLENS_MCP_BIN (explicit kinolens-mcp executable)
 *   2. KINOLENS_PYTHON (explicit Python interpreter -> -m kinolens mcp)
 *   3. kinolens-mcp on PATH
 *   4. Well-known install locations (venv / user scripts)
 *   5. python / python3 on PATH where `import kinolens` succeeds
 */
import { existsSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { spawn, spawnSync } from 'node:child_process'

const IS_WIN = process.platform === 'win32'

function whichCommand(cmd, env) {
  const probe = IS_WIN ? 'where.exe' : 'which'
  const res = spawnSync(probe, [cmd], { env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
  if (res.status !== 0 || !res.stdout) return null
  const first = res.stdout.split(/\r?\n/).map(s => s.trim()).find(Boolean)
  return first && existsSync(first) ? first : null
}

function pythonHasKinolens(pyCmd, env) {
  const res = spawnSync(pyCmd, ['-c', 'import kinolens'], {
    env,
    encoding: 'utf8',
    stdio: ['ignore', 'ignore', 'ignore'],
    timeout: 8000,
  })
  return res.status === 0
}

export function getWellKnownMcpCandidates(env = process.env, platform = process.platform) {
  const home = env.USERPROFILE || env.HOME || homedir()
  if (platform === 'win32') {
    const localApp = env.LOCALAPPDATA || join(home, 'AppData', 'Local')
    const roaming = env.APPDATA || join(home, 'AppData', 'Roaming')
    return [
      join(localApp, 'kinolens', 'venv', 'Scripts', 'kinolens-mcp.exe'),
      join(home, '.local', 'bin', 'kinolens-mcp.exe'),
      join(roaming, 'Python', 'Scripts', 'kinolens-mcp.exe'),
      'H:\\WorkBuddyData\\kinolens\\.venv\\Scripts\\kinolens-mcp.exe',
    ]
  }
  return [
    join(home, '.local', 'bin', 'kinolens-mcp'),
    join(home, '.local', 'share', 'kinolens', 'venv', 'bin', 'kinolens-mcp'),
    '/usr/local/bin/kinolens-mcp',
    '/opt/homebrew/bin/kinolens-mcp',
  ]
}

export function resolveRuntime(env = process.env, platform = process.platform, opts = {}) {
  const { skipPathProbe = false } = opts

  const explicitBin = env.KINOLENS_MCP_BIN?.trim()
  if (explicitBin) {
    if (existsSync(explicitBin)) {
      return { ok: true, kind: 'bin', command: explicitBin, baseArgs: [], source: 'KINOLENS_MCP_BIN' }
    }
    return {
      ok: false,
      code: 'EXPLICIT_BIN_NOT_FOUND',
      message: `KINOLENS_MCP_BIN points to a missing file: ${explicitBin}`,
    }
  }

  const explicitPy = env.KINOLENS_PYTHON?.trim()
  if (explicitPy) {
    if (existsSync(explicitPy)) {
      return { ok: true, kind: 'python', command: explicitPy, baseArgs: ['-m', 'kinolens', 'mcp'], source: 'KINOLENS_PYTHON' }
    }
    return {
      ok: false,
      code: 'EXPLICIT_PYTHON_NOT_FOUND',
      message: `KINOLENS_PYTHON points to a missing interpreter: ${explicitPy}`,
    }
  }

  if (!skipPathProbe) {
    const onPath = whichCommand('kinolens-mcp', env)
    if (onPath) {
      return { ok: true, kind: 'bin', command: onPath, baseArgs: [], source: 'PATH' }
    }
  }

  for (const candidate of getWellKnownMcpCandidates(env, platform)) {
    if (existsSync(candidate)) {
      return { ok: true, kind: 'bin', command: candidate, baseArgs: [], source: 'well-known' }
    }
  }

  if (!skipPathProbe) {
    for (const py of platform === 'win32' ? ['python', 'py'] : ['python3', 'python']) {
      const found = whichCommand(py, env)
      if (found && pythonHasKinolens(found, env)) {
        return { ok: true, kind: 'python', command: found, baseArgs: ['-m', 'kinolens', 'mcp'], source: 'python-PATH' }
      }
    }
  }

  return {
    ok: false,
    code: 'CORE_NOT_INSTALLED',
    message:
      'KinoLens core Python package is not installed or not on PATH. ' +
      'Install core once (Windows: run install.cmd; macOS/Linux: pip install git+https://github.com/chenzhao1221/kinolens.git) ' +
      'or set KINOLENS_MCP_BIN / KINOLENS_PYTHON to reuse an existing installation.',
  }
}

export function checkBrowserBridgeReady(env = process.env, platform = process.platform) {
  if (platform !== 'win32') {
    return {
      ready: false,
      code: 'BROWSER_BRIDGE_WINDOWS_ONLY',
      message:
        'KinoLens browser bridge (--browser) requires Windows with Edge or Chrome. ' +
        'Local video analysis and standard URL MCP remain fully available.',
    }
  }
  const home = env.USERPROFILE || env.HOME || homedir()
  const bridgeHome = env.KINOLENS_BRIDGE_HOME?.trim() || join(home, '.kinolens-bridge')
  const manifestCandidates = [
    join(bridgeHome, 'com.kinolens.bridge.edge.json'),
    join(bridgeHome, 'com.kinolens.bridge.chrome.json'),
    join(bridgeHome, 'native-host.json'),
    join(bridgeHome, 'extension', 'manifest.json'),
  ]
  const found = manifestCandidates.find(p => existsSync(p))
  if (!found && !existsSync(bridgeHome)) {
    return {
      ready: false,
      code: 'BROWSER_BRIDGE_NOT_CONFIGURED',
      message:
        'KinoLens browser bridge is not installed yet (missing ~/.kinolens-bridge). ' +
        'Run `kinolens-bridge Prepare`, load the unpacked extension in Edge/Chrome, then run `kinolens-bridge Install` and `kinolens-bridge Check`. ' +
        'Local video analysis (kinolens MCP) is unaffected.',
    }
  }
  return { ready: true, bridgeHome, detectedFile: found || bridgeHome }
}

export function parseArgs(argv) {
  let mode = 'local'
  let probe = false
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--mode' && argv[i + 1]) {
      mode = argv[++i]
    } else if (argv[i] === '--probe') {
      probe = true
    }
  }
  return { mode, probe }
}

export function runLauncher(argv = process.argv.slice(2), env = process.env, platform = process.platform) {
  const { mode, probe } = parseArgs(argv)
  const runtime = resolveRuntime(env, platform)

  if (mode === 'browser') {
    const bridge = checkBrowserBridgeReady(env, platform)
    if (!bridge.ready) {
      if (probe) {
        process.stdout.write(JSON.stringify({ mode, runtime, bridge }, null, 2) + '\n')
        return 0
      }
      process.stderr.write(`[kinolens-dsh] ${bridge.message}\n`)
      return 1
    }
    if (!runtime.ok) {
      if (probe) {
        process.stdout.write(JSON.stringify({ mode, runtime, bridge }, null, 2) + '\n')
        return 0
      }
      process.stderr.write(`[kinolens-dsh] ${runtime.message}\n`)
      return 1
    }
    if (probe) {
      process.stdout.write(JSON.stringify({ mode, runtime, bridge, ready: true }, null, 2) + '\n')
      return 0
    }
    const child = spawn(runtime.command, [...runtime.baseArgs, '--browser'], {
      env: { PYTHONUTF8: '1', ...env },
      stdio: 'inherit',
    })
    child.on('exit', (code) => process.exit(code ?? 0))
    return null
  }

  // Default: local / standard MCP mode
  if (!runtime.ok) {
    if (probe) {
      process.stdout.write(JSON.stringify({ mode, runtime, ready: false }, null, 2) + '\n')
      return 0
    }
    process.stderr.write(`[kinolens-dsh] ${runtime.message}\n`)
    return 1
  }

  if (probe) {
    process.stdout.write(JSON.stringify({ mode, runtime, ready: true }, null, 2) + '\n')
    return 0
  }

  const child = spawn(runtime.command, runtime.baseArgs, {
    env: { PYTHONUTF8: '1', KINOLENS_DEVICE: 'auto', ...env },
    stdio: 'inherit',
  })
  child.on('exit', (code) => process.exit(code ?? 0))
  return null
}

if (process.env.KINOLENS_DSH_NO_AUTOSTART !== '1') {
  const code = runLauncher()
  if (typeof code === 'number') process.exit(code)
}
