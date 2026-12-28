/* The Workbench: one inspector beside the conversation for everything an agent touches. Files, the browser, this
   machine's screen, the branch's changes, the steps taken, and handing the session off. #artpane holds it. */
"use strict";
const WB={tab:"files",sets:{},ctx:"",gen:0,br:{id:"",live:false,sessions:[],sig:""},sc:{paused:false,control:false,url:""},ch:{id:"",path:null}};
const WB_TABS=[["files","file","Files"],["browser","globe","Browser"],["screen","screen","Screen"],["changes","diff","Changes"],["steps","steps","Steps"],["handoff","handoff","Hand off"]];
const benchOpen=()=>document.body.classList.contains("art-open");
const tokenQ=()=>token()?"&token="+encodeURIComponent(token()):"";
const authHead=()=>token()?{Authorization:"Bearer "+token()}:{};
const curSession=()=>S.view==="session"&&S.sess&&S.sess!=="new"?sess(S.sess):null;
const ib=(id,ic,label,extra="")=>`<button class="tbtn" id="${id}" title="${label}" aria-label="${label}" ${extra}>${icon(ic)}</button>`;
const empty=(ic,title,text="")=>`<div class="wbempty">${icon(ic)}<b>${title}</b>${text?`<p>${text}</p>`:""}</div>`;

function copyOut(text){
  const old=()=>{const t=document.createElement("textarea");t.value=text;t.style.cssText="position:fixed;opacity:0";document.body.append(t);t.select();
    let ok=false;try{ok=document.execCommand("copy")}catch{}t.remove();return ok?Promise.resolve():Promise.reject()};
  return navigator.clipboard?navigator.clipboard.writeText(text).catch(old):old();
}

/* ---------- the frame ---------- */
function frameBench(){
  const pane=$("#artpane");if(pane.querySelector(".wbhead"))return;
  pane.innerHTML=`<div class="artgrip" id="artGrip"></div><div class="wbhead"><div class="wbtabs" role="tablist" aria-label="Workbench"><i class="thumb" aria-hidden="true"></i>${WB_TABS.map(([k,ic,l])=>`<button role="tab" data-wb="${k}" title="${l}">${icon(ic)}<span>${l}</span></button>`).join("")}</div>
    ${ib("wbFull","expand","Full width")}${ib("vX","x","Close")}</div><div class="wbbody" id="wbBody"></div>`;
  $("#vX").onclick=closeArt;
  $("#wbFull").onclick=()=>benchFull(!document.body.classList.contains("wb-full"));
  const grip=$("#artGrip");grip.onpointerdown=e=>{grip.setPointerCapture(e.pointerId);grip.classList.add("drag")};
  grip.onpointermove=e=>{if(grip.classList.contains("drag"))document.documentElement.style.setProperty("--artw",Math.max(340,Math.min(innerWidth-520,innerWidth-e.clientX))+"px")};
  grip.onpointerup=()=>grip.classList.remove("drag");
  pane.onclick=benchClick;
}
function benchFull(on){
  const pane=$("#artpane"),from=pane.getBoundingClientRect();
  document.body.classList.toggle("wb-full",on);const b=$("#wbFull");if(!b)return;
  grow(pane,from);setTimeout(moveThumb,340);
  b.innerHTML=icon(on?"collapse":"expand");b.title=on?"Exit full width":"Full width";b.setAttribute("aria-label",b.title);
}
function openBench(tab){
  frameBench();document.body.classList.add("art-open");showTab(tab||WB.tab);
}
function toggleBench(){benchOpen()?closeArt():openBench()}
/* what's inside stays while the pane slides away, then goes */
function closeArt(){
  document.body.classList.remove("art-open","wb-full");WB.gen++;WB.ctx="";
  const clear=()=>{if(!benchOpen())$("#artpane").innerHTML=""};CALM.matches?clear():setTimeout(clear,340);
}
/* into and out of full width: the pane itself stretches from one rectangle to the other */
function grow(pane,from){
  const to=pane.getBoundingClientRect();if(PHONE.matches||CALM.matches||!pane.animate||!from.width)return;
  const box=r=>({left:r.left+"px",top:r.top+"px",width:r.width+"px",height:r.height+"px"});
  Object.assign(pane.style,{position:"fixed",right:"auto",bottom:"auto",margin:"0",zIndex:38});
  const run=pane.animate([box(from),box(to)],{duration:340,easing:EASE,fill:"forwards"});  // held until the styles are back, or one frame snaps
  const done=()=>{["position","right","bottom","margin","zIndex"].forEach(k=>pane.style[k]="");run.cancel()};
  run.finished.then(done,()=>{});
}
/* the highlight slides to the tab you picked */
function moveThumb(){
  const on=$(".wbtabs button.on"),t=$(".wbtabs .thumb");if(!on||!t)return;
  Object.assign(t.style,{width:on.offsetWidth+"px",height:on.offsetHeight+"px",transform:`translate(${on.offsetLeft}px,${on.offsetTop}px)`});
}
addEventListener("resize",()=>benchOpen()&&moveThumb());
/* which conversation (or project folder) the pane is about */
const ctxNow=()=>curSession()?.id||(S.view==="project"?"p:"+S.proj:"");
function showTab(tab){
  const changed=tab!==WB.tab;WB.tab=tab;WB.gen++;WB.ctx=ctxNow();
  $$("[data-wb]").forEach(b=>{const on=b.dataset.wb===tab;b.classList.toggle("on",on);b.setAttribute("aria-selected",on)});
  moveThumb();setTimeout(moveThumb,340);
  const body=$("#wbBody");body._h="";body.className="wbbody wb-"+tab;body.innerHTML="";
  if(changed)glide(body,[{opacity:0,transform:"translateY(6px)"},{opacity:1,transform:"none"}],220);
  ({files:paintFiles,browser:paintBrowser,screen:paintScreen,changes:paintChanges,steps:paintSteps,handoff:paintHandoff})[tab](body);
}
/* called after every render: follow the conversation on screen */
function wbSync(){
  if(!benchOpen()||!$("#wbBody"))return;
  if(ctxNow()!==WB.ctx)return showTab(WB.tab);
  if(WB.tab==="steps")paintSteps($("#wbBody"));
  else if(WB.tab==="files"&&!set().active)paintFiles($("#wbBody"));
}

