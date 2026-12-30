/* The app shell around the views in index.html: tabs, Back, the Sessions and Library screens, grouped settings,
   sheets and focus, gestures, connection state, theme and install. Loaded after index.html's script, before /ext.js. */
"use strict";
const PHONE=matchMedia("(max-width:800px)"),CALM=matchMedia("(prefers-reduced-motion:reduce)");
const icon=(n,c="")=>`<svg class="ico ${c}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const EASE="cubic-bezier(.2,.8,.2,1)";
/* Animate and resolve when done; instant when the system asks for less motion. */
const glide=(el,frames,ms=220)=>CALM.matches||!el.animate?Promise.resolve():el.animate(frames,{duration:ms,easing:EASE}).finished.catch(()=>{});

/* ---------- motion: things move from where they were to where they are ---------- */
const composerRect=()=>$("#dock .cpill")?.getBoundingClientRect();
/* the message box glides between the middle of a new chat and the foot of a conversation */
function flyComposer(from){
  const el=$("#dock .cpill"),to=el?.getBoundingClientRect();if(!from||!to||!to.width||PHONE.matches)return;
  const dx=from.left-to.left,dy=from.top-to.top;if(Math.abs(dy)<4&&Math.abs(dx)<4)return;
  glide($("#footbar"),[{transform:`translate(${dx}px,${dy}px)`},{transform:"none"}],380);  /* the bar, not the box: live updates redraw the box */
}
/* what you switched to settles in; the header stays put */
function arrive(){
  if(PHONE.matches)return;
  const rise=[{opacity:0,transform:"translateY(8px)"},{opacity:1,transform:"none"}];
  if($("#sthread")){glide($("#sthread"),rise,260);glide($("#sext"),rise,260);glide($("#shead .shead"),[{opacity:0},{opacity:1}],200)}
  else glide($("#page"),rise,260);
}
const arriveNew=(box,had)=>[...box.children].slice(had).forEach(el=>glide(el,[{opacity:0,transform:"translateY(10px)"},{opacity:1,transform:"none"}],280));

/* ---------- tabs, title bar, Back ---------- */
const canBack=()=>!Gest.isTab(S.view,curArg());
function goBack(){if(S.hn>0)return history.back();const p=Gest.parentOf(S.view,curArg());if(p)setView(p[0],p[1],"replace")}
function onNav(from,dir){
  const back=canBack();
  document.body.dataset.screen=S.view;
  $$(".nav-item[data-view]").forEach(b=>b.classList.contains("on")?b.setAttribute("aria-current","page"):b.removeAttribute("aria-current"));
  $("#tbBack").hidden=!back;$("#tbMark").hidden=back;
  $("#tbNew").hidden=S.view!=="session"||S.sess==="new";$("#tbMore").hidden=$("#tbNew").hidden;
  $("#tbFind").hidden=S.view==="session";$("#tbTools").hidden=S.view!=="sessions";$("#tbBench").hidden=S.view!=="session"||S.sess==="new";
  $("#page").style.transform=$("#page").style.opacity="";
  if(dir&&PHONE.matches)glide($("#page"),[{transform:`translateX(${dir*28}px)`,opacity:0},{transform:"none",opacity:1}]);
}
$("#tbBack").onclick=goBack;
$("#tbFind").onclick=()=>openPal();
/* the phone's session menu also carries the header buttons that don't fit there (Take over, Guard) */
$("#tbMore").onclick=e=>sessMenu(e.currentTarget,[{label:"Search and commands",run:openPal}]);
$("#main").addEventListener("scroll",()=>document.body.classList.toggle("scrolled",$("#main").scrollTop>4),{passive:true});
/* badges and the lamp: lit while something runs, brass when you are needed */
function paintShell(attn){
  const run=tasks().some(t=>["running","queued"].includes(t.status));
  const st=attn?"warn":run?"run":"";document.body.dataset.lamp=st;
  $("#tbMark").title=st==="warn"?`${attn} need you`:run?"Working":"Idle";
  try{attn?navigator.setAppBadge?.(attn):navigator.clearAppBadge?.()}catch{}
}

const waitHtml=n=>S.netDown?`<div class="empty">Desk can't be reached, so nothing is loaded yet. It reconnects on its own.</div>`:`<div role="status" aria-label="Loading">${`<div class="skel"></div>`.repeat(n)}</div>`;

