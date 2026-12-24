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
  const videos = [...document.querySelectorAll("video")].filter(v => {
    const r = v.getBoundingClientRect()
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < innerHeight &&
      r.left < innerWidth && r.right > 0 && v.readyState >= 1 &&
      getComputedStyle(v).visibility === "visible"
  })
  if (videos.length !== 1) return null
  const v = videos[0]
  const result = {href: location.href, src: v.currentSrc, width: v.videoWidth, height: v.videoHeight,
    duration: v.duration, title: document.title.slice(0, 180), encrypted: !!v.mediaKeys}
  const active = v.closest("[data-aweme-id]")
  if (active) result.aweme = active.dataset.awemeId
  if (location.hostname === "www.bilibili.com") {
    const state = window.__INITIAL_STATE__
    const info = state?.videoData
    const p = Number(new URL(location.href).searchParams.get("p") || 1)
    const play = window.__playinfo__?.data
    const urls = list => (list || []).slice(0, 50).map(i => i.baseUrl || i.base_url).filter(Boolean)
    result.bv = info?.bvid
    result.cid = String(info?.pages?.find(i => i.page === p)?.cid || "")
    result.current = String(state?.cid || info?.cid || "")
    result.playCid = String(play?.cid || "")
    result.video = urls(play?.dash?.video)
    result.audio = urls(play?.dash?.audio)
  }
  return result
}

export function choose(start, player, rows) {
  const key = keyOf(player.href)
  ensure(start === "short" ? key.startsWith("dy:") : key === start)
  ensure(!player.encrypted && Number.isFinite(player.duration) && player.duration > 0, "UNSUPPORTED_STREAM_TYPE")
  ensure(player.width && player.height)
  const site = key.split(":")[0]
  const captured = new Map()
  for (const row of rows) {
    try {
      const url = mediaURL(row.url, site)
      captured.set(url, String(row.type || row.mime || "").split(";")[0].toLowerCase())
    } catch { /* unrelated preloads */ }
  }
  const meta = {key, title: String(player.title).slice(0, 180), duration: player.duration}
  if (site === "bili") {
    const cid = player.cid
    ensure(player.bv === key.split(":")[1] && /^[1-9]\d{0,19}$/.test(cid) && player.current === cid)
    const match = list => list.map(u => mediaURL(u, site)).find(url =>
      captured.has(url) && (player.playCid ? player.playCid === cid :
        new RegExp("(?:^|/)" + cid + "(?:-|/|\\.)").test(new URL(url).pathname)))
    const video = match(player.video), audio = match(player.audio)
    ensure(video && audio && video !== audio)
    return {type: "separate", site, meta: {...meta, cid}, files: [
      {url: video, name: "video.m4s"}, {url: audio, name: "audio.m4s"}]}
  }
  if (player.aweme) ensure("dy:" + player.aweme === key)
  ensure(/^https:/.test(player.src))
  const url = mediaURL(player.src, site)
  ensure(captured.has(url))
  const mime = captured.get(url)
  const path = new URL(url).pathname.toLowerCase()
  if (mime.includes("mpegurl") || path.endsWith(".m3u8")) return {type: "segmented", site, meta, url}
  ensure(site === "dy" && (["video/webm", "video/mp4"].includes(mime) || /\.(webm|mp4)$/.test(path)),
         "UNSUPPORTED_STREAM_TYPE")
  const name = mime === "video/webm" || path.endsWith(".webm") ? "raw.webm" : "raw.mp4"
  return {type: "direct", site, meta, files: [{url, name}]}
}
