/* Take over: continue a session in the real agent CLI, or open it on your phone (server/ext/takeover.py). */
const TK={id:"",tab:"term",info:null,phone:null};
if(!document.getElementById("tkCss")){const st=document.createElement("style");st.id="tkCss";st.textContent=`
.tk pre{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:10px;margin:10px 0;font:12.5px/1.5 var(--mono);white-space:pre-wrap;word-break:break-all}
.tk .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:8px 0}
.tk .qr{background:#fff;border-radius:12px;padding:6px;width:220px;height:220px;margin:12px auto}.tk .qr svg{width:100%;height:100%;display:block}
.tk .lnk{word-break:break-all;font:12px/1.4 var(--mono);color:var(--dim)}`;document.head.appendChild(st)}

const tkTaken=r=>{const t=(r?.meta||{}).takeover;return t&&t.at&&!t.back?t:null};
const tkNames={terminal:"Terminal",iterm:"iTerm",tmux:"tmux"};

async function tkOpen(id,tab="term"){
  TK.id=id;TK.tab=tab;TK.info=TK.phone=null;
  try{TK.info=await api(`/api/sessions/${id}/takeover`)}catch(e){if(tab==="term")return toast(e.message)}  // goals still get a phone link
  tkDraw();if(tab==="phone")tkPhone();
}
async function tkPhone(){
  if(!TK.phone)try{TK.phone=await api(`/api/sessions/${TK.id}/phone`)}catch(e){TK.phone={err:e.message}}
  if(TK.tab==="phone")tkDraw();
}
function tkDraw(){
  const i=TK.info,p=TK.phone;let body;
  if(TK.tab==="phone"){
    body=!p?`<p class="hint">Making a link…</p>`:p.err?`<p class="hint">${esc(p.err)}</p>`
      :`<div class="qr">${p.qr_svg}</div><div class="lnk">${esc(p.url)}</div>
        <div class="row"><button class="btn sm" data-tk="copy" data-v="${esc(p.url)}">Copy link</button></div>
        <p class="hint">${esc(p.note||(p.expires_in?`Scan to sign in and open this session. The link works for ${Math.round(p.expires_in/60)} minutes.`:"Scan to open this session on your phone."))}</p>`;
  }else if(!i)body=`<p class="hint">Autopilot goals run several agents, so there is no single session to open in a terminal. Use the phone tab to look in on one.</p>`;
  else if(!i.resumable)body=`<p class="hint">${esc(i.reason)}.</p>`;
  else{
    const t=tkTaken({meta:{takeover:i.taken}}),apps=i.apps||[];
    body=`<p class="hint" style="margin:0">Runs the same executor session in your terminal. Anything it does there is in the session when you come back.</p>
      <pre>${esc(i.command)}</pre>
      <div class="row"><button class="btn sm" data-tk="copy" data-v="${esc(i.command)}">Copy</button>
        ${apps.map((a,n)=>`<button class="btn sm ${n?"ghost":"primary"}" data-tk="open" data-app="${a}">Open in ${tkNames[a]||a}</button>`).join("")}
        ${t?`<button class="btn sm ghost" data-tk="back">Back in desk</button>`:""}</div>
      <p class="hint">${apps.length?"Opening stops this session's running turn first, so two processes never write one session.":esc(i.why_not||"")}</p>`;
  }
  showModal(`<div class="tk"><h3>Take over</h3>
    <div class="seg" style="margin:8px 0"><button data-tk="tab" data-t="term" class="${TK.tab==="term"?"on":""}">Terminal</button><button data-tk="tab" data-t="phone" class="${TK.tab==="phone"?"on":""}">Phone</button></div>${body}
    <div class="row"><span class="spacer"></span><button class="btn sm ghost" data-tk="close">Close</button></div></div>`);
}
async function tkDo(b){
  const k=b.dataset.tk;
  if(k==="close")return closeModal();
  if(k==="copy")return copyText(b.dataset.v);
  if(k==="tab"){TK.tab=b.dataset.t;tkDraw();if(TK.tab==="phone")tkPhone();return}
  if(k==="back"){try{await post(`/api/sessions/${TK.id}/handback`);toast("Back in desk");closeModal()}catch(e){toast(e.message)}return}
  if(k==="open"){
    try{const r=await post(`/api/sessions/${TK.id}/takeover/open`,{app:b.dataset.app});
      if(r.opened){toast(`Opened in ${tkNames[r.app]||r.app}`);closeModal()}else toast(r.reason)}catch(e){toast(e.message)}
  }
}

hook("click",e=>{const b=e.target.closest("[data-tk]");if(!b)return;tkDo(b);return true});
hook("sessAct",x=>!x.g&&x.last.session_id?`<button class="btn sm ghost" data-tk-open="${esc(x.id)}" title="Continue this session in the agent's own CLI, or open it on your phone">Take over</button>`:"");
hook("click",e=>{const b=e.target.closest("[data-tk-open]");if(!b)return;tkOpen(b.dataset.tkOpen);return true});
hook("sessPanel",x=>{const t=!x.g&&tkTaken(x.r);return t?`<div class="hint" style="padding:0 2px 8px">Continued in ${esc(tkNames[t.app]||t.app)}. <button class="link" data-tk-back="${esc(x.id)}">Back in desk</button></div>`:""});
hook("click",e=>{const b=e.target.closest("[data-tk-back]");if(!b)return;TK.id=b.dataset.tkBack;tkDo({dataset:{tk:"back"}});return true});
hook("pal",()=>{const x=S.view==="session"&&S.sess!=="new"&&sess(S.sess);
  return x?[...x.g?[]:[["Take over in terminal","",()=>tkOpen(x.id)]],["Open on your phone","",()=>tkOpen(x.id,"phone")]]:[]});
SLASHX.takeover={desc:"Continue this session in your terminal",bare:true,run:(arg,c,x)=>x&&!x.g?tkOpen(x.id):toast("Open a session first")};
SLASHX.phone={desc:"Open this session on your phone (QR)",bare:true,run:(arg,c,x)=>x?tkOpen(x.id,"phone"):toast("Open a session first")};
