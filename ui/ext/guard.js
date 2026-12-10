/* Guard: safety rules for unattended agents (server/ext/guard.py). A mode tag in the session header, a toast on blocks and /guard. */
const GD={mode:"",order:["auto","strict","off"],tip:{auto:"blocks the dangerous few, allows the rest",strict:"also asks about ambiguous actions",off:"no checks"}};
const gdTag=()=>`<button class="btn sm ghost" data-guard title="Guard: ${GD.mode?GD.tip[GD.mode]:"safety rules for agents"}. Click to change mode">🛡 ${GD.mode||"Guard"}</button>`;
const gdPaint=()=>document.querySelectorAll("[data-guard]").forEach(b=>b.outerHTML=gdTag());
async function gdSet(mode){try{GD.mode=(await api("/api/guard",{method:"PUT",body:{mode}})).mode;gdPaint();toast(`Guard: ${GD.mode}, ${GD.tip[GD.mode]}`)}catch(e){toast(e.message)}}
async function gdLoad(){try{GD.mode=(await api("/api/guard")).mode;gdPaint()}catch{}}

hook("sessAct",()=>{if(!GD.mode)gdLoad();return gdTag()});
hook("click",e=>{if(!e.target.closest("[data-guard]"))return false;gdSet(GD.order[(GD.order.indexOf(GD.mode)+1)%3]);return true});
hook("ws",m=>{if(m.name!=="guard"||!m.blocked)return;const b=m.blocked;
  toast(`${b.decision==="ask"?"Guard needs approval":"Guard blocked"}: ${b.reason}${b.subject?` (${b.subject.slice(0,60)})`:""}`)});
SLASHX.guard={desc:"Guard mode: /guard auto | strict | off",bare:true,run:async(arg)=>{
  const m=arg.trim().toLowerCase();if(GD.order.includes(m))return gdSet(m);
  await gdLoad();toast(`Guard: ${GD.mode} (/guard ${GD.order.join(" | ")})`)}};
