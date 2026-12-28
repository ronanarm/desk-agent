/* Devices: shared browser, computer use and the login vault agents use (server/ext/devices.py). A section in Settings. */
const DV={st:null,watch:"",shot:""};
if(!document.getElementById("dvCss")){const st=document.createElement("style");st.id="dvCss";st.textContent=`
.dv h4{margin:14px 0 6px}.dv h4:first-child{margin-top:0}.dv .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:6px 0}
.dv table{width:100%;border-collapse:collapse;font-size:13px}.dv td{padding:5px 6px;border-top:1px solid var(--line);vertical-align:middle}
.dv td.x{text-align:right;white-space:nowrap}.dv .tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:8px;background:var(--bg2);border:1px solid var(--line);margin-right:3px;color:var(--dim)}
.dv .tag.on{color:var(--accent);border-color:var(--accent)}.dv .live{margin-top:8px}.dv .live img{width:100%;border:1px solid var(--line);border-radius:10px;cursor:crosshair;display:block}
.dv video,.dv .shot{width:100%;border-radius:10px;border:1px solid var(--line);margin-top:6px;display:block}.dv tr.sel td{background:var(--bg2)}`;document.head.appendChild(st)}

const dvTok=()=>token()?"&token="+encodeURIComponent(token()):"";
const dvSize=b=>b>1e6?(b/1e6).toFixed(1)+" MB":Math.max(1,Math.round(b/1e3))+" KB";
async function dvLoad(){try{DV.st=await api("/api/devices")}catch(e){DV.st={err:e.message}}dvDraw()}
function dvDraw(){
  const box=$("#dvBox");if(!box)return;const s=DV.st;
  if(!s){box.innerHTML=`<div class="empty">Loading…</div>`;return}
  if(s.err){box.innerHTML=`<p class="hint">${esc(s.err)}</p>`;return}
  const c=s.computer,tg=(k,label,on)=>`<label class="hint"><input type="checkbox" data-dvt="${k}" ${on?"checked":""}> ${label}</label>`;
  box.innerHTML=`<div class="dv">
    <section data-part="settings"><p class="hint" style="margin-top:0">Agents with full Claude Code access get these as desk MCP tools: <b>browser</b> (a shared headless Chromium that keeps logins, signs in from the vault, uses passkeys and records video), <b>computer</b> (screenshots, mouse and keyboard on this machine) and <b>vault</b>. Secrets are typed into pages without reaching the model.</p>
    <div class="row">${Object.entries({browser:"Browser",computer:"Computer use",vault:"Vault",recordings:"Recordings",web_task:"Web tasks"}).map(([k,l])=>tg(k,l,s.tools[k])).join("")}${tg("record_web","Record web tasks",s.record_web)}</div>
    <p class="hint">Agents can add, update and delete logins and passkeys, close browser sessions, manage recordings and run web tasks. Only you can let agents read a login's values. Deleted items wait in Recently deleted.</p>
    <div class="row"><span class="dot ${c.ok?"ok":"bad"}"></span><span class="hint">Computer use: ${c.ok?`${esc(c.platform)} ${c.size?.join("×")||""}, ready`:esc(c.why)}</span><span class="spacer"></span>${!c.ok&&c.platform==="macOS"?`<button class="btn sm" id="dvAccess">Request access</button>`:""}<button class="btn sm" id="dvShot" ${c.ok?"":"disabled"}>Test screenshot</button></div>
    ${DV.shot?`<img class="shot" src="${DV.shot}" alt="screenshot">`:""}
    ${s.ffmpeg?"":`<p class="hint" style="color:var(--warn)">ffmpeg not found: recordings need it (brew install ffmpeg / apt install ffmpeg).</p>`}

    </section><section data-part="vault">
    <h4>Logins</h4>
    ${s.vault.length?`<table>${s.vault.map(e=>`<tr data-dve="${esc(e.service)}"><td><b>${esc(e.service)}</b><div class="hint">${esc(e.username||"")}${e.url?` · ${esc(e.url)}`:""}</div></td>
      <td>${e.has_password?`<span class="tag">password</span>`:""}${e.has_totp?`<span class="tag">2FA</span>`:""}${e.has_note?`<span class="tag">note</span>`:""}${e.reveal?`<span class="tag on">agents can read</span>`:""}${e.by_agent?`<span class="tag">made by an agent</span>`:""}</td>
      <td class="x"><button class="btn sm" data-dvedit="${esc(e.service)}">Edit</button> <button class="btn sm danger" data-dvdel="${esc(e.service)}">Delete</button></td></tr>`).join("")}</table>`:`<p class="hint">No logins yet.</p>`}
    <div class="grid2" style="margin-top:8px">
      <div><label class="lbl">Name</label><input class="f" id="dvSvc" style="width:100%" placeholder="github"></div>
      <div><label class="lbl">Site</label><input class="f" id="dvUrl" style="width:100%" placeholder="github.com"></div>
      <div><label class="lbl">Username or email</label><input class="f" id="dvUser" style="width:100%" autocomplete="off"></div>
      <div><label class="lbl">Password</label><input class="f" id="dvPass" type="password" style="width:100%" autocomplete="new-password"></div>
      <div><label class="lbl">2FA setup key (optional)</label><input class="f" id="dvTotp" type="password" style="width:100%" placeholder="base32 secret" autocomplete="off"></div>
      <div><label class="lbl">Note (optional)</label><input class="f" id="dvNote" type="password" style="width:100%" placeholder="recovery codes, API key…" autocomplete="off"></div></div>
    <div class="row"><label class="hint"><input type="checkbox" id="dvReveal"> Agents may read the values (for CLI or API logins; websites never need this)</label><span class="spacer"></span><button class="btn primary" id="dvSave">Save login</button></div>
    <p class="hint">Editing keeps any secret you leave blank. The site lets agents sign in without naming the login.</p>

    <h4>Passkeys</h4>
    ${s.passkeys.length?`<table>${s.passkeys.map(p=>`<tr><td><b>${esc(p.rp)}</b><div class="hint">${esc(p.user||"")} · used ${p.uses} times</div></td><td class="x"><button class="btn sm danger" data-dvpk="${esc(p.rp)}|${esc(p.id)}">Delete</button></td></tr>`).join("")}</table>`
      :`<p class="hint">None yet. When a site offers “create a passkey” in the agents' browser, it is saved here and used to sign in from then on.</p>`}

    </section><section data-part="vault recordings">
    ${s.trash.length||s.trashed_recordings.length?`<h4>Recently deleted</h4><table>${s.trash.map(g=>`<tr><td><b>${esc(g.service)}</b><div class="hint">${esc(g.what)} · ${new Date(g.at*1000).toLocaleString()} · kept 30 days</div></td><td class="x"><button class="btn sm" data-dvrestore="${esc(g.id)}">Restore</button></td></tr>`).join("")}
      ${s.trashed_recordings.map(n=>`<tr><td class="mono">${esc(n)}<div class="hint">recording · kept 7 days</div></td><td class="x"><button class="btn sm" data-dvrrestore="${esc(n)}">Restore</button></td></tr>`).join("")}</table>`:""}

    </section><section data-part="settings">
    <h4>Browser</h4>
    ${s.sessions.length?`<table>${s.sessions.map(b=>`<tr class="${DV.watch===b.id?"sel":""}"><td><b>${esc(b.id)}</b> ${b.agent?"":`<span class="tag">web task</span>`}${b.recording?`<span class="tag on">● recording</span>`:""}<div class="hint mono">${esc(b.url)}</div>${b.error?`<div class="hint" style="color:var(--bad)">${esc(b.error)}</div>`:""}</td>
      <td class="x"><button class="btn sm" data-dvwatch="${esc(b.id)}">${DV.watch===b.id?"Hide":"Watch"}</button>${b.agent?` <button class="btn sm" data-dvclose="${esc(b.id)}">Close</button>`:""}</td></tr>`).join("")}</table>`:`<p class="hint">No browser open.</p>`}
    <div class="row"><input class="f" id="dvOpenUrl" placeholder="Sign-in page, e.g. github.com/login" style="flex:1"><button class="btn" id="dvOpen">Open to sign in by hand</button></div>
    <p class="hint">Logins you make here stay in the shared profile, so agents are signed in too.</p>
    <div class="live" id="dvLive"></div>

    </section><section data-part="recordings">
    <h4>Recordings</h4>
    ${s.recordings.length?`<table>${s.recordings.map(r=>`<tr><td class="mono">${esc(r.name)}<div class="hint">${dvSize(r.bytes)} · ${new Date(r.at*1000).toLocaleString()}</div></td>
      <td class="x"><button class="btn sm" data-dvplay="${esc(r.name)}">Play</button> <a class="btn sm" href="${BASE}/api/recordings/${encodeURIComponent(r.name)}?x=1${dvTok()}" download>Download</a> <button class="btn sm danger" data-dvrm="${esc(r.name)}">Delete</button></td></tr>
      <tr hidden data-dvv="${esc(r.name)}"><td colspan="2"></td></tr>`).join("")}</table>`:`<p class="hint">No recordings yet. Web tasks record themselves; agents record with browser or computer record_start.</p>`}
    </section>
  </div>`;
  if(DV.watch)dvWatch(DV.watch);
}
async function dvPut(body){try{DV.st=await api("/api/devices",{method:"PUT",body});dvDraw()}catch(e){toast(e.message)}}
function dvWatch(id){
  const live=$("#dvLive");if(!live)return;
  live.innerHTML=`<div class="hint" id="dvLiveSt">Opening the browser…</div><img id="dvImg" alt="browser"><div class="row"><input class="f" id="dvTxt" placeholder="Type into the page (Enter sends)" style="flex:1"><input class="f" id="dvGo" placeholder="Go to URL" style="flex:1"></div>`;
  const img=$("#dvImg"),st=$("#dvLiveSt");let n=0,fails=0;
  const alive=()=>DV.watch===id&&document.body.contains(img);
  const info=async()=>{try{const i=await api(`/api/tasks/${id}/browser-info`);
    st.innerHTML=i.error?`<span style="color:var(--bad)">Couldn't load the page: ${esc(i.error)}</span>`:`${esc(i.title||"Loading…")} <span class="mono">${esc(i.url)}</span>`}catch{}};
  const tick=async()=>{if(!alive())return;
    try{const r=await fetch(`${BASE}/api/tasks/${id}/frame?t=${Date.now()}${dvTok()}`);
      if(r.ok){const b=await r.blob();URL.revokeObjectURL(img.src);img.src=URL.createObjectURL(b);fails=0}
      else if(r.status===409||r.status===404){st.textContent="This browser session has closed.";DV.watch="";return dvLoad()}
      else if(++fails===5)st.innerHTML=`<span style="color:var(--bad)">No picture from the browser (${r.status}): ${esc(((await r.json().catch(()=>({}))).detail)||r.statusText)}. Still retrying…</span>`}
    catch{}
    if(n++%3===0)info();setTimeout(tick,1000)};tick();
  const send=b=>post(`/api/tasks/${id}/browser`,b).catch(e=>toast(e.message));
  img.onclick=e=>{const b=img.getBoundingClientRect();send({action:"click",x:(e.clientX-b.left)*img.naturalWidth/b.width,y:(e.clientY-b.top)*img.naturalHeight/b.height})};
  $("#dvTxt").onkeydown=e=>{if(e.key!=="Enter")return;const v=e.target.value;e.target.value="";(v?send({action:"type",text:v}):Promise.resolve()).then(()=>send({action:"key",key:"Enter"}))};
  $("#dvGo").onkeydown=e=>{if(e.key==="Enter"&&e.target.value.trim()){st.textContent="Loading…";send({action:"goto",url:/^\w+:\/\//.test(e.target.value)?e.target.value.trim():"https://"+e.target.value.trim()}).then(info)}};
  live.scrollIntoView({block:"nearest"});
}

hook("settings",body=>{
  const anchor=$("#mcpBox")?.previousElementSibling,sec=document.createElement("div");
  sec.innerHTML=`<h2>Devices: browser, computer use and logins</h2><div class="set" id="dvBox"><div class="empty">Loading…</div></div>`;
  anchor?body.insertBefore(sec,anchor):body.appendChild(sec);
  DV.watch="";DV.shot="";dvLoad();
});
hook("click",e=>{
  const t=e.target.closest("[data-dvt],[data-dvedit],[data-dvdel],[data-dvpk],[data-dvwatch],[data-dvclose],[data-dvplay],[data-dvrm],[data-dvrestore],[data-dvrrestore],#dvSave,#dvOpen,#dvShot,#dvAccess");
  if(!t||!t.closest(".dv"))return false;
  const d=t.dataset;
  if(d.dvt){dvPut({[d.dvt]:t.checked});return true}
  if(d.dvedit){const v=DV.st.vault.find(x=>x.service===d.dvedit);$("#dvSvc").value=v.service;$("#dvUrl").value=v.url;$("#dvUser").value=v.username;$("#dvReveal").checked=v.reveal;
    ["#dvPass","#dvTotp","#dvNote"].forEach(s=>{$(s).value="";$(s).placeholder="unchanged"});$("#dvSvc").scrollIntoView({block:"center"});return true}
  if(d.dvrestore){post("/api/vault/restore/"+encodeURIComponent(d.dvrestore)).then(r=>{DV.st=r;dvDraw()},x=>toast(x.message));return true}
  if(d.dvrrestore){post(`/api/recordings/${encodeURIComponent(d.dvrrestore)}/restore`).then(r=>{DV.st=r;dvDraw()},x=>toast(x.message));return true}
  if(d.dvdel){if(confirm(`Delete the ${d.dvdel} login? It stays in Recently deleted for 30 days.`))api("/api/vault/"+encodeURIComponent(d.dvdel),{method:"DELETE"}).then(r=>{DV.st=r;dvDraw()},x=>toast(x.message));return true}
  if(d.dvpk){const [rp,id]=d.dvpk.split("|");if(confirm(`Delete this passkey for ${rp}? It stays in Recently deleted for 30 days.`))api(`/api/passkeys/${encodeURIComponent(rp)}/${encodeURIComponent(id)}`,{method:"DELETE"}).then(r=>{DV.st=r;dvDraw()},x=>toast(x.message));return true}
  if(d.dvwatch){DV.watch=DV.watch===d.dvwatch?"":d.dvwatch;dvDraw();return true}
  if(d.dvclose){api("/api/devices/browser/"+d.dvclose,{method:"DELETE"}).then(r=>{if(DV.watch===d.dvclose)DV.watch="";DV.st=r;dvDraw()});return true}
  if(d.dvplay){const row=document.querySelector(`[data-dvv="${CSS.escape(d.dvplay)}"]`);row.hidden=!row.hidden;
    row.firstElementChild.innerHTML=row.hidden?"":`<video src="${BASE}/api/recordings/${encodeURIComponent(d.dvplay)}?x=1${dvTok()}" controls autoplay playsinline></video>`;return true}
  if(d.dvrm){if(confirm(`Delete ${d.dvrm}?`))api("/api/recordings/"+encodeURIComponent(d.dvrm),{method:"DELETE"}).then(r=>{DV.st=r;dvDraw()});return true}
  if(t.id==="dvSave"){const body={service:$("#dvSvc").value.trim(),url:$("#dvUrl").value.trim(),username:$("#dvUser").value.trim(),password:$("#dvPass").value,
      totp:$("#dvTotp").value.trim(),note:$("#dvNote").value,reveal:$("#dvReveal").checked};
    post("/api/vault",body).then(r=>{DV.st=r;dvDraw();toast(`Saved ${body.service}`)},x=>toast(x.message));return true}
  if(t.id==="dvOpen"){const u=$("#dvOpenUrl").value.trim();if(!u){toast("Enter the address of the sign-in page first");$("#dvOpenUrl").focus();return true}
    t.disabled=true;t.textContent="Opening…";const slow=setTimeout(()=>{t.textContent="Installing the browser, this takes a minute or two…"},8000);
    post("/api/devices/browser",{url:u}).then(r=>{clearTimeout(slow);DV.watch=r.id;toast(`Browser open: loading ${r.url}`);dvLoad()},x=>{clearTimeout(slow);toast(x.message);t.disabled=false;t.textContent="Open to sign in by hand"});return true}
  if(t.id==="dvAccess"){post("/api/devices/computer/access").then(c=>{DV.st.computer=c;dvDraw();toast(c.ok?"Computer use is ready":"Switch desk on in the lists macOS opened, then restart desk")},x=>toast(x.message));return true}
  if(t.id==="dvShot"){t.disabled=true;fetch(`${BASE}/api/devices/computer/screenshot?x=1${dvTok()}`,{method:"POST",headers:token()?{Authorization:"Bearer "+token()}:{}})
    .then(async r=>{if(!r.ok)throw new Error((await r.json()).detail||r.statusText);DV.shot=URL.createObjectURL(await r.blob());dvDraw()}).catch(x=>{toast(x.message);t.disabled=false});return true}
  return false;
});
