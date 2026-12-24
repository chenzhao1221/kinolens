import {CAT_ID} from "./config.mjs"
import {choose, inspectPlayer, keyOf, fail, ensure} from "./adapters/select.mjs"
import {stream} from "./hls.mjs"

let active, port
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
const matched = (j, m) => j && j.job_id === m.job_id && j.attempt === m.attempt
const ruleIds = [7101, 7102]
const dnr = chrome.declarativeNetRequest
const codes = new Set(["DOMAIN_NOT_ALLOWED","CAT_CATCH_UNAVAILABLE","CAT_CATCH_TIMEOUT",
  "AMBIGUOUS_MEDIA","UNSUPPORTED_STREAM_TYPE","FAILED_DOWNLOAD_AUTH","FAILED_INTEGRITY_CHECK",
  "FAILED_SNIFF_TIMEOUT","HANDOFF_REJECTED","QUOTA_EXCEEDED","NETWORK_TEMPORARY",
  "TAB_RELEASED","TIMEOUT","CANCELED","DOWNLOAD_FAILED"])

function send(j, payload) {
  if (j.port === port) port.postMessage({...payload, v:1, job_id:j.job_id, attempt:j.attempt})
}
function remember(j) {
  const {job_id, attempt, tabId, downloads, deadline, state} = j
  return chrome.storage.local.set({task:{job_id, attempt, tabId, downloads, deadline, state, ruleIds}})
}
function abort(j, reason) {
  if (j.signal.aborted) return
  j.controller.abort(new Error(reason))
  if (j.preparing) void chrome.offscreen.closeDocument().catch(() => {})
  j.waiter?.reject(new Error(reason))
}
function bound(promise, ms, code) {
  let timer
  const timeout = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(code)), ms) })
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer))
}
async function acknowledged(j, msg) {
  j.signal.throwIfAborted()
  const promise = new Promise((resolve, reject) => { j.waiter = {resolve, reject, seq:msg.seq, type:msg.type} })
  send(j, msg)
  try { await bound(promise, 30000, "TIMEOUT") } finally { j.waiter = null }
}
async function cat(tabId) {
  ensure(Number.isSafeInteger(tabId) && tabId > 0 && /^[a-p]{32}$/.test(CAT_ID), "CAT_CATCH_UNAVAILABLE")
  const result = await bound(chrome.runtime.sendMessage(CAT_ID, {action:"getData", tabId})
    .catch(() => fail("CAT_CATCH_UNAVAILABLE")), 3000, "CAT_CATCH_TIMEOUT")
  ensure(result !== undefined, "CAT_CATCH_TIMEOUT")
  return Array.isArray(result) ? result : []
}
function belongs(j, url) {
  if (url === "about:blank" && !j.landed) return true
  try {
    const key = keyOf(url)
    if (j.landed) return key === j.landed
    return key === j.start || (j.start === "short" && key.startsWith("dy:"))
  } catch { return false }
}
async function guard(j) {
  j.signal.throwIfAborted()
  const tab = await chrome.tabs.get(j.tabId)
  ensure(!tab.active && tab.mutedInfo?.muted && belongs(j, tab.pendingUrl || tab.url), "TAB_RELEASED")
}

