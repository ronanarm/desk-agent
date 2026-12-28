/* Profiles: separate desks (work, personal, …), each with its own logins, chats and settings. The switcher at the foot of
   the sidebar, and signing Claude Code, Codex and GitHub in. PROF and BASE (which profile this page is) are set at the top
   of index.html; server/profiles.py does the rest. Loaded after sidebar.js. */
"use strict";
S.profiles=[{id:PROF,name:PROF==="main"?"Main":PROF,hue:18,attn:0,busy:0}];S.profBase="";
const profile=()=>S.profiles.find(p=>p.id===PROF)||S.profiles[0];
const pmono=p=>`<span class="mono2 round" style="--h:${+p.hue||0}">${esc((p.name.match(/[\p{L}\p{N}]/u)?.[0]||"?").toUpperCase())}</span>`;
const PHUES=[18,215,150,280,45,340,185];

async function loadProfiles(){
  let r;try{r=await api("/api/profiles")}catch{return}
  S.profiles=r.items;S.profBase=r.projects_base;
  if(!r.items.some(p=>p.id===PROF))return useProfile("main");  // removed from another device
  paintProfiles();
}
function paintProfiles(){
  const me=profile(),n=S.profiles.filter(p=>p.id!==PROF).reduce((a,p)=>a+p.attn,0);  // this profile's own are in the list above
  const label=`Profile: ${me.name}${n?`. ${n} waiting in other profiles`:""}`;
  $$("[data-profiles]").forEach(b=>{b.title=label;b.setAttribute("aria-label",label);patchHTML(b,pmono(me)+(n?`<span class="n">${n}</span>`:""))});
  document.title=document.title.replace(/^(\(\d+\) )?.*/,`$1${S.profiles.length>1?me.name+" · ":""}Desk Agent`);
  if($("#pfList")){patchHTML($("#pfList"),profRows());$("#pfMine").textContent=me.name}
}
/* a profile is its own desk, so the page starts over in it */
function useProfile(id){
  try{sessionStorage.setItem("desk_profile",id);localStorage.setItem("desk_profile",id)}catch{}
  document.body.classList.add("leaving");
  if(location.hash)history.replaceState(null,"","/");
  location.reload();
}

const profRows=()=>S.profiles.map(p=>{
  const on=p.id===PROF,sub=on?"You are here":p.attn?`${p.attn} waiting for you`:p.busy?`${p.busy} running`:p.awake?"Ready":"Asleep, starts when you open it";
  return `<div class="pfrow ${on?"on":""}"><button class="pfgo" data-pfgo="${esc(p.id)}" ${on?'aria-current="true"':""}>${pmono(p)}<span class="mt"><b>${esc(p.name)}</b><small>${esc(sub)}</small></span>${p.attn&&!on?`<span class="count">${p.attn}</span>`:on?icon("check"):""}</button><button class="tbtn" data-pfmore="${esc(p.id)}" aria-label="Options for ${esc(p.name)}">${icon("more")}</button></div>`}).join("");

function profileSheet(){
  showModal(`<h3>Profiles</h3><p class="hint" style="margin:0 0 12px">Each profile has its own accounts, logins, chats, memory and settings.</p>
    <div id="pfList">${profRows()}</div><button class="btn" data-pfnew style="margin-top:10px">${icon("plus")} New profile</button>
    <label class="lbl" style="margin-top:20px">Accounts in <span id="pfMine">${esc(profile().name)}</span></label><div id="pfAcc"><div class="hint">Checking…</div></div>
    <div class="mfoot"><button class="btn" data-pfvault>Website logins</button><button class="btn primary" data-pfclose>Done</button></div>`);
  loadProfiles();loadAccounts();
}
async function loadAccounts(){
  let r;try{r=await api("/api/signin")}catch(e){if($("#pfAcc"))$("#pfAcc").innerHTML=`<div class="merr">${esc(e.message)}</div>`;return}
  if(!$("#pfAcc"))return;
  $("#pfAcc").innerHTML=r.items.map(a=>`<div class="pfacc" data-acc="${a.tool}"><span class="mt"><b>${esc(a.label)}</b><small>${esc(!a.installed?"Not installed on this machine":a.signed_in?a.who||"Signed in":"Not signed in")}</small></span>${a.installed?`<button class="btn sm ${a.signed_in?"":"primary"}" data-pfsign="${a.tool}">${a.signed_in?"Switch account":"Sign in"}</button>`:""}</div>`).join("");
}

