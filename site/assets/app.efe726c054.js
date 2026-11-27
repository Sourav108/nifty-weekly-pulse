(function(){
var t=document.getElementById('cons');
if(t){
  var tb=t.tBodies[0],ths=[].slice.call(t.tHead.rows[0].cells),st=document.getElementById('sort-status');
  [].forEach.call(tb.rows,function(r,i){r._i=i});
  ths.forEach(function(th,col){
    var b=th.querySelector('button');
    b.addEventListener('click',function(){
      var text=th.dataset.type==='text',cur=th.getAttribute('aria-sort');
      var dir=cur==='descending'?'ascending':cur==='ascending'?'descending':(text?'ascending':'descending');
      ths.forEach(function(h){h.removeAttribute('aria-sort')});
      th.setAttribute('aria-sort',dir);
      var s=dir==='ascending'?1:-1,rows=[].slice.call(tb.rows);
      rows.sort(function(a,b){
        var x=a.cells[col].dataset.v,y=b.cells[col].dataset.v;
        if(x===''||y===''){return x===y?a._i-b._i:(x===''?1:-1)}
        var c=text?x.localeCompare(y,'en-IN'):x-y;
        return c?c*s:a._i-b._i;
      });
      var f=document.createDocumentFragment();rows.forEach(function(r){f.appendChild(r)});tb.appendChild(f);
      st.textContent='Sorted by '+b.textContent+', '+dir;
    });
  });
}
var d=document.querySelector('.picker details');
if(d){
  document.addEventListener('click',function(ev){if(d.open&&!d.contains(ev.target))d.open=false});
  document.addEventListener('keydown',function(ev){if(ev.key==='Escape'&&d.open){d.open=false;d.querySelector('summary').focus()}});
  d.addEventListener('toggle',function(){if(d.open){var c=d.querySelector('[aria-current]');if(c)c.scrollIntoView({block:'nearest'})}});
}
})();

/* Weekly table: a click anywhere on a row opens the stock (the symbol is the real link). */
(function(){
var t=document.getElementById('cons');
if(!t)return;
t.tBodies[0].addEventListener('click',function(ev){
  if(ev.target.closest('a,button'))return;
  var sel=window.getSelection&&window.getSelection();
  if(sel&&String(sel).length)return;
  var tr=ev.target.closest('tr'),a=tr&&tr.querySelector('th a');
  if(!a)return;
  if(ev.metaKey||ev.ctrlKey){window.open(a.href,'_blank');return}
  location.href=a.href;
});
})();

/* Stock chart. chartModel and its helpers mirror pipeline/stock_page.py line for line
   (same float operations, same rounding) so the redrawn SVG is identical to the
   server-rendered one; tests/test_stock_page.py checks this in a real browser. */