/* ---------- Library: everything that isn't a session ---------- */
const mi=(ic,title,sub,attrs,tag="button")=>`<${tag} class="mi" ${attrs}>${icon(ic)}<span class="mt"><b>${title}</b><small>${sub}</small></span></${tag}>`;
const to=(v,ic,title,sub)=>mi(ic,title,sub,`data-view="${v}"`);
VIEWS.library=(page,full)=>{
  if(!full&&$("#libStat")){paintLibrary();return}
  page.innerHTML=`<h1 class="vt">All tools</h1><h2>Work</h2><div class="menu">${to("home","sun","Today","What needs you and what finished")}${to("goals","goal","Goals","Long-running objectives")}${to("backlog","board","Backlog","Cards agents pull from")}${to("schedules","clock","Schedules","Work that starts on its own")}${to("tasks","runs","Agent runs","Every delegated piece of work")}</div>
    <h2>This machine</h2><div class="menu">${to("agents","agent","Agents","Claude Code, Codex and other sessions")}${to("memory","memory","Memory","What agents remember about you")}${to("vault","vault","Logins","Passwords and passkeys for agents")}${to("recordings","rec","Recordings","Videos of agent work")}${mi("link","Connectors","Mail, calendar, SSH, remote access",'href="/setup"',"a")}</div>
    <h2>Desk</h2><div class="menu">${to("usage","chart","Usage","Plan and API spend")}${to("settings","settings","Settings","Executors, budget, devices")}${mi("mic","Jarvis",'<span id="libVoice"></span>','data-shell="voice"')}${mi("key","Shortcuts and gestures","Everything you can press or swipe",'data-shell="keys"')}${mi("phone","Install desk","Open it from your home screen",'data-shell="install"')}</div>
    <h2>This desk</h2><div class="set" id="libStat"></div>${themeSeg()}${previewSeg()}`;
  paintLibrary();
};
function paintLibrary(){const v=$("#libVoice"),s=$("#libStat");if(!v||!s)return;
  v.textContent=V.ws?"On. Tap to turn off":"Hands-free voice. Tap to turn on";$('[data-shell="install"]').hidden=standalone();
  patchHTML(s,`<div class="row"><b>${esc($("#conn").textContent)}</b><span class="hint">${esc($("#conn").title)}</span><span class="spacer"></span><button class="btn sm" data-shell="refresh">Refresh</button></div><p class="hint" style="margin:4px 0 10px">${esc($("#spend").textContent)}</p><div class="execs">${$("#execs").innerHTML}</div>${S.update?.available?`<button class="btn primary" data-view="settings" data-arg="updates" style="margin-top:12px">Update available</button>`:""}`)}

/* ---------- settings in groups: one form (Save still saves all of it), one group on screen ---------- */
const SET_HINT={"ai-accounts":"Claude and ChatGPT logins, and their models","executors":"What runs your work, and its models","routing-preference":"Which executor goes first","web-search":"Where research looks","budget":"Caps on spend and plan use","about-you":"Your name, context and folders","projects":"Where new projects live","voice":"Wake word, voice and push-to-talk","updates":"Check for and install new versions","morning-briefing":"When and how it reaches you","notifications":"Desktop alerts and phone pushes","account":"Sign-in and password","approvals":"What agents must ask about","devices":"Browser, computer use and logins","mcp-servers-for-desk-s-tasks":"Tools your agents can use","connect-your-tools":"Use desk from other apps","connectors":"Mail, calendar and SSH","appearance":"Theme and chat list"};
const slugOf=t=>t.toLowerCase().replace(/\(.*\)|:.*/g,"").trim().replace(/[^a-z0-9]+/g,"-").replace(/^-|-$/g,"");
function groupSettings(body){
  body.insertAdjacentHTML("beforeend",`<h2>Appearance</h2>${themeSeg()}${previewSeg()}`);
  const groups=[];let cur=null;
  [...body.children].forEach(el=>{const h=el.matches("h2")?el:el.firstElementChild?.matches?.("h2")?el.firstElementChild:null;
    if(h||!cur){cur=document.createElement("section");cur.className="sgrp";cur.dataset.g=slugOf(h?.textContent||"general");cur.title2=h?.textContent||"General";groups.push(cur);body.append(cur)}
    cur.append(el)});
  const idx=document.createElement("div");idx.className="setidx";
  idx.innerHTML=groups.map(g=>`<button data-setg="${g.dataset.g}"><span class="mt">${esc(g.title2)}<small>${SET_HINT[g.dataset.g]||""}</small></span>${icon("next","go")}</button>`).join("");
  const wrap=document.createElement("div");wrap.className="setwrap";const right=document.createElement("div");right.append(...groups);wrap.append(idx,right);body.append(wrap);
  showGroup();
}
function showGroup(){const w=$(".setwrap");if(!w)return false;const g=$(`.sgrp[data-g="${CSS.escape(S.setg||"")}"]`);
  w.classList.toggle("in",!!g);const on=g||$(".sgrp");
  $$(".sgrp").forEach(x=>x.classList.toggle("on",x===on));$$("[data-setg]").forEach(b=>{const o=b.dataset.setg===on.dataset.g;b.classList.toggle("on",o);b.setAttribute("aria-current",o)});
  setTitle();return true}
