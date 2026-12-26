import test from "node:test"
import assert from "node:assert/strict"
import {choose,keyOf,mediaURL} from "../extension/adapters/select.mjs"
import {observe} from "../extension/sniffer.mjs"
import {parse,stream,get} from "../extension/hls.mjs"

const url = "https://test-streams.mux.dev/test/vod.m3u8"
const playlist = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\na.ts\n#EXT-X-ENDLIST"
const p = {href:"https://www.douyin.com/video/123", src:"https://a.douyinvod.com/ok.mp4",
           width:100, height:100, duration:1, title:"Title"}
function captured(url, headers = {}) {
  const job = {tabId:1, observed:new Map(), seenHosts:new Set()}
  observe(job,{tabId:1, url, statusCode:200, type:"xmlhttprequest",
    responseHeaders:Object.entries(headers).map(([name,value]) => ({name,value}))})
  return job.observed.get(url)
}

test("attachment-only direct and HLS hints still require a matching unencrypted player", () => {
  const src = "https://www.douyin.com/opaque"
  const rows = [captured(src, {"Content-Disposition":"inline; filename=clip.webm"})]
  assert.equal(choose("dy:123",{...p,src},rows).files[0].name,"raw.webm")
  assert.throws(()=>choose("dy:123",p,rows),/AMBIGUOUS/)
  assert.throws(()=>choose("dy:123",{...p,src,encrypted:true},rows),/UNSUPPORTED/)
  const master = "https://test-streams.mux.dev/vod/opaque"
  const player = {...p,href:"https://hlsjs.video-dev.org/demo/",src:"blob:https://hlsjs.video-dev.org/abc"}
  const hls = [captured(master, {"Content-Disposition":"attachment; filename=master.m3u8"})]
  assert.equal(choose("mux:player",player,hls).url,master)
  assert.throws(()=>choose("mux:player",player,[...hls,captured(url)]),/AMBIGUOUS/)
})

test("exact active video only, never preloads or blobs", () => {
  const rows = [{url:"https://a.douyinvod.com/big.mp4", size:1e9},{url:p.src,size:10,requestHeaders:{Cookie:"private"}}]
  const plan = choose("dy:123",p,rows)
  assert.equal(plan.files[0].url,p.src)
  assert(!JSON.stringify(plan).includes("private"))
  for (const mod of [{aweme:"2"},{src:"blob:foo"},{src:"https://a.douyinvod.com/other.mp4"}]) {
    assert.throws(()=>choose("dy:123",{...p,...mod},rows),/AMBIGUOUS/)
  }
  assert.equal(choose("short",p,rows).meta.key,"dy:123")
  assert.throws(()=>choose("dy:432",p,rows),/AMBIGUOUS/)
})
test("Bilibili single play record bound to page and CID", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=2"
  const video = ["https://up.bilivideo.com/77-100.m4s"], audio = ["https://up.bilivideo.com/77-200.m4s"]
  const bad = ["https://up.bilivideo.com/79-200.m4s"]
  const rows = [...video,...audio,...bad].map(url=>captured(url))
  const cur = {...p, href, bv, cid:"77",current:"77",video,audio}
  assert.equal(choose(keyOf(href),cur,rows).meta.cid,"77")
  for(const mod of [{audio:bad},{current:"78"},{playCid:"80"},{audio:[]},{href:href.replace("p=2","p=1")}])
    assert.throws(()=>choose(keyOf(href),{...cur,...mod},rows),/AMBIGUOUS/)
})
test("VOD and fixed master", () => {
  assert.equal(parse(playlist,url,"mux").parts[0],"https://test-streams.mux.dev/test/a.ts")
  assert.equal(parse(playlist.replace("#EXTINF",'#EXT-X-MAP:URI="init.mp4"\n#EXTINF'),url,"mux").kind,"fmp4")
  assert.equal(parse("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=4000\nv.m3u8",url,"mux").variant,
    "https://test-streams.mux.dev/test/v.m3u8")
})
for (const tag of ["KEY:METHOD=AES-128","MEDIA:TYPE=AUDIO","BYTERANGE:5","DISCONTINUITY","PART:URI=x",
                   "PLAYLIST-TYPE:EVENT",'MAP:URI="x"\n#EXT-X-MAP:URI="y"',"GAP","SKIP:SKIPPED-SEGMENTS=1"]) {
  test("reject "+tag,()=>assert.throws(()=>parse(playlist.replace("#EXTINF","#EXT-X-"+tag+"\n#EXTINF"),url,"mux"),/UNSUPPORTED/))
}
test("no live streams, credentials, local hosts or cross-site segments", () => {
  assert.throws(()=>parse(playlist.split("#EXT-X-ENDLIST")[0],url,"mux"))
  for(const u of ["http://test-streams.mux.dev/a","https://foo@test-streams.mux.dev/a","//127.0.0.1/a",
                  "//test-streams.mux.dev.evil.com/a","file:///something"]) {
    assert.throws(()=>mediaURL(u,"mux",url))
    assert.throws(()=>parse(playlist.replace("a.ts",u),url,"mux"))
  }
})
test("ordered chunk ACKs, no redirects, cancellation and HTTP failures",async t=>{
  const pieces = []
  let status = 200
  t.mock.method(globalThis,"fetch",async (u,opts)=>{
    assert.equal(opts.redirect,"error")
    assert.equal(opts.credentials,"omit")
    return new Response(u===url?playlist:"123456789",{status})
  })
  const plan = {url,site:"mux",meta:{duration:4}}
  const abort = new AbortController(), job = {signal:abort.signal,limit:12,chunk:4}
  const end = await stream(plan,job,async m=>{
    assert.equal(pieces.length,m.seq)
    await new Promise(resolve=>setImmediate(resolve))
    pieces.push(atob(m.data))
  })
  assert.equal(end.bytes,9)
  assert.deepEqual(pieces,["1234","5678","9"])
  let count = 0
  await assert.rejects(stream(plan,job,async()=>{count++; abort.abort()}))
  assert.equal(count,1)
  for(status of [401,403]) await assert.rejects(get(url,undefined,100),/FAILED_DOWNLOAD_AUTH/)
  status=503
  await assert.rejects(get(url,undefined,100),/NETWORK_TEMPORARY/)
})

