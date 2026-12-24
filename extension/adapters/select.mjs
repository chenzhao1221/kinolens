export const fail = code => { throw new Error(code) }
export const ensure = (ok, code = "AMBIGUOUS_MEDIA") => { if (!ok) fail(code) }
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
  if (u.hostname === "v.douyin.com" && /^\/[\w-]+\/?$/.test(u.pathname)) return "short"
  const bv = u.pathname.match(/^\/video\/(BV[A-Za-z0-9]{10})\/?$/)
  const p = u.searchParams.get("p") ?? "1"
  if (bv && u.hostname === "www.bilibili.com" && /^[1-9]\d{0,4}$/.test(p) &&
      u.searchParams.getAll("p").length <= 1) return "bili:" + bv[1] + ":" + p
  if (u.href === "https://test-streams.mux.dev/") return "mux:player"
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
    const urls = list => (list || []).slice(0, 50).flatMap(i => [i.baseUrl, i.base_url, ...(i.backupUrl || i.backup_url || [])]).filter(Boolean)
    result.bv = info?.bvid
    result.cid = String(pageInfo?.cid || "")
    result.current = String(state?.cid || info?.cid || "")
    result.playCid = String(play?.cid || "")
    result.video = urls(play?.dash?.video)
    result.audio = urls(play?.dash?.audio)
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

export function choose(start, player, rows) {
  const key = keyOf(player.href)
  ensure(start === "short" ? key.startsWith("dy:") : key === start)
  ensure(!player.encrypted, "UNSUPPORTED_STREAM_TYPE")
  const site = key.split(":")[0]
  const allowDeferred = !!player.deferred && site === "dy"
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
    const cid = player.cid
    ensure(player.bv === key.split(":")[1] && /^[1-9]\d{0,19}$/.test(cid) && player.current === cid)
    const valid = list => (list || []).flatMap(u => { try { return [mediaURL(u, site)] } catch { return [] } })
    const cidOk = url => player.playCid ? player.playCid === cid : new RegExp("(?:^|/)" + cid + "(?:-|/|\\.)").test(new URL(url).pathname)
    const vList = valid(player.video).filter(cidOk), aList = valid(player.audio).filter(cidOk)
    const vCap = vList.find(u => captured.has(u)), aCap = aList.find(u => captured.has(u))
    const video = vCap || (player.deferred && aCap ? vList[0] : undefined)
    const audio = aCap || (player.deferred && vCap ? aList[0] : undefined)
    ensure(video && audio && video !== audio)
    return {type: "separate", site, meta: {...meta, cid}, files: [
      {url: video, name: "video.m4s"}, {url: audio, name: "audio.m4s"}]}
  }
  if (player.aweme) ensure("dy:" + player.aweme === key)
  ensure(/^https:/.test(player.src))
  const url = mediaURL(player.src, site)
  if (!allowDeferred || captured.size > 0) ensure(captured.has(url))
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
