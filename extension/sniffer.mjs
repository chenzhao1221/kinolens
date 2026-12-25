// Task-local response hints only. The player and site adapter decide ownership.
const cdn = /(?:^|\.)(douyinvod\.com|bilivideo\.com|bilivideo\.cn|zjcdn\.com|bytecdn\.cn|douyincdn\.com)$/
const formats = new Map([
  ["mp4", "video/mp4"], ["webm", "video/webm"], ["m4s", "application/m4s"],
  ["m3u8", "application/vnd.apple.mpegurl"]
])
const SAFE_HOST = /^[a-zA-Z0-9.-]{1,128}$/
const SAFE_CODE = /^[A-Z0-9_]{1,48}$/
const SAFE_MIME = /^[a-zA-Z0-9/+._-]{0,64}$/
const SAFE_TOKEN = /^[a-zA-Z0-9_-]{0,32}$/

function suffix(name) {
  try { name = decodeURIComponent(name) } catch { /* keep literal suffix */ }
  return /\.([a-z0-9]+)$/i.exec(name)?.[1].toLowerCase()
}

function attachment(value) {
  let fallback
  for (const [, key, quoted, plain] of value.matchAll(/;\s*([\w*-]+)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;]*))/g)) {
    const name = quoted ?? plain.trim()
    if (key.toLowerCase() === "filename*") {
      const encoded = /^utf-8'[^']*'(.+)$/i.exec(name)
      if (encoded) return suffix(encoded[1])
    } else if (key.toLowerCase() === "filename") fallback = suffix(name)
  }
  return fallback
}

function totalSize(range, length, status) {
  if (range || status === 206) {
    const match = /^bytes\s+(\d+)-(\d+)\/(\d+)$/i.exec(range)
    if (!match) return
    const [, start, end, total] = match.map(Number)
    if (start <= end && end < total && Number.isSafeInteger(total)) return total
  } else if (/^\d+$/.test(length) && Number.isSafeInteger(Number(length))) return Number(length)
}