test("deferred Douyin background tab accepts single allowlisted https src only", () => {
  const dp = {href:"https://www.douyin.com/video/123", src:"https://v26-web.douyinvod.com/abc/video", width:0, height:0, duration:null, title:"T", deferred:true}
  const plan = choose("dy:123", dp, [])
  assert.equal(plan.files[0].url, dp.src)
  assert.equal(plan.meta.duration, null)
  assert.throws(() => choose("dy:123", {...dp, src:"blob:https://www.douyin.com/1"}, []), /AMBIGUOUS/)
  assert.throws(() => choose("dy:123", {...dp, src:"https://evil.example/v.mp4"}, []), /DOMAIN_NOT_ALLOWED/)
})

test("Bilibili backupUrl CDN fallback matches captured track", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=2"
  const vBase = "https://upos-sz-estgcos.bilivideo.com/77-100.m4s"
  const vBak = "https://upos-sz-mirrorcos.bilivideo.com/77-100.m4s"
  const aBak = "https://upos-sz-mirrorcos.bilivideo.com/77-200.m4s"
  const cur = {...p, href, bv, cid:"77", current:"77", video:[vBase, vBak], audio:[aBak]}
  const plan = choose(keyOf(href), cur, [{url:vBak}, {url:aBak}])
  assert.equal(plan.meta.cid, "77")
  assert.equal(plan.files[0].url, vBak)
  assert.equal(plan.files[1].url, aBak)
})

test("deferred Bilibili background tab pairs same-playinfo CID track and ignores port backupUrl", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=2"
  const v = "https://upos-sz-estgcos.bilivideo.com/upgcxcode/92/78/77/77-100.m4s"
  const a = "https://upos-sz-estgcos.bilivideo.com/upgcxcode/92/78/77/77-200.m4s"
  const badPort = "https://xy1.mcdn.bilivideo.cn:4483/77-100.m4s"
  const cur = {...p, href, bv, cid:"77", current:"77", deferred:true, video:[badPort, v], audio:[a]}
  const plan = choose(keyOf(href), cur, [{url:v}])
  assert.equal(plan.files[0].url, v)
  assert.equal(plan.files[1].url, a)
  assert.throws(() => choose(keyOf(href), {...cur, deferred:false}, [{url:v}]), /AMBIGUOUS/)
})

test("Douyin short link intermediate iesdouyin redirect and landing", () => {
  assert.equal(keyOf("https://v.douyin.com/pTvjaKlDFVo/"), "short")
  assert.equal(keyOf("https://www.iesdouyin.com/share/video/7715725551889042751/?region=CN"), "short")
  const landed = {...p, href:"https://www.douyin.com/video/7715725551889042751?previous_page=app_code_link"}
  assert.equal(choose("short", landed, [{url:p.src}]).meta.key, "dy:7715725551889042751")
  assert.throws(() => choose("short", {...p, href:"https://www.iesdouyin.com/share/video/7715725551889042751/"}, [{url:p.src}]), /AMBIGUOUS/)
})

test("Bilibili short link b23.tv redirects to BV page and lands on bili key", () => {
  assert.equal(keyOf("https://b23.tv/AbC123"), "short:bili")
  assert.equal(keyOf("https://b23.tv/AbC123/"), "short:bili")
  assert.throws(() => keyOf("https://b23.tv/"), /DOMAIN_NOT_ALLOWED/)
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=2"
  const video = ["https://up.bilivideo.com/77-100.m4s"], audio = ["https://up.bilivideo.com/77-200.m4s"]
  const rows = [...video, ...audio].map(url => captured(url))
  const cur = {...p, href, bv, cid:"77", current:"77", video, audio}
  const plan = choose("short:bili", cur, rows)
  assert.equal(plan.meta.key, "bili:" + bv + ":2")
  assert.throws(() => choose("short:bili", p, [{url:p.src}]), /AMBIGUOUS/)
})

