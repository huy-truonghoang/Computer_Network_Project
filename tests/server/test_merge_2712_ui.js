"use strict";
// Lab DOM harness; calls actual family.js handlers with scripted HTTP responses.
// Backend contract is separately exercised by the real ASGI/SQLite tests.
const assert=require("node:assert/strict"), fs=require("node:fs"), vm=require("node:vm"), path=require("node:path");
const root=path.resolve(__dirname,"../..");
const html=fs.readFileSync(path.join(root,"server/ogk_server/templates/family.html"),"utf8");
const source=fs.readFileSync(path.join(root,"server/ogk_server/static/js/family.js"),"utf8");
class Element {
  constructor(){this.value="";this.hidden=false;this.selectedIndex=0;this.children=[];this.attrs=new Set();this.classList={add(){},remove(){},toggle(){}};this.style={};}
  addEventListener(){}
  replaceChildren(...a){this.children=a;}
  append(...a){this.children.push(...a);}
  blur(){}
  setAttribute(k){this.attrs.add(k);}
  hasAttribute(k){return this.attrs.has(k);}
  removeAttribute(k){this.attrs.delete(k);}
}
const elements=new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>[m[1],new Element()]));
const doc={getElementById:id=>elements.get(id),body:new Element(),addEventListener(){},querySelectorAll(){return[]},createElement:()=>new Element()};
const ctx=vm.createContext({document:doc,window:{addEventListener(){}},Option:class {},console, setTimeout:()=>1,clearTimeout(){},setInterval:()=>1,clearInterval(){},location:{hash:"#schedule"}});
let wire={version:7,content:{daily_quota_minutes:{weekday:120,weekend:180},schedule:Array.from({length:7},()=>Array(48).fill(1))}};
let info={date:"2026-12-28",timezone:"Asia/Ho_Chi_Minh",version:7,default_minutes:120,override_minutes:null,minutes:120,is_override:false};
let posted=[],mode="ok",reloaded=0;
ctx.fetch=async(url,opts)=>{
  assert.equal(url,"/children/1/quota-today");
  if(opts.method==="GET")return {ok:true,status:200,json:async()=>info};
  assert.equal(opts.method,"PUT");assert.equal(opts.headers["X-CSRF-Token"],"csrf-test");
  const body=JSON.parse(opts.body);posted.push(body);
  if(mode==="409")return {ok:false,status:409,json:async()=>({detail:"conflict"})};
  assert.equal(body.expected_version,info.version);
  wire={...wire,version:wire.version+1};
  info={...info,version:wire.version,override_minutes:body.minutes,minutes:body.minutes??info.default_minutes,is_override:body.minutes!=null};
  return {ok:true,status:200,json:async()=>wire};
};
ctx.initialWire=wire; ctx.reload=()=>{reloaded++};
vm.runInContext(source,ctx);
const run=s=>vm.runInContext(s,ctx);
run('path="/children/1"; csrf="csrf-test"; policy=initialWire; refresh=async()=>{}; loadDevice=async()=>{reload();quotaDraft=null;};');
const event={preventDefault(){}};
(async()=>{
  // Date from server even when browser is on a different date; correct zero/null semantics.
  await run('fetchTodayQuota({force:true})');
  assert.equal(run('getTodayWeekdayIndex()'),0); assert.equal(run('getTodayBaseQuotaMinutes()'),120);
  assert.equal(run('formatTodayDateVi()'),"Thứ Hai, 28/12/2026");
  const input=elements.get("todayQuota");
  input.value="0"; input.oninput();
  await elements.get("applyTodayQuota").onclick(event);
  assert.deepEqual(posted[0],{expected_version:7,minutes:0});
  assert.equal(run('getTodayBaseQuotaMinutes()'),0);
  assert.equal(run('policy.content.daily_quota_minutes.weekday'),120);
  await elements.get("clearTodayQuota").onclick(event);
  assert.deepEqual(posted[1],{expected_version:8,minutes:null});
  assert.equal(run('getTodayBaseQuotaMinutes()'),120);
  // Decimal and blank rejected; no PUT.
  for(const invalid of ["","1.5","1441","-1"]){input.value=invalid;await elements.get("applyTodayQuota").onclick(event);}
  assert.equal(posted.length,2);
  // Request race returns HTTP409: reload state, no retry.
  input.value="45";input.oninput();mode="409";
  await elements.get("applyTodayQuota").onclick(event);
  assert.equal(posted.length,3);assert.equal(reloaded,1);
  assert.match(elements.get("notice").textContent,/phiên bản/);
  mode="ok";
  // Midnight between editing and submission: no write to another day.
  input.value="35";input.oninput(); info={...info,date:"2026-12-29"};
  await elements.get("applyTodayQuota").onclick(event);
  assert.equal(posted.length,3);assert.equal(reloaded,2);
  // Old telemetry day or outdated version must not fabricate reward/remaining.
  assert.equal(run('quotaTelemetry({telemetry_at:"2026-12-26T00:00:00Z",quota_used_sec:17,bonus_sec:20})'),null);
  const stale=run('quotaTelemetry({telemetry_at:"2026-12-28T20:00:00Z",telemetry_policy_version:1,quota_used_sec:17,bonus_sec:20})');
  assert.equal(stale.used,17);assert.equal(stale.bonus,null);
  const fresh=run('quotaTelemetry({telemetry_at:"2026-12-28T20:00:00Z",telemetry_policy_version:99,quota_used_sec:17,bonus_sec:20})');
  assert.equal(fresh.bonus,20);
  assert.match(run('summarizePolicyDiff({daily_quota_overrides:{"2026-12-29":0}},{daily_quota_overrides:{}}).join(" ")'),/0 phút → mặc định/);
  assert.equal(run('requestStatusMeta("rejected").text'),"Không được duyệt");
  assert.equal(run('formatDuration(7466)'),"2 giờ 4 phút");
  // UX-05: the day-specific editor sends exactly one changed schedule day.
  ctx.fetch=async(url,opts)=>{
    assert.equal(url,"/children/1/policy"); assert.equal(opts.method,"PUT");
    assert.equal(opts.headers["X-CSRF-Token"],"csrf-test");
    const body=JSON.parse(opts.body);
    assert.equal(body.expected_version,wire.version);
    for(let i=0;i<7;i++)assert.equal(body.content.schedule[i][0],i===3?0:1);
    assert.deepEqual(body.content.daily_quota_minutes,{weekday:120,weekend:180});
    wire={...wire,version:wire.version+1,content:body.content};
    return {ok:true,status:200,json:async()=>wire};
  };
  run('slots=policy.content.schedule.map(d=>d.slice());');
  elements.get("day").selectedIndex=3;
  run('slots[3][0]=0;');
  await elements.get("saveDaySchedule").onclick(event);
  assert.match(elements.get("notice").textContent,/Đã lưu lịch riêng/);
  // UX-01: real handler renders requests, retains draft text, rejects duplicate clicks.
  let reviews=0;
  const request={id:31,device_id:2,status:"pending",request_type:"extra_time",requested_minutes:15,reason:"Học tiếp"};
  ctx.fetch=async(url,opts)=>{
    if(url==="/children/1/policy"){assert.equal(opts.method,"GET");return {ok:true,status:200,json:async()=>wire};}
    if(url==="/children/1/requests?limit=20&page=1")return {ok:true,status:200,json:async()=>({items:[request],total:1,total_pages:1})};
    assert.equal(url,"/requests/31/review");assert.equal(opts.method,"POST");
    assert.equal(opts.headers["X-CSRF-Token"],"csrf-test");
    assert.deepEqual(JSON.parse(opts.body),{decision:"approve",review_note:"Đồng ý",granted_minutes:15,confirm_daily_budget:false});
    reviews++;request.status="approved";
    return {ok:true,status:200,json:async()=>request};
  };
  await run('inbox(1)');
  assert.equal(elements.get("reqBadge").textContent,"1");
  let card=elements.get("requests").children[0];
  let actionRow=card.children.at(-1);
  actionRow.children[0].value="Đồng ý";
  actionRow.children[0].oninput();
  await run('inbox(1,{silent:true})');
  card=elements.get("requests").children[0];actionRow=card.children.at(-1);
  assert.equal(actionRow.children[0].value,"Đồng ý");
  const approve=actionRow.children[1];
  await Promise.all([approve.onclick(),approve.onclick()]);
  assert.equal(reviews,1);assert.equal(elements.get("reqBadge").textContent,"0");
  assert.equal(elements.get("reqBadge").hidden,true);
  console.log("PASS: M4 JS apply/clear/validation/CSRF/version/409/midnight/telemetry + UX status/audit/duration/one-day schedule/inbox/draft/duplicate review");
})().catch(e=>{console.error(e);process.exitCode=1;});