const groupTitle=()=>$(`.sgrp[data-g="${CSS.escape(S.setg||"")}"]`)?.title2;

/* ---------- theme: follows the system until you choose ---------- */
const themePref=()=>localStorage.getItem("desk_theme")||"system";
const themeSeg=()=>`<div class="set"><div class="row"><h4>Theme</h4><span class="spacer"></span><div class="seg">${["system","light","dark"].map(t=>`<button data-theme-set="${t}" class="${themePref()===t?"on":""}">${t}</button>`).join("")}</div></div></div>`;
const previewSeg=()=>`<div class="set"><div class="row"><h4>Chat list</h4><span class="spacer"></span><div class="seg">${[["0","Title only"],["1","Title and summary"]].map(([v,l])=>`<button data-subtext="${v}" class="${(v==="1")===S.subtext?"on":""}">${l}</button>`).join("")}</div></div><p class="hint">Titles come from each chat's first message. The summary adds a line on what it's working on. Rename a chat to use your own title.</p></div>`;
const DARK=matchMedia("(prefers-color-scheme:dark)");
function applyTheme(p){if(p==="system")localStorage.removeItem("desk_theme");else if(p)localStorage.setItem("desk_theme",p);
  const t=themePref();document.documentElement.dataset.theme=t==="system"?(DARK.matches?"dark":"light"):t;
  $$("[data-theme-set]").forEach(b=>b.classList.toggle("on",b.dataset.themeSet===t));syncChrome()}
DARK.addEventListener("change",()=>applyTheme());

/* ---------- connection ---------- */
let netT=0;
function netState(up){if(!up&&(netT||S.netDown)&&navigator.onLine)return;clearTimeout(netT);netT=0;  // failed retries don't restart the clock

  const set=down=>{const was=!!S.netDown;S.netDown=down;document.body.classList.toggle("offline",down);
    $("#netMsg").textContent=down?(S.loaded?"Offline. Showing what was last loaded.":"Can't reach desk."):"";if(down!==was&&!S.loaded)render()};
  if(up)set(false);else netT=setTimeout(()=>{netT=0;set(true)},navigator.onLine===false?0:2500)}
addEventListener("offline",()=>netState(false));
addEventListener("online",()=>retryNow());
function retryNow(){if(S.ws&&S.ws.readyState<2)return;clearTimeout(S.wsT);connect()}
$("#netRetry").onclick=retryNow;

/* sw.js opened the saved app because desk was slow or away, and has since stored a newer one */
navigator.serviceWorker?.addEventListener("message",e=>{if(e.data==="shell-updated")reloadWhenIdle()});

/* ---------- refresh (pull, R, or the button) ---------- */
async function resync(){const [t,g]=await Promise.all([api("/api/tasks?limit=100"),api("/api/goals?light=1")]);
  S.tasks=Object.fromEntries(t.tasks.map(x=>[x.id,x]));S.goals=Object.fromEntries(g.goals.map(x=>[x.id,x]));S.loaded=true;schedule()}
