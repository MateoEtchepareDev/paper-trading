// Mockup: a toy backtest on made-up daily candles, so every figure agrees with the others.
const $=id=>document.getElementById(id);
// English is the default; Spanish is the only other language
const lang=localStorage.getItem("lang")==="es"?"es":"en",LOCALE=lang==="es"?"es-ES":"en-US",T=(en,es)=>lang==="es"?es:en;
document.documentElement.lang=lang;
if(lang==="es"){document.querySelectorAll("[data-es]").forEach(e=>e.textContent=e.dataset.es);
  document.querySelectorAll("[data-es-label]").forEach(e=>e.setAttribute("aria-label",e.dataset.esLabel));
  document.querySelector("nav").setAttribute("aria-label","Principal")}
const FEE=.001,SLIP=.0005,FAST=5,SLOW=20,STOP=.03,SIZE=.5,START=10000,DAY=864e5,N=1096;
const nf=(v,d=2)=>v.toLocaleString(LOCALE,{minimumFractionDigits:d,maximumFractionDigits:d,useGrouping:"always"});
const pct=(v,d=1)=>(v>0?"+":"")+nf(v,d)+T("%"," %");
const date=(i,o={day:"2-digit",month:"short",year:"numeric"})=>new Date(Date.UTC(2023,0,1)+i*DAY).toLocaleDateString(LOCALE,{...o,timeZone:"UTC"});
const sum=a=>a.reduce((x,y)=>x+y,0),avg=a=>a.length?sum(a)/a.length:0;
const cls=v=>v>=0?"up":"down";

function candles(seed){let s=seed;const r=()=>(s=s*16807%2147483647)/2147483647,g=()=>Math.sqrt(-2*Math.log(r()))*Math.cos(2*Math.PI*r());
  const walk=[];let x=0,trend=0;for(let i=0;i<N;i++){if(i%60===0)trend=g()*.0022;x+=trend+g()*.014;walk.push(x)}
  let prev=81000;return walk.map((w,i)=>{const c=81000*Math.exp(w-walk[0]+(Math.log(1.112)-(walk[N-1]-walk[0]))*i/(N-1)),o=prev;prev=c;
    return{i,o,c,h:Math.max(o,c)*(1+r()*.012),l:Math.min(o,c)*(1-r()*.012),v:800+r()*2200+Math.abs(c-o)*1.5}})}

function backtest(k){let cash=START,pos=null,order=null,fees=0;const trades=[],equity=[];
  const ma=(i,n)=>avg(k.slice(i-n+1,i+1).map(c=>c.c));
  const close=(i,price,why)=>{const exit=price*(1-SLIP),fee=pos.qty*exit*FEE;cash+=pos.qty*exit-fee;fees+=fee;
    const cost=pos.qty*pos.price,pnl=pos.qty*exit-fee-cost-pos.fee;
    trades.push({in:pos.i,out:i,days:i-pos.i,buy:pos.price,sell:exit,qty:pos.qty,fee:fee+pos.fee,pnl,ret:pnl/cost*100,why,balance:cash});pos=null};
  k.forEach((c,i)=>{
    if(order==="buy"){const price=c.o*(1+SLIP),qty=cash*SIZE/price,fee=qty*price*FEE;cash-=qty*price+fee;fees+=fee;pos={i,price,qty,fee}}
    if(order==="sell"&&pos)close(i,c.o,"cross");order=null;
    if(pos&&c.l<=pos.price*(1-STOP))close(i,Math.min(c.o,pos.price*(1-STOP)),"stop");
    if(i>=SLOW){const up=ma(i,FAST)>ma(i,SLOW),was=ma(i-1,FAST)>ma(i-1,SLOW);
      if(!pos&&up&&(!was||ma(i,3)>ma(i,FAST)&&c.c>c.o))order="buy";else if(pos&&!up)order="sell"}
    equity.push(cash+(pos?pos.qty*c.c:0))});
  return{trades,equity,fees,open:pos}}

// Pick the sample market closest to a modest, believable result
let K,R,best=Infinity;for(let seed=7;seed<1500;seed++){const k=candles(seed),r=backtest(k),score=Math.abs(r.equity[N-1]/START-1.184);
  if(score<best&&r.trades.length>=40&&k.every(c=>c.c>55000&&c.c<125000)){best=score;K=k;R=r}}