async function open(j) {
  const tab = await chrome.tabs.create({active:false, url:"about:blank"})
  j.tabId = tab.id
  ensure(Number.isSafeInteger(tab.id) && tab.id > 0 && !tab.active, "TAB_RELEASED")
  await remember(j)
  const muted = await chrome.tabs.update(tab.id, {muted:true})
  ensure(muted.mutedInfo?.muted && !muted.active, "TAB_RELEASED")
  const condition = {tabIds:[tab.id], resourceTypes:["main_frame"]}
  const regexFilter = j.start.startsWith("bili:") ? "^https://www\\.bilibili\\.com/video/BV[a-zA-Z0-9]{10}/?([?#].*)?$"
    : j.start.startsWith("mux:") ? "^https://test-streams\\.mux\\.dev/$"
    : "^https://(v\\.douyin\\.com/[a-zA-Z0-9_-]+|www\\.douyin\\.com/video/[0-9]+)/?([?#].*)?$"
  await dnr.updateSessionRules({removeRuleIds:ruleIds, addRules:[
    {id:7101, priority:1, action:{type:"block"}, condition},
    {id:7102, priority:2, action:{type:"allow"}, condition:{...condition, regexFilter}}
  ]})
  await guard(j)
  await chrome.tabs.update(tab.id, {url:j.url})
  j.state = "SNIFFING"
  await remember(j)
  send(j, {type:"PROGRESS", state:j.state})
}
async function sniff(j) {
  const end = Date.now() + 25000
  let ambiguous = false
  do {
    await guard(j)
    const rows = await cat(j.tabId)
    if (rows.length) {
      ambiguous = true
      const [probe] = await chrome.scripting.executeScript({
        target:{tabId:j.tabId}, world:"MAIN", func:inspectPlayer
      }).catch(() => [])
      if (probe?.result) {
        try {
          const plan = choose(j.start, probe.result, rows)
          j.landed = plan.meta.key
          await guard(j)
          return plan
        } catch (e) { if (e.message !== "AMBIGUOUS_MEDIA") throw e }
      }
    }
    await pause(350)
  } while (Date.now() < end)
  fail(ambiguous ? "AMBIGUOUS_MEDIA" : "FAILED_SNIFF_TIMEOUT")
}
function owned(j, d) {
  return d?.byExtensionId === chrome.runtime.id &&
    d.filename.replaceAll("\\","/").endsWith("/agent-video-bridge/" + j.job_id + "/" + d.filename.split(/[\\/]/).pop()) &&
    /[\\/](raw\.mp4|raw\.webm|audio\.m4s|video\.m4s)$/.test(d.filename)
}
async function download(j, plan) {
  await chrome.offscreen.createDocument({url:"offscreen.html", reasons:["BLOBS"], justification:"限制跳转并核对下载字节"})
  const files = []
  let limit = j.limit
  for (const {url, name} of plan.files) {
    await guard(j)
    j.preparing = true
    const prepared = await chrome.runtime.sendMessage({type:"PREPARE", url, site:plan.site, limit})
    j.preparing = false
    ensure(!prepared.error, prepared.error)
    ensure(prepared.url.startsWith("blob:chrome-extension://" + chrome.runtime.id + "/"), "HANDOFF_REJECTED")
    await guard(j)
    const filename = "agent-video-bridge/" + j.job_id + "/" + name
    const id = await chrome.downloads.download({url:prepared.url, saveAs:false, filename, conflictAction:"uniquify"})
    j.downloads.push(id)
    await remember(j)
    for (;;) {
      j.signal.throwIfAborted()
      const [d] = await chrome.downloads.search({id})
      ensure(d && d.state !== "interrupted", "DOWNLOAD_FAILED")
      ensure(Math.max(d.bytesReceived, d.totalBytes) <= limit, "QUOTA_EXCEEDED")
      if (d.state === "complete") {
        ensure(owned(j,d) && d.filename.replaceAll("\\","/").endsWith("/" + filename) &&
          d.finalUrl === prepared.url && d.exists, "HANDOFF_REJECTED")
        ensure(d.bytesReceived === prepared.bytes, "FAILED_INTEGRITY_CHECK")
        files.push({id, name, path:d.filename, bytes:d.bytesReceived, total:prepared.bytes, cid:plan.meta.cid})
        limit -= d.bytesReceived
        break
      }
      await pause(200)
    }
  }
  await guard(j)
  return {type:"FILE_READY", files, ...plan.meta}
}

