"use strict";
// Execute the actual Dashboard handlers; HTTP is scripted, not a LIVE browser/VM.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const root=path.resolve(__dirname,"../..");
const html=fs.readFileSync(path.join(root,"server/ogk_server/templates/family.html"),"utf8");
const source=fs.readFileSync(path.join(root,"server/ogk_server/static/js/family.js"),"utf8");
class Element{
  constructor(){this.value="";this.hidden=false;this.selectedIndex=0;this.children=[];this.attrs=new Set();this.classList={add(){},remove(){},toggle(){}};this.style={};}
  addEventListener(){} replaceChildren(...a){this.children=a;} append(...a){this.children.push(...a);}
  blur(){} setAttribute(k){this.attrs.add(k);} hasAttribute(k){return this.attrs.has(k);} removeAttribute(k){this.attrs.delete(k);}
}
const elements=new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>[m[1],new Element()]));
const doc={getElementById:id=>elements.get(id),body:new Element(),addEventListener(){},querySelectorAll(){return[];},createElement:()=>new Element()};
const ctx=vm.createContext({document:doc,window:{addEventListener(){}},Option:class{},console,
  setTimeout:()=>1,clearTimeout(){},setInterval:()=>1,clearInterval(){},location:{hash:"#schedule"},
  crypto:{randomUUID:require("node:crypto").randomUUID}});
vm.runInContext(source,ctx);
const run=s=>vm.runInContext(s,ctx);
const sha="a".repeat(64),other="b".repeat(64);
const app={process_name:"mines.exe",display_name:"Mines",sha256:sha,aliases:["study puzzle.exe"],detected_filenames:["mines.exe","study puzzle.exe"]};
let wire={version:4,content:{app_rules:[
  {sha256:sha,process_name:"mines.exe",action:"block",rule_id:"hash",set_by:"parent:1"},
  {process_name:"study puzzle.exe",action:"block",rule_id:"alias",set_by:"parent:1"},
  {sha256:other,process_name:"mines.exe",action:"block",rule_id:"unrelated",set_by:"parent:1"},
  {process_name:"mspaint.exe",action:"block",rule_id:"paint",set_by:"parent:1"},
],dns_rules:{blacklist:[{domain:"youtube.com"}]},app_budgets:[{group_id:"game",limit_minutes:45}],schedule:[[1]],daily_quota_minutes:{weekday:120,weekend:180}}};
let items=[app],putCount=0,conflict=false,fail=false;
ctx.app=app;
ctx.fetch=async(url,opts)=>{
  if(url.includes("/detected-apps"))return {ok:true,status:200,json:async()=>({items})};
  assert.equal(url,"/children/1/policy");
  if(opts.method==="GET")return {ok:true,status:200,json:async()=>structuredClone(wire)};
  assert.equal(opts.method,"PUT");assert.equal(opts.headers["X-CSRF-Token"],"csrf-test");
  putCount++;
  if(conflict)return {ok:false,status:409,json:async()=>({detail:"conflict"})};
  if(fail)return {ok:false,status:503,json:async()=>({detail:"offline"})};
  const body=JSON.parse(opts.body);
  assert.equal(body.expected_version,wire.version);
  assert.deepEqual(body.content.dns_rules,wire.content.dns_rules);
  assert.deepEqual(body.content.app_budgets,wire.content.app_budgets);
  assert.deepEqual(body.content.schedule,wire.content.schedule);
  wire={version:wire.version+1,content:body.content};
  return {ok:true,status:200,json:async()=>structuredClone(wire)};
};
ctx.initialWire=structuredClone(wire);
run('path="/children/1";csrf="csrf-test";policy=initialWire;devices=[{device_id:1}];');
(async()=>{
  await run('loadDetectedApps()');
  // Saved hash block wins over an unsaved name allow draft.
  elements.get("allowedApps").value="mines.exe";
  elements.get("blockedApps").value="";
  assert.equal(run('_effectiveAppAction(app)'),"block");
  // Actual allow button saves immediately and removes exact hash + all known name aliases.
  let row=elements.get("detectedAppsList").children[0];
  await row.children[1].children[0].onclick({preventDefault(){}});
  assert.equal(putCount,1);
  assert.equal(wire.content.app_rules.filter(r=>r.sha256===sha).length,1);
  assert.equal(wire.content.app_rules.find(r=>r.sha256===sha).action,"allow");
  assert.equal(wire.content.app_rules.some(r=>!r.sha256 && r.process_name==="study puzzle.exe"),false);
  assert.equal(wire.content.app_rules.find(r=>r.sha256===other).action,"block");
  assert.equal(wire.content.app_rules.find(r=>r.rule_id==="paint").action,"block");
  assert.equal(run('_effectiveAppAction(app)'),"allow");
  // Block immediately applies to the SHA identity, including aliases.
  row=elements.get("detectedAppsList").children[0];
  await row.children[1].children[1].onclick({preventDefault(){}});
  assert.equal(putCount,2);assert.equal(run('_effectiveAppAction(app)'),"block");
  // Legacy SHA-only policy row after Purge stays actionable without guessing filenames.
  items=[{process_name:"",display_name:"SHA app",sha256:sha,aliases:[],detected_filenames:[],source:"policy"}];
  await run('loadDetectedApps()');
  row=elements.get("detectedAppsList").children[0];
  await row.children[1].children[0].onclick({preventDefault(){}});
  assert.equal(putCount,3);assert.equal(wire.content.app_rules.find(r=>r.sha256===sha).action,"allow");
  assert.equal(wire.content.app_rules.find(r=>r.rule_id==="paint").action,"block");
  // 409 and network errors leave the saved state truthful, with no blind retry.
  conflict=true;
  row=elements.get("detectedAppsList").children[0];
  await row.children[1].children[1].onclick({preventDefault(){}});
  assert.equal(putCount,4);assert.equal(run('_effectiveAppAction(app)'),"allow");
  conflict=false;fail=true;
  row=elements.get("detectedAppsList").children[0];
  await row.children[1].children[1].onclick({preventDefault(){}});
  assert.equal(putCount,5);assert.equal(run('_effectiveAppAction(app)'),"allow");
  fail=false;
  // Duplicate clicks issue only one policy update.
  await Promise.all([run('_setAppListMembership(app,"block")'),run('_setAppListMembership(app,"block")')]);
  assert.equal(putCount,6);assert.equal(run('_effectiveAppAction(app)'),"block");
  console.log("PASS: immediate Allow/Block, exact SHA priority, alias cleanup, unrelated SHA/Paint preserved, Purge fallback, CSRF/version, 409/offline, duplicate clicks");
})().catch(e=>{console.error(e);process.exitCode=1;});
