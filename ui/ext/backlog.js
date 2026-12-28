/* Backlog: cards that agents pull from (server/ext/backlog.py). The Backlog view, /todo and a palette entry. */
const BL={cards:[],cfg:{},loaded:false,busy:false};
const BL_MAX=8;
if(!document.getElementById("blCss")){const st=document.createElement("style");st.id="blCss";st.textContent=`
.bl{margin-top:26px}.bl .lanes{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px;margin-top:10px}
.bl .lane{background:var(--bg2);border:1px solid var(--line);border-radius:14px;padding:8px 10px;min-width:0}
.bl .lane h3{margin:2px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--faint);display:flex;gap:6px;align-items:center}
.bl .lane.warn h3{color:var(--warn)}
.bl .bc{display:flex;gap:6px;align-items:flex-start;padding:5px 0;border-top:1px solid var(--line);font-size:13px}.bl .bc:first-of-type{border-top:0}
.bl .bc .bt{flex:1;min-width:0}.bl .bc .bt b{font-weight:500;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bl .bc button.bt{background:none;border:0;padding:0;text-align:left;color:inherit;cursor:pointer;font:inherit}
.bl .bc .ba{display:flex;gap:2px;flex:none}.bl .bc .ba button{border:0;background:none;cursor:pointer;color:var(--faint);padding:0 4px;font-size:13px}.bl .bc .ba button:hover{color:var(--accent)}
.bl .pri{width:6px;height:6px;border-radius:50%;margin-top:7px;flex:none;background:var(--line)}.bl .pri.p1{background:var(--accent)}.bl .pri.p2{background:var(--warn)}
.bl .need{color:var(--warn)}.bl .bad{color:var(--bad)}`;document.head.appendChild(st)}

