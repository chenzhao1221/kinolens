export const fail = code => { throw new Error(code) }
export const ensure = (ok, code = "AMBIGUOUS_MEDIA") => { if (!ok) fail(code) }
const SAFE_CODEC = /^[a-zA-Z0-9._,-]{1,64}$/
const hosts = {
  dy: ["douyinvod.com", "douyin.com", "bytecdn.cn"],
  bili: ["bilivideo.com", "bilivideo.cn"],
  mux: ["test-streams.mux.dev"]
}
export function mediaURL(value, site, base) {
  ensure(typeof value === "string" && value.length && !/[\s\\]/.test(value), "DOMAIN_NOT_ALLOWED")
  const u = new URL(value, base)
  ensure(u.protocol === "https:" && !u.port && !u.username && !u.password &&
    hosts[site]?.some(h => u.hostname === h || (site !== "mux" && u.hostname.endsWith("." + h))),
    "DOMAIN_NOT_ALLOWED")
  return u.href
}

export function keyOf(url) {
  const u = new URL(url)
  ensure(u.protocol === "https:" && !u.username && !u.password && !u.port, "DOMAIN_NOT_ALLOWED")
  const id = u.pathname.match(/^\/video\/([0-9]{1,24})\/?$/)
  if (id && u.hostname === "www.douyin.com") return "dy:" + id[1]
  if ((u.hostname === "v.douyin.com" && /^\/[\w-]+\/?$/.test(u.pathname)) ||
      (u.hostname === "www.iesdouyin.com" && /^\/share\/video\/[0-9]{1,24}\/?$/.test(u.pathname))) return "short"
  if (u.hostname === "b23.tv" && /^\/[\w-]+\/?$/.test(u.pathname)) return "short:bili"
  const bv = u.pathname.match(/^\/video\/(BV[A-Za-z0-9]{10})\/?$/)
  const p = u.searchParams.get("p") ?? "1"
  if (bv && u.hostname === "www.bilibili.com" && /^[1-9]\d{0,4}$/.test(p) &&
      u.searchParams.getAll("p").length <= 1) return "bili:" + bv[1] + ":" + p
  if (u.href === "https://test-streams.mux.dev/" || u.href === "https://hlsjs.video-dev.org/demo/") return "mux:player"
  fail("DOMAIN_NOT_ALLOWED")
}

