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
