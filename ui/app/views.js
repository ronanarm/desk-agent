/* Full views that used to be sections of the Inbox or of Settings: Backlog, Schedules, Usage, Logins and Recordings. */
"use strict";
const head=(title,sub)=>`<h1 class="vt">${title}</h1><p class="sub">${sub}</p>`;
VIEWS.backlog=(page,full)=>{
  if(!full&&page._k==="backlog")return paintBacklog();
  page._k="backlog";page.className="page wide";
  page.innerHTML=head("Backlog","Cards that agents pull from, a few at a time.")+`<div id="hext">${waitHtml(2)}</div>`;
  paintBacklog();blLoad();
};
function paintBacklog(){const h=blHtml();if(h)swapIn($("#hext"),h)}
VIEWS.schedules=(page,full)=>{
  if(!full&&page._k==="schedules")return;
  page._k="schedules";
  page.innerHTML=head("Schedules","Work that starts on its own.")+`<div id="schedBox">${schedHtml(null)}</div>`;
  reloadScheds(null);
};
VIEWS.usage=(page,full)=>{
  if(!full&&page._k==="usage")return paintUsage();
  page._k="usage";page.className="page wide";
  page.innerHTML=head("Usage","What your plans and API keys have been spending.")+`<div class="usage" id="usage">${waitHtml(2)}</div>`;
  if($("#usage"))$("#usage")._h="";paintUsage();loadUsage();
};
/* Logins and recordings are parts of the devices panel (ui/ext/devices.js), shown on their own. */
const devicesPart=(part,title,sub)=>(page,full)=>{
  if(!full&&page._k===part)return;
  page._k=part;
  page.innerHTML=head(title,sub)+`<div class="set part-${part}" id="dvBox"><div class="empty">Loading…</div></div>`;
  DV.watch="";DV.shot="";dvLoad();
};
VIEWS.vault=devicesPart("vault","Logins and passkeys","Agents sign in with these. Secrets are typed into pages without reaching the model.");
VIEWS.recordings=devicesPart("recordings","Recordings","Videos of what agents did in the browser and on this machine.");
const VIEW_TITLE={home:"Today",tasks:"Agent runs",library:"All tools",vault:"Logins",sessions:"desk"};