test("HLS demo MSE blob player picks master mux m3u8 from captured rows", () => {
  const href = "https://hlsjs.video-dev.org/demo/"
  assert.equal(keyOf(href), "mux:player")
  const master = "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8"
  const variant = "https://test-streams.mux.dev/x36xhzz/url_2/193039199_mp4_h264_aac_ld_7.m3u8"
  const mp = {href, src:"blob:https://hlsjs.video-dev.org/abc", width:1280, height:720, duration:634.5, title:"hls.js demo"}
  const plan = choose("mux:player", mp, [{url:variant, type:"application/vnd.apple.mpegurl"}, {url:master, type:"application/vnd.apple.mpegurl"}])
  assert.equal(plan.type, "segmented")
  assert.equal(plan.url, master)
})

test("deferred Bilibili prefers same CDN host as captured track and exposes fallbacks", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=2"
  const v1 = "https://upos-sz-estgcos.bilivideo.com/77-100.m4s"
  const v2 = "https://upos-sz-mirrorcos.bilivideo.com/77-100.m4s"
  const a1 = "https://upos-sz-mirrorcos.bilivideo.com/77-200.m4s"
  const cur = {...p, href, bv, cid:"77", current:"77", deferred:true, video:[v1, v2], audio:[a1]}
  const plan = choose(keyOf(href), cur, [{url:a1}])
  assert.equal(plan.files[0].url, v2)
  assert.deepEqual(plan.files[0].fallbacks, [v1])
})

test("deferred Douyin uses unique visible currentSrc even when other preloads were captured", () => {
  const dp = {href:"https://www.douyin.com/video/7715725551889042751", src:"https://v26-web.douyinvod.com/target/video", width:0, height:0, duration:null, title:"T", deferred:true}
  const plan = choose("short", dp, [
    {url:"https://v11-weba.douyinvod.com/preload-a", type:"video/mp4"},
    {url:"https://v11-weba.douyinvod.com/preload-b", type:"video/mp4"}
  ])
  assert.equal(plan.files[0].url, dp.src)
  assert.equal(plan.meta.key, "dy:7715725551889042751")
})

test("deferred hls.js blob player with unknown duration still selects the master playlist", () => {
  const href = "https://hlsjs.video-dev.org/demo/"
  const master = "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8"
  const variant = "https://test-streams.mux.dev/x36xhzz/url_0/193039199_mp4_h264_aac_hd_7.m3u8"
  const mp = {href, src:"blob:https://hlsjs.video-dev.org/abc", width:0, height:0, duration:null, title:"hls.js demo", deferred:true}
  const plan = choose("mux:player", mp, [{url:master, type:"audio/mpegurl"}, {url:variant, type:"audio/mpegurl"}])
  assert.equal(plan.type, "segmented")
  assert.equal(plan.url, master)
  assert.equal(plan.meta.duration, null)
})


test("HLS bounded concurrency delivers out-of-order segments strictly in sequence with EXT-X-MAP", async t => {
  const m3u8 = [
    "#EXTM3U",
    "#EXT-X-VERSION:7",
    "#EXT-X-TARGETDURATION:2",
    '#EXT-X-MAP:URI="init.mp4"',
    "#EXTINF:1.0,",
    "seg0.m4s",
    "#EXTINF:1.0,",
    "seg1.m4s",
    "#EXTINF:1.0,",
    "seg2.m4s",
    "#EXTINF:1.0,",
    "seg3.m4s",
    "#EXT-X-ENDLIST"
  ].join("\n")
  const delays = { "init.mp4": 30, "seg0.m4s": 50, "seg1.m4s": 10, "seg2.m4s": 5, "seg3.m4s": 15 }
  const bodies = { "init.mp4": "INIT", "seg0.m4s": "AAAA", "seg1.m4s": "BBBB", "seg2.m4s": "CCCC", "seg3.m4s": "DDDD" }
  let inFlight = 0, peakInFlight = 0
  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    const name = u.split("/").pop()
    inFlight++
    peakInFlight = Math.max(peakInFlight, inFlight)
    try {
      await new Promise(r => setTimeout(r, delays[name] || 0))
      return new Response(bodies[name], { status: 200, headers: { "Content-Length": String(bodies[name].length) } })
    } finally {
      inFlight--
    }
  })
  const delivered = []
  const plan = { url, site: "mux", meta: { duration: 4 } }
  const end = await stream(plan, { signal: new AbortController().signal, limit: 1024, chunk: 4, concurrency: 4 }, async m => {
    assert.equal(m.seq, delivered.length)
    assert.equal(m.kind, "fmp4")
    delivered.push({ text: atob(m.data), last: m.last })
  })
  assert.equal(end.parts, 5)
  assert.equal(end.bytes, 20)
  assert.ok(peakInFlight >= 2 && peakInFlight <= 4, "peakInFlight=" + peakInFlight)
  assert.deepEqual(delivered.map(d => d.text), ["INIT", "AAAA", "BBBB", "CCCC", "DDDD"])
  assert.ok(delivered.every(d => d.last === true))
})

