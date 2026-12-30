/* Chat previews: titles and "working on" lines come from server/ext/previews.py; the switch is the same on every device */
(()=>{
const take=(d,all)=>{if(all)S.previews=d.items;else Object.assign(S.previews,d.items);if(d.subtext!==undefined)S.subtext=d.subtext;
  $$("[data-subtext]").forEach(b=>b.classList.toggle("on",(b.dataset.subtext==="1")===S.subtext));schedule()};
hook("snapshot",()=>{api("/api/previews").then(d=>take(d,true)).catch(()=>{})});
hook("ws",m=>{if(m.name==="previews")take(m)});
hook("click",e=>{const b=e.target.closest?.("[data-subtext]");if(!b)return;setSubtext(b.dataset.subtext==="1");return true});
window.setSubtext=on=>api("/api/previews",{method:"PUT",body:{subtext:on}}).then(d=>take(d,true)).catch(e=>toast(e.message));
})();
