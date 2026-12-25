import test from "node:test"
import assert from "node:assert/strict"
import {observe} from "../extension/sniffer.mjs"

const job = () => ({tabId:7, observed:new Map(), seenHosts:new Set()})
const url = "https://test-streams.mux.dev/opaque"
function response(headers = {}, overrides = {}) {
  return {url, tabId:7, statusCode:200, type:"xmlhttprequest",
    responseHeaders:Object.entries(headers).map(([name,value]) => ({name,value})), ...overrides}
}

test("only successful HTTPS responses in this task tab, with bounded URL deduplication", () => {
  const j = job()
  for (const change of [{tabId:8}, {statusCode:302}, {statusCode:403}, {url:"http://a/x.mp4"},
    {url:"https://user:password@a/x.mp4"}, {url:"https://a/%zz?name=x.mp4"}]) {
    observe(j,response({},change))
  }
  assert.equal(j.observed.size,0)
  for (let i=0;i<205;i++) observe(j,response({}, {url:url+i+".M4S?q=1"}))
  assert.equal(j.observed.size,200)
  observe(j,response({"Content-Length":"12"}, {url:url+"0.M4S?q=1"}))
  assert.equal(j.observed.get(url+"0.M4S?q=1").size,12)
  assert.equal(j.observed.size,200)
})

test("only selected response metadata survives, range total wins over chunk length", () => {
  const j = job()
  const d = response({"CONTENT-RANGE":"bytes 20-39/100", "Content-Length":"20",
    "Content-Type":" Video/MP4 ; codecs=private"}, {statusCode:206})
  const forbidden = () => assert.fail("credential accessed")
  Object.defineProperty(d,"requestHeaders",{get:forbidden})
  for (const name of ["Cookie","Set-Cookie","Authorization"])
    d.responseHeaders.unshift({name,get value(){ return forbidden() }})
  observe(j,d)
  assert.deepEqual(j.observed.get(url),{url,type:"video/mp4",status:206,reqType:"xmlhttprequest",size:100})
  observe(j,response({}, {statusCode:206,type:"media"}))
  assert.equal(j.observed.get(url).size,100)
  assert.equal(j.observed.get(url).type,"video/mp4")
})

test("unknown and malformed ranges never substitute the length of a chunk", () => {
  for (const range of ["","bytes 0-2/*","bytes 2-1/4","bytes 0-4/4","bytes 0-2/9007199254740992"]) {
    const j = job()
    observe(j,response({"Content-Length":"3","Content-Range":range},{type:"media",statusCode:206}))
    assert.equal(j.observed.get(url).size,undefined)
  }
})

test("attachment hints, MIME precedence, CDN boundary and request type", () => {
  for (const [headers,change,expected] of [
    [{"Content-Disposition":'inline; filename="a;b.WeBm"'}, {}, "video/webm"],
    [{"Content-Disposition":"attachment; filename=x.mp4; filename*=UTF-8'zh'%E7%89%87%2Em3u8",
      "Content-Type":"application/octet-stream"}, {}, "application/vnd.apple.mpegurl"],
    [{"Content-Disposition":"attachment; filename=x.mp4","Content-Type":"audio/mp4"}, {}, "audio/mp4"],
    [{"Content-Disposition":"inline; filename=%ZZ.mp4"}, {}, "video/mp4"],
    [{}, {url:"https://a.bilivideo.cn/path"}, ""],
    [{}, {url:"https://notbilivideo.cn/path"}, undefined],
    [{}, {type:"media"}, ""],
    [{"Content-Type":"application/x-mpegURL; charset=utf-8"}, {}, "application/x-mpegurl"]
  ]) {
    const j = job()
    observe(j,response(headers,change))
    assert.equal(j.observed.get(change.url || url)?.type,expected)
  }
})