test("HLS serial fallback path (concurrency=1) fetches one segment at a time", async t => {
  const m3u8 = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1,\ns0.ts\n#EXTINF:1,\ns1.ts\n#EXTINF:1,\ns2.ts\n#EXT-X-ENDLIST"
  let inFlight = 0, peak = 0
  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    inFlight++
    peak = Math.max(peak, inFlight)
    await new Promise(r => setTimeout(r, 10))
    inFlight--
    return new Response("XYZ", { status: 200 })
  })
  const chunks = []
  const end = await stream({ url, site: "mux", meta: { duration: 3 } },
    { signal: new AbortController().signal, limit: 1024, chunk: 8, concurrency: 1 },
    async m => chunks.push(atob(m.data)))
  assert.equal(peak, 1)
  assert.equal(end.bytes, 9)
  assert.deepEqual(chunks, ["XYZ", "XYZ", "XYZ"])
})

test("HLS concurrent rate limit (429) throttles down to serial and stops after bounded retries", async t => {
  const m3u8 = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1,\ns0.ts\n#EXTINF:1,\ns1.ts\n#EXTINF:1,\ns2.ts\n#EXTINF:1,\ns3.ts\n#EXT-X-ENDLIST"
  let s1Attempts = 0
  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    if (u.endsWith("s1.ts")) {
      s1Attempts++
      if (s1Attempts === 1) return new Response("", { status: 429 })
    }
    return new Response("OK", { status: 200 })
  })
  const out = []
  const end = await stream({ url, site: "mux", meta: { duration: 4 } },
    { signal: new AbortController().signal, limit: 1024, chunk: 8, concurrency: 4, retryDelayMs: 5, maxRateLimitRetries: 2 },
    async m => out.push(atob(m.data)))
  assert.equal(s1Attempts, 2)
  assert.equal(end.bytes, 8)
  assert.deepEqual(out, ["OK", "OK", "OK", "OK"])

  let persistentCalls = 0
  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    persistentCalls++
    return new Response("", { status: 429 })
  })
  await assert.rejects(
    stream({ url, site: "mux", meta: { duration: 4 } },
      { signal: new AbortController().signal, limit: 1024, chunk: 8, concurrency: 4, retryDelayMs: 5, maxRateLimitRetries: 2 },
      async () => {}),
    /NETWORK_TEMPORARY/
  )
  assert.ok(persistentCalls <= 12, "bounded retries, got " + persistentCalls)
})

test("HLS concurrent cancel, network error, and quota exceeded abort in-flight fetches cleanly", async t => {
  const m3u8 = "#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:1,\ns0.ts\n#EXTINF:1,\ns1.ts\n#EXTINF:1,\ns2.ts\n#EXTINF:1,\ns3.ts\n#EXT-X-ENDLIST"
  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    return new Response("12345678", { status: 200, headers: { "Content-Length": "8" } })
  })
  await assert.rejects(
    stream({ url, site: "mux", meta: { duration: 4 } },
      { signal: new AbortController().signal, limit: 12, chunk: 8, concurrency: 4 },
      async () => {}),
    /QUOTA_EXCEEDED/
  )

  let abortedCount = 0
  const ac = new AbortController()
  t.mock.method(globalThis, "fetch", async (u, opts) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    return new Promise((resolve, reject) => {
      opts.signal.addEventListener("abort", () => { abortedCount++; reject(opts.signal.reason || new Error("CANCELED")) })
    })
  })
  const pRun = stream({ url, site: "mux", meta: { duration: 4 } },
    { signal: ac.signal, limit: 1024, chunk: 8, concurrency: 4 },
    async () => {})
  setTimeout(() => ac.abort(new Error("CANCELED")), 20)
  await assert.rejects(pRun, /CANCELED/)
  assert.ok(abortedCount >= 1)

  t.mock.method(globalThis, "fetch", async (u) => {
    if (u.endsWith(".m3u8")) return new Response(m3u8, { status: 200 })
    if (u.endsWith("s1.ts")) return new Response("", { status: 403 })
    return new Response("OK", { status: 200 })
  })
  await assert.rejects(
    stream({ url, site: "mux", meta: { duration: 4 } },
      { signal: new AbortController().signal, limit: 1024, chunk: 8, concurrency: 4 },
      async () => {}),
    /FAILED_DOWNLOAD_AUTH/
  )
})

import {
  isAllowedSubtitleURL,
  validateSubtitleOwner,
  pickBestSubtitleTrack,
  normalizeSubtitles,
  fetchBilibiliSubtitles
} from "../extension/adapters/subtitles.mjs"