/* the tool's own login, run on the desk machine: open its link here, then paste the code back or type the one shown */
async function signIn(tool,name){
  S.signing=tool;
  showModal(`<h3>Sign in to ${esc(name)}</h3><div id="siBox"><p class="hint">Getting a sign-in link…</p></div><div class="mfoot"><button class="btn" data-pfback>Back</button></div>`);
  S.onDismiss=()=>{if(S.signing===tool)api("/api/signin/"+tool,{method:"DELETE"}).catch(()=>{});S.signing=null};
  const here=()=>S.signing===tool&&$("#siBox");
  const show=v=>{
    if(!here())return;
    if(v.state==="done"){S.signing=null;toast(`Signed in to ${name}`);refreshExecs();return profileSheet()}
    if(v.state==="failed"||!v.url){$("#siBox").innerHTML=`<div class="merr">${esc(v.message||"No sign-in link appeared.")}</div><button class="btn" data-pfsign="${tool}">Try again</button>`;return}
    if(!$("#siGo"))$("#siBox").innerHTML=`${v.code?`<p class="hint">Copy this code, then enter it on the page that opens.</p><div class="row sicode"><b class="mono">${esc(v.code)}</b><button class="btn sm" data-pfcopy="${esc(v.code)}">Copy</button></div>`:`<p class="hint">Sign in with the account for ${esc(profile().name)}, then paste the code it gives you.</p>`}
      <a class="btn primary" id="siGo" href="${esc(v.url)}" target="_blank" rel="noopener">Open the sign-in page</a>
      ${v.paste?`<label class="lbl" for="siCode">Code</label><div class="row"><input class="f" id="siCode" autocomplete="off" spellcheck="false" style="flex:1"><button class="btn" id="siSend">Finish</button></div>`:`<p class="hint">This finishes on its own once you approve.</p>`}<div class="merr" id="siErr"></div>`;
    $("#siErr").textContent=v.paste?v.message:"";
    if(v.paste&&!$("#siSend").onclick){
      const send=async()=>{const c=$("#siCode").value.trim();if(!c)return;$("#siSend").disabled=true;
        try{show(await post(`/api/signin/${tool}/code`,{code:c}))}catch(e){if(here()&&$("#siErr"))$("#siErr").textContent=e.message}
        if($("#siSend"))$("#siSend").disabled=false};
      $("#siSend").onclick=send;onEnter($("#siCode"),send)}
  };
  try{show(await post("/api/signin/"+tool))}catch(e){return show({state:"failed",message:e.message})}
  while(here()&&$("#siGo")){await new Promise(r=>setTimeout(r,2000));if(!here())return;try{const v=await api("/api/signin/"+tool);if(v.state!=="waiting")show(v)}catch{}}
}

