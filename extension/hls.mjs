import {ensure, fail, mediaURL} from "./adapters/select.mjs"

const unsupported = "UNSUPPORTED_STREAM_TYPE"
export const DEFAULT_CONCURRENCY = 4
const MAX_CONCURRENCY = 8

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

async function cancelBody(r) {
  try { await r?.body?.cancel?.() } catch { /* ignore */ }
}

export async function get(url, signal, limit) {
  const r = await fetch(url, {redirect: "error", credentials: "omit", referrerPolicy: "no-referrer",
    cache: "no-store", signal})
  if ([401, 403].includes(r.status)) {
    await cancelBody(r)
    fail("FAILED_DOWNLOAD_AUTH")
  }
  if ([408, 429, 502, 503, 504].includes(r.status)) {
    const err = new Error("NETWORK_TEMPORARY")
    if (r.status === 429 || r.status === 503) {
      err.rateLimited = true
      err.status = r.status
      const ra = Number(r.headers?.get?.("retry-after"))
      if (Number.isFinite(ra) && ra > 0) err.retryAfterMs = Math.min(ra * 1000, 5000)
    }
    await cancelBody(r)
    throw err
  }
  if (!(r.status === 200 && r.body && !/text\/html|application\/json/i.test(r.headers.get("Content-Type")))) {
    await cancelBody(r)
    fail("FAILED_INTEGRITY_CHECK")
  }
  if (!(Number(r.headers.get("content-length")) <= limit)) {
    await cancelBody(r)
    fail("QUOTA_EXCEEDED")
  }
  return r
}

async function playlist(url, site, signal, master) {
  const response = await get(url, signal, 1024 * 1024)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let size = 0, text = ""
  try {
    while (true) {
      const {done, value} = await reader.read()
      if (done) break
      size += value.length
      ensure(size <= 1024 * 1024, unsupported)
      text += decoder.decode(value, {stream: true})
    }
  } catch (err) {
    await reader.cancel().catch(() => {})
    throw err
  }
  const p = parse(text + decoder.decode(), url, site, master)
  return p.variant ? playlist(p.variant, site, signal, false) : p
}

function abortableDelay(ms, signal) {
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason || new Error("CANCELED"))
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort)
      resolve()
    }, ms)
    function onAbort() {
      clearTimeout(timer)
      reject(signal.reason || new Error("CANCELED"))
    }
    signal?.addEventListener("abort", onAbort, {once: true})
  })
}

function encodeBase64(buf, used) {
  let s = ""
  for (let i = 0; i < used; i += 16384) {
    s += String.fromCharCode(...buf.subarray(i, Math.min(i + 16384, used)))
  }
  return btoa(s)
}

async function streamSerial(kind, parts, plan, task, send) {
  const maxRateLimitRetries = Math.max(0, Math.min(3, task.maxRateLimitRetries ?? 2))
  const baseRetryMs = Math.max(0, task.retryDelayMs ?? 300)
  let seq = 0, bytes = 0
  const buf = new Uint8Array(task.chunk)
  for (const url of parts) {
    let attempt = 0
    while (true) {
      let r
      try {
        r = await get(url, task.signal, task.limit - bytes)
      } catch (err) {
        // M7: bounded per-segment backoff on 429/503 in serial branch
        if (err?.rateLimited && !task.signal.aborted && attempt < maxRateLimitRetries) {
          attempt++
          const waitMs = err.retryAfterMs ?? Math.min(baseRetryMs * attempt, 2000)
          await abortableDelay(waitMs, task.signal)
          continue
        }
        throw err
      }
      const reader = r.body.getReader()
      let used = 0
      async function flush(last) {
        ensure(used > 0, "FAILED_INTEGRITY_CHECK")
        task.signal.throwIfAborted()
        await send({type:"CHUNK", kind, seq:seq++, byte_count:used, data:encodeBase64(buf, used), last})
        used = 0
      }
      try {
        while (true) {
          const {value, done} = await reader.read()
          if (done) break
          bytes += value.length
          ensure(bytes <= task.limit, "QUOTA_EXCEEDED")
          for (let i = 0; i < value.length;) {
            if (used === buf.length) await flush(false)
            const n = Math.min(value.length - i, buf.length - used)
            buf.set(value.subarray(i, i + n), used)
            used += n
            i += n
          }
        }
        await flush(true)
        break
      } catch (err) {
        // M8: cancel reader on quota overflow or send failure
        await reader.cancel().catch(() => {})
        throw err
      }
    }
  }
  return {type:"END", seq, bytes, parts:parts.length, ...plan.meta}
}

