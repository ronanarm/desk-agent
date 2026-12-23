/* Gesture and navigation logic. The decisions are pure functions (tests/test_ui.py runs them in Node);
   attach() is the one touch engine. Everything reachable by gesture is also a button, menu item or key. */
(function(root,make){const m=make();if(typeof module==="object"&&module.exports)module.exports=m;else root.Gest=m})(typeof globalThis!=="undefined"?globalThis:this,function(){
"use strict";
const SLOP=9,EDGE=32,HOLD=480,PULL=72;

/* ---------- navigation model ---------- */
/* On a phone the session list is the one home screen; everything else is pushed on top of it. */
const TABS=["sessions"];
const isTab=(view,arg)=>TABS.includes(view)&&!arg;
const tabOf=view=>({goals:"library",tasks:"library",agents:"library",memory:"library",backlog:"library",schedules:"library",usage:"library",vault:"library",recordings:"library"})[view]||"sessions";
/* Where Back goes when there is no history to return to (a deep link, a notification). */
const parentOf=(view,arg)=>isTab(view,arg)?null:view==="settings"&&arg?["settings",""]:[tabOf(view),""];
const nextTab=(view,dir)=>TABS[TABS.indexOf(view)+dir]||null;
/* Does moving from a to b add a history entry? A new session replaces the empty "New session" screen it was started from. */
function historyMode(from,to){
  if(!from)return"replace";
  if(from.hash===to.hash)return"none";
  if(from.hash==="s/new"&&to.view==="session")return"replace";
  return isTab(from.view,from.arg)&&isTab(to.view,to.arg)?"replace":"push";
}

/* ---------- recognising ---------- */
const axis=(dx,dy,slop=SLOP)=>Math.max(Math.abs(dx),Math.abs(dy))<slop?null:Math.abs(dx)>Math.abs(dy)*1.25?"x":"y";
/* Which gesture a drag becomes. c describes where the finger landed; null leaves the drag to the browser. */
function pick(c,ax,dir){
  if(!ax||c.blocked)return null;
  if(c.side)return ax==="x"&&dir>0&&!c.hscroll?"side":null;
  if(c.sheet)return ax==="y"&&dir>0&&(c.onHandle||c.atTop)?"sheet":null;
  if(ax==="x"){
    if(c.canBack&&dir>0&&(c.edge||c.onBar))return"back";
    if(c.hscroll)return null;
    if(c.row&&!c.onBar)return"row";
    if(c.segs)return"seg";
    return c.root?"tab":null;
  }
  return dir>0&&c.atTop&&c.refresh&&!c.onBar?"pull":null;
}
/* Released: far enough, or a flick in the same direction. v is px/ms. */
const commits=(d,size,v,ratio=.35)=>Math.abs(d)>size*ratio||Math.abs(d)>24&&Math.abs(v)>.45&&Math.sign(v)===Math.sign(d);
/* Resistance past an end: follows the finger less and less, never beyond max. */
const rubber=(d,max=90)=>Math.sign(d)*max*(1-1/(Math.abs(d)/max+1));
function speed(pts,now){const L=pts.filter(p=>now-p[1]<100);if(L.length<2)return 0;const a=L[0],b=L[L.length-1];return b[1]===a[1]?0:(b[0]-a[0])/(b[1]-a[1])}

/* ---------- the engine ----------
   look(target,x,y) describes the landing point (see pick) · on[kind]={move(d,g),end(ok,g)} · hold(target,x,y) returns true if it used a long press.
   Touch events, not pointer events: only they can stop the browser's own scroll once we know the drag is ours. */
function attach(el,{look,on,hold,busy}){
  let g=null,timer=0,eat=false;
  const drop=ok=>{clearTimeout(timer);const k=g;g=null;if(k&&k.kind)on[k.kind].end(ok,k)};
  el.addEventListener("touchstart",e=>{
    eat=false;if(e.touches.length>1)return drop(false);
    const t=e.touches[0];drop(false);
    g={target:e.target,x:t.clientX,y:t.clientY,c:look(e.target,t.clientX,t.clientY),kind:null,d:0,pts:[]};
    timer=setTimeout(()=>{if(g&&!g.kind&&hold(g.target,g.x,g.y)){eat=true;g=null}},HOLD);
  },{passive:true});
  el.addEventListener("touchmove",e=>{
    if(!g)return;const t=e.touches[0],dx=t.clientX-g.x,dy=t.clientY-g.y;
    if(!g.kind){
      const ax=axis(dx,dy);if(!ax)return;clearTimeout(timer);
      g.ax=ax;g.kind=e.cancelable?pick(g.c,ax,Math.sign(ax==="x"?dx:dy)):null;
      if(!g.kind){g=null;return}
      eat=true;
    }
    if(e.cancelable)e.preventDefault();
    g.d=g.ax==="x"?dx:dy;g.pts.push([g.d,e.timeStamp]);if(g.pts.length>12)g.pts.shift();
    g.v=speed(g.pts,e.timeStamp);busy&&busy();on[g.kind].move(g.d,g);
  },{passive:false});
  el.addEventListener("touchend",e=>{if(g)g.v=speed(g.pts,e.timeStamp);if(eat&&e.cancelable)e.preventDefault();drop(true)},{passive:false});
  el.addEventListener("touchcancel",()=>drop(false),{passive:true});
  // a drag or long press must not also count as a tap
  el.addEventListener("click",e=>{if(eat&&e.isTrusted){eat=false;e.stopPropagation();e.preventDefault()}},true);
}
return{SLOP,EDGE,HOLD,PULL,TABS,isTab,tabOf,parentOf,nextTab,historyMode,axis,pick,commits,rubber,speed,attach};
});