/* ---------- files ---------- */
const set=key=>{const k=key??WB.ctx;return WB.sets[k]=WB.sets[k]||{tabs:[],active:"",src:false,narrow:false,pins:{}}};
/* everything this conversation made or showed, newest last wins */
function ctxFiles(){
  const x=curSession();
  if(x){const m=new Map();(x.g?tasks().filter(t=>t.goal_id===x.id).sort((a,b)=>a.updated_at-b.updated_at):x.turns).forEach(t=>[...taskFiles(t),...shownFiles(t)].forEach(a=>m.set(a.path,a)));
    return[...m.values()].reverse().map(a=>({path:a.path,review:a.review,open:()=>openViewer(a.tid,a.path)}))}
  if(S.view==="project"){const dir=S.fsub?S.fsub.replace(/\/?$/,"/"):"";return(S.fentries||[]).filter(e=>!e.dir).map(e=>({path:dir+e.name,open:()=>openProjFile(S.proj,dir+e.name)}))}
  return[];
}
function addFile(ctx,f){
  const s=set(ctx),had=s.tabs.find(t=>t.key===f.key);had?Object.assign(had,f):s.tabs.push(f);s.active=f.key;s.src=false;
  frameBench();document.body.classList.add("art-open");WB.sets[ctx]=s;showTab("files");
  if(WB.ctx!==ctx){WB.sets[WB.ctx]=s}  // opened from a list elsewhere: keep it beside whatever is on screen
}
function openViewer(id,path){addFile(ctxNow(),{key:`t:${id}|${path}`,path,url:fileUrl(id,path),dl:fileUrl(id,path,true),link:{task_id:id,path}})}
function openProjFile(root,path){addFile(ctxNow(),{key:`p:${root}|${path}`,path,url:projFileUrl(root,path),dl:projFileUrl(root,path,true),link:{root,path}})}
function closeFile(key){
  const s=set(),i=s.tabs.findIndex(t=>t.key===key);if(i<0)return;s.tabs.splice(i,1);
  if(s.active===key){s.active=s.tabs[Math.min(i,s.tabs.length-1)]?.key||"";s.src=false}
  showTab("files");
}
function addMenu(btn){
  const r=btn.getBoundingClientRect(),F=ctxFiles();
  if(!F.length)return toast("No files in this conversation yet");
  ctxMenu(r.left,r.bottom+4,F.slice(0,30).map(f=>({label:f.path,run:f.open})));
}
function paintFiles(body){
  const s=set(),f=s.tabs.find(t=>t.key===s.active);
  const tabs=s.tabs.length?`<div class="ftabs">${s.tabs.map(t=>`<span class="ftab ${t.key===s.active?"on":""}"><button data-ftab="${esc(t.key)}" title="${esc(t.path)}">${esc(t.path.split("/").pop())}</button><button data-fclose="${esc(t.key)}" aria-label="Close ${esc(t.path.split("/").pop())}" title="Close">${icon("x")}</button></span>`).join("")}${ib("fAdd","plus","Open another file")}</div>`:"";
  if(!f){const F=ctxFiles();
    body.innerHTML=tabs+(F.length?`<div class="flist2"><h3>${curSession()?"Files in this session":"Files in this folder"}</h3>${F.slice(0,60).map((a,i)=>`<button data-fpick="${i}">${icon("file")}<span>${esc(a.path)}</span>${a.review?`<b class="rvb">Review</b>`:""}</button>`).join("")}</div>`
      :empty("file",curSession()?"No files yet":"Nothing open",curSession()?"Files the agent makes or shows appear here.":"Open a session, or a file from a project."));
    return}
  const path=f.path,isHtml=/\.html?$/i.test(path),isMd=/\.md$/i.test(path),isText=!IMG.test(path)&&!/\.(mp4|webm|mov|pdf|zip)$/i.test(path);
  body.innerHTML=tabs+`<div class="ftool"><span class="fpath mono">${esc(path)}</span><span class="spacer"></span>
    ${isHtml||isMd?`<button class="btn sm ghost" id="vSrc">${s.src?"Preview":"Source"}</button>`:""}
    ${(isHtml||isMd||IMG.test(path))&&curSession()?ib("vPin","comment","Comment on the preview",'aria-pressed="false"'):""}
    ${isHtml||isMd?ib("vWidth",s.narrow?"desktop":"phone",s.narrow?"Desktop width":"Mobile width"):""}
    ${isText?ib("vCopy","copy","Copy contents","hidden"):""}
    <a class="tbtn" href="${f.dl}" download title="Download" aria-label="Download">${icon("download")}</a></div>
    <div class="vstage ${s.narrow?"narrow":""}"><div class="vbody" id="vBody">Loading…</div><div class="pinlayer" id="pinLayer" hidden></div></div><div class="pinbar" id="pinBar" hidden></div>`;
  S.artLink=f.link;paintPins();loadFile(f,s,WB.gen);
}
async function loadFile(f,s,gen){
  const {url,path,link}=f,stale=()=>gen!==WB.gen,body=$("#vBody"),isHtml=/\.html?$/i.test(path),isMd=/\.md$/i.test(path);
  if(IMG.test(path)){body.innerHTML=`<img src="${url}" alt="${esc(path)}">`;return}
  if(/\.(mp4|webm|mov)$/i.test(path)){body.innerHTML=`<video src="${url}" controls playsinline style="width:100%;max-height:100%"></video>`;return}
  let site="";if(isHtml)try{site=(await api("/api/artifact-url",{method:"POST",body:JSON.stringify(link)})).url}catch{}
  if(stale())return;
  /* its own origin gets cookies and storage; without one the page stays in an opaque sandbox */
  const frame=()=>{body.className="vbody fill";body.innerHTML=site?`<iframe sandbox="allow-scripts allow-forms allow-modals allow-same-origin" src="${site}" title="${esc(path)}"></iframe>`:`<iframe sandbox="allow-scripts allow-forms allow-modals" src="${url}" title="${esc(path)}"></iframe>`};
  try{
    if(isHtml&&!s.src)frame();
    const r=await fetch(url);if(stale())return;
    if(!r.ok){body.className="vbody";body.textContent="This file no longer exists or is too large to preview.";return}
    if(!/^text\/|json|xml|javascript|yaml|x-sh|csv/.test(r.headers.get("content-type")||"")){body.className="vbody";body.innerHTML=`<p class="hint">No preview for this file type. Use Download.</p>`;return}
    const raw=(await r.text()).slice(0,300000);if(stale())return;
    if(!isHtml||s.src){body.className="vbody";body.innerHTML=s.src||!isMd?`<pre>${esc(raw)}</pre>`:`<div class="md">${md(raw)}</div>`}
    const c=$("#vCopy");if(c){c.hidden=false;c.onclick=()=>copyOut(raw).then(()=>{c.innerHTML=icon("check");setTimeout(()=>c.innerHTML=icon("copy"),1200);toast("Copied")},()=>toast("Couldn't copy"))}
  }catch{if(!stale()){body.className="vbody";body.textContent="Couldn't load this file."}}
}
/* comments pinned to a preview, sent back to the session in one message */
const pinsOf=()=>{const s=set();return s.pins[s.active]=s.pins[s.active]||[]};
function paintPins(){
  const layer=$("#pinLayer"),bar=$("#pinBar");if(!layer)return;
  const P=pinsOf(),on=$("#vPin")?.getAttribute("aria-pressed")==="true";
  layer.hidden=!on&&!P.length;layer.classList.toggle("armed",on);
  layer.innerHTML=P.map((p,i)=>`<span class="pinmark" style="left:${p.x}%;top:${p.y}%" title="${esc(p.text)}">${i+1}</span>`).join("");
  bar.hidden=!P.length;
  bar.innerHTML=P.map((p,i)=>`<div><b>${i+1}</b><span>${esc(p.text)}</span><button class="tbtn" data-unpin="${i}" aria-label="Remove comment ${i+1}">${icon("x")}</button></div>`).join("")+`<button class="btn sm primary" id="pinSend">Send to session</button>`;
  layer.onclick=async e=>{if(!on)return;const r=layer.getBoundingClientRect(),x=Math.round((e.clientX-r.left)/r.width*100),y=Math.round((e.clientY-r.top)/r.height*100);
    const text=await askText("Comment","",{ok:"Pin"});if(text){pinsOf().push({x,y,text});paintPins()}};
}
async function sendPins(){
  const x=curSession(),s=set(),f=s.tabs.find(t=>t.key===s.active),P=pinsOf();if(!x||!f||!P.length)return;
  const text=`Feedback on ${f.path}:\n`+P.map((p,i)=>`${i+1}. (${p.x}% across, ${p.y}% down) ${p.text}`).join("\n");
  try{if(x.g)await post(`/api/goals/${x.id}/answer`,{reply:text});
    else{const r=await post(`/api/sessions/${x.id}/send`,{text});if(r.task)S.tasks[r.task.id]=r.task}
    s.pins[s.active]=[];$("#vPin")?.setAttribute("aria-pressed","false");paintPins();toast("Comments sent");render()}catch(e){toast(e.message)}
}

