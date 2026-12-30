/* The session list: the sidebar on a desktop, the home screen on a phone. What needs you comes first as cards you can
   answer in place, then pinned, working and everything else by day. Projects are "spaces" along the bottom.
   Loaded after shell.js; index.html calls projNav() and paintSessions(). */
"use strict";
const store=(k,v)=>{try{if(v===undefined)return localStorage.getItem(k);v===null?localStorage.removeItem(k):localStorage.setItem(k,v)}catch{return null}};
S.space=store("desk_space");  // null: every project
S.needsAll=false;S.navQ="";
const inSpace=x=>S.space===null||x.proj===S.space;
const spaceName=()=>S.space===null?"All spaces":pname(S.space);
const hueOf=p=>{let h=0;for(const c of p||"")h=(h*31+c.charCodeAt(0))>>>0;return h%360};
const mono=p=>{const w=pname(p).split(/[\s_.-]+|(?<=[a-z])(?=[A-Z])/).filter(Boolean);return((w[0]?.[0]||"?")+(w[1]?.[0]||w[0]?.[1]||"")).toUpperCase()};
const isPinned=x=>!!(x.r.meta||{}).pinned;
const lineOf=s=>String(s||"").replace(/[#*`>_]/g,"").replace(/\s+/g," ").trim();
const statusLine=x=>x.attn?lineOf(x.g?x.r.question:x.last.question)||"Needs you"
  :x.busy?lineOf(prettyProg(S.progress[x.last.id])||(x.g?(x.r.meta||{}).last_thought:""))||"Working…"
  :x.failed?"Failed":x.g?lineOf((x.r.meta||{}).last_thought)||x.r.status:x.last.status==="cancelled"?"Stopped":lineOf(x.last.summary)||"Done";

function row(x){
  const pinned=isPinned(x);
  return `<button class="srow ${S.view==="session"&&S.sess===x.id?"on":""} ${x.unread?"unread":""}" data-sess="${x.id}" title="${esc((x.full||x.title).slice(0,200))} · ${sstate(x)}"><span class="${sglyph(x)}"></span><span class="smain"><span class="sn">${esc(x.title)}</span>${S.subtext?`<span class="ss"><i class="pdot" style="--h:${hueOf(x.proj)}"></i>${S.space===null?`<span class="sp">${esc(pname(x.proj))}</span> · `:""}<span class="sl">${esc(subLine(x,statusLine(x)).slice(0,140))}</span></span>`:""}</span>${x.q?`<span class="sq">+${x.q}</span>`:""}${!S.subtext&&S.space===null?`<i class="pdot solo" style="--h:${hueOf(x.proj)}" title="${esc(pname(x.proj))}"></i>`:""}<span class="sa">${x.attn?"you":agoS(x.at)}</span><span class="ract" aria-hidden="true"><span data-pin="${x.id}" data-on="${pinned?0:1}" title="${pinned?"Unpin":"Pin"}">${icon("pin")}</span><span data-arch="${x.id}" title="Archive">${icon("archive")}</span></span></button>`;
}

/* a card for something waiting on you, answerable without opening it */
function needCard(x){
  const t=x.g?null:x.last,m=(t?.meta)||{},opts=m.question_options||[];
  let act;
  if(x.g)act=x.r.status==="paused"?`<button class="btn sm primary" data-goal-act="resume" data-id="${x.id}">Resume</button>`
    :`<input class="f" placeholder="Answer…" data-answer-goal="${x.id}"><button class="btn sm primary" data-send-goal="${x.id}">Send</button>`;
  else if(m.question_kind==="approval")act=`<button class="btn sm primary" data-approve="${t.id}">Approve</button><button class="btn sm" data-reject="${t.id}">Reject</button>`;
  else if(opts.length)act=opts.slice(0,3).map(o=>`<button class="btn sm" data-opt="${t.id}" data-val="${esc(o)}">${esc(o)}</button>`).join("");
  else act=`<input class="f" placeholder="Reply…" data-answer-task="${t.id}"><button class="btn sm primary" data-send-task="${t.id}">Send</button>`;
  return `<div class="ncard" data-need="${x.id}"><button class="nhead" data-sess="${x.id}"><span class="nt">${esc(x.title)}</span><span class="na">${agoS(x.at)}</span></button>
    <p class="nq">${esc(statusLine(x))}</p><div class="answer" data-stop>${act}</div><div class="nfoot"><i class="pdot" style="--h:${hueOf(x.proj)}"></i>${esc(pname(x.proj))}</div></div>`;
}

const sec=(title,extra="")=>`<div class="lsec"><span>${title}</span>${extra}</div>`;
/* max: how many of the older sessions show before "more" */
function listHtml(max=12){
  const q=S.navQ.toLowerCase(),f=S.sfilt;
  let all=sessionList().filter(x=>!x.arch&&inSpace(x)&&(!q||`${x.title} ${x.full} ${pname(x.proj)}`.toLowerCase().includes(q))).sort((a,b)=>b.at-a.at);
  const need=all.filter(x=>x.attn),rest=all.filter(x=>!x.attn);
  let h="";
  if(need.length){
    const shown=S.needsAll?need:need.slice(0,1);
    h+=sec(`Needs you <b class="count">${need.length}</b>`,need.length>1?`<button class="link" data-needs>${S.needsAll?"Stack":`Show all ${need.length}`}</button>`:"")
      +`<div class="needs-stack ${!S.needsAll&&need.length>1?"folded":""}">${shown.map(needCard).join("")}</div>`;
  }
  const pin=rest.filter(isPinned);if(pin.length)h+=sec("Pinned")+pin.map(row).join("");
  const others=rest.filter(x=>!isPinned(x));
  const work=others.filter(x=>x.busy);if(work.length)h+=sec("Working")+work.map(row).join("");
  let idle=others.filter(x=>!x.busy);
  if(f==="active")idle=idle.filter(x=>x.unread||Date.now()/1000-(S.opened[x.id]||0)<300);
  const day=new Date().setHours(0,0,0,0)/1000,groups=[["Today",idle.filter(x=>x.at>=day)],["Yesterday",idle.filter(x=>x.at<day&&x.at>=day-86400)],["Earlier",idle.filter(x=>x.at<day-86400)]];
  let left=S.more.all||q?Infinity:max;const total=idle.length;
  for(const[name,L]of groups){const s=L.slice(0,Math.max(0,left));left-=s.length;if(s.length)h+=sec(name)+s.map(row).join("")}
  if(total>max&&!q)h+=`<button class="smore" data-smore="all">${S.more.all?"Show less":`${total-max} more`}</button>`;
  if(!h)h=`<div class="hint lempty">${q?"Nothing matches.":f==="active"?"Nothing running or waiting.":"No sessions yet. Start one with C."}</div>`;
  return h;
}

/* the dock of projects, each with a count of what it is waiting on you for */
function spacesHtml(){
  const b=(key,label,content,n,on,extra="")=>`<button class="space ${on?"on":""}" data-space="${esc(key)}" title="${esc(label)}" aria-label="${esc(label)}${n?`, ${n} need you`:""}" ${extra}>${content}${n?`<span class="n">${n}</span>`:""}</button>`;
  return b("*","All spaces",icon("grid"),0,S.space===null)
    +navSpaces().map(p=>b(p,pname(p),`<span class="mono2" style="--h:${hueOf(p)}">${esc(mono(p))}</span>${pBusy(p)?`<i class="live"></i>`:""}`,pAttn(p),S.space===p,`data-pspace="${esc(p)}"`)).join("")
    +`<button class="space add" data-addproj title="Add project" aria-label="Add project">${icon("plus")}</button>`;
}
function setSpace(p){S.space=p;S.needsAll=false;S.more.all=false;store("desk_space",p);projNav();
  if(!PHONE.matches)glide($("#sessNav"),[{opacity:0,transform:"translateY(6px)"},{opacity:1,transform:"none"}],240)}
/* the light behind the glass takes the colour of the space you're in */
const tint=()=>document.documentElement.style.setProperty("--sp",S.space===null?"var(--accent)":`hsl(${hueOf(S.space)} 55% 55%)`);
const allSpaces=()=>[null,...navSpaces()];
const nextSpace=dir=>{const L=allSpaces(),i=L.indexOf(S.space)+dir;return i<0||i>=L.length?undefined:L[i]};
function spaceMenu(el){
  const r=el.getBoundingClientRect(),p=S.space;
  ctxMenu(r.left,r.bottom+4,[{label:(p===null?"✓ ":"")+"All spaces",run:()=>setSpace(null)},...navSpaces().map(q=>({label:(p===q?"✓ ":"")+pname(q)+(S.missing?.[q]?" (folder not found)":""),run:()=>setSpace(q)})),null,
    p!==null&&{label:"Open project page",run:()=>setView("project",p)},p!==null&&{label:"New session here",run:()=>newSess(p)},p&&{label:"Copy path",run:()=>copyText(p)},p&&p!==PERS()&&{label:"Remove from desk…",danger:true,run:()=>removeProjectModal(p)},
    {label:"Add project…",run:()=>addProjectModal()},null,{label:(S.subtext?"✓ ":"")+"Show summary under chats",run:()=>setSubtext(!S.subtext)}].filter(x=>x||x===null));
}

/* the bar at the bottom: a slice per Claude and ChatGPT account, filled by its limit closest to full */
function paintStatus(){
  const b=$("#statusBtn");if(!b)return;
  const A=accts(S.usage?.subscriptions),on=!!A.length,html=on?useBar(A):"";
  for(const [sel,h] of [["#stBar",html],["#tabUse",html],["#useMenu",on?useList(A):""]]){const el=$(sel);el.hidden=!on;if(el._h!==h){el._h=h;el.innerHTML=h}}
  $("#stLabel").hidden=$("#stVal").hidden=on;
  $("#stLabel").textContent=S.netDown?"Offline":"desk";$("#stVal").textContent=$("#conn").textContent;
}

function paintList(box,max){
  if(!box)return;
  if(S.space!==null&&S.loaded&&!navSpaces().includes(S.space))S.space=null;
  patchHTML(box,S.loaded?listHtml(max):waitHtml(5));
}
function projNav(){
  paintList($("#sessNav"),12);
  const t=$("#spaceName");if(t)t.textContent=spaceName();
  tint();
  [$("#spaces"),$("#tabSpaces")].forEach(el=>patchHTML(el,S.loaded?spacesHtml():""));
  $$("[data-sf]").forEach(b=>b.classList.toggle("on",b.dataset.sf===S.sfilt));
  paintStatus();paintSessions();
}
function paintSessions(){
  if(!$("#sessPage"))return;
  paintList($("#sessPage"),20);
  const t=$("#phoneSpace");if(t)t.textContent=spaceName();
  $$("[data-sf]").forEach(b=>b.classList.toggle("on",b.dataset.sf===S.sfilt));
}

/* the phone's home screen */
VIEWS.sessions=(page,full)=>{
  if(!full&&$("#sessPage")){projNav();return}
  page._k="sessions";
  const tile=(v,ic,label)=>`<button class="qt" data-view="${v}">${icon(ic)}<span>${label}</span></button>`;
  page.innerHTML=`<h1 class="vt">Sessions</h1><div class="phead2"><button class="spacebtn" data-spacemenu><b id="phoneSpace">${esc(spaceName())}</b>${icon("down")}</button><span class="spacer"></span><div class="seg"><button data-sf="all">All</button><button data-sf="active">Active</button></div></div>
    <div class="qtiles">${tile("home","sun","Today")}${tile("goals","goal","Goals")}${tile("backlog","board","Backlog")}${tile("memory","memory","Memory")}</div><div id="sessPage"></div>`;
  projNav();
};

/* ---------- pin, archive, spaces, the status menu, hiding and resizing ---------- */
const pinThread=(r,on)=>post(`/api/threads/${r.id}/pin`,{pinned:on}).then(()=>{r.meta={...(r.meta||{}),pinned:on};render()},e=>toast(e.message));
function statusOpen(on){const m=$("#statusMenu"),b=$("#statusBtn");on=on??m.hidden;m.hidden=!on;b.setAttribute("aria-expanded",on)}
function toggleNav(on){
  const hidden=on??!document.body.classList.contains("nav-hidden");
  document.body.classList.toggle("nav-hidden",hidden);document.body.classList.remove("nav-peek");store("desk_nav_hidden",hidden?"1":null);
}
document.addEventListener("click",e=>{
  const t=e.target;
  const pin=t.closest("[data-pin]"),arch=t.closest("[data-arch]");
  if(pin||arch){e.stopPropagation();e.preventDefault();const x=sess((pin||arch).dataset.pin||arch.dataset.arch);if(x)pin?pinThread(x.r,pin.dataset.on==="1"):archiveThread(x.r,true);return}
  if(t.closest("[data-needs]")){e.stopPropagation();S.needsAll=!S.needsAll;projNav();return}
  const sp=t.closest("[data-space]");if(sp){e.stopPropagation();return setSpace(sp.dataset.space==="*"?null:sp.dataset.space)}
  const sm=t.closest("[data-spacemenu]");if(sm){e.stopPropagation();return spaceMenu(sm)}
  if(t.closest("#statusBtn")){e.stopPropagation();return statusOpen()}
  if(t.closest("#hideNav,#showNav")){e.stopPropagation();return toggleNav()}
  if(!t.closest("#statusMenu")||t.closest("[data-view],#updPill"))statusOpen(false);
},true);
document.addEventListener("keydown",e=>{
  if((e.metaKey||e.ctrlKey)&&e.key==="\\"){e.preventDefault();return toggleNav()}
  if(e.key==="Escape"&&!$("#statusMenu").hidden){e.stopImmediatePropagation();statusOpen(false);$("#statusBtn").focus();return}
  if(e.target.matches("input,textarea,select,[contenteditable]")||e.metaKey||e.ctrlKey||e.altKey||topLayer())return;
  if(/^[1-9]$/.test(e.key)){const L=allSpaces();if(e.key-1<L.length){e.preventDefault();setSpace(L[e.key-1])}}
},true);
$("#navQ").addEventListener("input",e=>{S.navQ=e.target.value.trim();projNav()});
$("#navQ").addEventListener("keydown",e=>{
  if(e.key==="Enter"){const b=$("#sessNav [data-sess]");if(b){e.preventDefault();setView("session",b.dataset.sess)}}
  else if(e.key==="Escape"){e.stopPropagation();e.target.value=S.navQ="";e.target.blur();projNav()}
});
if(store("desk_nav_hidden"))document.body.classList.add("nav-hidden");
$("#navPeek").addEventListener("mouseenter",()=>document.body.classList.add("nav-peek"));
$("#nav").addEventListener("mouseleave",()=>{if($("#statusMenu").hidden)document.body.classList.remove("nav-peek")});
{const grip=$("#navGrip"),set=w=>{w=Math.max(232,Math.min(420,w));document.documentElement.style.setProperty("--navw",w+"px");return w};
  const saved=+store("desk_navw");if(saved)set(saved);
  grip.addEventListener("pointerdown",e=>{e.preventDefault();grip.setPointerCapture(e.pointerId);grip.classList.add("drag");
    const move=ev=>store("desk_navw",set(ev.clientX)),up=()=>{grip.classList.remove("drag");grip.removeEventListener("pointermove",move)};
    grip.addEventListener("pointermove",move);grip.addEventListener("pointerup",up,{once:true})})}