async function blLoad(){
  if(BL.busy)return;BL.busy=true;
  try{const r=await api("/api/backlog");BL.cards=r.cards;BL.cfg=r.settings;BL.loaded=true}catch(e){console.error("backlog",e)}
  BL.busy=false;if(S.view!=="backlog"||!$("#hext"))return;
  const f=$("#blText"),idle=f&&document.activeElement===f&&!f.value;  // an empty focused box would block the refresh
  if(idle)f.blur();paintBacklog();if(idle)$("#blText")?.focus();
}
function blAct(id,verb){return post(`/api/backlog/${id}/${verb}`).then(blLoad,e=>toast(e.message))}
async function blAdd(text,start,proj=""){
  if(!text.trim())return;
  try{const r=await post("/api/backlog",{prompts:text,project:proj});
    if(start)await Promise.all(r.cards.map(c=>post(`/api/backlog/${c.id}/start`)));
    toast(start?"Started":`Added ${r.cards.length} to the backlog`);blLoad()}catch(e){toast(e.message)}
}
function blCard(c){
  const sess=c.session_id&&["running","review","failed"].includes(c.status);
  const sub=c.status==="running"?(c.needs_you?`<span class="need">needs you</span>`:"working…"):c.status==="failed"?`<span class="bad">failed</span>`:c.status==="paused"?"paused":c.status==="review"?"ready to review":"";
  const note=(c.note||"").replace(/\s+/g," ").slice(0,90);
  return `<div class="bc"><span class="pri p${c.priority}" title="priority ${c.priority}"></span>
    ${sess?`<button class="bt" data-bl="sess" data-id="${esc(c.session_id)}">`:`<div class="bt">`}<b title="${esc(c.prompt)}">${esc(c.title)}</b>
      <span class="hint">${[c.project?esc(pname(c.project)):"",sub,esc(note)].filter(Boolean).join(" · ")}</span>${sess?"</button>":"</div>"}
    <span class="ba">${c.status==="todo"||c.status==="paused"||c.status==="failed"?`<button data-bl="run" data-id="${c.id}" title="${c.status==="failed"?"Retry":"Run now"}">▶</button>`:""}
      ${c.status==="todo"||c.status==="paused"?`<button data-bl="up" data-id="${c.id}" data-p="${c.priority}" title="Raise priority">↑</button>`:""}
      ${c.status==="review"||c.status==="failed"?`<button data-bl="done" data-id="${c.id}" title="Mark done">✓</button>`:""}
      <button data-bl="del" data-id="${c.id}" title="Delete">✕</button></span></div>`;
}
function blLane(title,list,cls=""){
  if(!list.length)return "";
  return `<div class="lane ${cls}"><h3>${title}<span class="n">${list.length}</span></h3>${list.slice(0,BL_MAX).map(blCard).join("")}${list.length>BL_MAX?`<div class="hint">+${list.length-BL_MAX} more</div>`:""}</div>`;
}
function blHtml(){
  if(!BL.loaded){blLoad();return ""}
  const C=BL.cards,day=new Date().setHours(0,0,0,0)/1000,paused=BL.cfg.paused;
  const todo=C.filter(c=>["todo","paused"].includes(c.status)),run=C.filter(c=>c.status==="running"),rev=C.filter(c=>["review","failed"].includes(c.status));
  const done=C.filter(c=>c.status==="done"&&c.finished_at>=day).sort((a,b)=>b.finished_at-a.finished_at);
  const meta=[`${run.length}${BL.cfg.max_parallel?`/${BL.cfg.max_parallel}`:""} running`,paused?"paused":""].filter(Boolean).join(" · ");
  return `<div class="bl" id="blBox"><div class="row" style="align-items:center"><h2 style="margin:0">Backlog</h2><span class="hint" style="margin-left:10px">${meta}</span><span class="spacer"></span>
      <button class="btn sm ghost" data-bl="${paused?"resume":"pause"}" data-id="-">${paused?"Resume queue":"Pause queue"}</button></div>
    <textarea class="f" id="blText" aria-label="New backlog tasks" rows="2" style="width:100%;margin-top:8px;resize:vertical" placeholder="One task per line. Enter to add, ⌘↵ to add and start"></textarea>
    ${C.length?`<div class="lanes">${blLane("To do",todo)}${blLane("Running",run)}${blLane("Review",rev,rev.some(c=>c.status==="failed")?"warn":"")}${blLane("Done today",done)}</div>`:""}</div>`;
}

hook("ws",m=>{if(m.name==="backlog"){clearTimeout(BL.t);BL.t=setTimeout(blLoad,150)}});
hook("pal",q=>{const t=/^todo\s+(.+)/i.exec(q);
  return[["Add to backlog…","",()=>{setView("backlog");setTimeout(()=>$("#blText")?.focus(),150)}],t&&[`Add to backlog: ${t[1]}`,"",()=>blAdd(t[1],false)]]});
hook("click",e=>{
  const b=e.target.closest("[data-bl]");if(!b)return false;
  const v=b.dataset.bl,id=b.dataset.id;
  if(v==="sess")setView("session",id);
  else if(v==="up")api(`/api/backlog/${id}`,{method:"PATCH",body:{priority:(+b.dataset.p+1)%3}}).then(blLoad,e=>toast(e.message));
  else if(v==="del")api(`/api/backlog/${id}`,{method:"DELETE"}).then(blLoad,e=>toast(e.message));
  else if(v==="pause"||v==="resume")post(`/api/backlog/${v}`).then(blLoad,e=>toast(e.message));
  else blAct(id,v==="run"?"start":"done");
  return true;
});
document.addEventListener("keydown",e=>{
  const t=e.target;if(t.id!=="blText"||e.key!=="Enter"||e.shiftKey||e.isComposing)return;
  e.preventDefault();const text=t.value;t.value="";blAdd(text,e.metaKey||e.ctrlKey);
});
SLASHX.todo={desc:"Add to the backlog",run:(arg,c,x)=>blAdd(arg,false,x?.proj||"")};
