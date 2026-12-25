// Task-local response hints only. The player and site adapter decide ownership.
const cdn = /(?:^|\.)(douyinvod\.com|bilivideo\.com|bilivideo\.cn|zjcdn\.com|bytecdn\.cn|douyincdn\.com)$/
const formats = new Map([
  ["mp4", "video/mp4"], ["webm", "video/webm"], ["m4s", "application/m4s"],
  ["m3u8", "application/vnd.apple.mpegurl"]
])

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