// Runs in MAIN only to read the active HTMLMediaElement and public player metadata.
// Do not return arbitrary objects, headers or page storage.
export function inspectPlayer() {
  const allVideos = [...document.querySelectorAll("video")]
  const activeVideos = allVideos.filter(v => {
    const r = v.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
      r.left < innerWidth && r.right > 0 && v.readyState >= 1 &&
      getComputedStyle(v).visibility === "visible"
  })
  let v = null
  let deferred = false
  if (activeVideos.length === 1) {
    v = activeVideos[0]
  } else if (activeVideos.length === 0 && document.visibilityState === "hidden") {
    if (location.hostname === "www.douyin.com") {
      const visHttps = allVideos.filter(x =>
        getComputedStyle(x).visibility === "visible" && /^https:/.test(x.currentSrc || ""))
      if (visHttps.length === 1) { v = visHttps[0]; deferred = true }
    } else if (location.hostname === "www.bilibili.com") {
      const visVids = allVideos.filter(x => getComputedStyle(x).visibility === "visible")
      if (visVids.length === 1) { v = visVids[0]; deferred = true }
    } else if (location.hostname === "hlsjs.video-dev.org") {
      // Background tabs pause hls.js before metadata, so readyState stays 0.
      const visVids = allVideos.filter(x => getComputedStyle(x).visibility === "visible" &&
        /^blob:https:\/\/hlsjs\.video-dev\.org\//.test(x.currentSrc || ""))
      if (visVids.length === 1) { v = visVids[0]; deferred = true }
    }
  }
  if (!v) return null
  const result = {
    href: location.href, src: v.currentSrc, width: v.videoWidth, height: v.videoHeight,
    duration: Number.isFinite(v.duration) && v.duration > 0 ? v.duration : null,
    title: document.title.slice(0, 180), encrypted: !!v.mediaKeys, deferred
  }
  const active = v.closest("[data-aweme-id]")
  if (active) result.aweme = active.dataset.awemeId
  if (location.hostname === "www.bilibili.com") {
    const state = window.__INITIAL_STATE__
    const info = state?.videoData
    const p = Number(new URL(location.href).searchParams.get("p") || 1)
    const pageInfo = info?.pages?.find(i => i.page === p)
    const play = window.__playinfo__?.data
    const trackUrls = i => [i.baseUrl, i.base_url, ...(i.backupUrl || i.backup_url || [])].filter(u => typeof u === "string" && u)
    const toTracks = list => (list || []).slice(0, 50).map(i => ({
      id: Number(i.id) || 0,
      width: Number(i.width) || 0,
      height: Number(i.height) || 0,
      bandwidth: Number(i.bandwidth) || 0,
      codecs: String(i.codecs || ""),
      mimeType: String(i.mimeType || i.mime_type || ""),
      frameRate: String(i.frameRate || i.frame_rate || ""),
      urls: trackUrls(i)
    })).filter(t => t.urls.length > 0)
    const videoTracks = toTracks(play?.dash?.video)
    const audioTracks = toTracks(play?.dash?.audio)
    result.bv = info?.bvid
    result.part = p
    result.cid = String(pageInfo?.cid || "")
    result.current = String(state?.cid || info?.cid || "")
    result.playCid = String(play?.cid || "")
    result.videoTracks = videoTracks
    result.audioTracks = audioTracks
    result.video = videoTracks.flatMap(t => t.urls)
    result.audio = audioTracks.flatMap(t => t.urls)
    if (!result.duration) {
      const tl = Number(play?.timelength) / 1000
      const pd = Number(pageInfo?.duration)
      result.duration = Number.isFinite(tl) && tl > 0 ? tl : (Number.isFinite(pd) && pd > 0 ? pd : null)
    }
    const v0 = play?.dash?.video?.[0]
    if (!result.width && v0?.width) result.width = v0.width
    if (!result.height && v0?.height) result.height = v0.height
  }
  return result
}

function parseQualityPolicy(quality) {
  if (!quality || quality === "auto" || quality === "standard" || quality === "default") {
    return { mode: "band", minH: 360, maxH: 480, idealH: 360 }
  }
  const q = String(quality).trim().toLowerCase()
  if (q === "ocr" || q === "screen" || q === "tutorial") {
    return { mode: "band", minH: 720, maxH: 1080, idealH: 720 }
  }
  if (q === "high" || q === "detail" || q === "max") {
    return { mode: "high" }
  }
  if (q === "low" || q === "min") {
    return { mode: "low" }
  }
  if (q === "4k" || q === "2160p") return { mode: "exact", targetH: 2160 }
  const m = q.match(/^(\d{3,4})p?$/)
  if (m) return { mode: "exact", targetH: Number(m[1]) }
  return { mode: "band", minH: 360, maxH: 480, idealH: 360 }
}

function codecRank(codecs) {
  const c = String(codecs || "").toLowerCase()
  // Prefer H.264/AVC for universal fast decoding, then HEVC, then AV1
  if (c.startsWith("avc")) return 0
  if (c.startsWith("hev") || c.startsWith("hvc")) return 1
  if (c.startsWith("av01")) return 2
  return 3
}

function sanitizeCodec(codecs) {
  const c = String(codecs || "").trim()
  return SAFE_CODEC.test(c) ? c : ""
}

function pickBestVideoTrack(tracks, policy) {
  if (!Array.isArray(tracks) || !tracks.length) return null
  const withDim = tracks.filter(t => t.height > 0)
  if (!withDim.length) return tracks[0] || null
  if (policy.mode === "high") {
    return [...withDim].sort((a, b) => (b.height - a.height) || (b.bandwidth - a.bandwidth) || (codecRank(a.codecs) - codecRank(b.codecs)))[0]
  }
  if (policy.mode === "low") {
    return [...withDim].sort((a, b) => (a.height - b.height) || (a.bandwidth - b.bandwidth) || (codecRank(a.codecs) - codecRank(b.codecs)))[0]
  }
  if (policy.mode === "exact") {
    return [...withDim].sort((a, b) =>
      (Math.abs(a.height - policy.targetH) - Math.abs(b.height - policy.targetH)) ||
      (codecRank(a.codecs) - codecRank(b.codecs)) ||
      ((a.bandwidth || 0) - (b.bandwidth || 0))
    )[0]
  }
  // band mode: prefer tracks inside [minH, maxH]
  const inBand = withDim.filter(t => t.height >= policy.minH && t.height <= policy.maxH)
  if (inBand.length) {
    return [...inBand].sort((a, b) =>
      (Math.abs(a.height - policy.idealH) - Math.abs(b.height - policy.idealH)) ||
      (codecRank(a.codecs) - codecRank(b.codecs)) ||
      ((a.bandwidth || 0) - (b.bandwidth || 0))
    )[0]
  }
  const above = withDim.filter(t => t.height > policy.maxH)
  if (above.length) {
    return [...above].sort((a, b) => (a.height - b.height) || (codecRank(a.codecs) - codecRank(b.codecs)) || ((a.bandwidth || 0) - (b.bandwidth || 0)))[0]
  }
  return [...withDim].sort((a, b) => (b.height - a.height) || (codecRank(a.codecs) - codecRank(b.codecs)))[0]
}

function normalizeBiliTracks(structured, bareUrls, site, cidOk) {
  const valid = list => [...new Set((list || []).flatMap(u => {
    try { return [mediaURL(u, site)] } catch { return [] }
  }).filter(cidOk))]
  if (Array.isArray(structured) && structured.length) {
    return structured.map(t => ({
      id: Number(t.id) || 0,
      width: Number(t.width) || 0,
      height: Number(t.height) || 0,
      bandwidth: Number(t.bandwidth) || 0,
      codecs: sanitizeCodec(t.codecs),
      mimeType: String(t.mimeType || ""),
      frameRate: String(t.frameRate || ""),
      urls: valid(t.urls || [t.baseUrl, t.base_url, ...(t.backupUrl || t.backup_url || [])])
    })).filter(t => t.urls.length > 0)
  }
  const urls = valid(bareUrls)
  return urls.length ? [{ id: 0, width: 0, height: 0, bandwidth: 0, codecs: "", mimeType: "", frameRate: "", urls }] : []
}

function pickTrackUrl(track, captured, peerUrl, observedOnly = false) {
  if (!track || !Array.isArray(track.urls) || !track.urls.length) return null
  const cap = track.urls.find(u => captured.has(u))
  if (cap) return cap
  if (observedOnly) return null
  if (peerUrl) {
    const peerHost = new URL(peerUrl).hostname
    const sameHost = track.urls.find(u => new URL(u).hostname === peerHost)
    if (sameHost) return sameHost
  }
  return track.urls[0]
}

function buildFallbacks(track, chosenUrl, captured, allowUnobserved) {
  const pool = track?.urls || []
  return [...new Set(pool)]
    .filter(u => u !== chosenUrl && (allowUnobserved || captured.has(u)))
    .slice(0, 3)
}

export function choose(start, player, rows, options = {}) {
  const key = keyOf(player.href)
  ensure(start === "short" ? key.startsWith("dy:")
    : start === "short:bili" ? key.startsWith("bili:")
    : key === start)
  ensure(!player.encrypted, "UNSUPPORTED_STREAM_TYPE")
  const site = key.split(":")[0]
  const allowDeferred = !!player.deferred && (site === "dy" || site === "mux")
  if (!allowDeferred) {
    ensure(Number.isFinite(player.duration) && player.duration > 0, "UNSUPPORTED_STREAM_TYPE")
    ensure(player.width && player.height)
  }
  const captured = new Map()
  for (const row of rows) {
    try {
      const url = mediaURL(row.url, site)
      captured.set(url, String(row.type || row.mime || "").split(";")[0].toLowerCase())
    } catch { /* unrelated preloads */ }
  }
  const meta = {key, title: String(player.title).slice(0, 180),
    duration: Number.isFinite(player.duration) && player.duration > 0 ? player.duration : null}
  if (site === "bili") {
    const [, bv, partStr] = key.split(":")
    const cid = String(player.cid || "")
    ensure(player.bv === bv && /^[1-9]\d{0,19}$/.test(cid) && String(player.current || "") === cid)
    if (player.part != null) ensure(String(player.part) === partStr)
    if (player.playCid != null && player.playCid !== "") ensure(String(player.playCid) === cid)

    // H1: Validate CID on EVERY candidate URL (primary + backup); never short-circuit on playCid alone.
    const cidPattern = new RegExp("(?:^|/)" + cid + "(?:-|/|\\.)")
    const cidOk = url => {
      const pathname = new URL(url).pathname
      if (!cidPattern.test(pathname)) return false
      const base = pathname.split("/").pop() || ""
      const fileCid = base.match(/^([1-9]\d{0,19})(?:-|\.)/)
      if (fileCid && fileCid[1] !== cid) return false
      return true
    }

    const hasStructuredVideo = Array.isArray(player.videoTracks) && player.videoTracks.length > 0
    const hasStructuredAudio = Array.isArray(player.audioTracks) && player.audioTracks.length > 0
    const vTracks = normalizeBiliTracks(player.videoTracks, player.video, site, cidOk)
    const aTracks = normalizeBiliTracks(player.audioTracks, player.audio, site, cidOk)
    const vAllUrls = [...new Set(vTracks.flatMap(t => t.urls))]
    const aAllUrls = [...new Set(aTracks.flatMap(t => t.urls))]

    const vObsTracks = vTracks.filter(t => t.urls.some(u => captured.has(u)))
    const aObsTracks = aTracks.filter(t => t.urls.some(u => captured.has(u)))
    const vCapUrl = vAllUrls.find(u => captured.has(u))
    const aCapUrl = aAllUrls.find(u => captured.has(u))
    const hasAnyObserved = Boolean(vCapUrl || aCapUrl)
    // Security invariant: at least one track from this verified player data must be observed.
    ensure(hasAnyObserved)

    const mediaMode = options.mediaMode || "full"
    // M1: Unobserved track selection requires verified part + structured tracks + per-URL CID validation + >=1 observed.
    const partVerified = player.part != null && String(player.part) === partStr
    const canPickUnobservedVideo = hasStructuredVideo && hasAnyObserved && partVerified
    const canPickUnobservedAudio = hasStructuredAudio && Boolean(vCapUrl) && partVerified

    // Select audio track (prefer observed; otherwise verified unobserved when allowed)
    let chosenAudioTrack = null
    let audioUrl = null
    let audioAllowUnobserved = false
    if (mediaMode !== "video_only") {
      if (aObsTracks.length) {
        chosenAudioTrack = aObsTracks[0]
        audioUrl = pickTrackUrl(chosenAudioTrack, captured, vCapUrl, true)
        audioAllowUnobserved = canPickUnobservedAudio || !!player.deferred
      } else if (canPickUnobservedAudio || (player.deferred && vCapUrl)) {
        chosenAudioTrack = [...aTracks].sort((a, b) => (a.bandwidth || 0) - (b.bandwidth || 0))[0] || null
        if (chosenAudioTrack) {
          audioUrl = pickTrackUrl(chosenAudioTrack, captured, vCapUrl, false)
          audioAllowUnobserved = true
        }
      }
      ensure(audioUrl)
    }

    if (mediaMode === "audio_only" || mediaMode === "text_only") {
      const aFallbacks = buildFallbacks(chosenAudioTrack, audioUrl, captured, audioAllowUnobserved)
      return {
        type: "separate", site, mediaMode: "audio_only",
        meta: { ...meta, cid, bvid: bv, part: Number(partStr), audioOnly: true },
        files: [{ url: audioUrl, name: "audio.m4s", fallbacks: aFallbacks }]
      }
    }

    // Select video track according to quality policy when ownership evidence is sufficient,
    // otherwise fall back strictly to observed track.
    let chosenVideoTrack = null
    let videoUrl = null
    let videoAllowUnobserved = false
    if (canPickUnobservedVideo) {
      const policy = parseQualityPolicy(options.quality)
      chosenVideoTrack = pickBestVideoTrack(vTracks, policy)
      // M2: explicitly reject with AMBIGUOUS_MEDIA when filtered video tracks are empty
      ensure(chosenVideoTrack)
      videoUrl = pickTrackUrl(chosenVideoTrack, captured, aCapUrl || vCapUrl, false)
      videoAllowUnobserved = true
    } else if (vObsTracks.length) {
      chosenVideoTrack = vObsTracks[0]
      videoUrl = pickTrackUrl(chosenVideoTrack, captured, aCapUrl, true)
      videoAllowUnobserved = !!player.deferred
    } else if (player.deferred && aCapUrl && vTracks.length) {
      chosenVideoTrack = vTracks[0]
      videoUrl = pickTrackUrl(chosenVideoTrack, captured, aCapUrl, false)
      videoAllowUnobserved = true
    }
    ensure(videoUrl)
    if (audioUrl) ensure(videoUrl !== audioUrl)

    const vFallbacks = buildFallbacks(chosenVideoTrack, videoUrl, captured, videoAllowUnobserved)
    const trackMeta = chosenVideoTrack && chosenVideoTrack.height ? {
      qualityId: chosenVideoTrack.id,
      width: chosenVideoTrack.width,
      height: chosenVideoTrack.height,
      bandwidth: chosenVideoTrack.bandwidth,
      codecs: sanitizeCodec(chosenVideoTrack.codecs),
      observed: chosenVideoTrack.urls.some(u => captured.has(u))
    } : undefined

    if (mediaMode === "video_only") {
      return {
        type: "separate", site, mediaMode: "video_only",
        meta: { ...meta, cid, bvid: bv, part: Number(partStr), videoOnly: true, ...(trackMeta ? { trackMeta } : {}) },
        files: [{ url: videoUrl, name: "video.m4s", fallbacks: vFallbacks }]
      }
    }

    const aFallbacks = buildFallbacks(chosenAudioTrack, audioUrl, captured, audioAllowUnobserved)
    return {
      type: "separate", site, mediaMode: "full",
      meta: { ...meta, cid, bvid: bv, part: Number(partStr), ...(trackMeta ? { trackMeta } : {}) },
      files: [
        { url: videoUrl, name: "video.m4s", fallbacks: vFallbacks },
        { url: audioUrl, name: "audio.m4s", fallbacks: aFallbacks }
      ]
    }
  }
  if (site === "mux" && /^blob:https:\/\/hlsjs\.video-dev\.org\//.test(player.src || "")) {
    const m3u8s = [...captured.entries()]
      .filter(([u, m]) => m.includes("mpegurl") || new URL(u).pathname.toLowerCase().endsWith(".m3u8"))
      .map(([u]) => u)
    ensure(m3u8s.length > 0)
    const roots = new Set(m3u8s.map(u => new URL(u).pathname.split("/").filter(Boolean)[0] || ""))
    ensure(roots.size === 1)
    m3u8s.sort((a, b) => new URL(a).pathname.length - new URL(b).pathname.length)
    return {type: "segmented", site, meta, url: m3u8s[0]}
  }
  if (player.aweme) ensure("dy:" + player.aweme === key)
  ensure(/^https:/.test(player.src))
  const url = mediaURL(player.src, site)
  // Deferred detail pages may prefetch other works; the unique visible https currentSrc is the target.
  if (!allowDeferred) ensure(captured.has(url))
  const mime = captured.get(url) || ""
  const path = new URL(url).pathname.toLowerCase()
  if (mime.includes("mpegurl") || path.endsWith(".m3u8")) return {type: "segmented", site, meta, url}
  if (!allowDeferred) {
    ensure(site === "dy" && (["video/webm", "video/mp4"].includes(mime) || /\.(webm|mp4)$/.test(path)),
           "UNSUPPORTED_STREAM_TYPE")
  } else {
    ensure(site === "dy" && (!mime || ["video/webm", "video/mp4", "application/octet-stream"].includes(mime)),
           "UNSUPPORTED_STREAM_TYPE")
  }
  const name = mime === "video/webm" || path.endsWith(".webm") ? "raw.webm" : "raw.mp4"
  return {type: "direct", site, meta, files: [{url, name}]}
}
