/* Review and land a session's branch; best-of-N compare. Server half: server/ext/review.py */
(()=>{
const RV={c:{},p:{},m:null,cmp:null,last:null};
document.head.append(Object.assign(document.createElement("style"),{textContent:`
.rvbar{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:10px;padding:6px 8px;border:1px solid var(--line);border-radius:10px;background:var(--panel)}
.rvbar .sp{flex:1}.rvadd{color:var(--ok)}.rvdel{color:var(--bad)}
.tag.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 40%,transparent)}.tag.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 40%,transparent)}
.rvh{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:14px 18px;border-bottom:1px solid var(--line)}.rvh h3{margin:0}.rvh .sp{flex:1}
.rvbody{flex:1;min-height:0;display:flex}
.rvfiles{width:250px;flex:none;overflow:auto;border-right:1px solid var(--line);padding:6px}
.rvfiles button{display:flex;gap:6px;align-items:center;width:100%;text-align:left;padding:4px 8px;border:0;background:none;border-radius:6px;cursor:pointer;font-size:12px;color:var(--fg)}
.rvfiles button:hover,.rvfiles button.on{background:var(--panel2)}.rvfiles .pth{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rvfiles .st{font:11px var(--mono);color:var(--dim);width:12px}
.rvdiff{flex:1;min-width:0;overflow:auto;padding:8px 0;font:12px/1.55 var(--mono)}.rvdiff div{padding:0 14px;white-space:pre}
.rvdiff .a{background:color-mix(in srgb,var(--ok) 14%,transparent)}.rvdiff .d{background:color-mix(in srgb,var(--bad) 14%,transparent)}
.rvdiff .h{color:var(--run)}.rvdiff .m{color:var(--dim);font-weight:600;margin-top:8px}
.rvcmp{flex:1;overflow:auto;padding:16px;display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;align-content:start}
.rvcard{border:1px solid var(--line);border-radius:12px;padding:12px;display:flex;flex-direction:column;gap:8px;background:var(--panel)}
.rvcard.won{border-color:var(--ok)}.rvcard.lost{opacity:.55}.rvcard .sum{font-size:13px;color:var(--dim);overflow-wrap:anywhere;max-height:7.5em;overflow:hidden}
@media(max-width:700px){.rvbody{flex-direction:column}.rvfiles{width:auto;max-height:32%;border-right:0;border-bottom:1px solid var(--line)}}`}));

const title=x=>x.title||"session";
const stat=d=>`${d.files.length} file${d.files.length===1?"":"s"} <b class="rvadd">+${d.additions}</b> <b class="rvdel">−${d.deletions}</b>`;
const inval=id=>{delete RV.c[id];if(typeof schedule==="function")schedule()};

async function load(x,key){
  if(RV.p[x.id])return;RV.p[x.id]=1;
  try{RV.c[x.id]={key,d:await api(`/api/sessions/${x.id}/review`)}}catch(e){RV.c[x.id]={key,d:null}}
  finally{delete RV.p[x.id];if(typeof schedule==="function")schedule()}
}

hook("sessPanel",x=>{
  if(x.g||x.busy||x.attn)return"";
  const wt=(x.last.meta||{}).worktree;if(!wt)return"";
  const landed=(x.r.meta||{}).landed;
  if(landed)return `<div class="rvbar"><span class="tag mono">⎇ ${esc(wt.branch)}</span><span class="tag ${landed==="discarded"?"bad":""}">${esc(landed)}</span></div>`;
  const key=`${x.id}|${x.last.id}|${x.last.status}`,e=RV.c[x.id];
  if(!e||e.key!==key){load(x,key);if(!e)return""}
  const d=e.d;if(!d||d.gone||(!d.files.length&&!d.ahead&&!d.uncommitted))return"";
  const b=(a,l,cls="")=>`<button class="btn sm ${cls}" data-rv="${a}" data-sid="${x.id}">${l}</button>`;
  return `<div class="rvbar"><span class="tag mono" title="Worktree ${esc(wt.path)}">⎇ ${esc(d.branch)} → ${esc(d.base||"?")}</span>
    <span class="hint">${stat(d)}</span>${d.ahead?`<span class="tag">${d.ahead} commit${d.ahead===1?"":"s"}</span>`:""}${d.behind?`<span class="tag" title="${esc(d.base)} has moved on">${d.behind} behind</span>`:""}
    ${d.uncommitted?`<span class="tag warn">uncommitted</span>`:""}${d.conflicts_predicted?`<span class="tag bad">conflicts with ${esc(d.base)}</span>`:""}${d.main_dirty?`<span class="tag warn" title="Commit or stash the changes in the main checkout to merge">main has local changes</span>`:""}
    <span class="sp"></span>${b("review","Review")}${d.uncommitted?b("commit","Commit"):""}
    <button class="btn sm primary" data-rv="mergemenu" data-sid="${x.id}" ${d.can_merge?"":`disabled title="${esc(d.why)}"`}>Merge ▾</button>${b("pr","Open PR")}${b("discard","Discard","danger")}</div>`;
});

/* ---------- review modal: file list + lazily loaded colored diff ---------- */
const diffHtml=t=>t.split("\n").map(l=>`<div class="${l.startsWith("+++")||l.startsWith("---")?"m":l.startsWith("+")?"a":l.startsWith("-")?"d":l.startsWith("@@")?"h":l.startsWith("diff ")?"m":""}">${esc(l)||" "}</div>`).join("");

async function openReview(id,back){
  const x=sess(id);if(!x)return;
  RV.m={id,back,sel:null,diffs:{}};showModal(`<div class="rvh"><h3>Review</h3><span class="hint">loading…</span></div>`,true);
  try{RV.m.d=await api(`/api/sessions/${id}/review`)}catch(e){closeModal();return toast(e.message)}
  const d=RV.m.d;if(d.gone){closeModal();return toast("This session's worktree is gone")}
  paintReview();selectFile(d.files[0]?.path||"");
}
function paintReview(){
  const m=RV.m,d=m&&m.d;if(!d||!$("#mbox .rvh"))return;
  const x=sess(m.id),b=(a,l,cls="")=>`<button class="btn sm ${cls}" data-rv="${a}" data-sid="${m.id}" data-from="modal">${l}</button>`;
  $("#mbox").innerHTML=`<div class="rvh">${m.back?`<button class="btn sm ghost" data-rvc="back">← Compare</button>`:""}<h3>${esc(x?title(x):"Review")}</h3><span class="tag mono">⎇ ${esc(d.branch)} → ${esc(d.base||"?")}</span><span class="hint">${stat(d)}</span>
      ${d.uncommitted?`<span class="tag warn">uncommitted</span>`:""}${d.conflicts_predicted?`<span class="tag bad">conflicts</span>`:""}<span class="sp"></span>
      ${d.uncommitted?b("commit","Commit"):""}<button class="btn sm primary" data-rv="mergemenu" data-sid="${m.id}" data-from="modal" ${d.can_merge?"":`disabled title="${esc(d.why)}"`}>Merge ▾</button>
      <button class="btn sm ghost" data-rvc="close">Close</button></div>
    <div class="rvbody" id="rvdiff-box"><div class="rvfiles"><button data-rvf="" class="${m.sel===""?"on":""}"><span class="pth">All files</span></button>${d.files.map(f=>`<button data-rvf="${esc(f.path)}" class="${m.sel===f.path?"on":""}" title="${esc(f.path)}"><span class="st">${esc(f.status)}</span><span class="pth">${esc(f.path)}</span>
        <span class="rvadd">+${f.additions}</span><span class="rvdel">−${f.deletions}</span></button>`).join("")||`<div class="hint" style="padding:8px">No changes yet.</div>`}</div>
      <div class="rvdiff" id="rvdiff"></div></div>`;
}
async function selectFile(path){
  const m=RV.m;if(!m)return;m.sel=path;paintReview();const box=$("#rvdiff");if(!box)return;
  if(m.diffs[path]==null){box.innerHTML=`<div class="hint">loading…</div>`;
    try{m.diffs[path]=await api(`/api/sessions/${m.id}/diff?path=${encodeURIComponent(path)}`)}catch(e){m.diffs[path]=e.message}}
  if(RV.m===m&&m.sel===path&&$("#rvdiff"))$("#rvdiff").innerHTML=m.diffs[path].trim()?diffHtml(m.diffs[path]):`<div class="hint" style="padding:0 14px">No changes.</div>`;
}

/* ---------- actions ---------- */
const guard=async(k,fn)=>{if(RV.p[k])return;RV.p[k]=1;try{await fn()}catch(e){toast(e.message)}finally{delete RV.p[k]}};
async function act(id,what,from,strategy){
  const x=sess(id),d=(RV.c[id]||RV.m&&RV.m.id===id&&RV.m)?.d;if(!x)return;
  const back=()=>from==="modal"&&openReview(id,RV.m?.back);  // the confirm dialogs replace the review modal
  await guard(id+what,async()=>{
    let r,done="";
    if(what==="commit"){const msg=await askText("Commit message",title(x),{ok:"Commit"});if(msg===null)return back();r=await post(`/api/sessions/${id}/commit`,{message:msg});done=r.committed?`Committed ${r.sha}`:"Nothing to commit"}
    else if(what==="merge"){
      if(!await askSure(`${strategy==="squash"?"Squash and merge":"Merge"} ${d?.branch||"this branch"} into ${d?.base||"the main branch"}?`,"Uncommitted work is committed first. The worktree and branch are removed afterwards.","Merge"))return back();
      r=await post(`/api/sessions/${id}/merge`,{strategy,delete_branch:true});done=`Merged into ${r.base} (${r.head})`}
    else if(what==="pr"){toast("Pushing…");r=await post(`/api/sessions/${id}/pr`,{});done=r.url?`PR: ${r.url}`:"Pushed";if(r.url)window.open(r.url,"_blank","noopener")}
    else if(what==="discard"){
      if(!await askSure(`Discard ${d?.branch||"this branch"}?`,"Deletes the worktree and branch with everything the agent changed. This can't be undone.","Discard"))return back();
      r=await post(`/api/sessions/${id}/discard`);done="Discarded"}
    toast(done);inval(id);
    if(from==="modal"){if(what==="commit"||what==="pr")back();else if(RV.cmp)openCompare(RV.cmp.group);else closeModal()}
  });
}
hook("click",e=>{
  const t=e.target,r=t.closest("[data-rv]"),c=t.closest("[data-rvc]"),f=t.closest("[data-rvf]");
  if(f){selectFile(f.dataset.rvf);return true}
  if(r){const id=r.dataset.sid,from=r.dataset.from||"",w=r.dataset.rv;
    if(w==="review")openReview(id);
    else if(w==="mergemenu"){const b=r.getBoundingClientRect();ctxMenu(b.left,b.bottom+4,[{label:"Merge (keep commits)",run:()=>act(id,"merge",from,"merge")},{label:"Squash and merge",run:()=>act(id,"merge",from,"squash")}])}
    else act(id,w,from);
    return true}
  if(c){const w=c.dataset.rvc;
    if(w==="close")closeModal();
    else if(w==="back")openCompare(RV.m.back);
    else if(w==="review")openReview(c.dataset.sid,RV.cmp?.group);
    else if(w==="pick")pick(c.dataset.sid);
    return true}
});

/* ---------- best of N ---------- */
const lbl=s=>[s.provider,s.model].filter(Boolean).join(" · ")||"auto";
const cardHtml=(s,i)=>{const live=["running","waiting"].includes(s.status),ok=!live&&!s.landed&&s.can_merge;
  return `<div class="rvcard ${s.landed==="merged"||s.landed==="squashed"?"won":s.landed==="discarded"?"lost":""}"><div class="row"><b>#${i+1}</b><span class="hint">${esc(lbl(s))}</span><span class="pill ${s.status}">${s.landed||s.status}</span></div>
    <div class="row hint"><span>${money(s.cost_usd)}</span><span>${dur(s.duration)||"0s"}</span><span>${s.files} file${s.files===1?"":"s"} <b class="rvadd">+${s.additions}</b> <b class="rvdel">−${s.deletions}</b></span>
      ${s.conflicts_predicted?`<span class="tag bad">conflicts</span>`:""}</div>
    ${s.paths.length?`<div class="hint mono" style="overflow-wrap:anywhere">${s.paths.map(esc).join("<br>")}</div>`:""}
    ${s.summary?`<div class="sum">${esc(s.summary.slice(0,400))}</div>`:""}
    <div class="row" style="margin-top:auto">${s.landed?"":`<button class="btn sm" data-rvc="review" data-sid="${s.id}" ${s.files?"":"disabled"}>Review</button>
      <button class="btn sm primary" data-rvc="pick" data-sid="${s.id}" ${ok?"":`disabled title="${live?"Still working":esc(s.conflicts_predicted?"Would conflict with the base branch":"Nothing to merge")}"`}>Pick this one</button>`}
      <button class="btn sm ghost" data-sess="${s.id}" onclick="closeModal()">Open session</button></div></div>`};
function paintCompare(){
  const c=RV.cmp,box=$("#rvcmp");if(!c||!c.d||!box)return;
  const live=c.d.sessions.some(s=>["running","waiting"].includes(s.status));
  patchHTML(box,c.d.sessions.map((s,i)=>cardHtml(s,i)).join(""));$("#rvcmp-h").textContent=`Best of ${c.d.sessions.length}`;$("#rvcmp-n").textContent=live?"working…":"";
}
async function tick(c){
  if(RV.cmp!==c||!$("#rvcmp")){if(RV.cmp===c)RV.cmp=null;return}
  clearTimeout(c.t);
  try{c.d=await api(`/api/bestof/${c.group}`);paintCompare()}catch(e){}
  if(RV.cmp===c)c.t=setTimeout(()=>tick(c),c.d&&c.d.sessions.some(s=>["running","waiting"].includes(s.status))?2500:6000);
}
async function openCompare(group,data){
  RV.last=group;const c=RV.cmp={group,d:data};
  showModal(`<div class="rvh"><h3 id="rvcmp-h">Best of</h3><span class="hint" id="rvcmp-n"></span><span class="sp"></span><button class="btn sm ghost" data-rvc="close">Close</button></div><div class="rvcmp" id="rvcmp"></div>`,true);
  if(data)paintCompare();tick(c);
}
async function pick(id){
  const c=RV.cmp;if(!c)return;
  if(!await askSure("Pick this one?","Merges this run into the main branch and discards the other runs, with their worktrees and branches. This can't be undone.","Pick and merge")){openCompare(c.group,c.d);return}
  try{const r=await post(`/api/bestof/${c.group}/pick`,{session_id:id});toast(`Merged; discarded ${r.discarded.length} other run${r.discarded.length===1?"":"s"}`);Object.keys(RV.c).forEach(inval)}catch(e){toast(e.message)}
  openCompare(c.group);
}
hook("ws",m=>{if(m.ext!=="review")return;inval(m.session);if(RV.cmp)tick(RV.cmp)});

SLASHX.bestof={desc:"Run the same prompt in N isolated worktrees and compare",async run(arg,c,x){
  const m=arg.match(/^([2-5])\s+([\s\S]+)$/),n=m?+m[1]:2,text=m?m[2]:arg,o=curOpt();
  if(!text){toast("Usage: /bestof 3 <prompt>");return}
  const cwd=x&&!x.g?((x.last.meta||{}).worktree?.repo||x.last.cwd):o.proj;
  if(!cwd||cwd==="auto"){toast("Pick a project first, or run /bestof inside a session");return}
  const [provider,tier]=(o.agent||"").split("|"),access=o.access==="full"?"":o.access;
  toast(`Starting ${n} runs…`);
  const r=await post("/api/bestof",{text,cwd,n,variants:provider||access?Array(n).fill({provider,tier,access}):[]});
  openCompare(r.group,r);
}};

hook("pal",()=>{
  const x=S.view==="session"&&S.sess!=="new"&&sess(S.sess),d=x&&RV.c[x.id]?.d;
  return[{label:"Best of N: run a prompt in parallel worktrees",hint:"/bestof",run:async()=>{
      const v=await askText("Best of N",S.view==="session"&&x&&!x.g?title(x):"",{hint:"Start with 2–5 for the number of runs, e.g. “3 add retries to the fetcher”. Uses this project and the selected model.",ok:"Run"});
      if(v)try{await SLASHX.bestof.run(v,null,x&&!x.g?x:null)}catch(e){toast(e.message)}}},
    d&&!d.gone&&(d.files.length||d.ahead)&&{label:"Review changes in this session",hint:d.branch,run:()=>openReview(x.id)},
    RV.last&&{label:"Compare best-of runs",hint:"last group",run:()=>openCompare(RV.last)}].filter(Boolean)});
})();