async function cleanup(j, recovered = false) {
  await dnr.updateSessionRules({removeRuleIds:ruleIds}).catch(() => {})
  if (await chrome.offscreen.hasDocument()) await chrome.offscreen.closeDocument().catch(() => {})
  for (const id of j.downloads) {
    const [d] = await chrome.downloads.search({id})
    if (d?.byExtensionId !== chrome.runtime.id) continue
    if (d.state === "in_progress") await chrome.downloads.cancel(id).catch(() => {})
    if (d.state === "complete" && !j.accepted && owned(j,d) && !recovered)
      await chrome.downloads.removeFile(id).catch(() => {})
  }
  if (j.tabId && !j.released && !recovered) {
    const tab = await chrome.tabs.get(j.tabId).catch(() => null)
    if (tab && !tab.active && tab.mutedInfo?.muted && belongs(j, tab.pendingUrl || tab.url))
      await chrome.tabs.remove(tab.id).catch(() => {})
  }
  await chrome.storage.local.remove("task")
  await chrome.alarms.clear("timeout")
}

async function start(m) {
  const controller = new AbortController()
  const j = active = {...m, start:keyOf(m.url), controller, signal:controller.signal, port,
    downloads:[], state:"OPENING_TAB", deadline:Date.now()+1800000}
  let error
  try {
    await chrome.alarms.create("timeout", {when:j.deadline})
    await open(j)
    const plan = await sniff(j)
    j.state = "DOWNLOADING"
    await remember(j)
    send(j, {type:"PROGRESS", state:j.state})
    const result = plan.type === "segmented" ? await stream(plan, j, msg => acknowledged(j,msg))
      : await download(j,plan)
    await guard(j)
    await acknowledged(j,result)
    j.accepted = true
  } catch (e) {
    const code = j.signal.reason?.message || e.message
    error = codes.has(code) ? code : "DOWNLOAD_FAILED"
    if (error === "TAB_RELEASED") j.released = true
  } finally {
    await cleanup(j).catch(() => {})
    active = null
    if (error) send(j, error === "CANCELED" ? {type:"CANCELED"} : {type:"ERROR", code:error})
  }
}

function connect() {
  if (port) return
  const p = port = chrome.runtime.connectNative("com.yueying.bridge")
  p.onMessage.addListener(async m => {
    if (m.v !== 1 || p !== port) return
    if (m.type === "PING") return p.postMessage({v:1,type:"PONG"})
    if (m.type === "START" && /^[0-9a-f-]{36}$/.test(m.job_id) && [1,2].includes(m.attempt)) {
      if (matched(active,m)) return
      while (active && p === port) await pause(50)
      if (p === port) void start(m)
    } else if (matched(active,m)) {
      const w = active.waiter
      if (m.type === "CANCEL") abort(active, "CANCELED")
      if (w && (w.type === "CHUNK" ? m.type === "ACK" && m.seq === w.seq : m.type === "ACCEPTED")) w.resolve()
    }
  })
  p.onDisconnect.addListener(() => {
    void chrome.runtime.lastError
    port = null
    if (active) abort(active, "CANCELED")
    setTimeout(connect, 5000)
  })
}
chrome.tabs.onActivated.addListener(({tabId}) => {
  if (tabId === active?.tabId) { active.released = true; abort(active,"TAB_RELEASED") }
})
chrome.tabs.onUpdated.addListener((id, change) => {
  if (id === active?.tabId && ((change.url && !belongs(active,change.url)) || change.mutedInfo?.muted === false)) {
    active.released = true
    abort(active,"TAB_RELEASED")
  }
})
chrome.tabs.onRemoved.addListener(id => {
  if (id === active?.tabId && !active.accepted) abort(active,"TAB_RELEASED")
})
chrome.alarms.onAlarm.addListener(a => {
  if (a.name === "timeout" && active && active.deadline <= Date.now()) abort(active,"TIMEOUT")
})
chrome.runtime.onStartup.addListener(connect)
chrome.storage.local.get("task").then(async ({task}) => {
  if (task) await cleanup(task, true)
  connect()
})
