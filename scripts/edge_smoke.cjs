/* Offline integration harness. Run in a fresh Windows profile with Playwright installed.
   Uses a disposable Edge profile. Only page/CDN responses and Cat Catch are simulated. */
const {chromium} = require("playwright")
const path = require("node:path")
const os = require("node:os")
const fs = require("node:fs")
const {execFileSync, spawn} = require("node:child_process")
const assert = require("node:assert/strict")
const base = path.resolve(__dirname, "..")
const temp = fs.mkdtempSync(path.join(base,"..","yy-edge-"))
const ext = path.join(temp, "extension")
const downloads = path.join(temp, "downloads")
const profile = path.join(temp, "profile")
const python = process.argv[2]
const host = process.argv[3]
const ps = process.argv[4] || "pwsh"
const sleep = n => new Promise(resolve => setTimeout(resolve, n))
function setup(action, args=[]) {
  execFileSync(ps, ["-NoProfile","-File",path.join(__dirname,"Bridge.ps1"),action,...args],
    {windowsHide:true,stdio:"inherit"})
}
async function run() {
  assert(python && host)
  assert(!fs.existsSync(path.join(os.homedir(),".yueying-bridge","config.json")))
  execFileSync(ps, ["-NoProfile","-Command","if(Test-Path 'HKCU:\\Software\\Microsoft\\Edge\\NativeMessagingHosts\\com.yueying.bridge'){exit 1}"],{windowsHide:true})
  fs.mkdirSync(downloads)
  fs.mkdirSync(path.join(profile,"Default"),{recursive:true})
  fs.writeFileSync(path.join(profile,"Default","Preferences"),JSON.stringify({
    download:{default_directory:downloads,prompt_for_download:false}
  }))
  fs.cpSync(path.join(base,"extension"), ext, {recursive:true})
  fs.copyFileSync(path.join(base,"test-media","test_zh_small.mp4"),path.join(ext,"sample.mp4"))
  fs.writeFileSync(path.join(ext,"config.mjs"),'export const CAT_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"')
  const url = "https://fixture.douyinvod.com/video.mp4"
  fs.appendFileSync(path.join(ext,"worker.mjs"),
    '\nchrome.runtime.sendMessage = new Proxy(chrome.runtime.sendMessage,{apply(f,o,a){' +
    'if(a[0]===CAT_ID && a[1].action==="getData" && a[1].tabId>0)return Promise.resolve([{url:"'+url+'",type:"video/mp4"}]);return Reflect.apply(f,o,a)}})\n')
  fs.appendFileSync(path.join(ext,"offscreen.mjs"),
    '\nglobalThis.fetch = new Proxy(fetch,{apply(f,o,a){if(a[0]==="'+url+'")a[0]=chrome.runtime.getURL("sample.mp4");return Reflect.apply(f,o,a)}})\n')
  const context = await chromium.launchPersistentContext(profile,{channel:"msedge",headless:true,
    acceptDownloads:"internal-browser-default",
    args:["--disable-extensions-except="+ext,"--load-extension="+ext,"--disable-background-networking",
          "--host-resolver-rules=MAP * ~NOTFOUND"], ignoreDefaultArgs:["--disable-extensions"]})
  let installed = false, child
  try {
    const cdp = await context.newCDPSession(context.pages()[0])
    await cdp.send("Browser.setDownloadBehavior",{behavior:"default"})
    await context.route("**/*", route => {
      const u = route.request().url()
      if (u === "https://www.douyin.com/video/123")
        return route.fulfill({contentType:"text/html",body:'<title>Offline</title><video muted preload="auto" src="'+url+'"></video>'})
      if (u === url) return route.fulfill({contentType:"video/mp4",path:path.join(ext,"sample.mp4")})
      return route.abort()
    })
    const w = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker",{timeout:10000})
    const id = await w.evaluate(()=>chrome.runtime.id)
    console.log("Edge",context.browser()?.version(),id)
    setup("Install",["-Python",python,"-HostExe",host,"-ExtensionId",id,"-Downloads",downloads,
                     "-Workspace",path.join(temp,"work")])
    installed = true
    execFileSync(python,["-c","from yueying.bridge.policy import CONFIG,Config; Config.load()"],{windowsHide:true,stdio:"inherit"})
    child = spawn(python, [path.join(__dirname,"edge_smoke.py")], {stdio:"inherit",windowsHide:true})
    const code = await new Promise(resolve=>child.once("exit",resolve))
    const report = await w.evaluate(async()=>({
      tabs:(await chrome.tabs.query({})).map(t=>[t.active,t.mutedInfo.muted,new URL(t.url).hostname]),
      rules:(await chrome.declarativeNetRequest.getSessionRules()).length,
      downloads:(await chrome.downloads.search({})).map(d=>[d.state,d.bytesReceived,d.byExtensionId===chrome.runtime.id,
        d.filename.endsWith("raw.mp4"),d.filename.split(/[\\/]/).pop(),d.finalUrl===d.url]), task:!!(await chrome.storage.local.get("task")).task
    }))
    console.log(report)
    assert.equal(code,0)
    assert(!report.task && report.rules===0 && report.tabs.length===1)
  } finally {
    if (child && child.exitCode===null) child.kill()
    await context.close()
    if (installed) setup("Uninstall")
    const own = fs.realpathSync(temp)
    if (path.dirname(own) === fs.realpathSync(path.dirname(base)) && /^yy-edge-[a-zA-Z0-9]{6}$/.test(path.basename(own)))
      fs.rmSync(own,{recursive:true,maxRetries:3})
  }
}
run().catch(e=>{console.error(e);process.exitCode=1})