(function(){
var el=document.getElementById('series');
if(!el)return;
var S=JSON.parse(el.textContent);
/*<chart-core>: pure, DOM-free; tests/test_stock_page.py runs this block in Node */
var VB_W=1000,PH={price:220,rsi:76,vol:56},PAD=8;
var RANGES={'3M':92,'6M':183,'1Y':365,'3Y':null},MSTEP={'3M':1,'6M':1,'1Y':2,'3Y':6};
var MON=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
var DAY=864e5;

function f1(v){var r=Math.floor(v*10+0.5)/10;return r?r.toFixed(1):'0.0'}
function f2(v){var r=Math.floor(v*100+0.5)/100;return r?r.toFixed(2):'0.00'}
function expand(o,n){var a=[];for(var i=0;i<o.start;i++)a.push(null);return a.concat(o.values)}
function decode(s){var p=s.first_date.split('-'),t=Date.UTC(+p[0],p[1]-1,+p[2]),out=[t];
  for(var i=0;i<s.date_deltas.length;i++){t+=s.date_deltas[i]*DAY;out.push(t)}return out}
function rangeStart(dates,days){if(days==null)return 0;var cut=dates[dates.length-1]-days*DAY;
  for(var i=0;i<dates.length;i++)if(dates[i]>cut)return i;return dates.length-1}
function niceStep(span){var raw=span/4,mag=Math.pow(10,Math.floor(Math.log10(raw))),ms=[1,2,2.5,5,10];
  for(var k=0;k<ms.length;k++)if(raw<=ms[k]*mag+1e-12)return ms[k]*mag;return 10*mag}
function priceDomain(v){var lo=Math.min.apply(null,v),hi=Math.max.apply(null,v),span=(hi-lo)||Math.abs(hi)*0.02||1;
  return [lo-span*0.06,hi+span*0.06]}
function ticks(lo,hi){var step=niceStep(hi-lo),t=Math.ceil(lo/step)*step,out=[];
  while(t<=hi+1e-9){out.push(Math.floor(t*1e6+0.5)/1e6);t+=step}return [out,step]}
function linePath(vals,i0,n,y){var slot=VB_W/(n-i0),s='',pen=false;
  for(var i=i0;i<n;i++){var v=vals[i];if(v==null){pen=false;continue}
    s+=(pen?'L':'M')+f1((i-i0+0.5)*slot)+' '+f1(y(v));pen=true}return s}
var nf={};
function fmt(x,dp){var k=dp;if(!nf[k])nf[k]=new Intl.NumberFormat('en-IN',{minimumFractionDigits:dp,maximumFractionDigits:dp});
  var s=nf[k].format(Math.abs(x));return (x<0&&s.replace(/[0.,]/g,'')?'−':'')+s}

function chartModel(dates,close,d50,d200,rsi,vol,key){
  var n=close.length,i0=rangeStart(dates,RANGES[key]),slot=VB_W/(n-i0),i,v;
  var H=PH.price,seen=[];
  [close,d50,d200].forEach(function(a){for(var j=i0;j<n;j++)if(a[j]!=null)seen.push(a[j])});
  var dom=priceDomain(seen),lo=dom[0],hi=dom[1];
  var py=function(v){return PAD+(hi-v)/(hi-lo)*(H-2*PAD)};
  var tk=ticks(lo,hi),tv=tk[0],dp=tk[1]>=1?0:2,yt=[],grid='';
  for(i=0;i<tv.length;i++){yt.push([f1(py(tv[i])),fmt(tv[i],dp)]);grid+='M0 '+f1(py(tv[i]))+'H'+VB_W}
  var RH=PH.rsi,ry=function(v){return PAD+(100-v)/100*(RH-2*PAD)};
  var VH=PH.vol,vmax=0;for(i=i0;i<n;i++)if(vol[i]&&vol[i]>vmax)vmax=vol[i];vmax=vmax||1;
  var up='',down='',bw=slot*0.7;
  for(i=i0;i<n;i++){v=vol[i]||0;var h=v/vmax*(VH-PAD),x=(i-i0+0.5)*slot-bw/2;
    var seg='M'+f1(x)+' '+f1(VH)+'v'+f1(-h)+'h'+f1(bw)+'v'+f1(h)+'z';
    if(i>0&&close[i]<close[i-1])down+=seg;else up+=seg}
  var step=MSTEP[key],xt=[];
  for(i=i0+1;i<n;i++){var d=new Date(dates[i]),p=new Date(dates[i-1]),m=d.getUTCMonth();
    if(m!==p.getUTCMonth()&&m%step===0){var left=(i-i0+0.5)/(n-i0)*100;
      if(left>=3&&left<=97)xt.push([f2(left),m===0?String(d.getUTCFullYear()):MON[m]])}}
  return {i0:i0,n:n,py:py,close:linePath(close,i0,n,py),d50:linePath(d50,i0,n,py),d200:linePath(d200,i0,n,py),
    grid:grid,yticks:yt,rsi:linePath(rsi,i0,n,ry),r70:f1(ry(70)),r30:f1(ry(30)),vol_up:up,vol_down:down,vmax:vmax,xticks:xt}}

/*</chart-core>*/
function priceSvg(m){return '<path class="grid" d="'+m.grid+'"/><path class="ln d200" d="'+m.d200+'"/><path class="ln d50" d="'+m.d50+'"/><path class="ln close" d="'+m.close+'"/>'}
function rsiSvg(m){return '<rect class="band" x="0" y="'+m.r70+'" width="'+VB_W+'" height="'+f1(parseFloat(m.r30)-parseFloat(m.r70))+'"/><path class="lvl" d="M0 '+m.r70+'H'+VB_W+'M0 '+m.r30+'H'+VB_W+'"/><path class="ln rsi" d="'+m.rsi+'"/>'}
function volSvg(m){return '<path class="vb up" d="'+m.vol_up+'"/><path class="vb down" d="'+m.vol_down+'"/>'}
function yTicksHtml(m){return m.yticks.map(function(t){return '<span style="top:'+t[0]+'px">'+t[1]+'</span>'}).join('')}
function xTicksHtml(m){return m.xticks.map(function(t){return '<span style="left:'+t[0]+'%">'+t[1]+'</span>'}).join('')}

var dates=decode(S),n=S.close.length,close=S.close,vol=S.volume;
var d50=expand(S.dma_50,n),d200=expand(S.dma_200,n),rsi=expand(S.rsi_14,n);
var root=el.closest('.chart'),pcol=root.querySelector('.pcol'),svgs=root.querySelectorAll('.pn');
var xh=root.querySelector('.xhair'),tip=root.querySelector('.tip'),note=root.querySelector('.tipnote');
var dot=document.createElement('div');dot.className='hdot';dot.hidden=true;pcol.appendChild(dot);
var M=null,cur=-1;

function draw(key){
  M=chartModel(dates,close,d50,d200,rsi,vol,key);
  svgs[0].innerHTML=priceSvg(M);svgs[1].innerHTML=rsiSvg(M);svgs[2].innerHTML=volSvg(M);
  root.querySelector('.yl-price').innerHTML=yTicksHtml(M);
  root.querySelector('.vmax').textContent=fmt(M.vmax/1e7,2)+' Cr';
  root.querySelector('.xaxis').innerHTML=xTicksHtml(M);
  root.querySelectorAll('.ranges button').forEach(function(b){b.setAttribute('aria-pressed',String(b.dataset.range===key))});
  root.dataset.range=key;hide();
}
window.__chart={chartModel:chartModel,draw:draw,model:function(){return M}};

var WD=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
function dfmt(t){var d=new Date(t);return WD[d.getUTCDay()]+', '+d.getUTCDate()+' '+MON[d.getUTCMonth()]+' '+d.getUTCFullYear()}
function val(x,dp,pre){return x==null?'—':(pre||'')+fmt(x,dp)}
function show(i){
  cur=i;var pct=(i-M.i0+0.5)/(M.n-M.i0)*100;
  xh.style.left=pct+'%';xh.hidden=false;
  dot.style.left=pct+'%';dot.style.top=M.py(close[i])+'px';dot.hidden=false;
  var chg=i>0?(close[i]/close[i-1]-1)*100:null;
  tip.innerHTML='<div class="td">'+dfmt(dates[i])+'</div><dl>'+
    '<dt><i class="sw close"></i>Close</dt><dd>'+val(close[i],2,'₹')+'</dd>'+
    (chg==null?'':'<dt>Day</dt><dd class="'+(chg>0.005?'up':chg<-0.005?'down':'flat')+'">'+(chg>0.005?'+':'')+fmt(chg,2)+'%</dd>')+
    '<dt><i class="sw d50"></i>50 DMA</dt><dd>'+val(d50[i],2,'₹')+'</dd>'+
    '<dt><i class="sw d200"></i>200 DMA</dt><dd>'+val(d200[i],2,'₹')+'</dd>'+
    '<dt>RSI 14</dt><dd>'+val(rsi[i],1)+'</dd>'+
    '<dt>Volume</dt><dd>'+(vol[i]==null?'—':fmt(vol[i]/1e7,2)+' Cr')+'</dd></dl>';
  tip.hidden=false;
  if(pct>55){tip.style.left='';tip.style.right='calc('+(100-pct)+'% + 10px)'}
  else{tip.style.right='';tip.style.left='calc('+pct+'% + 10px)'}
}
function hide(){cur=-1;xh.hidden=true;tip.hidden=true;dot.hidden=true}
function idxAt(clientX){var r=pcol.getBoundingClientRect(),k=M.n-M.i0;
  return M.i0+Math.max(0,Math.min(k-1,Math.floor((clientX-r.left)/r.width*k)))}

pcol.addEventListener('pointermove',function(ev){show(idxAt(ev.clientX))});
pcol.addEventListener('pointerdown',function(ev){show(idxAt(ev.clientX))});
pcol.addEventListener('pointerleave',function(ev){if(ev.pointerType==='mouse')hide()});
pcol.addEventListener('keydown',function(ev){
  var k=ev.key,step=ev.shiftKey?10:1,first=cur<0,i=first?M.n-1:cur;
  if(k==='ArrowLeft')i=first?i:Math.max(M.i0,i-step);else if(k==='ArrowRight')i=first?i:Math.min(M.n-1,i+step);
  else if(k==='Home')i=M.i0;else if(k==='End')i=M.n-1;else if(k==='Escape'){hide();return}else return;
  ev.preventDefault();show(i);
  note.textContent=tip.innerText.replace(/\n+/g,", ");
});
pcol.addEventListener('blur',hide);
root.querySelectorAll('.ranges button').forEach(function(b){b.addEventListener('click',function(){draw(b.dataset.range)})});
document.addEventListener('pointerdown',function(ev){if(cur>=0&&!pcol.contains(ev.target))hide()});
M=chartModel(dates,close,d50,d200,rsi,vol,root.dataset.range||'1Y');
})();