const REFRESHES=["home","sessions","library","project","session","goals","tasks","agents","memory","backlog","schedules","usage","vault","recordings"];
const refreshable=()=>REFRESHES.includes(S.view)&&S.sess!=="new";
async function refreshView(){
  if(!refreshable()||S.refreshing)return;S.refreshing=true;const v=S.view,jobs=[refreshExecs(),loadUsage()];
  if(!["agents","memory","library"].includes(v))jobs.push(resync());
  if(v==="home")jobs.push(loadBrief());
  if(v==="backlog")jobs.push(blLoad());if(v==="schedules")jobs.push(reloadScheds(null));if(["vault","recordings"].includes(v))jobs.push(dvLoad());
  if(v==="project"){jobs.push(loadMissing());if($("#pfiles"))jobs.push(loadFiles(S.proj,S.fsub||""));if($("#povr"))jobs.push(reloadScheds(S.proj))}
  if(v==="session"){if(S.goals[S.sess]){delete S.gev[S.sess+"@"];jobs.push(loadGoalEv(S.sess))}else jobs.push(loadTranscript(S.sess,true))}
  if(v==="agents")$("#agDays").dispatchEvent(new Event("change"));if(v==="memory")$("#mQ").dispatchEvent(new Event("input"));
  const r=await Promise.allSettled(jobs),bad=r.find(x=>x.status==="rejected");S.refreshing=false;
  if(v==="library")paintLibrary();toast(bad?"Couldn't refresh: "+bad.reason.message:"Up to date");
}
$("#refreshBtn").onclick=refreshView;

/* ---------- install ---------- */
const standalone=()=>matchMedia("(display-mode:standalone)").matches||navigator.standalone===true;
addEventListener("beforeinstallprompt",e=>{e.preventDefault();S.install=e});
addEventListener("appinstalled",()=>{S.install=null;toast("Installed");paintLibrary()});
async function installApp(){
  if(S.install){const e=S.install;S.install=null;e.prompt();return}
  showModal(`<h3>Install desk</h3><p class="hint" style="font-size:14px">On iPhone or iPad, open desk in Safari, tap Share, then Add to Home Screen. In Chrome or Edge, use Install app in the browser menu. The address has to be https, or localhost.</p><div class="mfoot"><button class="btn" onclick="closeModal()">Close</button></div>`)}

document.addEventListener("click",e=>{
  const a=e.target.closest("[data-shell]")?.dataset.shell,th=e.target.closest("[data-theme-set]"),sg=e.target.closest("[data-setg]");
  if(a==="voice"){V.ws?voiceStop():voiceStart();setTimeout(paintLibrary,50)}
  else if(a==="keys")showKeys();else if(a==="refresh")refreshView();else if(a==="install")installApp();
  else if(th)applyTheme(th.dataset.themeSet);
  else if(sg)setView("settings",sg.dataset.setg);
});
document.addEventListener("keydown",e=>{
  if(e.target.matches("input,textarea,select,[contenteditable]")||e.metaKey||e.ctrlKey||e.altKey||topLayer())return;
  if(e.key==="r"){e.preventDefault();refreshView()}
  else if(e.key==="["&&canBack()){e.preventDefault();goBack()}
  });

/* ---------- layers: one place knows what is on top, traps focus there and closes it ---------- */
const LAYERS=[["ctx",()=>$("#ctx").classList.contains("on"),()=>closeCtx()],["pal",()=>$("#pal").classList.contains("on"),()=>closePal()],["modal",()=>$("#modal").classList.contains("on"),()=>closeModal()],
  ["artpane",()=>PHONE.matches&&document.body.classList.contains("art-open"),()=>closeArt()],["drawer",()=>!!S.drawer,()=>closeDrawer()],["art",()=>document.body.classList.contains("art-open"),()=>closeArt()]];