test("Bilibili multi-quality selection respects standard/ocr/high/explicit policies and security invariants", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=1"
  const v360 = { id: 16, width: 640, height: 360, bandwidth: 400000, codecs: "avc1.64001e", urls: ["https://upos-sz-estgcos.bilivideo.com/77-16.m4s", "https://upos-sz-mirrorcos.bilivideo.com/77-16.m4s"] }
  const v480 = { id: 32, width: 852, height: 480, bandwidth: 700000, codecs: "avc1.64001f", urls: ["https://upos-sz-estgcos.bilivideo.com/77-32.m4s"] }
  const v720 = { id: 64, width: 1280, height: 720, bandwidth: 1500000, codecs: "avc1.640028", urls: ["https://upos-sz-estgcos.bilivideo.com/77-64.m4s"] }
  const v1080 = { id: 80, width: 1920, height: 1080, bandwidth: 3200000, codecs: "avc1.640032", urls: ["https://upos-sz-estgcos.bilivideo.com/77-80.m4s"] }
  const aLow = { id: 30216, width: 0, height: 0, bandwidth: 64000, codecs: "mp4a.40.2", urls: ["https://upos-sz-estgcos.bilivideo.com/77-30216.m4s"] }
  const aHigh = { id: 30280, width: 0, height: 0, bandwidth: 192000, codecs: "mp4a.40.2", urls: ["https://upos-sz-estgcos.bilivideo.com/77-30280.m4s"] }

  const cur = {
    ...p, href, bv, part: 1, cid: "77", current: "77", playCid: "77",
    videoTracks: [v1080, v720, v480, v360],
    audioTracks: [aHigh, aLow],
    video: [v1080, v720, v480, v360].flatMap(t => t.urls),
    audio: [aHigh, aLow].flatMap(t => t.urls)
  }
  // Browser defaults to playing 1080P + audio (observed by webRequest)
  const rows = [captured(v1080.urls[0]), captured(aHigh.urls[0])]

  // Standard video understanding -> prefers 360P-480P (unobserved lower-res allowed because ownership + >=1 observed verified)
  const stdPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "standard" })
  assert.equal(stdPlan.files[0].url, v360.urls[0])
  assert.equal(stdPlan.meta.trackMeta.height, 360)
  assert.deepEqual(stdPlan.files[0].fallbacks.slice(0, 1), [v360.urls[1]])

  // OCR / screen tutorial -> prefers 720P-1080P
  const ocrPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "ocr" })
  assert.equal(ocrPlan.files[0].url, v720.urls[0])
  assert.equal(ocrPlan.meta.trackMeta.height, 720)

  // Detail / high -> highest available (1080P)
  const highPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "high" })
  assert.equal(highPlan.files[0].url, v1080.urls[0])
  assert.equal(highPlan.meta.trackMeta.height, 1080)

  // Explicit quality -> respects user choice (480p)
  const expPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "480p" })
  assert.equal(expPlan.files[0].url, v480.urls[0])

  // Audio-only mode -> only audio.m4s, no video.m4s
  const audioPlan = choose(keyOf(href), cur, rows, { mediaMode: "audio_only" })
  assert.equal(audioPlan.files.length, 1)
  assert.equal(audioPlan.files[0].name, "audio.m4s")

  // Video-only mode -> only video.m4s
  const videoPlan = choose(keyOf(href), cur, rows, { mediaMode: "video_only", quality: "720p" })
  assert.equal(videoPlan.files.length, 1)
  assert.equal(videoPlan.files[0].name, "video.m4s")
  assert.equal(videoPlan.files[0].url, v720.urls[0])

  // Security invariant: if NO track is observed at all -> reject AMBIGUOUS_MEDIA
  assert.throws(() => choose(keyOf(href), cur, [], { mediaMode: "full", quality: "standard" }), /AMBIGUOUS/)
  // Wrong part -> reject AMBIGUOUS_MEDIA
  assert.throws(() => choose(keyOf(href), { ...cur, part: 2 }, rows, { mediaMode: "full", quality: "standard" }), /AMBIGUOUS/)
  // Wrong playCid -> reject AMBIGUOUS_MEDIA
  assert.throws(() => choose(keyOf(href), { ...cur, playCid: "99" }, rows, { mediaMode: "full", quality: "standard" }), /AMBIGUOUS/)
  // Without structured metadata, falls back strictly to observed track
  const legacyCur = { ...p, href, bv, cid: "77", current: "77", video: [v360.urls[0], v1080.urls[0]], audio: [aHigh.urls[0]] }
  const legacyPlan = choose(keyOf(href), legacyCur, rows, { mediaMode: "full", quality: "standard" })
  assert.equal(legacyPlan.files[0].url, v1080.urls[0])
})

