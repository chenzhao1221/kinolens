import {observe} from "./sniffer.mjs"
import {choose, inspectPlayer, keyOf, fail, ensure} from "./adapters/select.mjs"
import {stream} from "./hls.mjs"
import {getSubtitleAdapter} from "./adapters/subtitles.mjs"

let active, port
const pause = ms => new Promise(resolve => setTimeout(resolve, ms))
const matched = (j, m) => j && j.job_id === m.job_id && j.attempt === m.attempt
const ruleIds = [7101, 7102, 7103]
const dnr = chrome.declarativeNetRequest
const codes = new Set(["DOMAIN_NOT_ALLOWED",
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
function notifySniff(j) {
  if (!j?.sniffWake) return
  const wake = j.sniffWake
  j.sniffWake = null
  wake()
}
function waitSniffTick(j, ms) {
  if (j.signal.aborted) return Promise.reject(j.signal.reason || new Error("CANCELED"))
  return new Promise((resolve, reject) => {
    const timer = setTimeout(done, ms)
    function done() {
      clearTimeout(timer)
      j.signal.removeEventListener("abort", onAbort)
      if (j.sniffWake === done) j.sniffWake = null
      resolve()
    }
    function onAbort() {
      clearTimeout(timer)
      if (j.sniffWake === done) j.sniffWake = null
      reject(j.signal.reason || new Error("CANCELED"))
    }
    j.sniffWake = done
    j.signal.addEventListener("abort", onAbort, {once: true})
  })
}
function abort(j, reason) {
  if (j.signal.aborted) return
  j.sniffWake = null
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
    : j.start.startsWith("mux:") ? "^https://(test-streams\\.mux\\.dev/|hlsjs\\.video-dev\\.org/demo/)$"
    : "^https://(v\\.douyin\\.com/[a-zA-Z0-9_-]+|www\\.iesdouyin\\.com/share/video/[0-9]+|www\\.douyin\\.com/video/[0-9]+)/?([?#].*)?$"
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

function safeHost(u) {
  try { return new URL(u).hostname } catch { return '' }
}
function safePathPrefix(u) {
  try { return new URL(u).pathname.slice(0, 36) } catch { return '' }
}
function inspectDiag() {
  const vids = [...document.querySelectorAll('video')].slice(0, 6).map(v => {
    const r = v.getBoundingClientRect()
    const s = v.currentSrc || ''
    let srcKind = 'empty', srcHost = '', srcPathPrefix = ''
    if (s.startsWith('blob:')) srcKind = 'blob'
    else if (s.startsWith('https:')) {
      srcKind = 'https'
      try { const u = new URL(s); srcHost = u.hostname; srcPathPrefix = u.pathname.slice(0, 36) } catch {}
    } else if (s) srcKind = s.split(':')[0].slice(0, 12)
    return {
      rs: v.readyState, ns: v.networkState, paused: v.paused, muted: v.muted,
      w: Math.round(r.width), h: Math.round(r.height), vw: v.videoWidth, vh: v.videoHeight,
      vis: getComputedStyle(v).visibility, dur: Number.isFinite(v.duration) ? Number(v.duration.toFixed(2)) : null,
      srcKind, srcHost, srcPathPrefix, enc: !!v.mediaKeys,
      aweme: v.closest('[data-aweme-id]')?.dataset?.awemeId || ''
    }
  })
  const out = {
    href: location.origin + location.pathname.slice(0, 64),
    title: document.title.slice(0, 48),
    visState: document.visibilityState,
    readyState: document.readyState,
    videoCount: document.querySelectorAll('video').length,
    videos: vids
  }
  if (location.hostname === 'www.bilibili.com') {
    const st = window.__INITIAL_STATE__
    const info = st?.videoData
    const p = Number(new URL(location.href).searchParams.get('p') || 1)
    const play = window.__playinfo__?.data
    out.bili = {
      hasInit: !!st, hasPlay: !!play, bv: info?.bvid || '',
      p, cid: String(info?.pages?.find(i => i.page === p)?.cid || ''),
      current: String(st?.cid || info?.cid || ''),
      playCid: String(play?.cid || ''),
      vCount: (play?.dash?.video || []).length,
      aCount: (play?.dash?.audio || []).length
    }
  }
  return out
}

async function sniff(j) {
  const end = Date.now() + 25000
  let ambiguous = false
  let lastErr = ''
  do {
    await guard(j)
    const rows = [...j.observed.values()]
    const curTab = rows.length ? null : await chrome.tabs.get(j.tabId).catch(() => null)
    if (rows.length || curTab?.status === "complete") {
      if (rows.length) ambiguous = true
      const [probe] = await chrome.scripting.executeScript({
        target:{tabId:j.tabId}, world:'MAIN', func:inspectPlayer
      }).catch(() => [])
      if (probe?.result) {
        try {
          const plan = choose(j.start, probe.result, rows, { mediaMode: j.media_mode || "full", quality: j.quality || "standard" })
          j.landed = plan.meta.key
          await guard(j)
          return plan
        } catch (e) {
          lastErr = e.message
          if (e.message !== 'AMBIGUOUS_MEDIA') throw e
        }
      }
    }
    await waitSniffTick(j, 350)
    if (!j.signal.aborted) await pause(25)
  } while (Date.now() < end)
  const tab = await chrome.tabs.get(j.tabId).catch(() => null)
  const [diagProbe] = await chrome.scripting.executeScript({
    target:{tabId:j.tabId}, world:'MAIN', func:inspectDiag
  }).catch(() => [])
  const obsSummary = [...j.observed.values()].slice(0, 15).map(r => ({
    host: safeHost(r.url), path: safePathPrefix(r.url), type: String(r.type || '').split(';')[0],
    status: r.status || 0, reqType: r.reqType || ''
  }))
  const allHosts = [...(j.seenHosts || [])].slice(0, 20)
  send(j, {type:'DIAG', diag:{
    tabStatus: tab?.status || '', obsCount: j.observed.size,
    obsSummary, allHosts, lastErr, dom: diagProbe?.result || null
  }})
  fail(ambiguous ? 'AMBIGUOUS_MEDIA' : 'FAILED_SNIFF_TIMEOUT')
}
function owned(j, d) {
  return d?.byExtensionId === chrome.runtime.id &&
    d.filename.replaceAll("\\","/").endsWith("/agent-video-bridge/" + j.job_id + "/" + d.filename.split(/[\\/]/).pop()) &&
    /[\\/](raw\.mp4|raw\.webm|audio\.m4s|video\.m4s)$/.test(d.filename)
}
async function download(j, plan, subtitle = null) {
  const referer = plan.site === "bili" ? "https://www.bilibili.com/" : plan.site === "dy" ? "https://www.douyin.com/" : ""
  const domains = plan.site === "bili" ? ["bilivideo.com", "bilivideo.cn"] : plan.site === "dy" ? ["douyinvod.com", "douyin.com", "bytecdn.cn"] : []
  if (referer && domains.length) {
    await dnr.updateSessionRules({removeRuleIds:[7103], addRules:[{
      id:7103, priority:3,
      action:{type:"modifyHeaders", requestHeaders:[{header:"Referer", operation:"set", value:referer}]},
      condition:{initiatorDomains:[chrome.runtime.id], requestDomains:domains, resourceTypes:["xmlhttprequest", "other"]}
    }]})
  }
  if (!(await chrome.offscreen.hasDocument())) {
    await chrome.offscreen.createDocument({url:"offscreen.html", reasons:["BLOBS"], justification:"限制跳转并核对下载字节"})
  }
  const files = []
  let limit = j.limit
  for (const {url, name, fallbacks} of plan.files) {
    const candidates = [url, ...(fallbacks || [])]
    let prepared
    for (let idx = 0; idx < candidates.length; idx++) {
      await guard(j)
      j.preparing = true
      prepared = await chrome.runtime.sendMessage({type:"PREPARE", url:candidates[idx], site:plan.site, limit})
      j.preparing = false
      if (!prepared?.error) break
      if (prepared.error === "QUOTA_EXCEEDED" || prepared.error === "CANCELED" || prepared.error === "TAB_RELEASED") break
    }
    ensure(prepared && !prepared.error, prepared?.error || "DOWNLOAD_FAILED")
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
  return {type:"FILE_READY", files, media_mode:plan.mediaMode || "full", ...(subtitle ? {subtitle} : {}), ...plan.meta}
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
    downloads:[], observed:new Map(), seenHosts:new Set(), state:"OPENING_TAB", deadline:Date.now()+1800000}
  let error
  try {
    await chrome.alarms.create("timeout", {when:j.deadline})
    await open(j)
    const plan = await sniff(j)
    let subtitle = null
    if (j.prefer_subtitles !== false && j.media_mode !== "video_only") {
      const subAdapter = getSubtitleAdapter(plan.site)
      if (subAdapter && plan.meta?.bvid && plan.meta?.cid) {
        subtitle = await subAdapter({
          bvid: plan.meta.bvid, cid: plan.meta.cid, part: plan.meta.part, duration: plan.meta.duration
        }, { signal: j.signal }).catch(() => null)
      }
    }
    let result
    if (subtitle && j.media_mode === "text_only") {
      result = { type: "SUBTITLE_READY", subtitle, media_mode: "text_only", ...plan.meta }
    } else {
      j.state = "DOWNLOADING"
      await remember(j)
      send(j, {type:"PROGRESS", state:j.state})
      result = plan.type === "segmented" ? await stream(plan, j, msg => acknowledged(j,msg))
        : await download(j, plan, subtitle)
    }
    await guard(j)
    await acknowledged(j,result)
    j.accepted = true
  } catch (e) {
    const raw = String(j.signal.reason?.message || e?.message || "")
    error = codes.has(raw) ? raw : "DOWNLOAD_FAILED"
    if (error === "TAB_RELEASED") j.released = true
    if (error !== "CANCELED" && error !== "AMBIGUOUS_MEDIA" && error !== "FAILED_SNIFF_TIMEOUT") {
      send(j, {type:"DIAG", diag:{stage:j.state, errCode:error, rawErr:raw.replace(/https?:\/\/\S+/g, "<url>").slice(0, 120)}})
    }
  } finally {
    await cleanup(j).catch(() => {})
    active = null
    if (error) send(j, error === "CANCELED" ? {type:"CANCELED"} : {type:"ERROR", code:error})
  }
}

function connect() {
  if (port) return
  const p = port = chrome.runtime.connectNative("com.kinolens.bridge")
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
  if (id !== active?.tabId) return
  if ((change.url && !belongs(active,change.url)) || change.mutedInfo?.muted === false) {
    active.released = true
    abort(active,"TAB_RELEASED")
  } else if (change.status === "complete") {
    notifySniff(active)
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

chrome.webRequest.onResponseStarted.addListener(d => { if (observe(active, d)) notifySniff(active) },
  {urls:["https://*/*"]}, ["responseHeaders"])

