// Mock data only. Seeded so every reload looks the same.
const pages=[["1-live.html","Live"],["2-backtest.html","Backtest"],["3-experiments.html","Compare"],["4-strategy.html","Strategy"],["5-data.html","Data"]];
const here=location.pathname.split("/").pop();
document.querySelector("nav").innerHTML="<b>PT</b>"+pages.map(([f,n])=>`<a href="${f}" class="${f===here?"on":""}">${n}</a>`).join("");
function rng(s){return()=>(s=(s*16807)%2147483647)/2147483647}
const svg=(el,w,h,body)=>el.innerHTML=`<svg class="chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${el.dataset.label}">${body}</svg>`;
const grid=(w,h,lo,hi,fmt)=>[0,1,2,3,4].map(i=>{const y=10+i*(h-20)/4;return`<line x1="0" x2="${w-62}" y1="${y}" y2="${y}" stroke="#262e3c"/><text x="${w-56}" y="${y+4}" fill="#7f8a9c" font-size="11">${fmt(hi-i*(hi-lo)/4)}</text>`}).join("");
document.querySelectorAll("[data-candles]").forEach(el=>{
  const r=rng(+el.dataset.candles),w=900,h=380,n=90;let p=96000;
  const c=Array.from({length:n},(_,i)=>{const o=p,cl=o+(r()-.47)*900;p=cl;return{o,c:cl,h:Math.max(o,cl)+r()*350,l:Math.min(o,cl)-r()*350,v:r()}});
  const shift=98412.5-c[n-1].c;c.forEach(k=>{k.o+=shift;k.c+=shift;k.h+=shift;k.l+=shift});
  const hi=Math.max(...c.map(k=>k.h)),lo=Math.min(...c.map(k=>k.l)),Y=v=>10+(hi-v)/(hi-lo)*(h-80),step=(w-66)/n;
  let s=grid(w,h-60,lo,hi,v=>Math.round(v).toLocaleString("en-US"));
  c.forEach((k,i)=>{const x=i*step+step/2,col=k.c>=k.o?"#26a69a":"#ef5350";
    s+=`<line x1="${x}" x2="${x}" y1="${Y(k.h)}" y2="${Y(k.l)}" stroke="${col}"/><rect x="${x-step*.32}" width="${step*.64}" y="${Y(Math.max(k.o,k.c))}" height="${Math.max(1,Math.abs(Y(k.o)-Y(k.c)))}" fill="${col}"/><rect x="${x-step*.32}" width="${step*.64}" y="${h-k.v*45}" height="${k.v*45}" fill="${col}" opacity=".35"/>`});
  [[12,"B"],[27,"S"],[44,"B"],[61,"S"],[76,"B"]].forEach(([i,t])=>{const x=i*step+step/2,b=t==="B",y=b?Y(c[i].l)+16:Y(c[i].h)-16;
    s+=`<circle cx="${x}" cy="${y}" r="8" fill="${b?"#4c82fb":"#f0b90b"}"/><text x="${x}" y="${y+4}" text-anchor="middle" font-size="10" font-weight="700" fill="#0c0f14">${t}</text>`});
  const last=Y(c[n-1].c);s+=`<line x1="0" x2="${w-62}" y1="${last}" y2="${last}" stroke="#f0b90b" stroke-dasharray="4 4"/>`;
  svg(el,w,h,s)});
document.querySelectorAll("[data-lines]").forEach(el=>{
  const w=900,h=+el.dataset.h||260,n=120;
  const series=JSON.parse(el.dataset.lines).map(([seed,end,color])=>{const r=rng(seed);let v=0;const a=Array.from({length:n},()=>v+=r()-.5);
    return{color,pts:a.map((x,i)=>10000*(1+end/100*i/(n-1)+(x-a[0]-(a[n-1]-a[0])*i/(n-1))*.018))}});
  const all=series.flatMap(s=>s.pts),hi=Math.max(...all),lo=Math.min(...all);
  svg(el,w,h,grid(w,h,lo,hi,v=>Math.round(v).toLocaleString("en-US"))+series.map(s=>`<polyline fill="none" stroke="${s.color}" stroke-width="1.8" points="${s.pts.map((v,i)=>`${i*(w-66)/(n-1)},${10+(hi-v)/(hi-lo)*(h-20)}`).join(" ")}"/>`).join(""))});
// Attempt trail: one bar per version tried, height = size of return
document.querySelectorAll("[data-trail]").forEach(el=>{
  const v=[-8,-3,4,2,-11,6,9,7,-2,12,15,11,18,9,-4,16,21,14,19,22,17,24,18.4];
  el.innerHTML=v.map((x,i)=>`<i class="${x<0?"neg":""} ${i===+el.dataset.trail?"now":""}" style="height:${8+Math.abs(x)*1.6}px" title="Attempt ${i+1}: ${x>0?"+":""}${x}%"></i>`).join("")});