test("Bilibili subtitle adapter validates allowlist, ownership, normalization, and fallback", async () => {
  // Allowlist: only aisubtitle.hdslb.com over https
  assert.equal(isAllowedSubtitleURL("//aisubtitle.hdslb.com/bfs/ai_subtitle/s1.json", "bili"), "https://aisubtitle.hdslb.com/bfs/ai_subtitle/s1.json")
  assert.equal(isAllowedSubtitleURL("https://evil.hdslb.com/s1.json", "bili"), null)
  assert.equal(isAllowedSubtitleURL("http://aisubtitle.hdslb.com/s1.json", "bili"), null)

  // Ownership validation rejects wrong CID or wrong part
  assert.equal(validateSubtitleOwner({ bvid: "BV1234567890", cid: "77", part: 2 }, { bvid: "BV1234567890", cid: "77", part: 2 }), true)
  assert.equal(validateSubtitleOwner({ bvid: "BV1234567890", cid: "77", part: 2 }, { bvid: "BV1234567890", cid: "88", part: 2 }), false)
  assert.equal(validateSubtitleOwner({ bvid: "BV1234567890", cid: "77", part: 2 }, { bvid: "BV1234567890", cid: "77", part: 1 }), false)

  // Track preference: manual zh > AI zh
  const picked = pickBestSubtitleTrack([
    { lan: "ai-zh", lan_doc: "中文（自动生成）", subtitle_url: "//aisubtitle.hdslb.com/ai.json", type: 1 },
    { lan: "zh-CN", lan_doc: "中文（中国）", subtitle_url: "//aisubtitle.hdslb.com/man.json", type: 0 }
  ])
  assert.equal(picked.sourceKind, "platform_manual")
  assert.equal(picked.url, "https://aisubtitle.hdslb.com/man.json")

  // Normalization rejects out-of-bounds / millisecond corruption / empty
  assert.equal(normalizeSubtitles({ body: [{ from: 1000, to: 5000, content: "ms unit" }] }, { duration: 30 }), null)
  assert.equal(normalizeSubtitles({ body: [] }, { duration: 30 }), null)
  const norm = normalizeSubtitles({
    body: [
      { from: 0.5, to: 2.0, content: "你好世界" },
      { from: 2.1, to: 4.5, content: "第二句" }
    ]
  }, { duration: 30, sourceKind: "platform_auto", language: "ai-zh", bvid: "BV1234567890", cid: "77", part: 1 })
  assert.equal(norm.source_kind, "platform_auto")
  assert.equal(norm.segments.length, 2)
  assert.equal(norm.segments[0].text, "你好世界")

  // End-to-end fetchBilibiliSubtitles with mock fetcher: success + wrong CID rejection + no-subtitle fallback
  const okSub = await fetchBilibiliSubtitles({ bvid: "BV1234567890", cid: "77", part: 1, duration: 30 }, {
    fetcher: async (u) => {
      if (u.includes("api.bilibili.com")) {
        return new Response(JSON.stringify({
          code: 0,
          data: {
            bvid: "BV1234567890", cid: 77, page_no: 1,
            subtitle: { subtitles: [{ lan: "ai-zh", lan_doc: "中文（AI）", type: 1, subtitle_url: "//aisubtitle.hdslb.com/bfs/sub.json" }] }
          }
        }), { status: 200 })
      }
      return new Response(JSON.stringify({ body: [{ from: 1.0, to: 3.0, content: "测试字幕" }] }), { status: 200 })
    }
  })
  assert.equal(okSub.source_kind, "platform_auto")
  assert.equal(okSub.segments[0].text, "测试字幕")

  // Wrong CID returned by API -> rejected (returns null for fallback)
  const wrongCidSub = await fetchBilibiliSubtitles({ bvid: "BV1234567890", cid: "77", part: 1, duration: 30 }, {
    fetcher: async () => new Response(JSON.stringify({
      code: 0, data: { bvid: "BV1234567890", cid: 999, page_no: 1, subtitle: { subtitles: [{ lan: "zh-CN", subtitle_url: "//aisubtitle.hdslb.com/bfs/sub.json" }] } }
    }), { status: 200 })
  })
  assert.equal(wrongCidSub, null)

  // No subtitles -> clean null fallback
  const emptySub = await fetchBilibiliSubtitles({ bvid: "BV1234567890", cid: "77", part: 1, duration: 30 }, {
    fetcher: async () => new Response(JSON.stringify({ code: 0, data: { bvid: "BV1234567890", cid: 77, subtitle: { subtitles: [] } } }), { status: 200 })
  })
  assert.equal(emptySub, null)
})

import { notifySniff, waitSniffTick, sanitizeDiag } from "../extension/sniffer.mjs"
import { get as hlsGet } from "../extension/hls.mjs"

test("H1 + M1 + M2 + H4: per-URL CID validation, part verification, empty filtered video tracks, and safe codecs", () => {
  const bv = "BV1234567890", href = "https://www.bilibili.com/video/" + bv + "/?p=1"
  const v360WrongCid = { id: 16, width: 640, height: 360, bandwidth: 400000, codecs: "avc1.64001e", urls: ["https://upos-sz-estgcos.bilivideo.com/99-16.m4s"] }
  const v720MixedBackup = {
    id: 64, width: 1280, height: 720, bandwidth: 1500000, codecs: "avc1.640028",
    urls: ["https://upos-sz-estgcos.bilivideo.com/77-64.m4s", "https://upos-sz-mirrorcos.bilivideo.com/99-64.m4s"]
  }
  const v1080 = { id: 80, width: 1920, height: 1080, bandwidth: 3200000, codecs: "bad/codec?token=secret", urls: ["https://upos-sz-estgcos.bilivideo.com/77-80.m4s"] }
  const aHigh = { id: 30280, width: 0, height: 0, bandwidth: 192000, codecs: "mp4a.40.2", urls: ["https://upos-sz-estgcos.bilivideo.com/77-30280.m4s"] }

  // H1: playCid matches 77, but 360P track has CID 99 -> must be excluded even when >=1 track is observed
  const cur = {
    ...p, href, bv, part: 1, cid: "77", current: "77", playCid: "77",
    videoTracks: [v1080, v720MixedBackup, v360WrongCid],
    audioTracks: [aHigh],
    video: [v1080, v720MixedBackup, v360WrongCid].flatMap(t => t.urls),
    audio: aHigh.urls
  }
  const rows = [captured(v1080.urls[0]), captured(aHigh.urls[0])]
  const stdPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "standard" })
  assert.equal(stdPlan.files[0].url, v720MixedBackup.urls[0])
  // Backup URL with CID 99 must be stripped from fallbacks too
  assert.deepEqual(stdPlan.files[0].fallbacks, [])

  // H4: unsafe codecs string is stripped to ""
  const highPlan = choose(keyOf(href), cur, rows, { mediaMode: "full", quality: "high" })
  assert.equal(highPlan.meta.trackMeta.codecs, "")

  // M1: missing player.part prevents selecting unobserved lower-res track -> falls back strictly to observed 1080P
  const noPartCur = { ...cur, part: undefined }
  const noPartPlan = choose(keyOf(href), noPartCur, rows, { mediaMode: "full", quality: "standard" })
  assert.equal(noPartPlan.files[0].url, v1080.urls[0])
  assert.deepEqual(noPartPlan.files[0].fallbacks, [])

  // M2: raw videoTracks non-empty, all filtered out by CID, only audio observed -> throws AMBIGUOUS_MEDIA (not TypeError)
  const allBadVideo = {
    ...cur,
    videoTracks: [v360WrongCid],
    video: v360WrongCid.urls
  }
  assert.throws(
    () => choose(keyOf(href), allBadVideo, [captured(aHigh.urls[0])], { mediaMode: "full", quality: "standard" }),
    err => err.message === "AMBIGUOUS_MEDIA"
  )
})