const {trades,equity,fees}=R;
const hold=K.map(c=>START*c.c/K[0].o);
let peak=START,under=0,longest=0;const dd=equity.map(v=>{peak=Math.max(peak,v);under=v<peak?under+1:0;longest=Math.max(longest,under);return(v/peak-1)*100});
const rets=equity.slice(1).map((v,i)=>v/equity[i]-1),mean=avg(rets);
const sd=Math.sqrt(avg(rets.map(x=>(x-mean)**2))),dsd=Math.sqrt(avg(rets.map(x=>Math.min(x,0)**2)));
const total=(equity[N-1]/START-1)*100,annual=((equity[N-1]/START)**(365/N)-1)*100,maxdd=Math.min(...dd);
const wins=trades.filter(t=>t.pnl>0),losses=trades.filter(t=>t.pnl<=0);
let run=0,worst=0;trades.forEach(t=>{run=t.pnl<=0?run+1:0;worst=Math.max(worst,run)});

$("total").textContent=pct(total);$("total").className=cls(total);
$("bh").textContent=T("Buy and hold: ","Comprar y mantener: ")+pct((hold[N-1]/START-1)*100);
const cells=a=>a.map(([t,v,c=""])=>`<div><dt>${t}</dt><dd class="${c}">${v}</dd></div>`).join("");
$("headline").innerHTML=cells([[T("Max drawdown","Caída máxima"),pct(maxdd),"down"],["Sharpe",nf(mean/sd*Math.sqrt(365))],[T("Win rate","Aciertos"),nf(wins.length/trades.length*100,0)+T("%"," %")],[T("Trades","Operaciones"),trades.length],[T("Final value","Valor final"),nf(equity[N-1])]]);
$("metrics").innerHTML=cells([
 [T("Annual return","Rentabilidad anual"),pct(annual),cls(annual)],[T("Annual volatility","Volatilidad anual"),nf(sd*Math.sqrt(365)*100,1)+T("%"," %")],["Sortino",nf(mean/dsd*Math.sqrt(365))],["Calmar",nf(annual/-maxdd)],
 [T("Profit factor","Factor de beneficio"),nf(sum(wins.map(t=>t.pnl))/-sum(losses.map(t=>t.pnl)))],[T("Expectancy per trade","Esperanza por operación"),nf(avg(trades.map(t=>t.pnl)))],[T("Average win","Ganancia media"),pct(avg(wins.map(t=>t.ret))),"up"],[T("Average loss","Pérdida media"),pct(avg(losses.map(t=>t.ret))),"down"],
 [T("Best trade","Mejor operación"),pct(Math.max(...trades.map(t=>t.ret))),"up"],[T("Worst trade","Peor operación"),pct(Math.min(...trades.map(t=>t.ret))),"down"],[T("Average duration","Duración media"),nf(avg(trades.map(t=>t.days)),1)+T(" days"," días")],[T("Losses in a row (max)","Pérdidas seguidas (máx.)"),worst],
 [T("Days below peak (max)","Días bajo máximos (máx.)"),longest],[T("Time in market","Tiempo en mercado"),nf(sum(trades.map(t=>t.days))/N*100,0)+T("%"," %")],[T("Fees paid","Comisiones pagadas"),nf(fees)],[T("Starting capital","Capital inicial"),nf(START)]]);

const tries=[-8,-3,4,2,-11,6,9,7,-2,12,15,11,18,9,-4,16,21,14,19,22,17,24,total];
$("trail").innerHTML=`<line x1="0" x2="640" y1="76" y2="76" stroke="var(--muted)"/>`+tries.map((v,i)=>`<rect x="${i*28}" y="${v>0?76-v*3:77}" width="22" height="${Math.abs(v)*3}" fill="var(--${i===22?"accent":v>0?"up":"down"})"><title>${T("Attempt","Intento")} ${i+1}: ${pct(v)}</title></rect>`).join("");

