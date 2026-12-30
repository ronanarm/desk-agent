/* Settings → AI accounts: every Claude and ChatGPT login, signing in to more, and the models each one offers */
(()=>{
const NAME={claude:"Claude",codex:"ChatGPT"};
const PLAN=p=>String(p||"").replace(/^Claude\s+/i,"").replace(/^./,c=>c.toUpperCase());
const COLORS=["Blue","Orange","Teal","Yellow","Pink","Green","Violet","Red"];
let flow=null,poll=0;  // the sign-in on screen
const enc=encodeURIComponent;

/* the account's colour in the usage bar: eight that suit light and dark, or any other */
const inBar=n=>accts(S.usage?.subscriptions).find(a=>a.name===n);
function colorHtml(e){const a=inBar(e.name);if(!a)return"";
  const now=a.color,own=now.startsWith("#");
  return `<details class="aicol" data-aicol="${esc(e.name)}" style="--c:${now}"><summary><i class="udot"></i>Color</summary><div class="swatches" role="group" aria-label="Color for this account">${COLORS.map((c,i)=>`<button class="swatch" style="--c:var(--u${i+1})" data-aiset="${i+1}" title="${c}" aria-label="${c}" aria-pressed="${now===`var(--u${i+1})`}"></button>`).join("")}<label class="swatch own" title="Any color" aria-label="Any color"${own?` style="--c:${now}" data-on`:""}><input type="color" value="${own?now:"#8888ff"}" data-aipick></label></div></details>`}
async function setColor(box,color){const n=box.dataset.aicol;
  try{await api(`/api/ai-accounts/${enc(n)}`,{method:"PATCH",body:{color}})}catch(x){return toast(x.message)}
  const s=S.usage.subscriptions.find(x=>x.name===n);if(s)s.color=color;paintUsage();loadPlan();
  const v=acctColor(color),own=box.querySelector(".own");box.style.setProperty("--c",v);
  box.querySelectorAll("[data-aiset]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.aiset===color));
  own.toggleAttribute("data-on",v===color);if(v===color)own.style.setProperty("--c",v);else own.style.removeProperty("--c")}

function card(e){const c=e.catalog,n=c.models.length,who=e.nick||c.email||(e.available?"Signed in":"Not signed in");
  const sub=[e.nick&&c.email,c.plan&&PLAN(c.plan)+" plan",n&&`${n} models, checked ${ago(c.at)}`].filter(Boolean).join(" · ")||(e.available?"Reading its models…":e.detail);
  const live=e.available;
  return `<div class="set aiacc"><div class="row"><span class="dot ${live?"ok":"bad"}"></span><h4>${NAME[e.family]} · ${esc(who)}</h4><span class="spacer"></span>
      <label class="hint"><input type="checkbox" data-en="${esc(e.name)}" ${e.enabled?"checked":""}> enabled</label></div>
    <div class="hint" style="margin-top:4px">${esc(sub)}</div>
    ${c.error?`<div class="merr">Couldn't refresh the models: ${esc(c.error)}</div>`:""}
    ${live&&n?`<details class="aimods"><summary>Models</summary><div class="chips">${c.models.map(m=>`<span class="tag" title="${esc(m.desc||m.id)}">${esc(m.label)}</span>`).join("")}</div></details>`:""}
    ${live?colorHtml(e):""}
    <div class="row" style="margin-top:10px">${live?`<button class="btn sm" data-aitest="${esc(e.name)}">Test</button><button class="btn sm" data-airen="${esc(e.name)}" data-was="${esc(e.nick)}">Rename</button>`:""}
      <button class="btn sm ${live?"":"primary"}" data-ailogin="${esc(e.name)}" data-kind2="${e.family}">${live?"Sign in again":"Sign in"}</button>
      ${e.extra?`<button class="btn sm danger" data-aidel="${esc(e.name)}" data-who="${esc(who)}">Remove</button>`:""}</div></div>`}

function flowHtml(){if(!flow)return"";const k=NAME[flow.type],f=flow;
  const close=`<button class="btn sm ghost" data-aicancel>${f.state==="done"||f.state==="error"?"Close":"Cancel"}</button>`;
  if(f.state==="error")return `<div class="set aiflow"><h4>${k} sign-in didn't finish</h4><div class="merr">${esc(f.error)}</div><div class="row" style="margin-top:10px"><button class="btn sm primary" data-airetry>Start again</button>${close}</div></div>`;
  if(f.state==="starting"||f.state==="checking"||f.busy)return `<div class="set aiflow"><h4>${f.state==="starting"?`Starting the ${k} sign-in…`:"Checking the account and its models…"}</h4></div>`;
  if(f.type==="claude")return `<div class="set aiflow"><h4>Sign in to Claude</h4><ol>
      <li><a class="btn sm primary" href="${esc(f.url)}" target="_blank" rel="noopener">Open the Claude sign-in page</a></li>
      <li>Approve it, then copy the code it shows.</li>
      <li><label class="lbl" for="aiCode" style="margin-top:0">Paste the code here</label><div class="row"><input class="f" id="aiCode" autocomplete="off" autocapitalize="off" spellcheck="false" style="flex:1;min-width:0"><button class="btn primary" data-aicode>Finish</button></div></li></ol>
    <p class="hint">The page signs in whichever Claude account that browser is using. For a second account, switch there first or open the link in a private window.</p>${close}</div>`;
  return `<div class="set aiflow"><h4>Sign in to ChatGPT</h4><ol>
      <li>Copy this code: <b class="mono aicode">${esc(f.code)}</b> <button class="btn sm" data-aicopy>Copy</button></li>
      <li><a class="btn sm primary" href="${esc(f.url)}" target="_blank" rel="noopener">Open the ChatGPT sign-in page</a></li>
      <li>Enter the code there. This page continues on its own.</li></ol>
    <p class="hint">The page signs in whichever ChatGPT account that browser is using. For a second account, use a private window. If it refuses the code, turn on device code sign-in under ChatGPT → Settings → Security.</p>${close}</div>`}

function draw(){const b=$("#aiAccounts");if(!b)return;if(!S.usage)loadUsage().then(()=>S.usage&&draw());  // the colours come with it
  const shown=S.execs.filter(e=>NAME[e.family]).sort((a,c)=>a.family.localeCompare(c.family));
  b.innerHTML=`<div class="row" style="margin-bottom:12px"><button class="btn primary" data-aiadd="claude">Add Claude account</button><button class="btn primary" data-aiadd="codex">Add ChatGPT account</button><span class="spacer"></span><button class="btn" data-airefresh>Refresh models</button></div>
    <div id="aiFlow">${flowHtml()}</div>${shown.map(card).join("")}`}
const drawFlow=()=>{const f=$("#aiFlow");if(f)f.innerHTML=flowHtml()};

async function begin(type,name=""){clearTimeout(poll);flow={type,name,again:name,state:"starting"};drawFlow();$("#aiFlow")?.scrollIntoView({block:"center",behavior:"smooth"});
  try{step(await post("/api/ai-accounts/login",{type,name}))}catch(e){flow={...flow,state:"error",error:e.message};drawFlow()}}
async function step(s){if(!flow)return;const was=flow.state;flow={...flow,...s,busy:false};
  if(s.state==="done"){const n=flow.name;flow=null;await refreshExecs();draw();const e=S.execs.find(x=>x.name===n);toast(e?`${e.title} added: ${e.catalog.models.length} models`:"Account added");return}
  if(s.state==="cancelled"||s.state==="none"){flow=null;drawFlow();return}
  if(was!==s.state)drawFlow();  // leaves a half-typed code alone while waiting
  if(s.state!=="error"){clearTimeout(poll);poll=setTimeout(async()=>{if(!flow||flow.busy)return;try{step(await api(`/api/ai-accounts/${enc(flow.name)}/login`))}catch{poll=setTimeout(()=>flow&&step(flow),4000)}},2500)}}
async function sendCode(){const v=$("#aiCode")?.value.trim();if(!v)return toast("Paste the code first");clearTimeout(poll);flow.busy=true;drawFlow();
  try{const s=await post(`/api/ai-accounts/${enc(flow.name)}/code`,{code:v});flow.state="";step(s)}catch(e){flow={...flow,busy:false,state:"error",error:e.message};drawFlow()}}

hook("settings",body=>{const h=[...body.querySelectorAll("h2")].find(x=>x.textContent==="Executors");if(!h)return;
  h.insertAdjacentHTML("beforebegin",`<h2>AI accounts</h2><p class="hint" style="margin-top:-6px">In the message box, pick an account, then one of its models. Auto uses your main accounts; added accounts only do work you send them.</p><div id="aiAccounts"></div>`);draw()});
hook("click",e=>{const t=e.target,on=s=>t.closest?.(s);let b;
  if(b=on("[data-aiadd]")){begin(b.dataset.aiadd);return true}
  if(b=on("[data-ailogin]")){begin(b.dataset.kind2,b.dataset.ailogin);return true}
  if(b=on("[data-aitest]")){b.disabled=true;b.textContent="…";post(`/api/executors/${enc(b.dataset.aitest)}/test`).then(r=>toast(r.ok?`✓ Ready (${r.model||""}, ${r.ms}ms)`:`✗ ${r.error||r.reply}`)).catch(x=>toast(x.message)).finally(()=>{b.disabled=false;b.textContent="Test"});return true}
  if(on("[data-airetry]")){begin(flow.type,flow.again);return true}
  if(on("[data-aicode]")){sendCode();return true}
  if(on("[data-aicopy]")){navigator.clipboard?.writeText(flow.code).then(()=>toast("Copied"),()=>toast("Select the code to copy it"));return true}
  if(on("[data-aicancel]")){clearTimeout(poll);const n=flow?.name;flow=null;drawFlow();if(n)api(`/api/ai-accounts/${enc(n)}/login`,{method:"DELETE"}).catch(()=>{});return true}
  if(b=on("[data-aiset]")){setColor(b.closest("[data-aicol]"),b.dataset.aiset);return true}
  if(b=on("[data-airen]")){const v=prompt("Name for this account (empty uses its email)",b.dataset.was);if(v!==null)api(`/api/ai-accounts/${enc(b.dataset.airen)}`,{method:"PATCH",body:{label:v}}).then(()=>Promise.all([refreshExecs(),loadUsage()])).then(draw).catch(x=>toast(x.message));return true}
  if(b=on("[data-aidel]")){if(confirm(`Remove ${b.dataset.who} from desk? Its saved login on this machine is deleted. Your chats stay.`))api(`/api/ai-accounts/${enc(b.dataset.aidel)}`,{method:"DELETE"}).then(refreshExecs).then(draw).then(()=>toast("Removed")).catch(x=>toast(x.message));return true}
  if(b=on("[data-airefresh]")){b.disabled=true;b.textContent="Refreshing…";post("/api/models/refresh").then(async r=>{await refreshExecs();draw();const n=Object.values(r.counts).reduce((a,c)=>a+c,0),bad=Object.keys(r.errors);toast(bad.length?`${n} models. No answer from ${bad.join(", ")}`:`${n} models`)}).catch(x=>{toast(x.message);draw()});return true}
});
document.addEventListener("change",e=>{if(e.target.matches?.("[data-aipick]"))setColor(e.target.closest("[data-aicol]"),e.target.value)});
document.addEventListener("keydown",e=>{if(e.key==="Enter"&&e.target.id==="aiCode"){e.preventDefault();sendCode()}});
})();