function topLayer(){return LAYERS.find(l=>l[1]())?.[0]||""}
function closeTop(){const l=LAYERS.find(l=>l[1]());if(l)l[2]();return !!l}
let layer="",opener=null,watcher=null;
document.addEventListener("focusin",e=>{if(!e.target.closest("#ctx,#pal,#modal,#drawer,#artpane"))opener=e.target});
document.addEventListener("click",e=>{if(!topLayer()){const b=e.target.closest("button,[tabindex]");if(b)opener=b}},true);
function syncLayers(){
  const top=topLayer(),wide=!PHONE.matches,was=layer;layer=top;
  $("#ctxScrim").classList.toggle("on",top==="ctx");
  const lock=!!top&&!(wide&&["drawer","art","ctx"].includes(top)),art=top==="artpane";
  $(".app").inert=lock&&!art;[".col","#nav"].forEach(s=>$(s).inert=art);
  $("#drawer").inert=!!top&&!["drawer","art"].includes(top)&&lock;$("#modal").inert=top==="pal";
  if(top&&top!==was){const box=$("#"+(top==="art"?"artpane":top));if(!box.contains(document.activeElement))(box.querySelector("[data-close],#dx,#vX")||box.querySelector("button")||(box.tabIndex=-1,box)).focus({preventScroll:true})}
  if(!top&&was&&opener?.isConnected&&!(TOUCH&&opener.matches("input,textarea")))opener.focus({preventScroll:true});
  // Android's Back closes the top sheet instead of leaving the page
  if(TOUCH&&window.CloseWatcher){if(top&&!watcher)try{watcher=new CloseWatcher();watcher.onclose=()=>{watcher=null;closeTop();syncLayers()}}catch{}
    if(!top&&watcher){watcher.onclose=null;watcher.destroy();watcher=null}}
}
{const mo=new MutationObserver(syncLayers);["#ctx","#pal","#modal","#drawer"].forEach(s=>mo.observe($(s),{attributes:true,attributeFilter:["class"]}));mo.observe(document.body,{attributes:true,attributeFilter:["class"]})}
$("#ctxScrim").onclick=()=>closeCtx();$("#palX").onclick=()=>closePal();

/* ---------- labels and states assistive tech needs, for every template at once ---------- */
let a11yT=0;
function a11y(){a11yT=0;let n=0;
  $$("#page,#db,#mbox,#dock,#artpane").forEach(root=>{
    root.querySelectorAll("label.lbl:not([for])").forEach(l=>{const f=l.nextElementSibling;if(f?.matches("input,select,textarea")){f.id=f.id||`f${Date.now()}_${n++}`;l.htmlFor=f.id}});
    root.querySelectorAll("input:not([aria-label]),select:not([aria-label]),textarea:not([aria-label])").forEach(f=>{if(f.labels?.length)return;const t=f.placeholder||f.title||f.options?.[0]?.textContent;if(t)f.setAttribute("aria-label",t.replace(/…$/,""))});
    root.querySelectorAll("button[title]:not([aria-label])").forEach(b=>{if(!/[a-z]/i.test(b.textContent))b.setAttribute("aria-label",b.title)});
    root.querySelectorAll(".sg:not([role])").forEach(s=>s.setAttribute("aria-hidden","true"))});
  $$(".seg button,.tog").forEach(b=>{const p=String(b.classList.contains("on"));if(b.getAttribute("aria-pressed")!==p)b.setAttribute("aria-pressed",p)})}
const a11ySoon=()=>{if(!a11yT)a11yT=requestAnimationFrame(a11y)};
{const mo=new MutationObserver(a11ySoon);["#page","#db","#mbox","#dock","#artpane"].forEach(s=>mo.observe($(s),{childList:true,subtree:true}))}
document.addEventListener("click",a11ySoon);

/* ---------- composer folds on phones; tabs step aside for the keyboard ---------- */
const typeable=el=>!!el?.matches?.("textarea,input:not([type=checkbox],[type=range],[type=radio],[type=button])");
document.addEventListener("focusin",e=>{e.target.closest(".composer")?.classList.add("open");if(TOUCH&&typeable(e.target))document.body.classList.add("kb")});
document.addEventListener("focusout",()=>setTimeout(()=>{if(!typeable(document.activeElement))document.body.classList.remove("kb")},200));
document.addEventListener("click",e=>{const c=$("#dock .composer.open");if(c&&!e.target.closest(".composer,[data-fillp],[data-example],#ctx")&&!c.querySelector("textarea").value&&!pending().length)c.classList.remove("open")});

