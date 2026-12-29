
  const el = id => document.getElementById(id);
  let commandId, commandPoll, commandPollCount = 0;
  let liveTimer = null, fastPolicyTimer = null, fastPolicyTries = 0, awaitingPolicyVersion = null;
  let lastDailyReport = null;
  let activeReportMode = null;
  let activeScheduleSubtab = "time";
  let currentInboxPage = 1;
  let todayQuotaInfo = null, quotaDraft = null, quotaFetchedAt = 0, quotaFetchSequence = 0;
  let detectedAppsCache = [];
  let purgePollTimer = null;
  let activeEvidenceBlobUrl = null;
  const requestDraftNotes = new Map();
  function budgetScope(r){
    if(r.request_type!=="extra_time")return "";
    return ({budget_game:"Trò chơi",budget_study:"Học tập"})[r.target] || "";
  }
  function scopeText(r){
    return budgetScope(r)?" · tăng hạn mức hằng ngày nhóm "+budgetScope(r):" · thời gian máy";
  }
  const reviewingIds = new Set();

  function formatBytes(bytes){
    const n = Math.max(0, Number(bytes) || 0);
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(2) + " MB";
  }
  function policyDateAt(iso){
    if(!iso || !todayQuotaInfo)return null;
    try{
      const parts=new Intl.DateTimeFormat("en-CA",{timeZone:todayQuotaInfo.timezone,year:"numeric",month:"2-digit",day:"2-digit"}).formatToParts(new Date(iso));
      const get=type=>parts.find(p=>p.type===type)?.value;
      return [get("year"),get("month"),get("day")].join("-");
    }catch(_err){return null;}
  }
  function quotaTelemetry(d){
    // Do not combine last day's usage, or an old version's reward, with a newly saved quota.
    if(!d || !todayQuotaInfo || policyDateAt(d.telemetry_at)!==todayQuotaInfo.date)return null;
    if(d.telemetry_policy_version==null || d.telemetry_policy_version<todayQuotaInfo.version)return {used:d.quota_used_sec,bonus:null};
    return {used:d.quota_used_sec,bonus:d.bonus_sec};
  }
  async function fetchTodayQuota({force=false,resetDraft=false}={}){
    if(!path || !policy)return null;
    if(!force && todayQuotaInfo && Date.now()-quotaFetchedAt<30000)return todayQuotaInfo;
    const target=path, seq=++quotaFetchSequence;
    const info=await api(target+"/quota-today");
    if(target!==path || seq!==quotaFetchSequence)return null;
    todayQuotaInfo=info;
    quotaFetchedAt=Date.now();
    if(resetDraft)quotaDraft=null;
    return info;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  function makeSvg(size, paths){
    const svg=document.createElementNS(SVG_NS,"svg");
    svg.setAttribute("viewBox","0 0 24 24");
    svg.setAttribute("width",String(size));
    svg.setAttribute("height",String(size));
    svg.setAttribute("fill","none");
    svg.setAttribute("stroke","currentColor");
    svg.setAttribute("stroke-width","1.9");
    svg.setAttribute("stroke-linecap","round");
    svg.setAttribute("stroke-linejoin","round");
    svg.setAttribute("aria-hidden","true");
    for(const [tag,attrs] of paths){
      const node=document.createElementNS(SVG_NS,tag);
      for(const [k,v] of Object.entries(attrs)) node.setAttribute(k,String(v));
      svg.append(node);
    }
    return svg;
  }
  const ICON_PATHS = {
    browser: [["circle",{cx:12,cy:12,r:9}],["path",{d:"M3 12h18"}],["path",{d:"M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z"}]],
    code: [["polyline",{points:"16 18 22 12 16 6"}],["polyline",{points:"8 6 2 12 8 18"}]],
    doc: [["path",{d:"M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"}],["polyline",{points:"14 2 14 8 20 8"}],["line",{x1:8,y1:13,x2:16,y2:13}],["line",{x1:8,y1:17,x2:13,y2:17}]],
    chat: [["path",{d:"M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"}]],
    game: [["rect",{x:2,y:6,width:20,height:12,rx:3}],["line",{x1:6,y1:12,x2:10,y2:12}],["line",{x1:8,y1:10,x2:8,y2:14}],["circle",{cx:16,cy:11,r:1}],["circle",{cx:18,cy:13,r:1}]],
    other: [["rect",{x:3,y:4,width:18,height:16,rx:2}],["line",{x1:3,y1:9,x2:21,y2:9}]],
    check: [["circle",{cx:12,cy:12,r:9}],["path",{d:"m9 12 2 2 4-4"}]],
    mail: [["rect",{x:3,y:5,width:18,height:14,rx:2}],["path",{d:"m3 7 9 6 9-6"}]],
    chart: [["path",{d:"M18 20V10"}],["path",{d:"M12 20V4"}],["path",{d:"M6 20v-6"}]],
  };
  function detectAppCategory(subject, isDomain=false){
    if(isDomain) return "browser";
    const s=String(subject||"").toLowerCase();
    if(/(edge|chrome|firefox|brave|opera|safari|coccoc)/.test(s)) return "browser";
    if(/(code|pycharm|devenv|idea|powershell|cmd|python|node|wt\.exe|terminal)/.test(s)) return "code";
    if(/(notepad|word|excel|powerpnt|paint|calc|acrobat|onenote|pdf)/.test(s)) return "doc";
    if(/(zoom|teams|zalo|discord|skype|telegram|messenger)/.test(s)) return "chat";
    if(/(roblox|game|steam|minecraft|valorant|genshin|league|play\.exe)/.test(s)) return "game";
    return "other";
  }
  function createAppIcon(subject, isDomain=false){
    const cat=detectAppCategory(subject, isDomain);
    const wrap=document.createElement("span");
    wrap.className="app-icon-svg cat-"+cat;
    wrap.append(makeSvg(15, ICON_PATHS[cat] || ICON_PATHS.other));
    return wrap;
  }
  function createEmptyBox(text, iconKind="check"){
    const box=document.createElement("div");
    box.className="empty-box";
    const icon=document.createElement("span");
    icon.className="empty-icon";
    icon.append(makeSvg(18, ICON_PATHS[iconKind] || ICON_PATHS.check));
    const msg=document.createElement("span");
    msg.textContent=text;
    box.append(icon,msg);
    return box;
  }

  const DAY_NAMES = ["Thứ Hai","Thứ Ba","Thứ Tư","Thứ Năm","Thứ Sáu","Thứ Bảy","Chủ Nhật"];
  const APP_FRIENDLY_NAMES = {
    "msedge.exe":"Microsoft Edge",
    "chrome.exe":"Google Chrome",
    "firefox.exe":"Firefox",
    "notepad.exe":"Notepad",
    "mspaint.exe":"Paint",
    "wordpad.exe":"WordPad",
    "calc.exe":"Máy tính",
    "calculator.exe":"Máy tính",
    "calculatorapp.exe":"Máy tính",
    "windowscamera.exe":"Camera",
    "photos.exe":"Ảnh",
    "microsoft.photos.exe":"Ảnh",
    "snippingtool.exe":"Chụp màn hình",
    "mines.exe":"Mines (Dò mìn)",
    "code.exe":"Visual Studio Code",
    "winword.exe":"Microsoft Word",
    "excel.exe":"Microsoft Excel",
    "powerpnt.exe":"Microsoft PowerPoint",
    "zalo.exe":"Zalo",
    "discord.exe":"Discord",
    "zoom.exe":"Zoom",
    "teams.exe":"Microsoft Teams",
    "ms-teams.exe":"Microsoft Teams",
    "robloxplayerbeta.exe":"Roblox",
    "vlc.exe":"VLC Media Player",
    "cmd.exe":"Command Prompt",
    "powershell.exe":"PowerShell",
    "windowsterminal.exe":"Windows Terminal",
  };
  const DISPLAY_NAME_ALIASES = {
    "mine-finding puzzle":"Mines (Dò mìn)",
    "microsoft edge":"Microsoft Edge",
    "windows camera":"Camera",
    "windows calculator":"Máy tính",
  };

  function getTodayWeekdayIndex(){
    return todayQuotaInfo ? (new Date(todayQuotaInfo.date+"T00:00:00Z").getUTCDay()+6)%7 : null;
  }
  function formatTodayDateVi(){
    if(!todayQuotaInfo)return "Chờ ngày từ máy chủ";
    return DAY_NAMES[getTodayWeekdayIndex()]+", "+todayQuotaInfo.date.split("-").reverse().join("/");
  }
  function formatDuration(seconds){
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 60) return s + " giây";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return m > 0 ? h + " giờ " + m + " phút" : h + " giờ";
    if (m < 3 && rem > 0) return m + " phút " + rem + " giây";
    return m + " phút";
  }
  function duration(seconds){
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    if (s < 60) return s + " giây";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (h > 0) return m > 0 ? h + "g " + m + "p" : h + " giờ";
    return m + " phút";
  }
  function displayTimezone(){return policy?.content?.timezone || todayQuotaInfo?.timezone || "Asia/Ho_Chi_Minh";}
  function parseDisplayTimestamp(iso){
    // Compatibility with older UTC timestamps emitted without an offset.
    const raw=String(iso).trim();
    return new Date(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(raw)?raw+"Z":raw);
  }
  function formatTime(iso){
    if(!iso)return "";
    const d=parseDisplayTimestamp(iso);
    return Number.isNaN(d.getTime())?String(iso):d.toLocaleTimeString("vi-VN",{timeZone:displayTimezone(),hour12:false});
  }
  function formatDateTime(iso){
    if(!iso)return "";
    const d=parseDisplayTimestamp(iso);
    return Number.isNaN(d.getTime())?String(iso):d.toLocaleString("vi-VN",{timeZone:displayTimezone(),hour12:false});
  }
  function friendlyAppName(subject, displayName){
    if(!subject && !displayName)return "Không rõ";
    const key=String(subject||"").trim().toLowerCase();
    if(key && APP_FRIENDLY_NAMES[key]) return APP_FRIENDLY_NAMES[key];
    const disp=String(displayName||"").trim();
    const dispKey=disp.toLowerCase();
    if(dispKey && DISPLAY_NAME_ALIASES[dispKey]) return DISPLAY_NAME_ALIASES[dispKey];
    if(disp && dispKey!==key) return disp;
    return subject || disp || "Không rõ";
  }
  function requestStatusMeta(status){
    const s = String(status || "pending").toLowerCase();
    if (s === "approved" || s === "accepted") return { text: "Đã được duyệt", cls: "pill-open", cardCls: "is-approved" };
    if (s === "rejected" || s === "denied") return { text: "Không được duyệt", cls: "pill-rejected", cardCls: "is-rejected" };
    return { text: "Đang chờ duyệt", cls: "pill-warn", cardCls: "is-pending" };
  }
  function updatePendingBadges(count){
    const n = Math.max(0, Number(count) || 0);
    const kpi = el("pending");
    if (kpi) kpi.textContent = String(n);
    const badge = el("reqBadge");
    if (badge) {
      badge.textContent = String(n);
      badge.hidden = n <= 0;
    }
    const dot = el("bellDot");
    if (dot) dot.hidden = n <= 0;
    const pill = el("overviewPendingPill");
    if (pill) pill.hidden = n <= 0;
  }
  function clearTimers(){
    clearTimeout(commandPoll);
    clearInterval(liveTimer);
    clearTimeout(fastPolicyTimer);
    clearTimeout(purgePollTimer);
    commandPoll = liveTimer = fastPolicyTimer = purgePollTimer = null;
  }
  function closeEvidenceModal(){
    const modal = el("evidenceModal");
    const body = el("evidenceModalBody");
    if(activeEvidenceBlobUrl){
      URL.revokeObjectURL(activeEvidenceBlobUrl);
      activeEvidenceBlobUrl = null;
    }
    if(body) body.replaceChildren();
    if(modal) modal.hidden = true;
  }
  function isTypingInRequests(){
    const active = document.activeElement;
    return !!(active && el("requests")?.contains(active) && active.tagName === "INPUT");
  }
  function startLivePolling(){
    clearInterval(liveTimer);
    liveTimer = setInterval(()=>{
      if(csrf && !document.hidden && !document.body.hasAttribute("aria-busy")){
        pollDevicesSilent();
      }
    }, 5000);
  }
  document.addEventListener("visibilitychange", ()=>{
    if(!document.hidden && csrf && !document.body.hasAttribute("aria-busy")){
      pollDevicesSilent();
    }
  });
  function currentTabName(){
    const raw=location.hash.slice(1);
    if(raw==="security" || raw==="settings")return "profile";
    if(raw==="remote")return "remote";
    const active=document.querySelectorAll("[data-tab]");
    return [...active].some(x=>x.dataset.tab===raw)?raw:"overview";
  }
  function applyScheduleSubtab(){
    document.querySelectorAll("#scheduleSubTabs .subtab-btn").forEach(btn=>{
      const on=btn.dataset.subtab===activeScheduleSubtab;
      btn.classList.toggle("active",on);
      btn.setAttribute("aria-selected",String(on));
    });
    if(currentTabName()!=="schedule")return;
    document.querySelectorAll("[data-sched-group]").forEach(node=>{
      node.hidden=node.dataset.schedGroup!==activeScheduleSubtab;
    });
  }
  function page(){
    const raw=location.hash.slice(1);
    const active=document.querySelectorAll("[data-tab]");
    const name=currentTabName();
    for(const link of active){
      const selected=link.dataset.tab===name || (name==="remote" && link.dataset.tab==="profile");
      link.classList.toggle("active",selected);
      if(selected){
        const titleEl=link.querySelector(".nav-label span:last-child") || link.querySelector("span");
        el("pageTitle").textContent=name==="overview"?"Xin chào, Ba/Mẹ!":(titleEl?titleEl.textContent:link.textContent);
      }
    }
    for(const panel of document.querySelectorAll("[data-page]")){
      const pName=panel.dataset.page;
      const showRemoteInSettings=(name==="profile" && pName==="remote" && !el("controls").hidden);
      panel.hidden=(pName!==name && !showRemoteInSettings);
    }
    if(name==="schedule") applyScheduleSubtab();
    el("empty").hidden=!el("controls").hidden || ["profile","security","settings"].includes(name);
    if(name==="profile"){
      if(raw==="security"){
        el("security").open=true;
        el("pair").open=false;
      }else{
        el("pair").open=!devices?.length || raw==="profile";
      }
    }
    if(name==="requests" && path && !el("controls").hidden && !isTypingInRequests()){
      inbox(currentInboxPage, {silent:true});
    }
    if(name==="schedule" && path && !el("controls").hidden && !document.body.hasAttribute("aria-busy")){
      fetchTodayQuota({force:true}).then(info=>{if(info){renderLiveKpis(current());renderDay();}}).catch(()=>{});
      loadDetectedApps({silent:true}).catch(()=>{});
    }
    if(name==="reports" && path && !el("controls").hidden && !activeReportMode){
      loadActivityReport("day", {silent:true});
    }
  }
  window.addEventListener("hashchange",()=>{page();window.scrollTo(0,0);});
  function signedOut(){
    clearTimers();
    closeEvidenceModal();
    awaitingPolicyVersion = null;
    lastDailyReport = null;
    todayQuotaInfo = quotaDraft = null; quotaFetchedAt = 0; ++quotaFetchSequence; path = null;
    detectedAppsCache = [];
    activeReportMode = null;
    requestDraftNotes.clear();
    reviewingIds.clear();
    el("family").hidden=el("account").hidden=true;
    el("welcome").hidden=el("login").hidden=false;
    el("otpQr").removeAttribute("src");
    el("verifyOtp").hidden=true;
    el("context").textContent="Không chụp màn hình · Không giám sát lén";
    el("policySync").hidden=true;
    if(el("heroCommandBox")) el("heroCommandBox").hidden=true;
    if(el("deviceChips")) el("deviceChips").hidden=true;
    updatePendingBadges(0);
    for(const id of ["confirmPass","disableCode","enrollOtp","childName","age","task"])el(id).value="";
    el("erasures").replaceChildren();
    csrf=endpoint=policy=parentId=parentUsername=null;
    devices=[];
  }
  function security(enabled){
    el("makeQr").hidden=enabled;
    el("disableBox").hidden=!enabled;
    el("otpStatus").textContent=enabled
      ?"Đã bật xác thực hai bước cho tài khoản phụ huynh."
      :"Chưa bật xác thực hai bước. Bạn có thể bật để tăng cường bảo mật khi đăng nhập.";
  }
  function chart(days, targetId="weekChart"){
    const host=el(targetId);
    if(!host)return;
    host.replaceChildren();
    if(!days || !days.length){
      const empty=document.createElement("div");
      empty.className="empty-box";
      empty.textContent="Chưa có dữ liệu hoạt động trong khoảng thời gian này.";
      host.append(empty);
      return;
    }
    const max=Math.max(1,...days.map(d=>d.total_duration_sec));
    host.className="chart-wrap";
    for(const d of days){
      const col=document.createElement("div"),value=document.createElement("div"),bar=document.createElement("div"),date=document.createElement("div");
      col.className="bar-col"; value.className="bar-val"; date.className="bar-day";
      value.textContent=d.total_duration_sec?duration(d.total_duration_sec):"0";
      const dt=new Date(d.date+"T00:00:00Z");
      const isWeekend=[0,6].includes(dt.getUTCDay());
      bar.className="bar-rect"+(d.total_duration_sec?" has-data"+(isWeekend?" weekend":""):"");
      bar.style.height=Math.round(90*d.total_duration_sec/max)+"px";
      date.textContent=d.date.slice(5).split("-").reverse().join("/");
      col.append(value,bar,date);host.append(col);
    }
  }
  function renderPolicySync(d){
    const pill=el("policySync");
    if(!pill)return;
    if(!d || !policy){pill.hidden=true;return;}
    pill.hidden=false;
    const serverVer=policy.version;
    const appliedVer=d.applied_policy_version;
    const synced=appliedVer!=null && appliedVer>=serverVer;
    pill.classList.toggle("is-synced",synced);
    pill.classList.toggle("is-pending",!synced);
    if(synced){
      const msText=d.policy_apply_ms!=null?" ("+d.policy_apply_ms+" ms)":"";
      pill.textContent="Đã đồng bộ v"+appliedVer;
      pill.title="Máy con đã áp dụng quy định v"+appliedVer+msText;
    }else{
      pill.textContent="Đang gửi v"+serverVer+"...";
      pill.title="Đang gửi quy định v"+serverVer+" tới máy con"+(appliedVer?" (hiện ở v"+appliedVer+")":"");
    }
  }
  function renderTodayQuotaSection(d){
    const dateLbl=el("todayDateLabel");
    if(dateLbl) dateLbl.textContent="Hôm nay · "+formatTodayDateVi()+(todayQuotaInfo?" · "+todayQuotaInfo.timezone:"");
    const baseMin=getTodayBaseQuotaMinutes();
    const todayInput=el("todayQuota");
    if(todayInput && !quotaDraft && document.activeElement!==todayInput){
      todayInput.value=baseMin==null?"":String(baseMin);
      if(baseMin!=null) syncPresetChips(baseMin);
    }
    const clearBtn=el("clearTodayQuota");
    if(clearBtn) clearBtn.hidden=!todayQuotaInfo?.is_override;
    const summary=el("todayUsageSummary");
    if(!summary)return;
    summary.replaceChildren();
    const chips=[];
    if(todayQuotaInfo) chips.push("Mặc định: "+formatDuration(todayQuotaInfo.default_minutes*60));
    if(baseMin!=null) chips.push("Hạn mức hôm nay: "+formatDuration(baseMin*60)+(todayQuotaInfo?.is_override?" (riêng hôm nay)":" (mặc định)"));
    const usage=quotaTelemetry(d);
    if(usage?.used!=null){
      chips.push("Đã dùng: "+formatDuration(usage.used));
      if(usage.bonus!=null && usage.bonus>0) chips.push("Thưởng hôm nay: +"+formatDuration(usage.bonus));
      if(baseMin!=null && usage.bonus!=null){
        const remainSec=Math.max(0,baseMin*60+usage.bonus-usage.used);
        chips.push("Còn lại: ~"+formatDuration(remainSec));
      }else{
        chips.push("Còn lại: Chờ đồng bộ");
      }
    }else if(lastDailyReport){
      chips.push("Hoạt động đã đồng bộ: "+formatDuration(lastDailyReport.total_duration_sec));
    }else{
      chips.push("Chờ thiết bị gửi thời gian sử dụng");
    }
    for(const text of chips){
      const span=document.createElement("span");
      span.className="meta-chip";
      span.textContent=text;
      summary.append(span);
    }
  }
  function syncPresetChips(val){
    const num=Number(val);
    document.querySelectorAll("#todayPresets .preset-chip").forEach(btn=>{
      btn.classList.toggle("active", Number(btn.dataset.min)===num);
    });
  }
  function renderOverviewApps(daily){
    const host=el("overviewAppsList");
    if(!host)return;
    host.replaceChildren();
    const apps=daily?.top_apps||[];
    if(!apps.length){
      host.append(createEmptyBox("Chưa ghi nhận ứng dụng nào hôm nay. Dữ liệu sẽ tự động hiện khi con sử dụng máy.","other"));
      return;
    }
    const wrap=document.createElement("div");
    wrap.className="app-usage-list";
    const maxSec=Math.max(1,...apps.map(a=>a.duration_sec||a.count||0));
    apps.slice(0,5).forEach((item,idx)=>{
      const row=document.createElement("div");
      const top=document.createElement("div");
      top.className="app-row-top";
      const left=document.createElement("span");
      left.className="app-name-wrap";
      const friendly=item.display_name || friendlyAppName(item.subject);
      const name=document.createElement("span");
      name.textContent=friendly;
      left.append(createAppIcon(item.subject,false),name);

      const dur=document.createElement("span");
      dur.className="app-dur";
      dur.textContent=item.duration_sec>0?formatDuration(item.duration_sec):(item.count+" bản ghi");
      top.append(left,dur);

      const track=document.createElement("div");
      track.className="mini-track";
      const fill=document.createElement("div");
      fill.className="mini-fill c"+(idx%4);
      const val=item.duration_sec||item.count||0;
      fill.style.width=Math.max(4,Math.round((val/maxSec)*100))+"%";
      track.append(fill);
      row.append(top,track);
      wrap.append(row);
    });
    host.append(wrap);
  }
  function renderOverviewPending(items, totalPending){
    const titleEl=el("overviewReqTitle");
    const bodyEl=el("overviewReqBody");
    const childName=current()?.child||"con";
    if(titleEl) titleEl.textContent="Yêu cầu từ "+childName;
    if(!bodyEl)return;
    bodyEl.replaceChildren();
    const pending=(items||[]).filter(r=>r.status==="pending");
    const count=totalPending!=null?totalPending:pending.length;
    updatePendingBadges(count);
    if(!pending.length){
      bodyEl.append(createEmptyBox("Hiện không có yêu cầu nào đang chờ duyệt.","check"));
      return;
    }
    const r=pending[0];
    const p=document.createElement("p");
    p.className="ov-req-text";
    if(r.request_type==="extra_time"){
      p.textContent=childName+" muốn xin thêm "+(r.requested_minutes||15)+" phút"+scopeText(r)+(r.reason?" — "+r.reason:".");
    }else{
      const targetTxt=_resolveRequestTarget(r.target);
      p.textContent=childName+" báo trang/ứng dụng "+targetTxt+" bị chặn nhầm"+(r.reason?" — "+r.reason:".");
    }
    const acts=document.createElement("div");
    acts.className="ov-req-actions";
    const okBtn=document.createElement("button");
    okBtn.type="button";
    okBtn.className="approve";
    okBtn.textContent="Đồng ý";
    const noBtn=document.createElement("button");
    noBtn.type="button";
    noBtn.className="secondary-btn";
    noBtn.textContent="Từ chối";
    const decideQuick=async(decision)=>{
      if(reviewingIds.has(r.id))return;
      if(decision==="approve" && budgetScope(r) && !confirm("Tăng hạn mức hằng ngày nhóm "+budgetScope(r)+" thêm "+r.requested_minutes+" phút cho cả những ngày sau?"))return;
      reviewingIds.add(r.id);
      okBtn.disabled=noBtn.disabled=true;
      el("notice").classList.remove("error");
      el("notice").textContent="";
      try{
        await api("/requests/"+r.id+"/review","POST",{
          decision,
          review_note:"",
          granted_minutes:r.requested_minutes||15, confirm_daily_budget:!!budgetScope(r),
        });
        if(decision==="approve" && path){
          policy=await api(path+"/policy");
          syncPolicyForm();
        }
        el("notice").textContent=decision==="approve"
          ?"Đã đồng ý yêu cầu #"+r.id+" của "+childName+"."
          :"Đã từ chối yêu cầu #"+r.id+".";
        await refresh();
      }catch(err){
        el("notice").classList.add("error");
        el("notice").textContent=err.message;
        okBtn.disabled=noBtn.disabled=false;
      }finally{
        reviewingIds.delete(r.id);
      }
    };
    okBtn.onclick=()=>decideQuick("approve");
    noBtn.onclick=()=>decideQuick("reject");
    acts.append(okBtn,noBtn);
    bodyEl.append(p,acts);
    if(count>1){
      const more=document.createElement("a");
      more.href="#requests";
      more.className="ov-req-more";
      more.textContent="Xem tất cả "+count+" yêu cầu đang chờ →";
      bodyEl.append(more);
    }
  }
  function renderLiveKpis(d){
    if(!d || !policy)return;
    const baseMin=getTodayBaseQuotaMinutes();
    el("quota").textContent=baseMin!=null?formatDuration(baseMin*60):"—";
    const usedSub=el("usedSub");
    const usage=quotaTelemetry(d);
    let usedSec=0;
    let bonusSec=0;
    if(usage?.used!=null){
      usedSec=usage.used;
      bonusSec=usage.bonus ?? 0;
      el("used").textContent=formatDuration(usedSec);
      if(usedSub)usedSub.textContent=lastDailyReport
        ?"· Đồng bộ: "+formatDuration(lastDailyReport.total_duration_sec)
        :"· Cập nhật trực tiếp";
    }else{
      el("used").textContent="—";
      if(usedSub)usedSub.textContent=lastDailyReport
        ?"· Hoạt động đồng bộ: "+formatDuration(lastDailyReport.total_duration_sec)
        :"· Chờ đồng bộ thời gian";
    }
    const totalLimitSec=baseMin!=null?Math.max(0,baseMin*60+bonusSec):0;
    const pct=(usage?.used!=null && usage?.bonus!=null && totalLimitSec>0)?Math.min(100,Math.round((usedSec/totalLimitSec)*100)):0;
    const bar=el("heroProgressBar");
    if(bar)bar.style.width=pct+"%";
    const pctText=el("heroPctText");
    if(pctText)pctText.textContent=(usage?.used!=null && usage?.bonus!=null)?(pct+"%"):"—";
    const arc=el("heroDonutArc");
    if(arc)arc.setAttribute("stroke-dashoffset",String(245.04*(1-pct/100)));

    const bonusLine=el("bonusLine");
    if(bonusLine){
      if(baseMin==null || usage?.used==null || usage?.bonus==null){
        bonusLine.textContent="Chờ đồng bộ thời gian còn lại và thưởng";
      }else{
        const parts=[];
        const remainSec=Math.max(0,totalLimitSec-usedSec);
        parts.push(remainSec>0?"Còn "+formatDuration(remainSec)+" sử dụng":"Đã dùng hết hạn mức hôm nay");
        if(bonusSec>0)parts.push("+"+Math.floor(bonusSec/60)+" phút thưởng");
        bonusLine.textContent=parts.join(" · ");
      }
    }
    renderTodayQuotaSection(d);
  }
  function getTodayBaseQuotaMinutes(){
    if(todayQuotaInfo?.minutes!=null) return todayQuotaInfo.minutes;
    if(!policy?.content?.daily_quota_minutes)return null;
    const day=lastDailyReport?new Date(lastDailyReport.start_date+"T00:00:00Z").getUTCDay():new Date().getDay();
    return policy.content.daily_quota_minutes[[0,6].includes(day)?"weekend":"weekday"];
  }
  let manualSending=false;
  function renderManual(d){
    const btn=el("heroLock");
    if(!btn)return;
    const online=!!(d?.ws_connected ?? d?.connected);
    const busy=manualSending || d?.manual_pending;
    const known=typeof d?.manual_locked==="boolean";
    btn.disabled=!!busy || !known || !online || document.body.hasAttribute("aria-busy");
    btn.textContent=busy?"Đang chờ xác nhận…":!online?"Máy con ngoại tuyến":!known?"Chờ trạng thái khóa":d.manual_locked?"Mở khóa":"Khóa máy";
    btn.title="Chỉ đổi khóa thủ công. Lịch và giới hạn thời gian vẫn áp dụng.";
  }
  function deviceStatus(d){
    renderManual(d);
    const conn=el("connection");
    const wsLive=!!(d?.ws_connected ?? d?.connected);
    const active=!!(d?.agent_active ?? wsLive);
    conn.classList.toggle("is-online",wsLive);
    conn.classList.toggle("is-active",!wsLive && active);
    conn.classList.toggle("is-offline",!wsLive && !active);
    conn.textContent=wsLive
      ?"Trực tuyến"
      :active?"Đang hoạt động":"Ngoại tuyến";
    const childNameEl=el("activeChildName");
    if(childNameEl){
      childNameEl.textContent=d?(d.child+(d.age?" ("+d.age+" tuổi)":"")):"Chưa có thiết bị ghép đôi";
    }
    const lineEl=el("deviceLine");
    if(d){
      lineEl.textContent="Máy tính "+d.device+(d.last_seen?" · Cập nhật "+formatTime(d.last_seen):"");
      const details=["Máy "+d.device];
      if(d.last_seen)details.push("Đồng bộ lúc "+formatTime(d.last_seen));
      if(wsLive && d.ws_last_activity)details.push("Trực tiếp "+formatTime(d.ws_last_activity));
      if(d.applied_policy_version!=null)details.push("Quy định v"+d.applied_policy_version);
      lineEl.title=details.join(" · ");
    }else{
      lineEl.textContent="Thêm hồ sơ con và ghép máy trong mục Cài đặt.";
      lineEl.title="";
    }
    renderPolicySync(d);
    renderLiveKpis(d);
  }
  async function pollDevicesSilent(){
    if(!csrf)return;
    let received=false;
    try{
      const r=await fetch("/family/devices",{cache:"no-store"});
      if(r.status===401){signedOut();return;}
      if(!r.ok)return;
      const data=await r.json();
      const selectedId=current()?.device_id;
      if(!Array.isArray(data.items))return;
      devices=data.items;
      const updated=devices.find(x=>x.device_id===selectedId)||devices[0];
      if(updated){
        received=true;
        deviceStatus(updated);
        if(awaitingPolicyVersion!=null && updated.applied_policy_version!=null
           && updated.applied_policy_version>=awaitingPolicyVersion){
          const v=awaitingPolicyVersion;
          awaitingPolicyVersion=null;
          clearTimeout(fastPolicyTimer);
          const msText=updated.policy_apply_ms!=null?" ("+updated.policy_apply_ms+" ms)":"";
          el("notice").classList.remove("error");
          el("notice").textContent="Máy con đã áp dụng quy định v"+v+msText+".";
        }
      }
      // Cập nhật ngầm số yêu cầu chờ duyệt, danh sách yêu cầu và nhiệm vụ thưởng (không phá ô đang gõ)
      if(path && !el("controls").hidden){
        if(currentTabName()==="schedule") await loadDetectedApps({silent:true});
        const pendingRes=await fetch(path+"/requests?status_filter=pending&limit=5&page=1",{cache:"no-store"});
        if(pendingRes.ok){
          const pData=await pendingRes.json();
          renderOverviewPending(pData.items, pData.total);
        }
        if(currentTabName()==="requests" && !isTypingInRequests() && reviewingIds.size===0){
          await inbox(currentInboxPage, {silent:true});
          const active = document.activeElement;
          const typingTask = active && el("assign")?.contains(active) && active.tagName === "INPUT";
          if(!typingTask && endpoint){
            const rwRes = await fetch(endpoint, {cache:"no-store"});
            if(rwRes.ok){
              const rwData = await rwRes.json();
              renderRewardTasks(rwData.reward_tasks || []);
            }
          }
        }
      }
    }catch(_err){
      /* Keep the last report; an unknown lock state must not issue a command. */
    }finally{
      if(!received){
        const d=current();
        if(d){ d.manual_locked=null; d.manual_pending=false; }
        renderManual(d);
      }
    }
  }
  function scheduleFastPolicyPoll(version){
    awaitingPolicyVersion=version;
    fastPolicyTries=0;
    clearTimeout(fastPolicyTimer);
    const tick=async()=>{
      if(!csrf || awaitingPolicyVersion!==version)return;
      fastPolicyTries+=1;
      await pollDevicesSilent();
      if(awaitingPolicyVersion===version && fastPolicyTries<20){
        fastPolicyTimer=setTimeout(tick,1000);
      }
    };
    fastPolicyTimer=setTimeout(tick,600);
  }
  async function commandStatus(id){
    clearTimeout(commandPoll);
    const r=await api("/family/commands/"+id);
    if(id!==commandId)return;
    if(r.status==="acked")void pollDevicesSilent();
    const states={pending:"Đang chờ máy con kết nối lại",delivered:"Đã gửi, đang chờ máy con thực hiện",acked:"Máy con đã thực hiện thành công",expired:"Lệnh đã hết hạn",nacked:"Máy con không thể thực hiện lệnh này",exhausted:"Đã hết số lần gửi lại"};
    let timing="";
    if(r.ack_ms!=null){
      timing=" · "+r.ack_ms+" ms";
      if(r.delivery_ms!=null && r.exec_ms!=null){
        timing+=" (gửi "+r.delivery_ms+" ms · thực thi "+r.exec_ms+" ms)";
      }
    }
    const msg="Lệnh #"+id+" · "+(states[r.status]||r.status)+timing;
    el("commandState").textContent=msg;
    const hBox=el("heroCommandBox"), hTxt=el("heroCommandText");
    if(hBox && hTxt){ hTxt.textContent=msg; hBox.hidden=false; }
    el("checkCommand").hidden=!["pending","delivered"].includes(r.status);
    if(!el("checkCommand").hidden && csrf){
      commandPollCount+=1;
      const delay=commandPollCount<=10?1000:3000;
      commandPoll=setTimeout(()=>{
        if(id===commandId)commandStatus(id).catch(()=>{el("commandState").textContent="Chưa kiểm tra được trạng thái lệnh #"+id;});
      },delay);
    }
  }
  const rewardStatusMeta = {
    pending:{text:"Chờ con hoàn thành", cls:"pill-warn"},
    submitted:{text:"Con đã báo xong · Chờ duyệt", cls:"pill-warn"},
    approved:{text:"Đã duyệt · Đang gửi phút thưởng", cls:"pill-open"},
    acked:{text:"Đã cộng phút thưởng", cls:"pill-open"},
    failed:{text:"Chưa xác nhận được thưởng", cls:"pill-rejected"},
  };
  let csrf, devices, policy, path, endpoint;
  async function api(url, method="GET", body) {
    const headers = {"Content-Type":"application/json"};
    if (csrf && method !== "GET") headers["X-CSRF-Token"] = csrf;
    if(method==="DELETE")headers["Idempotency-Key"]=crypto.randomUUID();
    const r = await fetch(url, {method,headers,body:JSON.stringify(body),cache:"no-store"});
    let data = {};
    try { data = await r.json(); } catch(_e) { data = {}; }
    if (!r.ok) {
      if (r.status===401) signedOut();
      const err=Error(typeof data.detail==="string" ? data.detail : "Không thể hoàn tất thao tác. Vui lòng kiểm tra lại dữ liệu hoặc thử lại.");
      err.status=r.status;
      throw err;
    }
    return data;
  }
  function action(fn) {
    return async event => {
      event.preventDefault();
      if (document.body.hasAttribute("aria-busy")) return;
      document.body.setAttribute("aria-busy","true");
      document.querySelectorAll("button,select").forEach(x=>x.disabled=true);
      el("notice").classList.remove("error");el("notice").textContent="";
      try { await fn(event); } catch(e) { el("notice").classList.add("error");el("notice").textContent=e.message; }
      finally {
        document.body.removeAttribute("aria-busy");
        document.querySelectorAll("button,select").forEach(x=>x.disabled=false);
        renderManual(current());
      }
    };
  }
  function renderRewardTasks(reward_tasks){
    const host = el("tasks");
    if(!host) return;
    host.replaceChildren();
    if(!reward_tasks || !reward_tasks.length){
      const empty=document.createElement("div");
      empty.className="empty-box";
      empty.textContent="Chưa có nhiệm vụ thưởng giờ nào cho thiết bị này.";
      host.append(empty);
      return;
    }
    for(const t of reward_tasks) {
      const row=document.createElement("div");
      row.className="task-card";
      const info=document.createElement("div");
      const title=document.createElement("strong");
      title.textContent=t.title+" (+"+t.reward_min+" phút)";
      const st=rewardStatusMeta[t.status]||{text:t.status,cls:"pill-closed"};
      const pill=document.createElement("span");
      pill.className="pill-status "+st.cls;
      pill.textContent=st.text;
      info.append(title," ",pill);
      const stamps=[["Giao",t.created_at],["Hoàn thành",t.completed_at],["Duyệt",t.approved_at]]
        .filter(([,ts])=>ts).map(([label,ts])=>label+": "+formatDateTime(ts));
      if(stamps.length){const meta=document.createElement("div");meta.className="req-meta";meta.textContent=stamps.join(" · ");info.append(meta);}
      const evList = Array.isArray(t.evidences) && t.evidences.length ? t.evidences : (t.evidence ? [t.evidence] : []);
      if(evList.length && endpoint){
        for(const ev of evList){
          const evRow=document.createElement("div");
          evRow.className="task-evidence";
          const label=document.createElement("span");
          label.textContent="📎 "+ev.filename+" ("+formatBytes(ev.size_bytes)+")";
          evRow.append(label);
          const evBase=endpoint+"/"+encodeURIComponent(t.id)+"/evidence";
          const evQs=ev.id ? ("?evidence_id="+encodeURIComponent(ev.id)) : "";
          const evUrl=evBase+evQs;
          const dlUrl=evBase+(evQs ? evQs+"&download=1" : "?download=1");
          if(ev.content_type && ev.content_type.startsWith("image/")){
            const viewBtn=document.createElement("button");
            viewBtn.type="button";
            viewBtn.className="secondary-btn";
            viewBtn.textContent="Xem ảnh";
            viewBtn.onclick=action(async()=>{
              const res=await fetch(evUrl,{cache:"no-store"});
              if(!res.ok) throw Error("Không tải được ảnh minh chứng.");
              const blob=await res.blob();
              closeEvidenceModal();
              activeEvidenceBlobUrl=URL.createObjectURL(blob);
              const img=document.createElement("img");
              img.src=activeEvidenceBlobUrl;
              img.alt=ev.filename;
              const cap=document.createElement("p");
              cap.className="helper-text";
              cap.textContent=ev.filename+" · "+formatBytes(ev.size_bytes);
              el("evidenceModalBody").append(cap, img);
              el("evidenceModal").hidden=false;
            });
            evRow.append(viewBtn);
          }
          const dlBtn=document.createElement("button");
          dlBtn.type="button";
          dlBtn.className="secondary-btn";
          dlBtn.textContent="Tải xuống";
          dlBtn.onclick=action(async()=>{
            const res=await fetch(dlUrl,{cache:"no-store"});
            if(!res.ok) throw Error("Không tải được tệp minh chứng.");
            const blob=await res.blob();
            const url=URL.createObjectURL(blob);
            const a=document.createElement("a");
            a.href=url;
            a.download=ev.filename||"minh-chung";
            document.body.append(a);
            a.click();
            a.remove();
            setTimeout(()=>URL.revokeObjectURL(url), 1000);
          });
          evRow.append(dlBtn);
          info.append(evRow);
        }
      }
      row.append(info);
      if(t.status==="submitted") {
        const actions=document.createElement("div");
        actions.className="task-actions";
        const btn=document.createElement("button");
        btn.type="button";
        btn.className="approve";
        btn.textContent="Duyệt thưởng";
        btn.onclick=action(async()=>{await api(endpoint+"/"+t.id+"/approve","POST",{});await refresh();});
        const rejBtn=document.createElement("button");
        rejBtn.type="button";
        rejBtn.className="reject";
        rejBtn.textContent="Từ chối";
        rejBtn.onclick=action(async()=>{
          if(!confirm("Từ chối báo cáo hoàn thành này để con làm lại?")) return;
          await api(endpoint+"/"+t.id+"/reject","POST",{});
          el("notice").textContent="Đã từ chối nhiệm vụ để con có thể gửi lại.";
          await refresh();
        });
        actions.append(btn, rejBtn);
        row.append(actions);
      }
      host.append(row);
    }
  }
  async function refresh() {
    if (!endpoint) return;
    await fetchTodayQuota({force:true});
    const {reward_tasks,snapshot}=await api(endpoint);
    const [daily,weekly,pendingData]=await Promise.all([
      api(path+"/reports?timezone="+encodeURIComponent(displayTimezone())+"&period=day"),
      api(path+"/reports?timezone="+encodeURIComponent(displayTimezone())+"&period=week"),
      api(path+"/requests?status_filter=pending&limit=5&page=1"),
    ]);
    lastDailyReport=daily;
    renderOverviewApps(daily);
    renderOverviewPending(pendingData.items, pendingData.total);
    el("context").textContent="Không chụp màn hình · Luật v"+policy.version;
    renderLiveKpis(current());
    renderPolicySync(current());
    chart(weekly.daily_breakdown, "weekChart");
    const u=snapshot?.usage;
    el("usage").textContent=snapshot && snapshot.version===policy.version
      ? "Thời gian theo nhóm ngày "+u.day+" · Học tập: "+(u.study!=null?formatDuration(u.study):"—")+" · Trò chơi: "+(u.game!=null?formatDuration(u.game):"—")+" · Cập nhật "+formatDateTime(snapshot.observed_at)
      : policy.content.app_budgets?.length?"Đang chờ máy con gửi thời gian sử dụng theo nhóm ứng dụng."
      :"Chưa thiết lập ngân sách riêng cho nhóm ứng dụng.";
    renderRewardTasks(reward_tasks);
  }
  const groups=["study","game"];
  function syncPolicyForm(){
    if(!policy || !policy.content) return;
    const c=policy.content;
    for(const k of ["weekday","weekend"]) el(k).value=c.daily_quota_minutes[k];
    el("grace").value=c.grace_period_sec;
    slots=c.schedule.map(day=>day.slice());
    renderDay();
    for(const [field,act] of ruleFields)
      el(field).value=(c.app_rules||[]).filter(r=>(r.action??"block")===act).map(selector).join(", ");
    for(const k of ["whitelist","blacklist"]) el(k).value=(c.dns_rules?.[k]||[]).map(r=>r.domain).join(", ");
    if(el("safeSearchToggle")) el("safeSearchToggle").checked = c.dns_rules?.safesearch !== false;
    for(const key of groups) {
      const g=policy.content.app_budgets?.find(x=>x.group_id===key);
      el(key).value=g?.apps.map(a=>a.sha256 || a.process_name).join(", ") ?? "";
      el(key+"Min").value=g?.limit_minutes ?? "";
    }
  }
  async function loadDevice() {
    el("controls").hidden=true;
    el("usage").textContent="";
    endpoint=null;
    activeReportMode=null;
    currentInboxPage=1;
    requestDraftNotes.clear();
    const d=devices[el("devices").selectedIndex];
    clearTimeout(commandPoll);
    commandId=null;
    el("commandState").textContent="";
    if(el("heroCommandBox")) el("heroCommandBox").hidden=true;
    el("checkCommand").hidden=true;
    el("revokeBox").hidden=!d;
    el("context").textContent="Không chụp màn hình · Không giám sát lén";
    deviceStatus(d);
    page();
    if (!d) {el("notice").textContent="Chưa có thiết bị nào được ghép.";return;}
    el("report").textContent="";
    el("report").hidden=true;
    el("reportView").replaceChildren();
    el("reportStatus").textContent="";
    el("chart").replaceChildren();
    el("requests").replaceChildren();
    el("progress").hidden=true;
    path="/children/"+d.child_id;
    policy=await api(path+"/policy");
    todayQuotaInfo = await api(path+"/quota-today");
    quotaFetchedAt = Date.now();
    quotaDraft = null;
    endpoint=path+"/devices/"+d.device_id+"/rewards";
    el("day").selectedIndex=getTodayWeekdayIndex();
    syncPolicyForm();
    el("task").value="";
    await refresh();
    loadDetectedApps({silent:true}).catch(()=>{});
    el("controls").hidden=false;
    page();
  }
  let parentId, parentUsername, slots;
  const current=()=>devices?.[el("devices").selectedIndex];
  const ruleFields=[["blockedApps","block"],["allowedApps","allow"]];
  const selector=a=>a.sha256 || a.process_name;
  const list=id=>[...new Set(el(id).value.split(",").map(s=>s.trim()).filter(Boolean))];
  function renderDeviceChips(){
    const chips=el("deviceChips");
    const picker=el("devicePickerWrap");
    if(picker) picker.hidden=true;
    if(!chips)return;
    chips.replaceChildren();
    if(!devices || devices.length<=1){
      chips.hidden=true;
      return;
    }
    chips.hidden=false;
    const selectedIdx=el("devices").selectedIndex;
    devices.forEach((d,idx)=>{
      const btn=document.createElement("button");
      btn.type="button";
      btn.className="device-chip"+(idx===selectedIdx?" active":"");
      btn.textContent=d.child+" · "+d.device;
      btn.onclick=action(async()=>{
        el("devices").selectedIndex=idx;
        renderDeviceChips();
        await loadDevice();
      });
      chips.append(btn);
    });
  }
  async function scan() {
    const previous=devices?.[el("devices").selectedIndex]?.device_id;
    el("controls").hidden=true;
    el("devices").replaceChildren();
    el("profiles").replaceChildren();
    const data=await api("/family/devices");
    devices=data.items;
    el("profiles").replaceChildren(...data.children.map(c=>new Option(c.name+" (Hồ sơ #"+c.id+")",c.id)));
    el("devices").replaceChildren(...devices.map(d=>new Option(d.child+" · "+d.device+" (#"+d.device_id+")",d.device_id)));
    if(devices.some(d=>d.device_id===previous))el("devices").value=previous;
    renderDeviceChips();
    if(!devices.length && location.hash!=="#security")location.hash="profile";
    el("pair").open=!devices.length;
    el("pairCode").textContent="";
    await loadDevice();
  }
  el("createChild").onsubmit=action(async()=>{
    const child=await api("/parents/"+parentId+"/children","POST",{display_name:el("childName").value.trim(),age:el("age").value?Number(el("age").value):null});
    el("childName").value=el("age").value="";
    await scan();
    el("profiles").value=child.id;
    el("pair").open=true;
  });
  el("code").onclick=action(async()=>{
    if(!el("profiles").value)throw Error("Hãy thêm hồ sơ con trước khi tạo mã ghép máy.");
    if(!confirm("Tôi là phụ huynh và đồng ý ghép máy này cho hồ sơ đã chọn."))return;
    const data=await api("/enrollment-codes","POST",{child_id:Number(el("profiles").value)});
    el("pairCode").textContent="Mã ghép máy: "+data.enrollment_code+" · Hết hạn lúc "+formatTime(data.expires_at);
  });
  el("profiles").onchange=()=>el("pairCode").textContent="";
  el("rescan").onclick=action(scan);
  async function showErasures() {
    const data=await api("/family/profile-erasures");
    el("erasures").replaceChildren();
    if (!data.items.length) {
      const item=document.createElement("li");
      item.textContent="Chưa có yêu cầu xóa hồ sơ nào.";
      el("erasures").append(item);
    }
    for (const job of data.items) {
      const item=document.createElement("li");
      item.textContent=job.id+" · "+(job.status==="complete" ? "Đã xóa hoàn tất trên máy chủ và thiết bị"
        : "Đã xóa trên máy chủ · Đang chờ "+job.pending_devices+" máy hoàn tất xóa dữ liệu");
      el("erasures").append(item);
    }
  }
  el("checkErasure").onclick=action(showErasures);
  el("deleteProfile").onclick=action(async()=>{
    const profile=el("profiles").selectedOptions[0];
    if(!profile)throw Error("Hãy chọn hồ sơ cần xóa.");
    if(prompt("Xóa vĩnh viễn hồ sơ "+profile.textContent+" và dữ liệu trên các máy đã ghép. Sau khi xóa cần ghép lại mới dùng được. Gõ XÓA để xác nhận.")!=="XÓA")return;
    const job=await api("/children/"+profile.value+"/profile","DELETE");
    await scan();
    await showErasures();
    el("erasures").closest("details").open=true;
    el("notice").textContent="Đã xóa hồ sơ trên máy chủ · Mã theo dõi: "+job.id;
  });
  el("revoke").onclick=action(async()=>{
    const device=current();
    if(!confirm("Thu hồi quyền quản lý của máy "+device.device+" (#"+device.device_id+")?"))return;
    const result=await api("/devices/"+device.device_id+"/revoke","POST",{});
    await scan();
    el("notice").textContent=result.message;
  });
  async function sendRemoteCmd(cmd, label){
    if(!confirm("Xác nhận thực hiện '"+label+"' trên máy "+current().device+"?"))return;
    const r=await api("/devices/"+current().device_id+"/commands","POST",{command_type:cmd});
    commandId=r.id;
    commandPollCount=0;
    const msg="Đang gửi lệnh #"+r.id+" tới máy con...";
    el("commandState").textContent=msg;
    if(el("heroCommandBox") && el("heroCommandText")){
      el("heroCommandText").textContent=msg;
      el("heroCommandBox").hidden=false;
    }
    el("checkCommand").hidden=false;
    await commandStatus(r.id);
  }
  for(const cmd of ["lock","unlock","add_time"]) el(cmd).onclick=action(()=>sendRemoteCmd(cmd, el(cmd).textContent));
  if(el("heroAddTime")) el("heroAddTime").onclick=action(()=>sendRemoteCmd("add_time", "+ 15 phút"));
  if(el("heroLock")) el("heroLock").onclick=action(async()=>{
    const d=current();
    if(manualSending || d?.manual_pending || !(d?.ws_connected ?? d?.connected) || typeof d.manual_locked!=="boolean")return;
    manualSending=true;
    renderManual(d);
    try{
      await sendRemoteCmd(d.manual_locked?"unlock":"lock",d.manual_locked?"Mở khóa":"Khóa máy");
    }finally{
      d.manual_locked=null;
      manualSending=false;
      await pollDevicesSilent();
    }
  });

  // Nút chọn nhanh hạn mức hôm nay (chỉ điền vào #todayQuota, không tự ghi weekday/weekend)
  document.querySelectorAll("#todayPresets .preset-chip").forEach(chip=>{
    chip.onclick=()=>{
      const inp=el("todayQuota");
      if(inp){
        inp.value=chip.dataset.min;
        syncPresetChips(chip.dataset.min);
      }
    };
  });
  if(el("todayQuota")) el("todayQuota").addEventListener("input", e=>syncPresetChips(e.target.value));

  // Sub-tabs cho Thời gian & App
  document.querySelectorAll("#scheduleSubTabs .subtab-btn").forEach(btn=>{
    btn.onclick=()=>{
      activeScheduleSubtab=btn.dataset.subtab;
      applyScheduleSubtab();
    };
  });

  // UX-05: Lịch theo từng ngày (mặc định hôm nay, lưu riêng ngày đang chọn)
  el("day").replaceChildren(...DAY_NAMES.map(s=>new Option(s)));
  el("day").selectedIndex=getTodayWeekdayIndex();
  function updateScheduleSummary(day){
    const pill=el("scheduleSummaryPill");
    if(!pill)return;
    const openIdx=[];
    for(let i=0;i<day.length;i++) if(day[i]) openIdx.push(i);
    if(openIdx.length===48) pill.textContent="Đang cho phép: Cả ngày (00:00–24:00)";
    else if(!openIdx.length) pill.textContent="Đang cho phép: Đóng cả ngày";
    else pill.textContent="Đang cho phép: "+summarizeSlotRanges(openIdx);
  }
  function renderDay(){
    const idx=el("day").selectedIndex;
    const day=slots[idx];
    updateScheduleSummary(day);
    const hint=el("scheduleDayHint");
    if(hint){
      const isToday=idx===getTodayWeekdayIndex();
      hint.textContent="Chỉnh chi tiết từng khung 30 phút cho "+DAY_NAMES[idx]+(isToday?" (Hôm nay)":"");
    }
    el("schedule").replaceChildren(...day.map((v,i)=>{
      const label=document.createElement("label"), box=document.createElement("input");
      box.type="checkbox";box.checked=!!v;
      box.onchange=()=>{day[i]=Number(box.checked);updateScheduleSummary(day);};
      label.append(box," "+String(Math.floor(i/2)).padStart(2,"0")+(i%2?":30":":00"));
      return label;
    }));
  }
  el("day").onchange=renderDay;
  el("dayOpenSchool").onclick=()=>{
    const idx=el("day").selectedIndex;
    slots[idx]=Array.from({length:48},(_,i)=>(i>=12 && i<=43)?1:0);
    renderDay();
  };
  el("dayOpenAll").onclick=()=>{
    slots[el("day").selectedIndex]=Array(48).fill(1);
    renderDay();
  };
  el("dayCloseAll").onclick=()=>{
    slots[el("day").selectedIndex]=Array(48).fill(0);
    renderDay();
  };

  // FEAT-01: Friendly Detected Apps Picker (no manual SHA-256 required)
  function _appTokenFor(app){
    return app.sha256 ? app.sha256.toLowerCase() : app.process_name.toLowerCase();
  }
  function _appIdentityNames(app){
    return new Set([app.process_name, ...(app.aliases||[]), ...(app.detected_filenames||[])]
      .filter(Boolean).map(x=>String(x).toLowerCase()));
  }
  function _ruleBelongsToApp(rule, app){
    // The filename on a hash rule is descriptive; never erase a different hash.
    if(rule.sha256) return !!app.sha256 && rule.sha256.toLowerCase()===app.sha256.toLowerCase();
    return _appIdentityNames(app).has(String(rule.process_name||"").toLowerCase());
  }
  function _effectiveAppAction(app){
    const rules=policy?.content?.app_rules||[];
    const hashRule=app.sha256 && rules.find(r=>r.sha256?.toLowerCase()===app.sha256.toLowerCase());
    if(hashRule) return hashRule.action??"block";
    const nameRules=rules.filter(r=>!r.sha256 && _ruleBelongsToApp(r,app));
    return nameRules.some(r=>(r.action??"block")==="block")?"block":nameRules.length?"allow":"none";
  }
  const changingApps=new Set();
  async function _setAppListMembership(app, targetAction){
    const token=_appTokenFor(app), selectedPath=path;
    if(!selectedPath || changingApps.has(token)) return;
    changingApps.add(token);
    try{
      const fresh=await api(selectedPath+"/policy");
      if(path!==selectedPath) return;
      const app_rules=(fresh.content.app_rules||[]).filter(r=>!_ruleBelongsToApp(r,app));
      if(targetAction!=="none"){
        const identity=app.sha256?{sha256:app.sha256}:{};
        if(app.process_name) identity.process_name=app.process_name;
        app_rules.push({...identity,action:targetAction,rule_id:crypto.randomUUID(),set_by:"parent"});
      }
      const saved=await api(selectedPath+"/policy","PUT",{
        expected_version:fresh.version,content:{...fresh.content,app_rules},
      });
      if(path!==selectedPath) return;
      policy=saved;
      for(const [field,act] of ruleFields)
        el(field).value=(saved.content.app_rules||[]).filter(r=>(r.action??"block")===act).map(selector).join(", ");
      el("notice").textContent="Đã lưu quy định ứng dụng v"+saved.version+". Đang chờ máy con áp dụng...";
      scheduleFastPolicyPoll(saved.version);
      await loadDetectedApps();
    }catch(err){
      if(err.status===409 && path===selectedPath){
        policy=await api(selectedPath+"/policy");
        renderDetectedApps();
      }
      throw err;
    }finally{
      changingApps.delete(token);
      renderDetectedApps();
    }
  }
  function _detectedLabel(app){
    return friendlyAppName(app?.process_name, app?.display_name);
  }
  function _addAppToBudget(app, groupId){
    const token = _appTokenFor(app);
    const otherId = groupId === "study" ? "game" : "study";
    el(otherId).value = list(otherId).filter(x => x.toLowerCase() !== token && x.toLowerCase() !== app.process_name.toLowerCase()).join(", ");
    const cur = list(groupId).filter(x => x.toLowerCase() !== token && x.toLowerCase() !== app.process_name.toLowerCase());
    cur.push(token);
    el(groupId).value = cur.join(", ");
    renderDetectedApps();
    el("notice").classList.remove("error");
    el("notice").textContent = "Đã thêm "+_detectedLabel(app)+" vào nhóm "+(groupId==="study"?"Học tập":"Trò chơi")+". Hãy bấm 'Lưu ngân sách nhóm' để áp dụng.";
  }
  function renderBudgetNames(id){
    const box=el(id+"Names");
    if(!box)return;
    box.textContent=list(id).map(x=>{
      const app=detectedAppsCache.find(a=>_appTokenFor(a)===x.toLowerCase());
      return app?_detectedLabel(app):(/^[a-f0-9]{64}$/i.test(x)?"Mã SHA-256 "+x.slice(0,8)+"…":friendlyAppName(x));
    }).join(" · ");
  }
  for(const id of ["game","study"])el(id)?.addEventListener("input",()=>renderBudgetNames(id));
  function _resolveRequestTarget(target){
    if(!target) return "";
    const low=String(target).trim().toLowerCase();
    const match=detectedAppsCache.find(a=>
      (a.process_name||"").toLowerCase()===low
      || (Array.isArray(a.aliases) && a.aliases.some(al=>String(al).toLowerCase()===low))
    );
    if(match){
      const label=_detectedLabel(match);
      if(match.process_name.toLowerCase()!==low && match.sha256){
        return label+" (tên file phát hiện: "+target+" · Phát hiện đổi tên)";
      }
      return label;
    }
    return /\.exe$/i.test(target) ? friendlyAppName(target) : target;
  }
  function _appendDetectedAppRows(host, items){
    for(const app of items){
      const token = _appTokenFor(app);
      const pname = app.process_name.toLowerCase();
      const aliasLows = Array.isArray(app.aliases) ? app.aliases.map(x=>String(x).toLowerCase()) : [];
      const effectiveAction = _effectiveAppAction(app);
      const isBlocked = effectiveAction === "block";
      const isAllowed = effectiveAction === "allow";
      const row = document.createElement("div");
      row.className = "detected-app-row";
      const info = document.createElement("div");
      info.className = "detected-app-info";
      const name = document.createElement("span");
      name.className = "detected-app-name";
      name.textContent = _detectedLabel(app);
      const allFiles = Array.isArray(app.detected_filenames) && app.detected_filenames.length ? app.detected_filenames.join(", ") : app.process_name;
      info.title = allFiles + (app.sha256 ? " · SHA-256: " + app.sha256 : "");
      const meta = document.createElement("div");
      meta.className = "detected-app-meta";
      const proc = document.createElement("span");
      const group=["game","study"].find(id=>list(id).some(x=>[token,pname,...aliasLows].includes(x.toLowerCase())));
      proc.textContent = (group==="game"?"Trò chơi":group==="study"?"Học tập":"Chưa phân nhóm") + (app.last_seen_at ? " · " + formatTime(app.last_seen_at) : "");
      const hashBadge = document.createElement("span");
      if(app.rename_detected && app.sha256){
        hashBadge.className = "hash-badge is-renamed";
        hashBadge.textContent = "Phát hiện đổi tên · SHA-256 trùng khớp";
      }else{
        hashBadge.className = "hash-badge" + (app.sha256 ? "" : " is-pending");
        hashBadge.textContent = app.sha256 ? "Có SHA-256" : "Chưa có mã băm";
      }
      meta.append(proc, hashBadge);
      info.append(name, meta);
      if(app.rename_detected && Array.isArray(app.aliases) && app.aliases.length){
        const sub = document.createElement("div");
        sub.className = "rename-subline";
        sub.textContent = "Tên file phát hiện: " + app.aliases.join(", ");
        info.append(sub);
      }

      const acts = document.createElement("div");
      acts.className = "detected-app-actions";
      const allowBtn = document.createElement("button");
      allowBtn.type = "button";
      allowBtn.className = isAllowed ? "approve" : "secondary-btn";
      allowBtn.textContent = isAllowed ? "Đang cho phép" : "Cho phép";
      allowBtn.disabled = changingApps.has(token);
      allowBtn.onclick = action(() => _setAppListMembership(app, isAllowed ? "none" : "allow"));

      const blockBtn = document.createElement("button");
      blockBtn.type = "button";
      blockBtn.className = isBlocked ? "reject" : "danger-outline";
      blockBtn.textContent = isBlocked ? "Đang chặn" : "Chặn";
      blockBtn.disabled = changingApps.has(token);
      blockBtn.onclick = action(() => _setAppListMembership(app, isBlocked ? "none" : "block"));

      const gameBtn = document.createElement("button");
      gameBtn.type = "button";
      gameBtn.className = "secondary-btn";
      gameBtn.textContent = "+ Trò chơi";
      gameBtn.onclick = () => _addAppToBudget(app, "game");

      const studyBtn = document.createElement("button");
      studyBtn.type = "button";
      studyBtn.className = "secondary-btn";
      studyBtn.textContent = "+ Học tập";
      studyBtn.onclick = () => _addAppToBudget(app, "study");

      acts.append(allowBtn, blockBtn, gameBtn, studyBtn);
      row.append(info, acts);
      host.append(row);
    }
  }
  function renderDetectedApps(){
    ["game","study"].forEach(renderBudgetNames);
    const host = el("detectedAppsList");
    if(!host) return;
    host.replaceChildren();
    const bgHost = el("backgroundAppsList");
    const bgDetails = el("backgroundAppsDetails");
    const bgSummary = el("backgroundAppsSummary");
    if(bgHost) bgHost.replaceChildren();
    const q = (el("detectedAppSearch")?.value || "").trim().toLowerCase();
    const filtered = detectedAppsCache.filter(a => {
      if(!q) return true;
      const aliases = Array.isArray(a.aliases) ? a.aliases.join(" ") : "";
      const allFn = Array.isArray(a.detected_filenames) ? a.detected_filenames.join(" ") : "";
      return _detectedLabel(a).toLowerCase().includes(q)
        || (a.display_name||"").toLowerCase().includes(q)
        || (a.process_name||"").toLowerCase().includes(q)
        || aliases.toLowerCase().includes(q)
        || allFn.toLowerCase().includes(q);
    });
    const userApps = filtered.filter(a => !a.is_background);
    const bgApps = filtered.filter(a => !!a.is_background);
    if(!userApps.length){
      const empty = document.createElement("div");
      empty.className = "detected-empty";
      empty.textContent = q
        ? "Không tìm thấy ứng dụng người dùng khớp với '"+q+"'."
        : "Chưa phát hiện ứng dụng nào. Khi con mở ứng dụng trên máy tính, danh sách sẽ tự xuất hiện tại đây.";
      host.append(empty);
    }else{
      _appendDetectedAppRows(host, userApps);
    }
    if(bgDetails && bgHost){
      bgDetails.hidden = bgApps.length === 0;
      if(bgSummary) bgSummary.textContent = "Tiến trình nền & kỹ thuật ("+bgApps.length+")";
      if(bgApps.length) _appendDetectedAppRows(bgHost, bgApps);
    }
  }
  async function loadDetectedApps({silent=false}={}){
    if(!path) return;
    const d = current();
    const selectedPath=path, selectedDevice=d?.device_id;
    const qs = d ? ("?device_id=" + encodeURIComponent(d.device_id)) : "";
    try{
      const [res, fresh] = await Promise.all([
        api(selectedPath + "/detected-apps" + qs), api(selectedPath+"/policy"),
      ]);
      if(path!==selectedPath || current()?.device_id!==selectedDevice) return;
      if(!policy || fresh.version>=policy.version) policy=fresh;
      detectedAppsCache = Array.isArray(res.items) ? res.items : [];
      renderDetectedApps();
    }catch(err){
      if(!silent) throw err;
    }
  }
  if(el("detectedAppSearch")) el("detectedAppSearch").oninput = renderDetectedApps;
  if(el("refreshDetectedApps")) el("refreshDetectedApps").onclick = action(() => loadDetectedApps({silent:false}));
  if(el("refreshRewards")) el("refreshRewards").onclick = action(async () => {
    if(!endpoint) return;
    const data = await api(endpoint);
    renderRewardTasks(data.reward_tasks || []);
    el("notice").textContent = "Đã làm mới danh sách nhiệm vụ thưởng giờ.";
  });
  if(el("closeEvidenceModal")) el("closeEvidenceModal").onclick = closeEvidenceModal;
  if(el("evidenceModal")) el("evidenceModal").onclick = (e) => { if(e.target === el("evidenceModal")) closeEvidenceModal(); };

  // M4: use the server's policy date and version; never save a stale draft into a new day.
  el("todayQuota").onfocus = el("todayQuota").oninput = () => {
    if(!quotaDraft && todayQuotaInfo) quotaDraft = {...todayQuotaInfo};
  };
  async function saveTodayQuota(minutes){
    const shown = quotaDraft || todayQuotaInfo;
    if(!shown || !policy) throw Error("Chưa tải được hạn mức hôm nay.");
    const fresh = await fetchTodayQuota({force:true});
    const conflict = async () => {
      await loadDevice();
      throw Error("Ngày hoặc phiên bản quy định đã thay đổi. Đã tải quy định mới; vui lòng kiểm tra và áp dụng lại.");
    };
    if(!fresh || fresh.date !== shown.date || fresh.version !== shown.version || fresh.version !== policy.version) return conflict();
    try{
      policy = await api(path+"/quota-today","PUT",{expected_version:fresh.version,minutes});
    }catch(err){
      if(err.status === 409) return conflict();
      throw err;
    }
    quotaDraft = null;
    el("todayQuota").blur();
    await fetchTodayQuota({force:true,resetDraft:true});
    el("notice").textContent = (minutes===null?"Đã trở về hạn mức mặc định.":"Đã lưu hạn mức riêng hôm nay.")+" Đang gửi quy định v"+policy.version+" tới máy con...";
    scheduleFastPolicyPoll(policy.version);
    await refresh();
  }
  el("applyTodayQuota").onclick = action(async () => {
    const raw = el("todayQuota").value.trim();
    const mins = Number(raw);
    if(raw==="" || !Number.isInteger(mins) || mins<0 || mins>1440){
      throw Error("Hạn mức hôm nay phải là số nguyên từ 0 đến 1440 phút.");
    }
    await saveTodayQuota(mins);
  });
  if(el("clearTodayQuota")) el("clearTodayQuota").onclick = action(async () => {
    await saveTodayQuota(null);
  });

  // UX-05: Lưu riêng lịch của ngày đang chọn, không ghi đè 6 ngày còn lại
  el("saveDaySchedule").onclick=action(async()=>{
    const idx=el("day").selectedIndex;
    const c=policy.content;
    const mergedSchedule=c.schedule.map((d,i)=>i===idx?slots[idx].slice():d.slice());
    policy=await api(path+"/policy","PUT",{expected_version:policy.version,content:{...c,schedule:mergedSchedule}});
    slots=policy.content.schedule.map(d=>d.slice());
    renderDay();
    el("notice").textContent="Đã lưu lịch riêng cho "+DAY_NAMES[idx]+" (quy định v"+policy.version+"). Đang gửi tới máy con...";
    scheduleFastPolicyPoll(policy.version);
    await refresh();
  });

  el("policyForm").onsubmit=action(async()=>{
    const c=policy.content, dns_rules={};
    const base=()=>({rule_id:crypto.randomUUID(),set_by:"parent"});
    for(const k of ["whitelist","blacklist"])
      dns_rules[k]=list(k).map(domain=>c.dns_rules?.[k]?.find(r=>r.domain===domain)||{...base(),domain});
    dns_rules.safesearch = el("safeSearchToggle") ? !!el("safeSearchToggle").checked : (c.dns_rules?.safesearch !== false);
    const app_rules=[], seen=new Set();
    for(const [field,act] of ruleFields) for(const s of list(field)){
      const key=s.toLowerCase();
      if(seen.has(key)) throw Error("Tên ứng dụng hoặc mã SHA-256 đang bị trùng giữa hai danh sách.");
      seen.add(key);
      const old=(c.app_rules||[]).find(a=>selector(a).toLowerCase()===key);
      const rule=old||{...base(),...(/^[a-f0-9]{64}$/i.test(s)?{sha256:s}:{process_name:s})};
      app_rules.push({...rule,action:act});
    }
    const wd=el("weekday").value.trim(), we=el("weekend").value.trim(), gr=el("grace").value.trim();
    const weekday=Number(wd), weekend=Number(we), grace_period_sec=Number(gr);
    if(wd===""||we===""||gr===""||!Number.isInteger(weekday)||!Number.isInteger(weekend)||!Number.isInteger(grace_period_sec)
       ||weekday<0||weekday>1440||weekend<0||weekend>1440||grace_period_sec<0||grace_period_sec>300){
      throw Error("Hạn mức ngày (0–1440 phút) và thời gian ân hạn (0–300 giây) phải là số nguyên hợp lệ.");
    }
    const dayKey=getTodayWeekdayIndex()>=5?"weekend":"weekday";
    const daily_quota_minutes={weekday,weekend};
    const quotaChangedToday=!!todayQuotaInfo && !todayQuotaInfo.is_override && daily_quota_minutes[dayKey]!==todayQuotaInfo.default_minutes;
    // Giữ nguyên schedule đã lưu trên server khi lưu cài đặt mặc định / app / web để không vô tình ghi đè lịch đang chỉnh dở
    const content={...c,app_rules,dns_rules,daily_quota_minutes,schedule:c.schedule,grace_period_sec};
    policy=await api(path+"/policy","PUT",{expected_version:policy.version,content});
    el("notice").textContent=quotaChangedToday
      ?"Đã lưu quy định v"+policy.version+" (hạn mức hôm nay đổi — phút thưởng trong ngày đặt lại về 0). Đang gửi tới máy con..."
      :"Đã lưu quy định v"+policy.version+". Đang gửi tới máy con...";
    scheduleFastPolicyPoll(policy.version);
    await refresh();
  });

  // UX-01 & BUG-03: Hộp yêu cầu tự tải, ô ghi chú trực tiếp, chống gửi trùng & giữ nháp khi polling
  async function inbox(pageNum=1, opts={}){
    if(!path)return;
    currentInboxPage=pageNum;
    const container=el("requests");
    if(!opts.silent){
      container.replaceChildren();
      const loading=document.createElement("div");
      loading.className="empty-box";
      loading.textContent="Đang tải danh sách yêu cầu...";
      container.append(loading);
    }
    let data;
    try{
      data=await api(path+"/requests?limit=20&page="+pageNum);
    }catch(err){
      if(!opts.silent) throw err;
      return;
    }
    // Nếu người dùng bắt đầu gõ trong lúc chờ phản hồi thì không vẽ lại để tránh mất focus/nháp
    if(opts.silent && isTypingInRequests()) return;
    container.replaceChildren();
    const pendingInPage=data.items.filter(x=>x.status==="pending").length;
    if(pageNum===1 && data.total<=20) updatePendingBadges(pendingInPage);

    if(!data.items.length){
      container.append(createEmptyBox("Chưa có yêu cầu nào từ con.","mail"));
      return;
    }
    for(const r of data.items){
      const meta=requestStatusMeta(r.status);
      const card=document.createElement("div");
      card.className="req-item "+meta.cardCls;

      const head=document.createElement("div");
      head.className="req-head";
      const title=document.createElement("span");
      title.className="req-title";
      title.textContent=r.request_type==="extra_time"
        ?"Xin thêm "+(r.requested_minutes||15)+" phút"+scopeText(r)
        :"Báo chặn nhầm · "+(_resolveRequestTarget(r.target)||"Ứng dụng/Trang web");
      const badge=document.createElement("span");
      badge.className="pill-status "+meta.cls;
      badge.textContent=meta.text;
      head.append(title,badge);

      const info=document.createElement("div");
      info.className="req-meta";
      info.textContent="Yêu cầu #"+r.id+" · Thiết bị #"+r.device_id+" · "+formatDateTime(r.created_at);
      card.append(head,info);

      if(r.reason){
        const reason=document.createElement("div");
        reason.className="req-reason";
        reason.textContent="Lời nhắn của con: "+r.reason;
        card.append(reason);
      }

      if(r.status==="pending"){
        const actRow=document.createElement("div");
        actRow.className="req-actions";
        const noteInput=document.createElement("input");
        noteInput.className="req-note-input";
        noteInput.maxLength=500;
        noteInput.placeholder=r.target
          ?"Phản hồi cho con (ghi chú nếu bạn sẽ mở chặn riêng)..."
          :"Lời nhắn gửi con (không bắt buộc)...";
        noteInput.value=requestDraftNotes.get(r.id)||"";
        noteInput.oninput=()=>requestDraftNotes.set(r.id,noteInput.value);

        const approveBtn=document.createElement("button");
        approveBtn.className="approve";
        approveBtn.textContent="Duyệt";
        const rejectBtn=document.createElement("button");
        rejectBtn.className="reject";
        rejectBtn.textContent="Từ chối";

        const submitDecision=async(decision)=>{
          if(reviewingIds.has(r.id))return;
      if(decision==="approve" && budgetScope(r) && !confirm("Tăng hạn mức hằng ngày nhóm "+budgetScope(r)+" thêm "+r.requested_minutes+" phút cho cả những ngày sau?"))return;
          reviewingIds.add(r.id);
          approveBtn.disabled=rejectBtn.disabled=noteInput.disabled=true;
          el("notice").classList.remove("error");
          el("notice").textContent="";
          try{
            const note=noteInput.value.trim();
            await api("/requests/"+r.id+"/review","POST",{
              decision,
              review_note:note,
              granted_minutes:r.requested_minutes||15, confirm_daily_budget:!!budgetScope(r),
            });
            if(decision==="approve" && path){
              policy=await api(path+"/policy");
              syncPolicyForm();
            }
            requestDraftNotes.delete(r.id);
            el("notice").textContent=decision==="approve"
              ?"Đã duyệt yêu cầu #"+r.id+"."
              :"Đã từ chối yêu cầu #"+r.id+".";
            await inbox(currentInboxPage, {silent:false});
            await refresh();
          }catch(err){
            el("notice").classList.add("error");
            el("notice").textContent=err.message;
            approveBtn.disabled=rejectBtn.disabled=noteInput.disabled=false;
          }finally{
            reviewingIds.delete(r.id);
          }
        };
        approveBtn.onclick=()=>submitDecision("approve");
        rejectBtn.onclick=()=>submitDecision("reject");
        if(reviewingIds.has(r.id)) approveBtn.disabled=rejectBtn.disabled=noteInput.disabled=true;
        actRow.append(noteInput,approveBtn,rejectBtn);
        card.append(actRow);
      }else if(r.review_note){
        const reply=document.createElement("div");
        reply.className="req-meta";
        reply.textContent="Phản hồi của phụ huynh: "+r.review_note;
        card.append(reply);
      }
      container.append(card);
    }

    const pager=document.createElement("div");
    pager.className="btn-row";
    if(pageNum>1){
      const prev=document.createElement("button");
      prev.className="secondary-btn";
      prev.textContent="← Trang trước";
      prev.onclick=action(()=>inbox(pageNum-1));
      pager.append(prev);
    }
    if(pageNum < (data.total_pages||1)){
      const next=document.createElement("button");
      next.className="secondary-btn";
      next.textContent="Trang tiếp →";
      next.onclick=action(()=>inbox(pageNum+1));
      pager.append(next);
    }
    if(pager.children.length) container.append(pager);
  }
  el("inbox").onclick=action(()=>inbox(currentInboxPage));

  // UX-02: Báo cáo hoạt động thân thiện (giờ/phút, thẻ KPI, thanh tỷ lệ)
  function renderBarList(title, items, kind){
    const sec=document.createElement("div");
    sec.className="report-section";
    const h=document.createElement("h4");
    h.textContent=title;
    sec.append(h);
    if(!items || !items.length){
      sec.append(createEmptyBox("Chưa ghi nhận hoạt động trong mục này.", kind==="domain"?"browser":"chart"));
      return sec;
    }
    const maxVal=Math.max(1,...items.map(i=>i.duration_sec||i.count||0));
    const wrap=document.createElement("div");
    wrap.className="bar-list";
    for(const item of items){
      const row=document.createElement("div");
      row.className="bar-row";
      const top=document.createElement("div");
      top.className="bar-row-top";
      const left=document.createElement("div");
      left.className="bar-row-left";
      left.append(createAppIcon(item.subject, kind==="domain" && item.type!=="blocked_app"));
      const textWrap=document.createElement("div");
      const name=document.createElement("span");
      name.className="bar-row-name";
      const friendly=item.display_name || (kind==="app" || item.type==="blocked_app"?friendlyAppName(item.subject):item.subject);
      name.textContent=friendly;
      textWrap.append(name);
      if(item.rename_detected && Array.isArray(item.detected_filenames) && item.detected_filenames.length){
        const rSub=document.createElement("div");
        rSub.className="rename-subline";
        rSub.textContent="Tên file phát hiện: "+item.detected_filenames.join(", ");
        const rBadge=document.createElement("span");
        rBadge.className="rename-badge-inline";
        rBadge.textContent="Phát hiện đổi tên · SHA-256 trùng khớp";
        textWrap.append(rSub, rBadge);
      }else if(kind==="app" && friendly!==item.subject){
        const tech=document.createElement("span");
        tech.className="bar-row-tech";
        tech.textContent="("+item.subject+")";
        textWrap.append(tech);
      }
      left.append(textWrap);
      const metric=document.createElement("span");
      metric.className="bar-row-metric";
      const durText=item.duration_sec>0?formatDuration(item.duration_sec)+" · ":"";
      metric.textContent=durText+item.count+(item.type?" đợt chặn":" bản ghi");
      top.append(left,metric);

      const track=document.createElement("div");
      track.className="bar-track";
      const fill=document.createElement("div");
      fill.className="bar-fill"+(kind==="domain"?" domain":"");
      const pct=Math.max(4,Math.round(100*((item.duration_sec||item.count||0)/maxVal)));
      fill.style.width=pct+"%";
      track.append(fill);
      row.append(top,track);
      wrap.append(row);
    }
    sec.append(wrap);
    return sec;
  }

  function setReportTabActive(activeId){
    for(const btnId of ["today","week","audit"]){
      const b=el(btnId);
      if(!b)continue;
      const on=btnId===activeId;
      b.classList.toggle("green", on);
      b.classList.toggle("secondary-btn", !on);
    }
  }
  async function loadActivityReport(period, opts={}){
    activeReportMode=period;
    setReportTabActive(period==="day"?"today":"week");
    const statusEl=el("reportStatus");
    const view=el("reportView");
    el("report").hidden=true;
    el("report").textContent="";
    statusEl.textContent="Đang tải báo cáo...";
    view.replaceChildren();
    el("chart").replaceChildren();
    try{
    const r=await api(path+"/reports?timezone="+encodeURIComponent(displayTimezone())+"&period="+period);
      const d=current();
      const label=period==="day"?"Báo cáo hôm nay":"Báo cáo 7 ngày gần nhất";
      const range=r.start_date===r.end_date?r.start_date:r.start_date+" đến "+r.end_date;
      statusEl.textContent=label+" · "+range+(d?" · "+d.child+" ("+d.device+")":"");
      statusEl.textContent+=" · Hoạt động đã đồng bộ của cả hồ sơ. Tổng quan dùng giờ máy theo thiết bị. Xóa lịch sử không hoàn lại hạn mức.";
      chart(r.daily_breakdown, "chart");

      const grid=document.createElement("div");
      grid.className="report-summary-grid";
      const kpis=[
        ["Tổng thời gian ghi nhận", formatDuration(r.total_duration_sec)],
        ["Số lần chặn", r.blocks.total+" lần"],
        ["Yêu cầu của con", r.requests.total+" (chờ "+r.requests.pending+")"],
      ];
      for(const [lbl,val] of kpis){
        const box=document.createElement("div");
        box.className="report-kpi";
        const l=document.createElement("div");l.className="report-kpi-label";l.textContent=lbl;
        const v=document.createElement("div");v.className="report-kpi-val";v.textContent=val;
        box.append(l,v);
        grid.append(box);
      }
      view.append(grid);
      view.append(renderBarList("Ứng dụng sử dụng nhiều nhất", r.top_apps, "app"));
      view.append(renderBarList("Truy vấn DNS được phép · đã gộp, chưa xác nhận mở trang", r.top_domains, "domain"));
      if(r.blocks.top_blocked && r.blocks.top_blocked.length){
        view.append(renderBarList("Các mục bị chặn gần đây", r.blocks.top_blocked.map(b=>({
          subject:b.subject, type:b.type,
          display_name:b.display_name,
          detected_filenames:b.detected_filenames,
          rename_detected:b.rename_detected,
          sha256_matched:b.sha256_matched,
          count:b.count,
          duration_sec:0,
        })), "domain"));
      }
    }catch(err){
      statusEl.textContent="Không tải được báo cáo: "+err.message;
      if(!opts.silent) throw err;
    }
  }

  // UX-02: Định dạng Audit diff cũ -> mới dễ hiểu, không dump JSON 336 phần tử mặc định
  function slotToTime(idx){
    const h=String(Math.floor(idx/2)).padStart(2,"0");
    const m=idx%2?"30":"00";
    return h+":"+m;
  }
  function summarizeSlotRanges(indices){
    if(!indices.length)return "";
    const ranges=[];
    let start=indices[0], prev=indices[0];
    for(let k=1;k<indices.length;k++){
      if(indices[k]===prev+1){prev=indices[k];}
      else{ranges.push(slotToTime(start)+"–"+slotToTime(prev+1));start=prev=indices[k];}
    }
    ranges.push(slotToTime(start)+"–"+slotToTime(prev+1));
    return ranges.join(", ");
  }
  function safeJson(raw){
    if(!raw || typeof raw!=="string")return null;
    try{return JSON.parse(raw);}catch(_e){return null;}
  }
  function summarizePolicyDiff(beforeObj, afterObj){
    const changes=[];
    const bq=beforeObj?.daily_quota_minutes||{}, aq=afterObj?.daily_quota_minutes||{};
    if(bq.weekday!==aq.weekday) changes.push("Hạn mức ngày thường: "+(bq.weekday??"—")+" → "+(aq.weekday??"—")+" phút");
    if(bq.weekend!==aq.weekend) changes.push("Hạn mức cuối tuần: "+(bq.weekend??"—")+" → "+(aq.weekend??"—")+" phút");
    if(beforeObj?.grace_period_sec!==afterObj?.grace_period_sec){
      changes.push("Thời gian ân hạn chung: "+(beforeObj?.grace_period_sec??"—")+" → "+(afterObj?.grace_period_sec??"—")+" giây");
    }
    const bo = beforeObj?.daily_quota_overrides || {}, ao = afterObj?.daily_quota_overrides || {};
    for(const day of new Set([...Object.keys(bo), ...Object.keys(ao)])){
      if(bo[day] !== ao[day]){
        changes.push("Hạn mức riêng "+day+": "+(bo[day]!=null?bo[day]+" phút":"mặc định")+" → "+(ao[day]!=null?ao[day]+" phút":"mặc định"));
      }
    }
    const bss = beforeObj?.dns_rules?.safesearch !== false, ass = afterObj?.dns_rules?.safesearch !== false;
    if(bss !== ass){
      changes.push("SafeSearch cưỡng chế: "+(bss?"Bật":"Tắt")+" → "+(ass?"Bật":"Tắt"));
    }
    const bs=beforeObj?.schedule, as=afterObj?.schedule;
    if(Array.isArray(bs) && Array.isArray(as) && bs.length===7 && as.length===7){
      for(let d=0;d<7;d++){
        const opened=[], closed=[];
        for(let s=0;s<48;s++){
          if(!bs[d]?.[s] && as[d]?.[s]) opened.push(s);
          else if(bs[d]?.[s] && !as[d]?.[s]) closed.push(s);
        }
        if(opened.length) changes.push(DAY_NAMES[d]+": mở thêm "+summarizeSlotRanges(opened));
        if(closed.length) changes.push(DAY_NAMES[d]+": đóng "+summarizeSlotRanges(closed));
      }
    }
    const fmtRules=arr=>(arr||[]).map(r=>(r.action==="allow"?"[Cho phép] ":"[Chặn] ")+(r.process_name?friendlyAppName(r.process_name):r.sha256)).sort();
    const ba=fmtRules(beforeObj?.app_rules), aa=fmtRules(afterObj?.app_rules);
    if(JSON.stringify(ba)!==JSON.stringify(aa)){
      const added=aa.filter(x=>!ba.includes(x)), removed=ba.filter(x=>!aa.includes(x));
      if(added.length) changes.push("Thêm quy tắc ứng dụng: "+added.join(", "));
      if(removed.length) changes.push("Gỡ quy tắc ứng dụng: "+removed.join(", "));
    }
    for(const [key,lbl] of [["blacklist","web bị chặn"],["whitelist","web cho phép"]]){
      const bd=(beforeObj?.dns_rules?.[key]||[]).map(x=>x.domain).sort();
      const ad=(afterObj?.dns_rules?.[key]||[]).map(x=>x.domain).sort();
      if(JSON.stringify(bd)!==JSON.stringify(ad)){
        const added=ad.filter(x=>!bd.includes(x)), removed=bd.filter(x=>!ad.includes(x));
        if(added.length) changes.push("Thêm "+lbl+": "+added.join(", "));
        if(removed.length) changes.push("Gỡ "+lbl+": "+removed.join(", "));
      }
    }
    const bb=beforeObj?.app_budgets||[], ab=afterObj?.app_budgets||[];
    if(JSON.stringify(bb)!==JSON.stringify(ab)){
      for(const [gid,gname] of [["study","Học tập"],["game","Trò chơi"]]){
        const oldG=bb.find(x=>x.group_id===gid), newG=ab.find(x=>x.group_id===gid);
        if(JSON.stringify(oldG)!==JSON.stringify(newG)){
          const fmtG=g=>!g?"Tắt":((g.apps||[]).map(a=>a.process_name?friendlyAppName(a.process_name):a.sha256).join(", ")+" ("+(g.limit_minutes==null?"không giới hạn":g.limit_minutes+" phút")+")");
          changes.push("Ngân sách "+gname+": "+fmtG(oldG)+" → "+fmtG(newG));
        }
      }
    }
    return changes.length?changes:["Đã lưu lại chính sách (không có thay đổi giá trị)."];
  }
  const AUDIT_ACTION_LABELS = {
    UPDATE_POLICY:"Cập nhật quy định sử dụng",
    APPROVE_CHILD_REQUEST:"Duyệt yêu cầu của con",
    REJECT_CHILD_REQUEST:"Từ chối yêu cầu của con",
    ASSIGN_REWARD:"Giao nhiệm vụ thưởng giờ",
    APPROVE_REWARD:"Duyệt thưởng nhiệm vụ",
    ENABLE_TOTP:"Bật xác thực hai bước",
    DISABLE_TOTP:"Tắt xác thực hai bước",
    REVOKE_DEVICE:"Thu hồi quyền thiết bị",
    PURGE_CHILD_DATA:"Xóa dữ liệu hoạt động",
    DEVICE_COMMAND_LOCK:"Gửi lệnh khóa máy",
    DEVICE_COMMAND_UNLOCK:"Gửi lệnh mở khóa",
    DEVICE_COMMAND_ADD_TIME:"Gửi lệnh cộng thêm thời gian",
  };
  function formatAuditLines(a){
    const bObj=safeJson(a.before_value), aObj=safeJson(a.after_value);
    if(a.action==="UPDATE_POLICY" && bObj && aObj) return summarizePolicyDiff(bObj, aObj);
    const lines=[];
    if(aObj && typeof aObj==="object"){
      if(aObj.status) lines.push("Trạng thái: "+requestStatusMeta(aObj.status).text);
      if(aObj.granted_minutes) lines.push("Thời gian cộng thêm: +"+aObj.granted_minutes+" phút");
      if(aObj.reward_min) lines.push("Phút thưởng: +"+aObj.reward_min+" phút");
      if(aObj.review_note) lines.push("Phản hồi: "+aObj.review_note);
    }
    if(!lines.length && (a.before_value || a.after_value)){
      lines.push((a.before_value||"—")+" → "+(a.after_value||"—"));
    }
    return lines;
  }

  for(const [id,period] of [["today","day"],["week","week"]]){
    el(id).onclick=action(()=>loadActivityReport(period));
  }
  el("audit").onclick=action(async()=>{
    activeReportMode="audit";
    setReportTabActive("audit");
    const statusEl=el("reportStatus");
    const view=el("reportView");
    el("chart").replaceChildren();
    el("report").hidden=true;
    el("report").textContent="";
    statusEl.textContent="Đang tải nhật ký thay đổi...";
    view.replaceChildren();
    const data=await api(path+"/audits");
    statusEl.textContent="Nhật ký thay đổi quy định ("+data.items.length+" mục gần nhất)";
    if(!data.items.length){
      const empty=document.createElement("div");
      empty.className="empty-box";
      empty.textContent="Chưa có lịch sử thay đổi quy định.";
      view.append(empty);
      return;
    }
    for(const a of data.items){
      const card=document.createElement("div");
      card.className="audit-item";
      const head=document.createElement("div");
      head.className="audit-head";
      const title=document.createElement("span");
      title.className="audit-action";
      title.textContent=AUDIT_ACTION_LABELS[a.action]||a.action;
      const tm=document.createElement("span");
      tm.className="audit-time";
      tm.textContent=formatDateTime(a.created_at);
      head.append(title,tm);

      const meta=document.createElement("div");
      meta.className="audit-meta";
      meta.textContent="Người thực hiện #"+a.actor_id+(a.ip_address?" · IP "+a.ip_address:"");
      card.append(head,meta);

      const ul=document.createElement("ul");
      ul.className="audit-changes";
      for(const line of formatAuditLines(a)){
        const li=document.createElement("li");
        li.textContent=line;
        ul.append(li);
      }
      card.append(ul);

      if(a.before_value || a.after_value){
        const det=document.createElement("details");
        det.className="audit-raw";
        const sum=document.createElement("summary");
        sum.textContent="Xem chi tiết kỹ thuật";
        const pre=document.createElement("pre");
        pre.textContent="Trước: "+(a.before_value||"—")+"\nSau: "+(a.after_value||"—");
        det.append(sum,pre);
        card.append(det);
      }
      view.append(card);
    }
  });

  function purgeStatus(r){
    clearTimeout(purgePollTimer);
    el("chart").replaceChildren();
    el("reportView").replaceChildren();
    el("report").hidden=false;
    el("reportStatus").textContent="Trạng thái xóa dữ liệu hoạt động";
    const statusText=r.status==="complete"?"Đã hoàn tất xóa trên máy chủ và máy con":"Đang chờ máy con xác nhận xóa";
    const waitingList = Array.isArray(r.pending_devices) && r.pending_devices.length
      ? r.pending_devices.map(d => d.device_name || ("Thiết bị #"+d.id)).join(", ")
      : (r.pending_device_ids?.length ? r.pending_device_ids.map(id => "Thiết bị #"+id).join(", ") : "");
    el("report").textContent="Đợt xóa #"+r.purge_epoch+" · "+statusText+(waitingList?" · Máy đang chờ: "+waitingList:"");
    el("progress").hidden=r.status==="complete";
    el("progress").onclick=action(async()=>purgeStatus(await api(path+"/purges/"+r.purge_epoch)));
    if(r.status !== "complete" && csrf && path){
      const purgePath = path;
      purgePollTimer = setTimeout(async()=>{
        if(!csrf || path !== purgePath) return;
        try{
          const next = await api(purgePath+"/purges/"+r.purge_epoch);
          purgeStatus(next);
        }catch(_e){}
      }, 4000);
    }
  }
  el("purge").onclick=action(async()=>{
    if(confirm("Xóa vĩnh viễn dữ liệu hoạt động của "+current().child+" trên máy chủ và mọi máy đã ghép? Thao tác này xóa cả nội dung yêu cầu/phản hồi, nhưng giữ lại hồ sơ và trạng thái ghép máy.")){
      purgeStatus(await api(path+"/data?include_requests=true","DELETE"));
      el("requests").replaceChildren();
      await refresh();
    }
  });
  el("checkCommand").onclick=action(()=>commandStatus(commandId));
  el("disableOtp").onclick=action(async()=>{
    const password=el("confirmPass").value, otp=el("disableCode").value.trim();
    if(!password||!/^[0-9]{6}$/.test(otp))throw Error("Hãy nhập lại mật khẩu và mã Authenticator 6 chữ số mới.");
    if(!confirm("Tắt xác thực hai bước cho tài khoản này?"))return;
    const body={username:parentUsername,password,otp};
    el("confirmPass").value=el("disableCode").value="";
    await api("/auth/totp/disable","POST",body);
    security(false);
    el("notice").textContent="Đã tắt xác thực hai bước.";
  });
  el("makeQr").onclick=action(async()=>{
    const password=el("confirmPass").value;
    if(!password)throw Error("Hãy nhập lại mật khẩu trước khi tạo mã QR.");
    el("confirmPass").value="";
    const result=await api("/auth/totp/setup","POST",{username:parentUsername,password});
    el("otpQr").src=result.qr;
    el("verifyOtp").hidden=false;
  });
  el("enableOtp").onclick=action(async()=>{
    await api("/auth/totp/confirm","POST",{otp:el("enrollOtp").value});
    el("otpQr").removeAttribute("src");
    el("enrollOtp").value="";
    security(true);
    el("verifyOtp").hidden=true;
    el("notice").textContent="Đã bật xác thực hai bước. Lần đăng nhập sau hãy nhập mã 6 số mới.";
  });
  el("login").onsubmit=action(async(event)=>{
    const password=el("password").value;
    el("password").value="";
    const body={username:el("username").value,password};
    if(event.submitter?.value==="register")await api("/parents","POST",body);
    if(el("otp").value)body.otp=el("otp").value;
    el("otp").value="";
    const session=await api("/auth/login","POST",body);
    security(session.totp_enabled);
    el("parentName").textContent=body.username;
    el("otpQr").removeAttribute("src");
    el("verifyOtp").hidden=true;
    csrf=session.csrf_token;
    parentId=session.parent_id;
    parentUsername=body.username;
    el("requests").replaceChildren();
    el("reportView").replaceChildren();
    el("reportStatus").textContent="";
    el("report").textContent="";
    el("report").hidden=true;
    el("chart").replaceChildren();
    el("family").hidden=el("account").hidden=false;
    el("welcome").hidden=el("login").hidden=true;
    await scan();
    startLivePolling();
  });
  el("devices").onchange=action(loadDevice);
  el("reload").onclick=action(async()=>{
    el("reload").classList.add("is-spinning");
    try{
      await scan();
      el("notice").textContent="Đã làm mới dữ liệu gia đình.";
    }finally{
      el("reload").classList.remove("is-spinning");
    }
  });
  el("logout").onclick=action(async()=>{await api("/auth/logout","POST",{});location.reload();});
  el("budgets").onsubmit=action(async()=>{
    const app_budgets=[];
    for(const group_id of groups) {
      const rawLimit=el(group_id+"Min").value.trim();
      const limitNum=rawLimit===""?null:Number(rawLimit);
      if(limitNum!==null && (!Number.isInteger(limitNum) || limitNum<0 || limitNum>1440)){
        throw Error("Giới hạn nhóm "+(group_id==="study"?"Học tập":"Trò chơi")+" phải là số nguyên từ 0 đến 1440 phút.");
      }
      const apps=el(group_id).value.split(",").map(x=>x.trim()).filter(Boolean)
        .map(x=>/^[a-f0-9]{64}$/i.test(x)?{sha256:x}:{process_name:x});
      if(apps.length) app_budgets.push({group_id,apps,limit_minutes:limitNum});
    }
    policy=await api(path+"/policy","PUT",{expected_version:policy.version,content:{...policy.content,app_budgets}});
    el("notice").textContent="Đã lưu ngân sách nhóm ứng dụng (quy định v"+policy.version+"). Đang gửi tới máy con...";
    scheduleFastPolicyPoll(policy.version);
    await refresh();
  });
  el("assign").onsubmit=action(async()=>{
    await api(endpoint,"POST",{title:el("task").value,reward_min:Number(el("minutes").value)});
    el("task").value="";
    el("notice").textContent="Đã giao nhiệm vụ thưởng giờ tới máy con.";
    await refresh();
  });

  // UX-05: Tự động khôi phục phiên đăng nhập hợp lệ khi F5 / Ctrl+F5
  async function restoreSession(){
    if(typeof fetch !== "function" || csrf) return;
    try{
      const r = await fetch("/auth/session", {cache:"no-store"});
      if(!r.ok) return;
      const session = await r.json();
      if(!session?.authenticated || !session?.csrf_token) return;
      security(!!session.totp_enabled);
      el("parentName").textContent = session.username;
      el("otpQr").removeAttribute("src");
      el("verifyOtp").hidden = true;
      csrf = session.csrf_token;
      parentId = session.parent_id;
      parentUsername = session.username;
      el("family").hidden = el("account").hidden = false;
      el("welcome").hidden = el("login").hidden = true;
      await scan();
      startLivePolling();
    }catch(_e){
      /* Giữ màn hình đăng nhập nếu chưa có phiên hoặc mất kết nối */
    }
  }
  restoreSession();

  // Tự động gắn kiểu phản hồi trạng thái cho thanh thông báo #notice
  const noticeEl=el("notice");
  if(noticeEl && typeof MutationObserver!=="undefined"){
    new MutationObserver(()=>{
      const txt=(noticeEl.textContent||"").trim();
      const isErr=noticeEl.classList.contains("error");
      const isOk=!isErr && /^(Đã |Máy con đã )/.test(txt);
      noticeEl.classList.toggle("is-success", isOk);
    }).observe(noticeEl,{childList:true,characterData:true,subtree:true});
  }
