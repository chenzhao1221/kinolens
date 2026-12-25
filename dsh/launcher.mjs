import { execFile } from 'node:child_process'
import { existsSync, readFileSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { basename, delimiter, isAbsolute, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

export const cwd = fileURLToPath(new URL('.', import.meta.url))
const run = promisify(execFile)
const isFile = path => isAbsolute(path) && statSync(path, { throwIfNoEntry: false })?.isFile()

// Only search absolute PATH directories, never the active DSH project.
function* candidates(env, platform) {
  if (env.KINOLENS_MCP_BIN) {
    yield [env.KINOLENS_MCP_BIN, [], 'KINOLENS_MCP_BIN']
    return
  }
  const args = ['-m', 'kinolens', 'mcp']
  if (env.KINOLENS_PYTHON) {
    yield [env.KINOLENS_PYTHON, args, 'KINOLENS_PYTHON']
    return
  }
  const win = platform === 'win32'
  const home = env.USERPROFILE || env.HOME || homedir()
  const dirs = (env.PATH || '').split(delimiter).filter(isAbsolute)
  const bin = win ? 'kinolens-mcp.exe' : 'kinolens-mcp'
  for (const dir of dirs) yield [join(dir, bin), [], 'PATH']
  if (win) yield [join(env.LOCALAPPDATA || join(home, 'AppData', 'Local'), 'kinolens', 'venv', 'Scripts', bin), [], 'install.cmd']
  yield [join(home, '.local', 'bin', bin), [], 'user']
  for (const dir of dirs) {
    if (win && /[\\/]WindowsApps[\\/]?$/i.test(dir)) continue
    for (const py of win ? ['python.exe'] : ['python3', 'python']) {
      yield [join(dir, py), args, 'python-PATH']
    }
  }
}

export async function resolveRuntime(env = process.env, platform = process.platform) {
  let failure
  const seen = new Set()
  for (const [command, args, source] of candidates(env, platform)) {
    if (seen.has(command)) continue
    seen.add(command)
    try {
      if (!isFile(command)) {
        if (source.startsWith('KINOLENS_')) return { ok: false, message: source + ' 需要有效的绝对文件路径' }
        continue
      }
      const { stderr } = await run(command, [...args, '--check'], {
        env, cwd, windowsHide: true, timeout: 12000, maxBuffer: 65536,
      })
      if (stderr.includes('ffmpeg NOT FOUND')) {
        failure = source + ' 未找到 FFmpeg，请检查 imageio-ffmpeg 或本机 FFmpeg'
      } else if (/kinolens-mcp .* ok /.test(stderr)) {
        return { ok: true, command, args, source }
      }
    } catch {
      // Never include arbitrary stderr, credentials or user paths in skill text.
    }
    failure ??= source + ' 的 mcp --check 未通过，请检查 Python 环境和核心依赖'
  }
  return { ok: false, message: failure || '未找到核心，请安装 KinoLens 或设置 KINOLENS_MCP_BIN / KINOLENS_PYTHON' }
}

export function checkBrowserBridgeReady(env = process.env, platform = process.platform) {
  if (platform !== 'win32') return { ready: false, message: '浏览器桥接仅支持 Windows Edge / Chrome' }
  const browser = (env.KINOLENS_BRIDGE_BROWSER ?? 'Edge').trim().toLowerCase()
  if (!['edge', 'chrome'].includes(browser)) return { ready: false, message: 'KINOLENS_BRIDGE_BROWSER 必须为 Edge 或 Chrome' }
  const root = join(env.USERPROFILE || homedir(), '.kinolens-bridge', browser === 'chrome' ? 'chrome' : '')
  const config = join(root, 'config.json')
  const manifest = join(root, 'com.kinolens.bridge.json')
  const missing = [config, manifest].filter(path => !existsSync(path))
  const repair = '。请检查 kinolens-bridge Prepare、扩展加载及 Install，停止浏览器 MCP 后执行 kinolens-bridge Check'
  if (missing.length) return { ready: false, message: browser + ' 缺少 ' + missing.map(p => basename(p)).join('、') + repair }
  try {
    const read = path => JSON.parse(readFileSync(path, 'utf8').replace(/^\uFEFF/, ''))
    const { extension, downloads } = read(config)
    const host = read(manifest)
    if (/^[a-p]{32}$/.test(extension) && isAbsolute(downloads) && isFile(host.path) &&
        Array.isArray(host.allowed_origins) && host.allowed_origins.includes('chrome-extension://' + extension + '/')) {
      return { ready: true, message: browser + ' 桥接文件已配置，尚未验证在线状态' }
    }
  } catch {
    // A damaged bridge should not disable the local server.
  }
  return { ready: false, message: browser + ' 扩展配置、下载目录设置或本机宿主无效' + repair }
}
