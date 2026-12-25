import {ensure, fail, mediaURL} from "./adapters/select.mjs"

const unsupported = "UNSUPPORTED_STREAM_TYPE"
export function parse(text, url, site, master = true) {
  const lines = text.trim().split(/\r?\n/).map(s => s.trim()).filter(Boolean)
  ensure(lines.shift() === "#EXTM3U" && lines.length < 40000, unsupported)
  const resolve = value => mediaURL(value, site, url)
  const parts = [], variants = []
  let init, pending = false, ended = false, duration = 0
  for (let i = 0; i < lines.length; ++i) {
    const line = lines[i]
    if (line.startsWith("#EXT-X-STREAM-INF:")) {
      const uri = lines[++i]
      ensure(master && uri && !uri.startsWith("#") && !pending && !parts.length && !init, unsupported)
      if (!/\b(AUDIO|VIDEO|SUBTITLES)=/.test(line)) {
        const rate = Number(line.match(/\bBANDWIDTH=(\d+)/)?.[1])
        if (rate > 0) variants.push({url: resolve(uri), rate})
      }
    } else if (line.startsWith("#EXT-X-MAP:")) {
      const match = line.match(/^#EXT-X-MAP:URI="([^"]+)"$/)
      ensure(match && !init && !parts.length && !pending && !ended, unsupported)
      init = resolve(match[1])
    } else if (line === "#EXT-X-ENDLIST") {
      ensure(!pending && !ended, unsupported)
      ended = true
    } else if (line.startsWith("#EXTINF:")) {
      const n = Number(line.slice(8).split(",")[0])
      ensure(!ended && !pending && Number.isFinite(n) && n > 0, unsupported)
      duration += n
      pending = true
    } else if (!line.startsWith("#")) {
      ensure(pending && !ended, unsupported)
      parts.push(resolve(line))
      pending = false
    } else if (line.startsWith("#EXT") && !/^#EXT-X-(VERSION:\d+|TARGETDURATION:\d+|MEDIA-SEQUENCE:\d+|PLAYLIST-TYPE:VOD|INDEPENDENT-SEGMENTS|PROGRAM-DATE-TIME:.+)$/.test(line)) {
      fail(unsupported)
    }
  }
  if (variants.length) {
    ensure(!ended && !parts.length && !pending && !init, unsupported)
    return {variant: variants.sort((a, b) => a.rate - b.rate)[0].url}
  }
  ensure(ended && parts.length && !pending, unsupported)
  return {kind: init ? "fmp4" : "ts", parts: init ? [init, ...parts] : parts, duration}
}

export async function get(url, signal, limit) {
  const r = await fetch(url, {redirect: "error", credentials: "omit", referrerPolicy: "no-referrer",
    cache: "no-store", signal})
  ensure(![401, 403].includes(r.status), "FAILED_DOWNLOAD_AUTH")
  if ([408, 502, 503, 504].includes(r.status)) fail("NETWORK_TEMPORARY")
  ensure(r.status === 200 && r.body && !/text\/html|application\/json/i.test(r.headers.get("Content-Type")),
    "FAILED_INTEGRITY_CHECK")
  ensure(Number(r.headers.get("content-length")) <= limit, "QUOTA_EXCEEDED")
  return r
}

async function playlist(url, site, signal, master) {
  const response = await get(url, signal, 1024 * 1024)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let size = 0, text = ""
  while (true) {
    const {done, value} = await reader.read()
    if (done) break
    size += value.length
    ensure(size <= 1024 * 1024, unsupported)
    text += decoder.decode(value, {stream: true})
  }
  const p = parse(text + decoder.decode(), url, site, master)
  return p.variant ? playlist(p.variant, site, signal, false) : p
}

export async function stream(plan, task, send) {
  const {kind, parts, duration} = await playlist(plan.url, plan.site, task.signal, true)
  if (plan.meta.duration != null) {
    ensure(Math.abs(duration - plan.meta.duration) <= Math.max(2, duration * .05), "FAILED_INTEGRITY_CHECK")
  }
  let seq = 0, bytes = 0
  const buf = new Uint8Array(task.chunk)
  for (const url of parts) {
    const r = await get(url, task.signal, task.limit - bytes)
    const reader = r.body.getReader()
    let used = 0
    async function flush(last) {
      ensure(used > 0, "FAILED_INTEGRITY_CHECK")
      task.signal.throwIfAborted()
      let s = ""
      for (let i = 0; i < used; i += 16384) {
        s += String.fromCharCode(...buf.subarray(i, Math.min(i + 16384, used)))
      }
      await send({type:"CHUNK", kind, seq:seq++, byte_count:used, data:btoa(s), last})
      used = 0
    }
    while (true) {
      const {value, done} = await reader.read()
      if (done) break
      bytes += value.length
      ensure(bytes <= task.limit, "QUOTA_EXCEEDED")
      for (let i = 0; i < value.length;) {
        if (used === buf.length) await flush(false)
        const n = Math.min(value.length - i, buf.length - used)
        buf.set(value.subarray(i, i+n), used)
        used += n
        i += n
      }
    }
    await flush(true)
  }
  return {type:"END", seq, bytes, parts:parts.length, ...plan.meta}
}