function drawCandles(n){
  let data=n?K.slice(-n):K;const size=n?1:7;
  if(size>1)data=Array.from({length:Math.ceil(N/7)},(_,j)=>{const w=K.slice(j*7,j*7+7);return{i:w[0].i,o:w[0].o,c:w.at(-1).c,h:Math.max(...w.map(c=>c.h)),l:Math.min(...w.map(c=>c.l)),v:sum(w.map(c=>c.v))}});
  const hi=Math.max(...data.map(c=>c.h)),lo=Math.min(...data.map(c=>c.l)),vmax=Math.max(...data.map(c=>c.v)),step=1120/data.length;
  const Y=v=>16+(hi-v)/(hi-lo)*290,X=j=>j*step+step/2;
  let s=[0,1,2,3,4].map(j=>{const v=hi-j*(hi-lo)/4;return`<line x1="0" x2="1120" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--rule)"/><text x="1130" y="${Y(v)+4}">${nf(v,0)}</text>`}).join("");
  data.forEach((c,j)=>{const col=`var(--${c.c>=c.o?"up":"down"})`,w=Math.max(1,step*.68);
    s+=`<line x1="${X(j)}" x2="${X(j)}" y1="${Y(c.h)}" y2="${Y(c.l)}" stroke="${col}"/><rect x="${X(j)-w/2}" y="${Y(Math.max(c.o,c.c))}" width="${w}" height="${Math.max(1,Math.abs(Y(c.o)-Y(c.c)))}" fill="${col}"/><rect x="${X(j)-w/2}" y="${400-c.v/vmax*70}" width="${w}" height="${c.v/vmax*70}" fill="${col}" opacity=".45"/>`});
  const first=data[0].i,mark=(i,buy)=>{if(i<first)return"";const j=Math.floor((i-first)/size),c=data[j],y=buy?Y(c.l)+12:Y(c.h)-12,d=buy?-7:7;
    return`<path d="M${X(j)} ${y+d}l5 ${-d*1.6}h-10z" fill="var(--${buy?"up":"down"})" stroke="var(--ink)" stroke-width=".8"/>`};
  trades.forEach(t=>s+=mark(t.in,true)+mark(t.out,false));
  s+=[0,.25,.5,.75,1].map(f=>{const j=Math.round(f*(data.length-1));return`<text x="${f*1060}" y="418">${date(data[j].i,{month:"short",year:"2-digit"})}</text>`}).join("");
  $("candles").innerHTML=s;
  const show=c=>$("ohlc").innerHTML=`${date(c.i)} &nbsp; ${T("Open","Apertura")} ${nf(c.o)} &nbsp; ${T("High","Máximo")} ${nf(c.h)} &nbsp; ${T("Low","Mínimo")} ${nf(c.l)} &nbsp; ${T("Close","Cierre")} <span class="${cls(c.c-c.o)}">${nf(c.c)} (${pct((c.c/c.o-1)*100,2)})</span> &nbsp; ${T("Volume","Volumen")} ${nf(c.v,0)}`;
  show(data.at(-1));
  $("candles").onpointermove=e=>{const b=$("candles").getBoundingClientRect(),j=Math.floor((e.clientX-b.left)/b.width*1200/step);if(data[j])show(data[j])};
  document.querySelectorAll("#ranges button").forEach(b=>b.setAttribute("aria-pressed",+b.dataset.n===n));
}
$("ranges").onclick=e=>{if(e.target.dataset.n)drawCandles(+e.target.dataset.n)};
drawCandles(365);

const X=i=>i*1120/(N-1);
const line=(v,Y,c)=>`<polyline fill="none" stroke="var(--${c})" stroke-width="2" points="${v.map((p,i)=>X(i)+","+Y(p)).join(" ")}"/>`;
const rule=(y,t)=>`<line x1="0" x2="1120" y1="${y}" y2="${y}" stroke="var(--rule)"/><text x="1130" y="${y+4}">${t}</text>`;
const all=equity.concat(hold),top_=Math.ceil(Math.max(...all)/1000)*1000,bot=Math.floor(Math.min(...all)/1000)*1000,Y=v=>10+(top_-v)/(top_-bot)*230;
$("equity").innerHTML=[0,1,2,3,4].map(j=>{const v=top_-j*(top_-bot)/4;return rule(Y(v),nf(v,0))}).join("")+line(hold,Y,"muted")+line(equity,Y,"accent")+[0,365,731,1095].map(i=>`<text x="${Math.min(X(i),1060)}" y="264">${date(i,{month:"short",year:"numeric"})}</text>`).join("");
const floor=Math.floor(maxdd/5)*5,D=v=>8+v/floor*80;
$("dd").innerHTML=rule(D(0),"0"+T("%"," %"))+rule(D(floor),floor+T("%"," %"))+`<polygon fill="var(--down)" opacity=".25" points="0,8 ${dd.map((v,i)=>X(i)+","+D(v)).join(" ")} 1120,8"/>`+line(dd,D,"down");