/* ---------- browser ---------- */
const webRuns=()=>tasks().filter(t=>t.kind==="web"&&ACTIVE.includes(t.status));
async function paintBrowser(body){
  const gen=WB.gen,B=WB.br;
  body.innerHTML=empty("globe","Looking for browsers…");
  let dev=null;try{dev=await api("/api/devices")}catch{}
  if(gen!==WB.gen)return;
  const runs=webRuns(),list=[...runs.map(t=>({id:t.id,label:t.title||t.goal,url:"",run:true})),...(dev?.sessions||[]).filter(s=>!runs.some(t=>t.id===s.id)).map(s=>({id:s.id,label:s.url||s.id,url:s.url,agent:s.agent,rec:s.recording}))];
  const mine=curSession()?.turns.map(t=>t.id)||[];
  if(!list.some(s=>s.id===B.id))B.id=(list.find(s=>mine.includes(s.id))||list[0])?.id||"";
  const open=`<form class="urlbar" id="brOpenForm"><input class="f" id="brOpen" placeholder="Open a page, e.g. github.com/login" aria-label="Open a page"><button class="btn sm" type="submit">Open</button></form>`;
  if(!B.id){body.innerHTML=empty("globe","No browser open","Agents open one when they need the web. You can open one to sign in by hand.")+open;wireOpen();return}
  const cur=list.find(s=>s.id===B.id);
  body.innerHTML=`${list.length>1?`<div class="brlist">${list.map(s=>`<button class="chip ${s.id===B.id?"on":""}" data-br="${esc(s.id)}">${s.rec?`<i class="recdot"></i>`:""}${esc(String(s.label).replace(/^https?:\/\//,"").slice(0,34))}</button>`).join("")}</div>`:""}
    <form class="urlbar" id="brGoForm"><input class="f" id="brUrl" aria-label="Address" spellcheck="false" autocomplete="off"><button class="btn sm ${B.live?"primary":""}" type="button" id="brTake" aria-pressed="${B.live}">${B.live?"You're driving":"Take control"}</button></form>
    <div id="brBanner"></div><div class="brview ${B.live?"live":""}"><img id="brImg" alt="What the browser shows"><div class="hint" id="brSt">Opening the browser…</div></div>
    <form class="urlbar" id="brTypeForm" ${B.live?"":"hidden"}><input class="f" id="brType" placeholder="Type into the page, Enter sends" aria-label="Type into the page"></form>
    ${cur.agent===false||cur.run?"":`<button class="link" data-brclose="${esc(B.id)}">Close this browser</button>`}
    <div class="log" id="brLog" hidden></div>${open}`;
  wireOpen();
  const id=B.id,img=$("#brImg"),st=$("#brSt");
  const send=b=>post(`/api/tasks/${id}/browser`,b).catch(e=>toast(e.message));
  img.onclick=e=>{if(!B.live)return;const b=img.getBoundingClientRect();send({action:"click",x:(e.clientX-b.left)*img.naturalWidth/b.width,y:(e.clientY-b.top)*img.naturalHeight/b.height})};
  $("#brTake").onclick=()=>{B.live=!B.live;showTab("browser")};
  $("#brGoForm").onsubmit=e=>{e.preventDefault();const u=$("#brUrl").value.trim();if(u)send({action:"goto",url:/^\w+:\/\//.test(u)?u:"https://"+u})};
  $("#brTypeForm").onsubmit=async e=>{e.preventDefault();const v=$("#brType").value;$("#brType").value="";if(v)await send({action:"type",text:v});send({action:"key",key:"Enter"})};
  const alive=()=>gen===WB.gen&&img.isConnected;
  let n=0,seen=0,lines=[];
  const tick=async()=>{if(!alive())return;
    if(document.visibilityState==="visible")try{const r=await fetch(`${BASE}/api/tasks/${id}/frame?t=${Date.now()}${tokenQ()}`,{headers:authHead()});
      if(r.ok){const b=await r.blob();if(!alive())return;URL.revokeObjectURL(img.src);img.src=URL.createObjectURL(b);st.textContent=""}
      else if(r.status===404||r.status===409)st.textContent="This browser has closed."}catch{}
    if(n++%3===0)info();setTimeout(tick,1000)};
  const info=async()=>{
    try{const i=await api(`/api/tasks/${id}/browser-info`);if(alive()&&document.activeElement!==$("#brUrl"))$("#brUrl").value=i.url}catch{}
    const t=S.tasks[id];if(!t||!alive())return;
    patchHTML($("#brBanner"),t.status==="waiting_for_human"?`<div class="ask">${esc(t.question)}<div class="answer" data-stop>${(t.meta||{}).question_kind==="approval"?`<button class="btn sm primary" data-approve="${t.id}">Approve</button><button class="btn sm" data-reject="${t.id}">Reject</button>`:`<button class="btn sm primary" data-brdone="${t.id}">I've done it, carry on</button>`}</div></div>`:"");
    try{const ev=(await api(`/api/tasks/${id}/events?limit=40&after=${seen}`)).events;if(!alive()||!ev.length||ev[ev.length-1].id<=seen)return;
      seen=ev[ev.length-1].id;lines=[...lines,...ev].slice(-40);const log=$("#brLog");log.hidden=false;
      patchHTML(log,lines.map(e=>`<div><b>${new Date(e.at*1000).toLocaleTimeString()}</b> ${esc(e.kind)} ${esc(e.payload.text||e.payload.summary||e.payload.q||"")}</div>`).join(""))}catch{}};
  tick();
}
function wireOpen(){
  $("#brOpenForm").onsubmit=async e=>{e.preventDefault();const u=$("#brOpen").value.trim();if(!u)return;const b=e.target.querySelector("button");b.disabled=true;b.textContent="Opening…";
    try{const r=await post("/api/devices/browser",{url:u});WB.br.id=r.id;WB.br.live=true;showTab("browser")}catch(x){toast(x.message);b.disabled=false;b.textContent="Open"}};
}

/* ---------- this machine's screen ---------- */
async function paintScreen(body){
  const gen=WB.gen,C=WB.sc;
  body.innerHTML=empty("screen","Checking the screen…");
  let st;try{st=(await api("/api/devices")).computer}catch(e){st={ok:false,why:e.message}}
  if(gen!==WB.gen)return;
  if(!st.ok){body.innerHTML=empty("screen","Screen unavailable",esc(st.why));return}
  body.innerHTML=`<div class="ftool"><span class="hint">${C.control?"Clicks and keys go to this machine":"Live view"}</span><span class="spacer"></span>
      <button class="btn sm ${C.control?"primary":""}" id="scTake" aria-pressed="${C.control}">${C.control?"Release":"Take control"}</button><button class="btn sm ghost" id="scPause" aria-pressed="${C.paused}">${C.paused?"Resume":"Pause"}</button>
      <a class="tbtn" id="scSave" download="screenshot.jpg" title="Save this screenshot" aria-label="Save this screenshot">${icon("download")}</a></div>
    <div class="brview ${C.control?"live":""}"><img id="scImg" alt="This machine's screen"><div class="hint" id="scSt">Taking a screenshot…</div></div>
    <form class="urlbar" id="scTypeForm" ${C.control?"":"hidden"}><input class="f" id="scType" placeholder="Type on the machine, Enter sends" aria-label="Type on the machine"></form>`;
  const img=$("#scImg"),note=$("#scSt"),alive=()=>gen===WB.gen&&img.isConnected;
  if(C.url){img.src=C.url;$("#scSave").href=C.url;note.textContent=""}
  const send=b=>post("/api/devices/computer/input",b).then(()=>shot(true),e=>toast(e.message));
  let busy=false,timer=0;
  async function shot(once){
    if(!alive())return;clearTimeout(timer);
    if(!busy&&(once||!C.paused)&&document.visibilityState==="visible"){busy=true;
      try{const r=await fetch(`${BASE}/api/devices/computer/screenshot?t=${Date.now()}${tokenQ()}`,{method:"POST",headers:authHead()});
        if(!r.ok)throw new Error((await r.json()).detail||r.statusText);const b=await r.blob();if(!alive())return;
        if(C.url)URL.revokeObjectURL(C.url);C.url=img.src=URL.createObjectURL(b);$("#scSave").href=C.url;note.textContent=""}
      catch(e){if(alive())note.textContent=e.message}busy=false}
    timer=setTimeout(shot,2500);
  }
  img.onclick=e=>{if(!C.control)return;const b=img.getBoundingClientRect();send({action:e.detail>1?"double_click":"left_click",coordinate:[Math.round((e.clientX-b.left)*img.naturalWidth/b.width),Math.round((e.clientY-b.top)*img.naturalHeight/b.height)]})};
  $("#scTake").onclick=()=>{C.control=!C.control;showTab("screen")};
  $("#scPause").onclick=()=>{C.paused=!C.paused;showTab("screen")};
  $("#scTypeForm").onsubmit=async e=>{e.preventDefault();const v=$("#scType").value;$("#scType").value="";if(v)await send({action:"type",text:v});send({action:"key",text:"Return"})};
  shot(!C.url);
}

/* ---------- the session's branch ---------- */
const diffLines=t=>t.split("\n").map(l=>`<div class="${l.startsWith("+++")||l.startsWith("---")||l.startsWith("diff ")?"m":l.startsWith("+")?"a":l.startsWith("-")?"d":l.startsWith("@@")?"h":""}">${esc(l)||" "}</div>`).join("");
async function paintChanges(body){
  const gen=WB.gen,x=curSession();
  if(!x||x.g){body.innerHTML=empty("diff","No branch here","Code sessions work on their own git branch. Open one to review and land its changes.");return}
  if(!(x.last.meta||{}).worktree){const landed=(x.r.meta||{}).landed;body.innerHTML=empty("diff",landed?`Branch ${esc(landed)}`:"No changes to show","This session isn't on a branch of its own.");return}
  body.innerHTML=empty("diff","Reading the branch…");
  let d;try{d=await api(`/api/sessions/${x.id}/review`)}catch(e){d={err:e.message}}
  if(gen!==WB.gen)return;
  const landed=(x.r.meta||{}).landed;
  if(landed||d.err||d.gone){body.innerHTML=empty("diff",landed?`Branch ${esc(landed)}`:"No changes to show",d.err?esc(d.err):"");return}
  if(WB.ch.id!==x.id||!d.files.some(f=>f.path===WB.ch.path))WB.ch={id:x.id,path:d.files[0]?.path??null};
  const b=(a,l,cls="",off="")=>`<button class="btn sm ${cls}" data-rv="${a}" data-sid="${x.id}" ${off}>${l}</button>`;
  body.innerHTML=`<div class="chhead"><span class="tag mono">⎇ ${esc(d.branch)} → ${esc(d.base||"?")}</span><span class="hint"><b class="rvadd">+${d.additions}</b> <b class="rvdel">−${d.deletions}</b></span>
      ${d.uncommitted?`<span class="tag warn">uncommitted</span>`:""}${d.conflicts_predicted?`<span class="tag bad">conflicts with ${esc(d.base)}</span>`:""}</div>
    <div class="chfiles">${d.files.map(f=>`<button data-chf="${esc(f.path)}" class="${f.path===WB.ch.path?"on":""}" title="${esc(f.path)}"><span>${esc(f.path)}</span><b class="rvadd">+${f.additions}</b><b class="rvdel">−${f.deletions}</b></button>`).join("")||`<div class="hint">No changes yet.</div>`}</div>
    <div class="rvdiff" id="wbDiff"></div>
    <div class="chacts">${b("discard","Discard","danger")}<span class="spacer"></span><button class="btn sm ghost" data-bestof>Best of 3</button>${d.uncommitted?b("commit","Commit"):""}${b("pr","Open PR")}${b("mergemenu","Merge ▾","primary",d.can_merge?"":`disabled title="${esc(d.why)}"`)}</div>`;
  const path=WB.ch.path;if(!path)return;
  try{const t=await api(`/api/sessions/${x.id}/diff?path=${encodeURIComponent(path)}`);if(gen===WB.gen&&$("#wbDiff"))$("#wbDiff").innerHTML=t.trim()?diffLines(t):`<div class="hint">No changes.</div>`}
  catch(e){if(gen===WB.gen&&$("#wbDiff"))$("#wbDiff").textContent=e.message}
}

/* ---------- what the agents did ---------- */
function paintSteps(body){
  const x=curSession();
  if(!x){body.innerHTML=empty("steps","No session open","Open one to follow its plan and every tool call.");return}
  const list=x.g?tasks().filter(t=>t.goal_id===x.id).sort((a,b)=>a.created_at-b.created_at):x.turns;
  if(!x.g&&list.some(t=>!S.steps[t.id])&&WB.loaded!==x.id){WB.loaded=x.id;loadTranscript(x.id).then(()=>benchOpen()&&WB.tab==="steps"&&paintSteps($("#wbBody"))).catch(()=>{})}
  const h=list.slice().reverse().map(t=>{const inner=todoHtml(t)+stepsHtml(t);
    return `<section class="wbturn"><button class="ag" data-open-task="${t.id}"><span class="dot ${dotFor(t.status)}"></span><span class="an2">${esc(t.title||t.goal)}</span><span class="am">${ago(t.updated_at)}</span></button>${inner}</section>`}).join("");
  patchHTML(body,h||empty("steps","Nothing run yet"));
}

/* ---------- handing the session off ---------- */
async function paintHandoff(body){
  const gen=WB.gen,x=curSession();
  if(!x){body.innerHTML=empty("handoff","No session open","Open one to continue it in a terminal or on your phone.");return}
  body.innerHTML=empty("handoff","Preparing…");
  const [tk,ph,gd]=await Promise.all([x.g?null:api(`/api/sessions/${x.id}/takeover`).catch(e=>({reason:e.message})),api(`/api/sessions/${x.id}/phone`).catch(e=>({err:e.message})),api("/api/guard").catch(()=>null)]);
  if(gen!==WB.gen)return;
  TK.id=x.id;
  const term=x.g?`<p class="hint">Autopilot goals run several agents, so there is no single session to open in a terminal.</p>`
    :!tk.resumable?`<p class="hint">${esc(tk.reason||"Nothing to resume yet")}.</p>`
    :`<pre class="cmd">${esc(tk.command)}</pre><div class="row"><button class="btn sm" data-tk="copy" data-v="${esc(tk.command)}">Copy</button>${(tk.apps||[]).map((a,n)=>`<button class="btn sm ${n?"ghost":"primary"}" data-tk="open" data-app="${a}">Open in ${tkNames[a]||a}</button>`).join("")}</div>`;
  body.innerHTML=`<div class="set"><h4>Terminal</h4><p class="hint">Continue the same session in the agent's own CLI.</p>${term}</div>
    <div class="set"><h4>Phone</h4>${ph.err?`<p class="hint">${esc(ph.err)}</p>`:`<div class="qr">${ph.qr_svg||""}</div><div class="lnk">${esc(ph.url)}</div><button class="btn sm" data-tk="copy" data-v="${esc(ph.url)}">Copy link</button>${ph.note?`<p class="hint">${esc(ph.note)}</p>`:""}`}</div>
    ${gd?`<div class="set"><div class="row"><h4>Guard</h4><span class="spacer"></span><div class="seg">${["auto","strict","off"].map(m=>`<button data-gd="${m}" class="${gd.mode===m?"on":""}">${m}</button>`).join("")}</div></div><p class="hint">Safety rules for unattended agents: ${GD.tip[gd.mode]}.</p></div>`:""}
    ${!x.g&&x.last.session_id?`<div class="set"><div class="row"><h4>Fork</h4><span class="spacer"></span><button class="btn sm" data-fork="${x.last.id}">Fork from the last turn</button></div></div>`:""}`;
}

/* ---------- clicks inside the pane ---------- */
function benchClick(e){
  const t=e.target,q=s=>t.closest(s);let m;
  if(m=q("[data-wb]"))return showTab(m.dataset.wb);
  if(m=q("[data-fclose]"))return closeFile(m.dataset.fclose);
  if(m=q("[data-ftab]")){set().active=m.dataset.ftab;set().src=false;return showTab("files")}
  if(m=q("[data-fpick]"))return ctxFiles()[+m.dataset.fpick]?.open();
  if(m=q("#fAdd"))return addMenu(m);
  if(q("#vSrc")){set().src=!set().src;return showTab("files")}
  if(q("#vWidth")){set().narrow=!set().narrow;return showTab("files")}
  if(m=q("#vPin")){m.setAttribute("aria-pressed",m.getAttribute("aria-pressed")!=="true");return paintPins()}
  if(m=q("[data-unpin]")){pinsOf().splice(+m.dataset.unpin,1);return paintPins()}
  if(q("#pinSend"))return sendPins();
  if(m=q("[data-br]")){WB.br.id=m.dataset.br;return showTab("browser")}
  if(m=q("[data-brclose]"))return api("/api/devices/browser/"+m.dataset.brclose,{method:"DELETE"}).then(()=>{WB.br.id="";showTab("browser")},x=>toast(x.message));
  if(m=q("[data-brdone]"))return post(`/api/tasks/${m.dataset.brdone}/browser`,{action:"done_login"}).then(()=>toast("Carrying on"),x=>toast(x.message));
  if(m=q("[data-chf]")){WB.ch.path=m.dataset.chf;return showTab("changes")}
  if(m=q("[data-gd]"))return gdSet(m.dataset.gd).then(()=>showTab("handoff"));
  if(q("[data-bestof]")){const x=curSession();return askText("Best of 3",x?.title||"",{hint:"Runs the prompt three times in separate branches so you can pick the best.",ok:"Run"}).then(v=>v&&SLASHX.bestof.run("3 "+v,null,x)).catch(x=>toast(x.message))}
}

document.addEventListener("click",e=>{if(e.target.closest("[data-bench]")){e.preventDefault();toggleBench()}});
document.addEventListener("keydown",e=>{
  if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==="i"&&!e.shiftKey&&!e.altKey){e.preventDefault();toggleBench()}
});