function newProfile(){
  let hue=PHUES[S.profiles.length%PHUES.length];
  showModal(`<h3>New profile</h3><p class="hint" style="margin:0">It starts signed out of everything, with no chats.</p>
    <label class="lbl" for="pfName">Name</label><input class="f" id="pfName" placeholder="Work" maxlength="40" autocomplete="off">
    <label class="lbl">Colour</label><div class="pfhues">${PHUES.map(h=>`<button class="pfhue" data-pfhue="${h}" style="--h:${h}" aria-label="Colour ${h}" aria-pressed="${h===hue}"></button>`).join("")}</div>
    <details class="pfadv"><summary>Folders</summary><label class="lbl" for="pfRoot">Projects folder</label><input class="f" id="pfRoot" placeholder="${esc(S.profBase)}work" autocomplete="off" spellcheck="false">
      <label class="lbl" for="pfClaude">Use an existing Claude Code config folder</label><input class="f" id="pfClaude" placeholder="Leave empty for a new, separate login" autocomplete="off" spellcheck="false"></details>
    <div class="merr" id="pfErr"></div><div class="mfoot"><button class="btn" data-pfback>Back</button><button class="btn primary" id="pfMake">Create and open</button></div>`);
  $$("[data-pfhue]").forEach(b=>b.onclick=()=>{hue=+b.dataset.pfhue;$$("[data-pfhue]").forEach(x=>x.setAttribute("aria-pressed",x===b))});
  const make=async()=>{$("#pfMake").disabled=true;
    try{const p=await post("/api/profiles",{name:$("#pfName").value,hue,projects_root:$("#pfRoot").value,claude_dir:$("#pfClaude").value});
      try{sessionStorage.setItem("desk_profile_new","1")}catch{}useProfile(p.id)}
    catch(e){$("#pfErr").textContent=e.message;$("#pfMake").disabled=false}};
  $("#pfMake").onclick=make;onEnter($("#pfName"),make);$("#pfName").focus();
}
function profileMenu(el,id){
  const p=S.profiles.find(x=>x.id===id),r=el.getBoundingClientRect();if(!p)return;
  const edit=b=>api("/api/profiles/"+id,{method:"PATCH",body:b}).then(loadProfiles,e=>toast(e.message));
  ctxMenu(r.left,r.bottom+4,[
    {label:"Rename…",run:()=>askText("Rename profile",p.name).then(n=>{if(n)edit({name:n}).then(profileSheet);else profileSheet()})},
    {label:"Next colour",run:()=>edit({hue:PHUES[(PHUES.indexOf(p.hue)+1)%PHUES.length]})},
    ...(id==="main"?[]:[null,{label:"Remove…",danger:true,run:async()=>{
      if(!await askSure(`Remove ${p.name}?`,"It leaves this list and its schedules stop. Its chats and logins are set aside in desk's data folder (profiles/.removed), not deleted. Project files stay where they are.","Remove"))return profileSheet();
      try{await api("/api/profiles/"+id,{method:"DELETE"});if(id===PROF)return useProfile("main");await loadProfiles()}catch(e){toast(e.message)}profileSheet()}}])]);
}
document.addEventListener("click",e=>{
  const q=s=>e.target.closest(s);let m;
  if(q("[data-profiles]")){e.stopPropagation();return profileSheet()}
  if(m=q("[data-pfgo]")){if(m.dataset.pfgo===PROF)return closeModal();return useProfile(m.dataset.pfgo)}
  if(m=q("[data-pfmore]")){e.stopPropagation();return profileMenu(m,m.dataset.pfmore)}
  if(q("[data-pfnew]"))return newProfile();
  if(m=q("[data-pfsign]"))return signIn(m.dataset.pfsign,{claude:"Claude Code",codex:"Codex",gh:"GitHub"}[m.dataset.pfsign]);
  if(m=q("[data-pfcopy]"))return copyText(m.dataset.pfcopy);
  if(q("[data-pfback]")){const f=S.onDismiss;S.onDismiss=null;f&&f();return profileSheet()}
  if(q("[data-pfvault]")){closeModal();return setView("vault")}
  if(q("[data-pfclose]"))return closeModal();
},true);
document.addEventListener("DOMContentLoaded",()=>{paintProfiles();loadProfiles();
  setInterval(()=>{if(document.visibilityState==="visible")loadProfiles()},30000);
  try{if(sessionStorage.getItem("desk_profile_new")){sessionStorage.removeItem("desk_profile_new");profileSheet()}}catch{}});