/* ---------- gestures ---------- */
const markRead=id=>{const x=sess(id);if(!x)return;S.seen[id]=x.at;post("/api/seen",{id,at:x.at}).catch(()=>{});render()};
const hscroller=(t,stop)=>{for(let e=t;e&&e!==stop&&e!==document.body;e=e.parentElement)if(e.scrollWidth>e.clientWidth+2&&/auto|scroll/.test(getComputedStyle(e).overflowX))return true;return false};
const scrolled=(t,stop)=>{for(let e=t;e;e=e.parentElement){if(e.scrollTop>0&&e.scrollHeight>e.clientHeight)return true;if(e===stop)break}return false};
function look(t,x){
  const phone=PHONE.matches,sheet=t.closest(phone?"#drawer,#mbox,#ctx,.pal-box":"#drawer"),art=t.closest("#artpane"),main=t.closest("#main"),bar=t.closest(".topbar,.tabbar");
  const blocked=!!t.closest("input,textarea,select,video,iframe,.browser img,#dvImg,#brImg,#scImg,.pinlayer.armed,.ftabs,.wbtabs,.artgrip,.vorb,#login")||!!(t.closest(".modal,.pal")&&!sheet);
  if(sheet){const r=sheet.getBoundingClientRect();return{blocked,sheet:phone?sheet:null,side:phone?null:sheet,onHandle:!!t.closest(".dh"),atTop:!scrolled(t,sheet),hscroll:hscroller(t,sheet.parentElement),h:r.height}}
  if(art)return{blocked,canBack:phone,art:true,edge:x<=Gest.EDGE,onBar:!!t.closest(".wbhead")};
  if(!main&&!bar||!phone&&!main)return{blocked:true};
  const row=main&&t.closest(".srow,.trow,.bcard"),arg=curArg();
  return{blocked,canBack:phone&&canBack(),edge:x<=Gest.EDGE,onBar:!!bar,root:phone&&!canBack(),segs:phone&&S.view==="project"&&!!main,row:row?.dataset.sess&&sess(row.dataset.sess)?row:null,
    hscroll:!!main&&hscroller(t,$("#main")),atTop:!scrolled(t,$("#main")),refresh:refreshable()&&!S.refreshing}}
