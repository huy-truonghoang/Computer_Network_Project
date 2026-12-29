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
run('policy={content:{timezone:"Asia/Ho_Chi_Minh"}}');
const cases=[
 ["2026-12-28T16:13:05","23:13:05","28/12/2026"],
 ["2026-12-28T16:13:05Z","23:13:05","28/12/2026"],
 ["2026-12-28T23:13:05+07:00","23:13:05","28/12/2026"],
 ["2026-12-28T16:59:59Z","23:59:59","28/12/2026"],
 ["2026-12-28T17:00:00Z","00:00:00","29/12/2026"]
];
for(const [ts,clock,date] of cases){
 const value=run('formatDateTime('+JSON.stringify(ts)+')');
 assert.ok(value.includes(clock) && value.includes(date),value);
 assert.equal(run('formatTime('+JSON.stringify(ts)+')'),clock);
}
run('policy={content:{timezone:"Asia/Tokyo"}}');
assert.ok(run('formatDateTime("2026-12-28T16:13:05Z")').includes("01:13:05"));
assert.ok(run('formatDateTime("2026-12-28T16:13:05Z")').includes("29/12/2026"));
console.log("PASS actual family.js formatter for naive UTC, Z, aware offset, midnight, and configured timezone; browser-host TZ="+process.env.TZ);