export async function stream(plan, task, send) {
  const {kind, parts, duration} = await playlist(plan.url, plan.site, task.signal, true)
  if (plan.meta.duration != null) {
    ensure(Math.abs(duration - plan.meta.duration) <= Math.max(2, duration * .05), "FAILED_INTEGRITY_CHECK")
  }
  const reqConc = task.concurrency == null ? DEFAULT_CONCURRENCY : Math.floor(Number(task.concurrency))
  const concurrency = Math.max(1, Math.min(MAX_CONCURRENCY, Number.isFinite(reqConc) ? reqConc : DEFAULT_CONCURRENCY))
  if (concurrency === 1 || parts.length <= 1) {
    return streamSerial(kind, parts, plan, task, send)
  }

  const maxPrefetch = Math.max(concurrency * 2, task.maxPrefetch || concurrency * 2)
  const maxBufferBytes = task.maxBufferBytes ?? Math.min(8 * 1024 * 1024, Math.max(task.chunk * 8, 2 * 1024 * 1024))
  const maxRateLimitRetries = Math.max(0, Math.min(3, task.maxRateLimitRetries ?? 2))
  const baseRetryMs = Math.max(0, task.retryDelayMs ?? 300)

  const inner = new AbortController()
  const onOuterAbort = () => inner.abort(task.signal.reason || new Error("CANCELED"))
  if (task.signal.aborted) onOuterAbort()
  else task.signal.addEventListener("abort", onOuterAbort, {once: true})

  let seq = 0
  let deliveredBytes = 0
  let fetchedBytes = 0
  let bufferedBytes = 0
  let reservedBytes = 0
  let estimatedSegBytes = Math.min(maxBufferBytes, Math.max(1, task.chunk))
  let nextFetch = 0
  let nextDeliver = 0
  let inFlight = 0
  let activeLimit = concurrency
  let fatalError = null
  const buffered = new Map()
  const workers = new Set()
  const retryQueue = []
  const retryTimers = new Set()
  const waiters = new Set()

  function wake() {
    if (waiters.size) {
      const list = [...waiters]
      waiters.clear()
      for (const r of list) r()
    }
  }
  function waitEvent() {
    return new Promise(resolve => { waiters.add(resolve) })
  }

  function scheduleRetry(idx, attempt, waitMs) {
    const readyAt = Date.now() + waitMs
    retryQueue.push({ idx, attempt, readyAt })
    retryQueue.sort((a, b) => a.idx - b.idx)
    const timer = setTimeout(() => {
      retryTimers.delete(timer)
      pump()
      wake()
    }, waitMs)
    retryTimers.add(timer)
  }

  async function fetchOne(idx, attempt) {
    const url = parts[idx]
    let segBytes = 0
    let myReserved = Math.min(maxBufferBytes, estimatedSegBytes)
    reservedBytes += myReserved
    const segChunks = []
    let reader = null
    try {
      inner.signal.throwIfAborted()
      const remaining = task.limit - fetchedBytes
      ensure(remaining > 0, "QUOTA_EXCEEDED")
      const r = await get(url, inner.signal, remaining)
      reader = r.body.getReader()
      while (true) {
        // M6: backpressure on non-head-of-line prefetches if buffer cap is reached
        while (idx !== nextDeliver && bufferedBytes >= maxBufferBytes && !fatalError && !inner.signal.aborted) {
          await waitEvent()
        }
        inner.signal.throwIfAborted()
        const {value, done} = await reader.read()
        if (done) break
        if (!value?.length) continue
        segBytes += value.length
        fetchedBytes += value.length
        bufferedBytes += value.length
        if (myReserved > 0) {
          const release = Math.min(myReserved, value.length)
          myReserved -= release
          reservedBytes -= release
        }
        if (fetchedBytes > task.limit) fail("QUOTA_EXCEEDED")
        segChunks.push(value)
      }
      ensure(segBytes > 0, "FAILED_INTEGRITY_CHECK")
      // Release any leftover reservation
      if (myReserved > 0) {
        reservedBytes -= myReserved
        myReserved = 0
      }
      estimatedSegBytes = Math.min(maxBufferBytes, Math.max(estimatedSegBytes, segBytes))
      // M6: store chunk list directly without duplicating into a contiguous Uint8Array
      buffered.set(idx, { chunks: segChunks, length: segBytes })
    } catch (err) {
      await reader?.cancel?.().catch(() => {})
      if (myReserved > 0) {
        reservedBytes -= myReserved
        myReserved = 0
      }
      // Roll back partial bytes from failed attempt before retry or abort
      fetchedBytes -= segBytes
      bufferedBytes -= segBytes
      if (err?.rateLimited && !inner.signal.aborted) {
        // M7: proactively throttle down to serial and route retry back through scheduler queue
        activeLimit = 1
        if (attempt < maxRateLimitRetries) {
          const nextAttempt = attempt + 1
          const waitMs = err.retryAfterMs ?? Math.min(baseRetryMs * nextAttempt, 2000)
          scheduleRetry(idx, nextAttempt, waitMs)
          return
        }
      }
      if (!fatalError) {
        fatalError = err
        inner.abort(err)
      }
    }
  }

  function hasHeadSlot(idx) {
    return idx === nextDeliver && inFlight === 0
  }

  function pump() {
    while (!fatalError && !inner.signal.aborted && inFlight < activeLimit) {
      const now = Date.now()
      // Prioritize ready retries (lowest idx first) so head-of-line unblocks first under activeLimit=1
      const readyRetryPos = retryQueue.findIndex(e => e.readyAt <= now)
      let job = null
      if (readyRetryPos !== -1) {
        const cand = retryQueue[readyRetryPos]
        if (bufferedBytes + reservedBytes < maxBufferBytes || hasHeadSlot(cand.idx)) {
          job = retryQueue.splice(readyRetryPos, 1)[0]
        } else {
          break
        }
      } else if (retryQueue.length > 0 && activeLimit === 1) {
        // Under serial throttle, wait for earlier queued retry rather than launching a newer segment ahead of it
        break
      } else if (
        nextFetch < parts.length &&
        (nextFetch - nextDeliver) < maxPrefetch &&
        (bufferedBytes + reservedBytes < maxBufferBytes || hasHeadSlot(nextFetch))
      ) {
        job = { idx: nextFetch++, attempt: 0 }
      } else {
        break
      }

      inFlight++
      const p = fetchOne(job.idx, job.attempt).finally(() => {
        inFlight--
        workers.delete(p)
        pump()
        wake()
      })
      workers.add(p)
    }
  }

  const buf = new Uint8Array(task.chunk)
  try {
    pump()
    while (nextDeliver < parts.length) {
      while (!buffered.has(nextDeliver) && !fatalError && !inner.signal.aborted) {
        pump()
        await waitEvent()
      }
      if (fatalError) throw fatalError
      task.signal.throwIfAborted()
      const seg = buffered.get(nextDeliver)
      buffered.delete(nextDeliver)
      bufferedBytes -= seg.length
      nextDeliver++
      pump()
      wake()

      let used = 0
      async function flush(last) {
        ensure(used > 0, "FAILED_INTEGRITY_CHECK")
        task.signal.throwIfAborted()
        await send({type:"CHUNK", kind, seq:seq++, byte_count:used, data:encodeBase64(buf, used), last})
        used = 0
      }
      for (const chunk of seg.chunks) {
        for (let i = 0; i < chunk.length;) {
          if (used === buf.length) await flush(false)
          const n = Math.min(chunk.length - i, buf.length - used)
          buf.set(chunk.subarray(i, i + n), used)
          used += n
          i += n
        }
      }
      await flush(true)
      deliveredBytes += seg.length
    }
    return {type:"END", seq, bytes:deliveredBytes, parts:parts.length, ...plan.meta}
  } catch (err) {
    if (!inner.signal.aborted) inner.abort(err)
    throw err
  } finally {
    task.signal.removeEventListener("abort", onOuterAbort)
    for (const t of retryTimers) clearTimeout(t)
    retryTimers.clear()
    retryQueue.length = 0
    buffered.clear()
    bufferedBytes = 0
    reservedBytes = 0
    wake()
    await Promise.allSettled([...workers])
  }
}
