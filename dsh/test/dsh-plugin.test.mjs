import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { name, inject, apply } from '../index.js'

process.env.KINOLENS_DSH_NO_AUTOSTART = '1'
const { resolveRuntime, checkBrowserBridgeReady } = await import('../launcher.mjs')

const ROOT = fileURLToPath(new URL('../..', import.meta.url))

test('root package.json and dsh/cordis.patch.yml follow DSH bundle spec and exclude heavy/private assets', () => {
  const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  assert.equal(pkg.name, 'kinolens-dsh')
  assert.equal(pkg.dsh?.bundle?.patch, './dsh/cordis.patch.yml')
  const py = readFileSync(join(ROOT, 'pyproject.toml'), 'utf8')
  const m = /^version\s*=\s*"([^"]+)"/m.exec(py)
  assert.equal(pkg.version, m?.[1], 'package.json version must match pyproject.toml')

  // Must not bundle models, ffmpeg, caches, or credentials
  for (const f of pkg.files) {
    assert.ok(!f.includes('.bin') && !f.includes('ffmpeg') && !f.includes('credentials'), `unexpected file in bundle: ${f}`)
  }

  const patch = readFileSync(join(ROOT, 'dsh', 'cordis.patch.yml'), 'utf8')
  assert.ok(patch.includes('@deepseek-ai/dsh-mcp-client'))
  assert.ok(patch.includes('serverName: kinolens'))
  assert.ok(patch.includes('serverName: kinolens-browser'))
  assert.ok(patch.includes('failOnStartupError: false'))
  assert.ok(patch.includes("name: 'kinolens-dsh'"))
})

test('apply(ctx) registers canonical SKILL.md + DSH install addendum', async () => {
  assert.equal(name, 'kinolens-dsh')
  assert.deepEqual(inject, ['skills'])
  let factory = null
  apply({ skills: { registerProvider: (fn) => { factory = fn } } })
  assert.equal(typeof factory, 'function')
  const provider = factory()
  const items = await provider.list()
  assert.equal(items.length, 1)
  assert.equal(items[0].name, 'kinolens')
  const loaded = await provider.get(items[0])
  assert.match(loaded.content, /kinolens config offer/)
  assert.match(loaded.content, /DeepSeek Harness \(DSH\)/)
  assert.match(loaded.content, /绝不自动开启原片导出/)
})

test('resolveRuntime respects explicit env overrides and reports missing core cleanly', () => {
  const dir = mkdtempSync(join(tmpdir(), 'kinolens-dsh-test-'))
  try {
    const fakeBin = join(dir, 'kinolens-mcp.exe')
    writeFileSync(fakeBin, 'stub')

    const r1 = resolveRuntime({ KINOLENS_MCP_BIN: fakeBin }, 'win32', { skipPathProbe: true })
    assert.equal(r1.ok, true)
    assert.equal(r1.source, 'KINOLENS_MCP_BIN')
    assert.equal(r1.command, fakeBin)

    const rMissing = resolveRuntime({ KINOLENS_MCP_BIN: join(dir, 'nope.exe') }, 'win32', { skipPathProbe: true })
    assert.equal(rMissing.ok, false)
    assert.equal(rMissing.code, 'EXPLICIT_BIN_NOT_FOUND')

    const rNoCore = resolveRuntime({ HOME: dir, USERPROFILE: dir, LOCALAPPDATA: dir, APPDATA: dir }, 'linux', { skipPathProbe: true })
    assert.equal(rNoCore.ok, false)
    assert.equal(rNoCore.code, 'CORE_NOT_INSTALLED')
    assert.match(rNoCore.message, /pip install/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('missing browser bridge reports clear diagnostic without breaking local mode', () => {
  const nonWin = checkBrowserBridgeReady({}, 'linux')
  assert.equal(nonWin.ready, false)
  assert.equal(nonWin.code, 'BROWSER_BRIDGE_WINDOWS_ONLY')
  assert.match(nonWin.message, /Local video analysis/)

  const dir = mkdtempSync(join(tmpdir(), 'kinolens-dsh-nobridge-'))
  try {
    const missing = checkBrowserBridgeReady({ KINOLENS_BRIDGE_HOME: join(dir, 'missing-bridge') }, 'win32')
    assert.equal(missing.ready, false)
    assert.equal(missing.code, 'BROWSER_BRIDGE_NOT_CONFIGURED')
    assert.match(missing.message, /kinolens-bridge Prepare/)
    assert.match(missing.message, /unaffected/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})
