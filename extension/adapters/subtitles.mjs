// Extensible platform subtitle adapter. First provider: Bilibili (manual + platform AI).
// Never exports Cookie or Authorization headers, never passes signed media URLs to local Python.

const SUBTITLE_HOSTS = {
  bili: ["aisubtitle.hdslb.com"]
}

export function isAllowedSubtitleURL(raw, site = "bili") {
  if (typeof raw !== "string" || !raw.trim() || /[\s\\]/.test(raw)) return null
  const normalized = raw.startsWith("//") ? "https:" + raw : raw
  let u
  try { u = new URL(normalized) } catch { return null }
  if (u.protocol !== "https:" || u.port || u.username || u.password) return null
  const allow = SUBTITLE_HOSTS[site] || []
  if (!allow.some(h => u.hostname === h)) return null
  return u.href
}

export function validateSubtitleOwner(expected, actual) {
  if (!expected || !actual) return false
  // H2: Require independently verified CID from actual response (never backfilled).
  const expCid = String(expected.cid || "")
  const actCid = actual.cid != null && actual.cid !== "" ? String(actual.cid) : ""
  if (!/^[1-9]\d{0,19}$/.test(expCid) || actCid !== expCid) return false
  if (expected.bvid && actual.bvid != null && actual.bvid !== "" && String(actual.bvid) !== String(expected.bvid)) return false
  if (expected.part != null && actual.part != null && Number(actual.part) !== Number(expected.part)) return false
  return true
}

function classifyBiliTrack(track) {
  const lan = String(track?.lan || "").toLowerCase()
  const isAi = lan.startsWith("ai-") || Number(track?.type) === 1 || Number(track?.ai_type) > 0
  return isAi ? "platform_auto" : "platform_manual"
}

export function rankSubtitleTracks(tracks, site = "bili") {
  if (!Array.isArray(tracks) || !tracks.length) return []
  const candidates = []
  for (const t of tracks) {
    const url = isAllowedSubtitleURL(t?.subtitle_url || t?.url, site)
    if (!url) continue
    const lan = String(t?.lan || "").toLowerCase()
    const sourceKind = classifyBiliTrack(t)
    const isZh = lan.includes("zh") || lan.includes("cn") || lan.includes("hans") || lan.includes("hant")
    // L2: Chinese manual > Chinese AI > other manual > other AI
    let rank = 10
    if (sourceKind === "platform_manual" && isZh) rank = 0
    else if (sourceKind === "platform_auto" && isZh) rank = 1
    else if (sourceKind === "platform_manual") rank = 2
    else rank = 3
    candidates.push({
      url,
      lan: String(t?.lan || "unknown"),
      lanDoc: String(t?.lan_doc || t?.lan || ""),
      sourceKind,
      rank
    })
  }
  candidates.sort((a, b) => a.rank - b.rank)
  return candidates
}

export function pickBestSubtitleTrack(tracks, site = "bili") {
  return rankSubtitleTracks(tracks, site)[0] || null
}

function cleanText(text) {
  if (typeof text !== "string") return null
  return text
    .replace(/<[^>]+>/g, "")
    .replace(/\s+/g, " ")
    .trim()
}

