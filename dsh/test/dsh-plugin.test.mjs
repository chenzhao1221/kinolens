import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { name, inject, apply } from '../index.js'


import { resolveRuntime, checkBrowserBridgeReady } from '../launcher.mjs'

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
  assert.match(patch, /name: kinolens-dsh/)
  assert.doesNotMatch(patch, /mcp-client|process.execPath/)
  assert.equal(pkg.engines.dsh, '0.2.2-rc.3')
  assert.deepEqual(pkg.files.slice().sort(), [
    'LICENSE', 'NOTICE', 'README.md', 'dsh/cordis.patch.yml', 'dsh/index.js',
    'dsh/launcher.mjs', 'dsh/manifest.json', 'dsh/skill-dsh-addendum.md', 'src/kinolens/skill/SKILL.md',
  ])
})

function sandbox(t) {
  const dir = mkdtempSync(join(tmpdir(), 'kinolens-dsh-test-'))
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  return dir
}

test('missing explicit runtime keeps the skill available without registering a dead service', async t => {
  assert.equal(name, 'kinolens-dsh')
  assert.deepEqual(inject, ['skills', 'mcpManager'])
  const dir = sandbox(t)
  const old = process.env
  process.env = { USERPROFILE: dir, KINOLENS_MCP_BIN: join(dir, 'missing.exe') }
  t.after(() => { process.env = old })
  let provider
  await apply({
    skills: { registerProvider(create) { provider = create() } },
    mcpManager: { register: () => assert.fail('unexpected registration') },
  })
  const items = await provider.list()
  assert.deepEqual(items.map(item => item.name), ['kinolens'])
  const { content } = await provider.get(items[0])
  assert.match(content, /KINOLENS_MCP_BIN 需要有效/)
  assert.match(content, /配置与首次完成回复/)
  assert.match(content, /kinolens config offer/)
  assert.match(content, /绝不自动开启原片导出/)
  assert.doesNotMatch(content, /\n---\r?\nname: kinolens/)
})

test('explicit override never silently falls back to a different runtime', async t => {
  const dir = sandbox(t)
  const env = { HOME: dir, USERPROFILE: dir, LOCALAPPDATA: dir }
  assert.match((await resolveRuntime(env, 'win32')).message, /未找到核心/)
  env.KINOLENS_PYTHON = 'relative-python'
  assert.match((await resolveRuntime(env)).message, /KINOLENS_PYTHON 需要有效/)
  env.KINOLENS_MCP_BIN = dir
  assert.match((await resolveRuntime(env)).message, /KINOLENS_MCP_BIN 需要有效/)
})

test('preferences alone, broken JSON and mismatched origins cannot enable browser tools', t => {
  const dir = sandbox(t)
  const env = { USERPROFILE: dir, KINOLENS_BRIDGE_BROWSER: 'Chrome' }
  const root = join(dir, '.kinolens-bridge', 'chrome')
  mkdirSync(root, { recursive: true })
  const probe = () => checkBrowserBridgeReady(env, 'win32')
  const config = join(root, 'config.json')
  const manifest = join(root, 'com.kinolens.bridge.json')
  const extension = 'a'.repeat(32)
  writeFileSync(config, '{"allow_media_export":false}')
  assert.match(probe().message, /com.kinolens.bridge.json/)
  writeFileSync(manifest, '{')
  assert.equal(probe().ready, false)
  writeFileSync(config, JSON.stringify({ extension, downloads: dir }))
  const host = { path: process.execPath, allowed_origins: [] }
  writeFileSync(manifest, JSON.stringify(host))
  assert.equal(probe().ready, false)
  host.allowed_origins.push('chrome-extension://' + extension + '/')
  writeFileSync(manifest, '\uFEFF' + JSON.stringify(host))
  assert.equal(probe().ready, true)
  assert.match(probe().message, /尚未验证在线/)
  env.KINOLENS_BRIDGE_BROWSER = 'Edge'
  assert.equal(probe().ready, false)
  assert.equal(checkBrowserBridgeReady(env, 'linux').ready, false)
})