export function observe(job, d) {
  if (!job || !Number.isSafeInteger(job.tabId) || job.tabId <= 0 || d.tabId !== job.tabId) return false
  if (!d.url?.startsWith("https://")) return false
  let url
  try { url = new URL(d.url) } catch { return false }
  if (url.username || url.password) return false
  if (job.seenHosts.size < 40) job.seenHosts.add(url.hostname)
  const rows = job.observed
  if (!(d.statusCode >= 200 && d.statusCode < 300) || (rows.size >= 200 && !rows.has(d.url))) return false

  const header = name => d.responseHeaders?.find(h => h.name?.toLowerCase() === name)?.value?.trim() || ""
  const raw = header("content-type").split(";")[0].trim().toLowerCase()
  const mime = /^[a-z0-9!#$&^_.+-]+\/[a-z0-9!#$&^_.+-]+$/.test(raw) ? raw : ""
  const hint = formats.get(suffix(url.pathname)) || formats.get(attachment(header("content-disposition")))
  const generic = !mime || mime === "application/octet-stream"
  if (!hint && d.type !== "media" && !/^(video|audio)\//.test(mime) &&
      !mime.includes("mpegurl") && !mime.includes("m4s") && !(generic && cdn.test(url.hostname))) return false

  const previous = rows.get(d.url)
  const type = generic ? hint || previous?.type || mime : mime
  const size = totalSize(header("content-range"), header("content-length"), d.statusCode)
  const next = {url:d.url, type, status:d.statusCode, reqType:d.type, size:size ?? previous?.size}
  const changed = !previous || previous.type !== next.type || previous.size !== next.size
  rows.set(d.url, next)
  return changed
}

// L3: Monotonic event counter so events arriving during executeScript()/guard() wake immediately.
export function notifySniff(j) {
  if (!j) return
  j.sniffSeq = (j.sniffSeq || 0) + 1
  if (!j.sniffWake) return
  const wake = j.sniffWake
  j.sniffWake = null
  wake()
}

export function waitSniffTick(j, ms, seenSeq = j.sniffSeq || 0) {
  if (j.signal.aborted) return Promise.reject(j.signal.reason || new Error("CANCELED"))
  if ((j.sniffSeq || 0) !== seenSeq) return Promise.resolve()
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

// H4: Strict allowlist sanitizer for diagnostics sent out of the browser extension.
export function sanitizeDiag(raw) {
  if (!raw || typeof raw !== "object") return {}
  const out = {}
  if (typeof raw.stage === "string" && SAFE_CODE.test(raw.stage)) out.stage = raw.stage
  if (typeof raw.errCode === "string" && SAFE_CODE.test(raw.errCode)) out.errCode = raw.errCode
  if (typeof raw.lastErr === "string" && SAFE_CODE.test(raw.lastErr)) out.lastErr = raw.lastErr
  if (typeof raw.tabStatus === "string" && ["loading", "complete", "unloaded", ""].includes(raw.tabStatus)) {
    out.tabStatus = raw.tabStatus
  }
  if (Number.isInteger(raw.obsCount) && raw.obsCount >= 0) out.obsCount = raw.obsCount
  if (Array.isArray(raw.allHosts)) {
    out.allHosts = raw.allHosts
      .filter(h => typeof h === "string" && SAFE_HOST.test(h))
      .slice(0, 20)
  }
  if (Array.isArray(raw.obsSummary)) {
    out.obsSummary = raw.obsSummary.slice(0, 15).map(item => {
      if (!item || typeof item !== "object") return null
      const host = typeof item.host === "string" && SAFE_HOST.test(item.host) ? item.host : ""
      const type = typeof item.type === "string" && SAFE_MIME.test(item.type) ? item.type : ""
      const reqType = typeof item.reqType === "string" && SAFE_TOKEN.test(item.reqType) ? item.reqType : ""
      const status = Number.isInteger(item.status) && item.status >= 0 && item.status < 1000 ? item.status : 0
      return { host, type, status, reqType }
    }).filter(Boolean)
  }
  if (raw.dom && typeof raw.dom === "object") {
    const d = raw.dom
    const dom = {}
    if (typeof d.host === "string" && SAFE_HOST.test(d.host)) dom.host = d.host
    if (typeof d.visState === "string" && SAFE_TOKEN.test(d.visState)) dom.visState = d.visState
    if (typeof d.readyState === "string" && SAFE_TOKEN.test(d.readyState)) dom.readyState = d.readyState
    if (Number.isInteger(d.videoCount) && d.videoCount >= 0) dom.videoCount = d.videoCount
    if (Array.isArray(d.videos)) {
      dom.videos = d.videos.slice(0, 6).map(v => {
        if (!v || typeof v !== "object") return null
        return {
          rs: Number(v.rs) || 0,
          ns: Number(v.ns) || 0,
          paused: Boolean(v.paused),
          muted: Boolean(v.muted),
          w: Math.round(Number(v.w) || 0),
          h: Math.round(Number(v.h) || 0),
          vw: Number(v.vw) || 0,
          vh: Number(v.vh) || 0,
          vis: typeof v.vis === "string" && SAFE_TOKEN.test(v.vis) ? v.vis : "",
          dur: Number.isFinite(v.dur) ? Number(Number(v.dur).toFixed(2)) : null,
          srcKind: typeof v.srcKind === "string" && SAFE_TOKEN.test(v.srcKind) ? v.srcKind : "",
          srcHost: typeof v.srcHost === "string" && SAFE_HOST.test(v.srcHost) ? v.srcHost : "",
          enc: Boolean(v.enc)
        }
      }).filter(Boolean)
    }
    if (d.bili && typeof d.bili === "object") {
      dom.bili = {
        hasInit: Boolean(d.bili.hasInit),
        hasPlay: Boolean(d.bili.hasPlay),
        p: Number.isInteger(d.bili.p) ? d.bili.p : 0,
        vCount: Number.isInteger(d.bili.vCount) ? d.bili.vCount : 0,
        aCount: Number.isInteger(d.bili.aCount) ? d.bili.aCount : 0,
        hasCid: Boolean(d.bili.hasCid),
        cidMatch: Boolean(d.bili.cidMatch)
      }
    }
    out.dom = dom
  }
  return out
}