export function normalizeSubtitles(payload, meta = {}) {
  const body = Array.isArray(payload) ? payload : payload?.body
  if (!Array.isArray(body) || body.length === 0) return null
  const duration = Number.isFinite(meta.duration) && meta.duration > 0 ? meta.duration : null
  const maxEnd = duration ? duration + Math.max(5, duration * 0.1) : Infinity

  const segments = []
  let invalid = 0
  let prevStart = -1

  for (const item of body) {
    if (!item || typeof item !== "object") { invalid++; continue }
    const start = Number(item.from ?? item.start)
    const end = Number(item.to ?? item.end)
    // M3: Reject non-string subtitle content (never coerce objects to "[object Object]").
    const rawText = item.content !== undefined ? item.content : item.text
    if (typeof rawText !== "string") { invalid++; continue }
    const text = cleanText(rawText)
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end < 0) {
      invalid++; continue
    }
    // M3: Reject segments starting at or beyond video duration, or far past duration (e.g. ms units).
    if (duration && (start >= duration || end > maxEnd)) {
      invalid++; continue
    }
    if (end < start) {
      invalid++; continue
    }
    // Reject severely out-of-order cues (>2s backwards jump)
    if (prevStart >= 0 && start + 2 < prevStart) {
      invalid++; continue
    }
    if (!text) continue
    const clampedStart = prevStart >= 0 ? Math.max(start, prevStart) : start
    if (duration && clampedStart >= duration) {
      invalid++; continue
    }
    let clampedEnd = Math.max(end, clampedStart)
    if (duration && clampedEnd > duration) clampedEnd = duration
    segments.push({
      start: Number(clampedStart.toFixed(3)),
      end: Number(clampedEnd.toFixed(3)),
      text
    })
    prevStart = clampedStart
  }

  if (segments.length === 0) return null
  // Reject obviously incomplete/corrupt payloads when >40% of entries failed validation
  if (invalid > 0 && invalid / body.length > 0.4) return null

  return {
    provider: meta.provider || "bilibili",
    source_kind: meta.sourceKind || "platform_auto",
    language: meta.language || "unknown",
    language_doc: meta.languageDoc || "",
    bvid: meta.bvid || "",
    cid: String(meta.cid || ""),
    part: meta.part != null ? Number(meta.part) : 1,
    segments
  }
}

export async function fetchBilibiliSubtitles(owner, { fetcher = globalThis.fetch, signal } = {}) {
  const bvid = String(owner?.bvid || "")
  const cid = String(owner?.cid || "")
  const part = owner?.part != null ? Number(owner.part) : 1
  if (!/^BV[A-Za-z0-9]{10}$/.test(bvid) || !/^[1-9]\d{0,19}$/.test(cid)) return null

  const endpoints = [
    "https://api.bilibili.com/x/player/wbi/v2?bvid=" + encodeURIComponent(bvid) + "&cid=" + encodeURIComponent(cid),
    "https://api.bilibili.com/x/player/v2?bvid=" + encodeURIComponent(bvid) + "&cid=" + encodeURIComponent(cid)
  ]

  let subTracks = null
  let verifiedOwner = null
  for (const apiUrl of endpoints) {
    try {
      const resp = await fetcher(apiUrl, {
        credentials: "include",
        redirect: "error",
        cache: "no-store",
        signal
      })
      if (!resp || resp.status !== 200) continue
      const json = await resp.json()
      if (json?.code !== 0 || !json?.data) continue
      const data = json.data
      // H2: Strictly separate actual response ownership fields from expected request fields (no backfilling).
      const actualOwner = {
        bvid: data.bvid != null ? String(data.bvid) : "",
        cid: data.cid != null ? String(data.cid) : "",
        part: data.page_no != null ? Number(data.page_no) : null
      }
      if (!validateSubtitleOwner({ bvid, cid, part }, actualOwner)) return null
      const list = data.subtitle?.subtitles
      if (Array.isArray(list) && list.length) {
        subTracks = list
        verifiedOwner = actualOwner
        break
      }
    } catch {
      // Try next endpoint or fall back cleanly
    }
  }

  // L2: Try ranked subtitle tracks in order; fall back to next candidate if primary fails/corrupt/empty.
  const ranked = rankSubtitleTracks(subTracks, "bili")
  if (!ranked.length || !verifiedOwner) return null

  for (const picked of ranked) {
    try {
      const subResp = await fetcher(picked.url, {
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
        cache: "no-store",
        signal
      })
      if (!subResp || subResp.status !== 200) continue
      const raw = await subResp.json()
      const normalized = normalizeSubtitles(raw, {
        provider: "bilibili",
        sourceKind: picked.sourceKind,
        language: picked.lan,
        languageDoc: picked.lanDoc,
        bvid: verifiedOwner.bvid || bvid,
        cid: verifiedOwner.cid,
        part: verifiedOwner.part != null ? verifiedOwner.part : part,
        duration: owner.duration
      })
      if (normalized) return normalized
    } catch {
      // Try next candidate track
    }
  }
  return null
}

const ADAPTERS = {
  bili: fetchBilibiliSubtitles
}

export function getSubtitleAdapter(site) {
  return ADAPTERS[site] || null
}
