import {get} from "./hls.mjs"
import {ensure, mediaURL} from "./adapters/select.mjs"

// downloads.download cannot reject a network redirect before it happens.
// Only hand it a same-extension blob. Closing this document cancels outstanding reads.
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (sender.id !== chrome.runtime.id || m.type !== "PREPARE") return
  async function prepare() {
    const url = mediaURL(m.url, m.site)
    const r = await get(url, AbortSignal.timeout(1200000), m.limit)
    let bytes = 0
    const body = r.body.pipeThrough(new TransformStream({
      transform(chunk, out) {
        bytes += chunk.length
        ensure(bytes <= m.limit, "QUOTA_EXCEEDED")
        out.enqueue(chunk)
      }
    }))
    const blob = await new Response(body, {headers: {"Content-Type": "application/octet-stream"}}).blob()
    const total = Number(r.headers.get("content-length"))
    ensure(bytes > 0 && (!total || total === bytes), "FAILED_INTEGRITY_CHECK")
    return {url: URL.createObjectURL(blob), bytes}
  }
  prepare().then(reply, e => reply({error: e.message}))
  return true
})