test("H2 + M3 + L2: strict subtitle ownership, non-string/out-of-bounds rejection, Chinese preference and candidate fallback", async () => {
  // H2: empty ownership in API response must NOT be backfilled with expected values
  const missingOwner = await fetchBilibiliSubtitles({ bvid: "BV1234567890", cid: "77", part: 1, duration: 30 }, {
    fetcher: async () => new Response(JSON.stringify({
      code: 0,
      data: {
        subtitle: { subtitles: [{ lan: "zh-CN", subtitle_url: "//aisubtitle.hdslb.com/bfs/sub.json" }] }
      }
    }), { status: 200 })
  })
  assert.equal(missingOwner, null)

  // M3: non-string content (object) must be rejected, never coerced to "[object Object]"
  assert.equal(normalizeSubtitles({
    body: [{ from: 1, to: 2, content: { nested: "bad" } }]
  }, { duration: 30 }), null)

  // M3: segment starting beyond video duration (31..32 on 30s video) must be rejected
  assert.equal(normalizeSubtitles({
    body: [{ from: 31, to: 32, content: "beyond end" }]
  }, { duration: 30 }), null)

  // M3: valid segment with slight end overshoot (29..30.5 on 30s video) is clamped to duration 30
  const clamped = normalizeSubtitles({
    body: [{ from: 29, to: 30.5, content: "tail line" }]
  }, { duration: 30 })
  assert.equal(clamped.segments[0].start, 29)
  assert.equal(clamped.segments[0].end, 30)

  // L2: Chinese AI beats English manual
  const picked = pickBestSubtitleTrack([
    { lan: "en-US", lan_doc: "English", subtitle_url: "//aisubtitle.hdslb.com/en.json", type: 0 },
    { lan: "ai-zh", lan_doc: "中文（AI）", subtitle_url: "//aisubtitle.hdslb.com/ai-zh.json", type: 1 }
  ])
  assert.equal(picked.lan, "ai-zh")

  // L2: fallback to next candidate when top-ranked subtitle fails/is corrupt
  const fallbackSub = await fetchBilibiliSubtitles({ bvid: "BV1234567890", cid: "77", part: 1, duration: 30 }, {
    fetcher: async (u) => {
      if (u.includes("api.bilibili.com")) {
        return new Response(JSON.stringify({
          code: 0,
          data: {
            bvid: "BV1234567890", cid: 77, page_no: 1,
            subtitle: {
              subtitles: [
                { lan: "zh-CN", lan_doc: "中文", type: 0, subtitle_url: "//aisubtitle.hdslb.com/broken.json" },
                { lan: "ai-zh", lan_doc: "中文（AI）", type: 1, subtitle_url: "//aisubtitle.hdslb.com/good.json" }
              ]
            }
          }
        }), { status: 200 })
      }
      if (u.endsWith("/broken.json")) return new Response(JSON.stringify({ body: [] }), { status: 200 })
      return new Response(JSON.stringify({ body: [{ from: 0.5, to: 2.5, content: "次选字幕生效" }] }), { status: 200 })
    }
  })
  assert.equal(fallbackSub.language, "ai-zh")
  assert.equal(fallbackSub.segments[0].text, "次选字幕生效")
})