// Monthly returns, tinted by size
const month={};equity.forEach((v,i)=>{const d=new Date(Date.UTC(2023,0,1)+i*DAY),y=d.getUTCFullYear(),m=d.getUTCMonth();((month[y]??=[])[m]??={from:i?equity[i-1]:START}).to=v});
const cell=v=>`<td style="background:color-mix(in oklch,var(--${cls(v)}) ${Math.min(40,Math.abs(v)*9)}%,transparent)">${pct(v)}</td>`;
$("months").innerHTML=`<tr><th>${T("Year","Año")}</th>${[..."0123456789AB"].map((_,m)=>`<th>${new Date(2023,m,1).toLocaleDateString(LOCALE,{month:"short"})}</th>`).join("")}<th>Total</th></tr>`+
  Object.entries(month).map(([y,ms])=>`<tr><td>${y}</td>${ms.map(m=>cell((m.to/m.from-1)*100)).join("")}${cell((ms.at(-1).to/ms[0].from-1)*100)}</tr>`).join("");

const rows=a=>a.map(([k,v])=>`<tr><td>${k}</td><td>${v}</td></tr>`).join("");
$("params").innerHTML=rows([[T("Fast average","Media rápida"),FAST],[T("Slow average","Media lenta"),SLOW],["Stop loss","3"+T("%"," %")],[T("Position size","Tamaño de posición"),"50"+T("%"," %")],[T("Fee","Comisión"),nf(.1)+T("%"," %")],[T("Slippage","Deslizamiento"),nf(.05)+T("%"," %")]]);
$("sides").innerHTML=rows([[T("Winners","Ganadoras"),wins.length],[T("Losers","Perdedoras"),losses.length],[T("Gross profit","Beneficio bruto"),nf(sum(wins.map(t=>t.pnl)))],[T("Gross loss","Pérdida bruta"),nf(sum(losses.map(t=>t.pnl)))],[T("Closed by stop","Cerradas por stop"),trades.filter(t=>t.why==="stop").length],[T("Closed by crossover","Cerradas por cruce"),trades.filter(t=>t.why==="cross").length]]);
$("info").innerHTML=rows([[T("Market","Mercado"),"BTC/USDT"],[T("Candles","Velas"),nf(N,0)+T(" of 1 day"," de 1 día")],[T("From","Desde"),date(0)],[T("To","Hasta"),date(N-1)],[T("Hidden data","Datos ocultos"),"0"+T("%"," %")],[T("Open position","Posición abierta"),R.open?T("Yes","Sí"):"No"]]);
$("count").textContent=trades.length+T(" closed, newest first"," cerradas, la más reciente primero");
$("trades").innerHTML=`<thead><tr>${[T("No.","N.º"),T("Entry","Entrada"),T("Exit","Salida"),T("Days","Días"),T("Entry price","Precio entrada"),T("Exit price","Precio salida"),T("Amount BTC","Cantidad BTC"),T("Fees","Comisiones"),T("Profit","Resultado"),T("Return","Rentabilidad"),T("Reason","Motivo"),T("Balance","Saldo")].map(h=>`<th>${h}</th>`).join("")}</tr></thead><tbody>`+
  trades.map((t,j)=>`<tr><td>${j+1}</td><td>${date(t.in)}</td><td>${date(t.out)}</td><td>${t.days}</td><td>${nf(t.buy)}</td><td>${nf(t.sell)}</td><td>${nf(t.qty,4)}</td><td>${nf(t.fee)}</td><td class="${cls(t.pnl)}">${nf(t.pnl)}</td><td class="${cls(t.ret)}">${pct(t.ret,2)}</td><td>${t.why==="stop"?"Stop":T("Crossover","Cruce")}</td><td>${nf(t.balance)}</td></tr>`).reverse().join("")+"</tbody>";

$("theme").value=document.documentElement.dataset.theme;
$("theme").onchange=e=>{document.documentElement.dataset.theme=e.target.value;localStorage.setItem("theme",e.target.value)};
$("lang").value=lang;
$("lang").onchange=e=>{localStorage.setItem("lang",e.target.value);location.reload()};