const page=()=>$("#page");
const follow=(el,css)=>{if(!CALM.matches)el.style.transform=css};
/* slide the page off, run the change, and let the next one come in from the other side */
async function leave(dir,go){const p=page();if(p.style.transform)await glide(p,[{transform:p.style.transform,opacity:p.style.opacity||1},{transform:`translateX(${dir*60}%)`,opacity:0}],130);go()}
const settle=(el,to="none")=>{const from=el.style.transform;el.style.transform=el.style.opacity="";if(from)glide(el,[{transform:from},{transform:to}])};
const PTABS=["chat","files","overview"];
const ON={
  tab:{move(d){const ok=nextSpace(d<0?1:-1)!==undefined;follow(page(),`translateX(${ok?d*.7:Gest.rubber(d,40)}px)`)},
    end(ok,g){const dir=Math.sign(g.d),to=ok&&Gest.commits(g.d,innerWidth,g.v,.3)?nextSpace(-dir):undefined;
      if(to===undefined)return settle(page());
      leave(dir,()=>{page().style.transform=page().style.opacity="";setSpace(to);glide(page(),[{transform:`translateX(${-dir*28}px)`,opacity:0},{transform:"none",opacity:1}])})}},
  seg:{next(d){return PTABS[PTABS.indexOf(S.ptab||"chat")+(d<0?1:-1)]},move(d){follow(page(),`translateX(${this.next(d)?d*.7:Gest.rubber(d,40)}px)`)},
    end(ok,g){const to=ok&&Gest.commits(g.d,innerWidth,g.v,.3)&&this.next(g.d);const dir=-Math.sign(g.d);
      to?leave(-dir,()=>{page().style.transform="";$(`#ptab [data-t="${to}"]`).click();glide(page(),[{transform:`translateX(${dir*28}px)`,opacity:0},{transform:"none",opacity:1}])}):settle(page())}},
  back:{el:g=>g.c.art?$("#artpane"):page(),move(d,g){d=Math.max(0,d);follow(this.el(g),`translateX(${d}px)`);if(!g.c.art)page().style.opacity=1-Math.min(.5,d/innerWidth*.6)},
    end(ok,g){const el=this.el(g);if(!ok||!Gest.commits(Math.max(0,g.d),innerWidth,g.v,.33))return settle(el);
      if(g.c.art)glide(el,[{transform:el.style.transform||"none"},{transform:"translateX(100%)"}],160).then(()=>{el.style.visibility="hidden";closeArt();el.style.transform="";setTimeout(()=>el.style.visibility="",340)});else leave(1,goBack)}},
  sheet:{move(d,g){d=Math.max(0,d);g.c.sheet.style.transition="none";g.c.sheet.style.transform=`translateY(${d}px)`},
    end(ok,g){const el=g.c.sheet,from=el.style.transform||"none",reset=()=>{el.style.transform=el.style.transition=""};
      if(ok&&Gest.commits(Math.max(0,g.d),g.c.h,g.v,.3))glide(el,[{transform:from},{transform:"translateY(102%)"}],170).then(()=>{closeTop();el.style.transform="";requestAnimationFrame(()=>requestAnimationFrame(reset))});
      else{reset();glide(el,[{transform:from},{transform:"none"}])}}},
  side:{move(d,g){const el=g.c.side;el.style.transition="none";el.style.transform=`translateX(${Math.max(0,d)}px)`},
    end(ok,g){g.c.side.style.transition=g.c.side.style.transform="";if(ok&&Gest.commits(Math.max(0,g.d),g.c.side.offsetWidth,g.v))closeDrawer()}},
  row:{act(g,d){const x=sess(g.c.row.dataset.sess);return !x?null:d<0?[x.arch?"Unarchive":"Archive",()=>archiveThread(x.r,!x.arch)]:x.unread?["Mark read",()=>markRead(x.id)]:null},
    move(d,g){const r=g.c.row,a=this.act(g,d);
      if(!g.under){r.classList.add("swiping");g.under=document.createElement("div");r.parentElement.append(g.under);const p=r.offsetParent;Object.assign(g.under.style,{left:r.offsetLeft+"px",top:r.offsetTop+"px",width:r.offsetWidth+"px",height:r.offsetHeight+"px"});if(getComputedStyle(r.parentElement).position==="static")r.parentElement.style.position="relative",Object.assign(g.under.style,{left:r.offsetLeft+"px",top:r.offsetTop+"px"})}
      g.under.className=`under ${d<0?"left":""} ${a&&Gest.commits(d,r.offsetWidth,0,.33)?"go":""}`;g.under.textContent=a?a[0]:"";g.under.style.visibility=a?"":"hidden";
      r.style.transform=`translateX(${a?d:Gest.rubber(d,36)}px)`},
    end(ok,g){const r=g.c.row,a=this.act(g,g.d),from=r.style.transform,clean=()=>{r.classList.remove("swiping");r.style.transform="";g.under?.remove()};
      if(ok&&a&&Gest.commits(g.d,r.offsetWidth,g.v,.33))glide(r,[{transform:from},{transform:g.d<0&&a[0]!=="Mark read"?"translateX(-105%)":"none"}],170).then(()=>{clean();S.touchUntil=0;a[1]()});
      else{r.style.transform="";glide(r,[{transform:from},{transform:"none"}]).then(clean)}}},
  pull:{move(d){const y=Gest.rubber(d,130),p=$("#ptr");p.style.opacity=Math.min(1,y/50);p.style.transform=`translateY(${y-80}px)`;p.dataset.lamp=y>=Gest.PULL*.8?"run":"";follow(page(),`translateY(${y}px)`)},
    end(ok,g){const p=$("#ptr"),go=ok&&Gest.rubber(g.d,130)>=Gest.PULL*.8;settle(page());
      const done=()=>{p.style.opacity=0;p.style.transform="";p.dataset.lamp=""};
      if(!go)return done();p.dataset.lamp="run";p.style.opacity=1;p.style.transform="translateY(-30px)";refreshView().finally(done)}},
};
let heldAt=0;
Gest.attach(document,{look,on:ON,busy:()=>{S.touchUntil=Date.now()+450},
  hold(t,x,y){if(topLayer()==="ctx")return true;if(t.closest("input,textarea,select,a[href],#orb"))return false;const it=ctxFor(t);if(!it||!it.length)return false;heldAt=Date.now();ctxMenu(x,y,it);return true}});
/* Android also sends its own contextmenu for the same press */
document.addEventListener("contextmenu",e=>{if(Date.now()-heldAt<900){e.preventDefault();e.stopImmediatePropagation()}},true);