test("M7 + M8: HLS 503 retry respects activeLimit=1, serial branch retries 429, and error paths cancel streams", async () => {
  const m3u8 = [
    "#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2",
    "#EXTINF:2.0,", "s0.ts",
    "#EXTINF:2.0,", "s1.ts",
    "#EXTINF:2.0,", "s2.ts",
    "#EXTINF:2.0,", "s3.ts",
    "#EXT-X-ENDLIST"
  ].join("\n")

  // M7: 4 concurrent segments all hit 503 simultaneously -> retries must run serially (peak retry concurrency === 1)
  let inFlightRetry = 0
  let peakRetry = 0
  const seenFirst = new Set()
  const origFetch = globalThis.fetch
  try {
    globalThis.fetch = async (url) => {
      if (url.endsWith("p.m3u8")) return new Response(m3u8, { status: 200, headers: { "content-type": "application/vnd.apple.mpegurl" } })
      const name = url.split("/").pop()
      if (!seenFirst.has(name)) {
        seenFirst.add(name)
        return new Response("busy", { status: 503 })
      }
      inFlightRetry++
      peakRetry = Math.max(peakRetry, inFlightRetry)
      await new Promise(r => setTimeout(r, 15))
      inFlightRetry--
      return new Response("DATA-" + name, { status: 200, headers: { "content-type": "video/mp2t" } })
    }
    const plan = { type: "segmented", site: "mux", url: "https://test-streams.mux.dev/p.m3u8", meta: { key: "mux:player", duration: 8 } }
    const task = { signal: new AbortController().signal, limit: 1024 * 1024, chunk: 4096, concurrency: 4, retryDelayMs: 10, maxRateLimitRetries: 2 }
    const chunks = []
    const end = await stream(plan, task, async m => { chunks.push(Buffer.from(m.data, "base64").toString()) })
    assert.equal(end.parts, 4)
    assert.equal(peakRetry, 1)
    assert.equal(chunks.join(""), "DATA-s0.tsDATA-s1.tsDATA-s2.tsDATA-s3.ts")

    // M7: serial branch (concurrency=1) also retries 429 with bounded backoff
    let serialHits = 0
    globalThis.fetch = async (url) => {
      if (url.endsWith("p.m3u8")) return new Response(m3u8, { status: 200, headers: { "content-type": "application/vnd.apple.mpegurl" } })
      if (url.endsWith("s0.ts") && serialHits++ === 0) return new Response("slow down", { status: 429 })
      return new Response("OK", { status: 200, headers: { "content-type": "video/mp2t" } })
    }
    const serialTask = { signal: new AbortController().signal, limit: 1024 * 1024, chunk: 4096, concurrency: 1, retryDelayMs: 10, maxRateLimitRetries: 2 }
    const serialEnd = await stream(plan, serialTask, async () => {})
    assert.equal(serialEnd.parts, 4)
    assert.equal(serialHits, 2)

    // M8: get() cancels response body on HTTP 403 / content-length overflow
    let canceledCount = 0
    globalThis.fetch = async () => ({
      status: 403,
      headers: new Headers(),
      body: { cancel: async () => { canceledCount++ } }
    })
    await assert.rejects(() => hlsGet("https://test-streams.mux.dev/s0.ts", new AbortController().signal, 100), /FAILED_DOWNLOAD_AUTH/)
    assert.equal(canceledCount, 1)
  } finally {
    globalThis.fetch = origFetch
  }
})

test("H4 + L3: extension diag sanitizer strips sensitive fields and sniffSeq wakes immediately on prior events", async () => {
  // H4: strict allowlist strips path, srcPathPrefix, title, href, rawErr
  const cleaned = sanitizeDiag({
    stage: "SNIFFING",
    errCode: "AMBIGUOUS_MEDIA",
    rawErr: "secret https://cdn.example.com/token=abc123",
    tabStatus: "complete",
    obsCount: 2,
    obsSummary: [{ host: "upos-sz-estgcos.bilivideo.com", path: "/secret/signed/path", type: "video/mp4", status: 206, reqType: "media" }],
    dom: {
      host: "www.bilibili.com",
      href: "https://www.bilibili.com/video/BV1234567890?secret=1",
      title: "Private Page Title",
      visState: "hidden",
      readyState: "complete",
      videoCount: 1,
      videos: [{ rs: 4, ns: 1, paused: false, muted: true, w: 640, h: 360, vw: 640, vh: 360, vis: "visible", dur: 12.5, srcKind: "https", srcHost: "upos-sz-estgcos.bilivideo.com", srcPathPrefix: "/signed/token", enc: false }]
    }
  })
  const serialized = JSON.stringify(cleaned)
  assert.ok(!serialized.includes("rawErr"))
  assert.ok(!serialized.includes("secret"))
  assert.ok(!serialized.includes("Private Page Title"))
  assert.ok(!serialized.includes("srcPathPrefix"))
  assert.ok(!serialized.includes("/signed/token"))
  assert.equal(cleaned.errCode, "AMBIGUOUS_MEDIA")
  assert.equal(cleaned.obsSummary[0].host, "upos-sz-estgcos.bilivideo.com")

  // L3: event arriving before waitSniffTick registers wakes immediately
  const j = { signal: new AbortController().signal, sniffSeq: 0, sniffWake: null }
  const seenSeq = j.sniffSeq
  notifySniff(j) // arrives during executeScript() before waitSniffTick is called
  const t0 = Date.now()
  await waitSniffTick(j, 5000, seenSeq)
  assert.ok(Date.now() - t0 < 200, "waitSniffTick must resolve immediately when sniffSeq advanced")
})
