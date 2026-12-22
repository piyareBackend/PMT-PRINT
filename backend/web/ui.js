'use strict';
const app=document.querySelector('#app'),err=document.querySelector('#error'),mode=document.body.dataset.mode;
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let token=sessionStorage.getItem(mode+'Token')||'', files=[], cfg={}, timer;
async function api(path,method='GET',body){let h={};if(token)h.Authorization='Bearer '+token;if(body && !(body instanceof FormData))h['Content-Type']='application/json';let r=await fetch('/api/v1'+path,{method,headers:h,body:body?(body instanceof FormData?body:JSON.stringify(body)):undefined});if(!r.ok)throw Error((await r.text()).slice(0,300));return r.json()}
function fail(e){err.textContent=e.message}function run(fn){return async e=>{if(e)e.preventDefault();err.textContent='';try{await fn(e)}catch(x){fail(x)}}}
function btn(id,t){return '<button type="button" id="'+id+'">'+t+'</button>'}
function bind(id,fn){document.getElementById(id).onclick=run(fn)}
function val(id){return document.getElementById(id).value}
document.querySelector('#theme').onclick=()=>document.body.classList.toggle('dark');
async function customer(){
if(!token){token=(await api('/customer/session','POST')).token;sessionStorage.setItem('customerToken',token)}
cfg=await api('/customer/config');files=await api('/uploads');
app.innerHTML='<h1>Print documents</h1><p>'+esc(cfg.shop)+'</p><section><h2>1. Upload</h2><input id="upload" type="file" multiple>'+btn('send','Upload')+'<div id="files"></div></section><section><h2>2. Print settings</h2><label>Pages across files <input id="pages" type="number" min="1" value="1"></label><label>Copies <input id="copies" type="number" min="1" value="1"></label><label>Colour <select id="color"><option value="0">B&W</option><option value="1">Colour</option></select></label><label>Payment <select id="pay"><option>Cash</option><option>UPI</option><option>Udhar</option><option>Split</option></select></label>'+btn('quote','Calculate')+' <span id="total"></span> '+btn('order','Submit order')+'</section><section><h2>My orders</h2><div id="orders"></div></section>';
showFiles();bind('send',async()=>{for(let f of document.querySelector('#upload').files){let d=new FormData();d.append('file',f);await api('/uploads','POST',d)}files=await api('/uploads');showFiles()});
bind('quote',async()=>{let p=await api('/checkout/quote','POST',body());document.querySelector('#total').textContent='₹'+p.total});
bind('order',async()=>{await api('/orders','POST',body());await refreshOrders()});await refreshOrders();
clearInterval(timer);timer=setInterval(()=>refreshOrders().catch(()=>{}),5000);
}
function body(){return {file_ids:files.map(f=>f.id),pages:Number(val('pages')),copies:Number(val('copies')),color:val('color')==='1',payment:val('pay')}}
function showFiles(){document.querySelector('#files').innerHTML=files.map(f=>'<p>'+esc(f.name)+' · '+f.size+' bytes <button data-del="'+f.id+'">Remove</button></p>').join('');document.querySelectorAll('[data-del]').forEach(b=>b.onclick=run(async()=>{await api('/uploads/'+b.dataset.del,'DELETE');files=await api('/uploads');showFiles()}))}
async function refreshOrders(){let a=await api('/orders');document.querySelector('#orders').innerHTML=a.map(o=>'<p>'+esc(o.id)+' · '+esc(o.status)+' · ₹'+esc(o.price.total)+'</p>').join('')||'No orders'}
function login(){app.innerHTML='<h1>Owner login</h1><section><label>Password <input id="pw" type="password" autocomplete="current-password"></label>'+btn('login','Sign in')+'</section>';bind('login',async()=>{token=(await api('/owner/login','POST',{password:val('pw')})).token;sessionStorage.setItem('ownerToken',token);await dashboard()})}
async function dashboard(){let r=await api('/owner/reports');app.innerHTML='<h1>Owner dashboard</h1><nav>'+['Orders','Files','Payments','Reports','Settings','Queue','Printers','Ledger','Backups','Logout'].map(x=>btn('nav'+x,x)).join('')+'</nav><section>Orders: '+r.orders+' · Receipts ₹'+r.verified_receipts_paise/100+'</section><div id="panel"></div>';for(let x of ['Orders','Files','Payments','Reports','Settings','Queue','Printers','Ledger','Backups'])bind('nav'+x,()=>panel(x));bind('navLogout',()=>{token='';sessionStorage.removeItem('ownerToken');login()});await panel('Orders')}
async function panel(x){let p=document.querySelector('#panel');if(x==='Settings'){let s=await api('/settings');p.innerHTML='<section><h2>Settings</h2><textarea id="cfg" rows="12" style="width:100%">'+esc(JSON.stringify(s,null,2))+'</textarea>'+btn('save','Save')+'</section>';bind('save',async()=>{await api('/settings','PUT',JSON.parse(val('cfg')));await panel(x)});return}
let path={Orders:'/owner/orders',Files:'/owner/files',Payments:'/owner/payments',Reports:'/owner/reports',Queue:'/owner/jobs',Printers:'/owner/printers',Ledger:'/owner/ledger',Backups:'/owner/backups'}[x];let data=await api(path);p.innerHTML='<section><h2>'+x+'</h2><div id="items"></div></section>';let items=p.querySelector('#items');
if(x==='Orders'){items.innerHTML=data.map(o=>'<section>'+esc(o.id)+' · '+esc(o.status)+' · ₹'+esc(o.price.total)+'<p><button data-id="'+o.id+'" data-status="Approved">Approve</button> <button data-id="'+o.id+'" data-status="Queued">Queue</button> <button data-id="'+o.id+'" data-status="Cancelled">Cancel</button></p></section>').join('')||'No orders';items.querySelectorAll('button').forEach(b=>b.onclick=run(async()=>{await api('/owner/orders/'+b.dataset.id+'/status','POST',{status:b.dataset.status});await panel(x)}));return}
items.innerHTML='<pre>'+esc(JSON.stringify(data,null,2))+'</pre>';
if(x==='Ledger'){items.innerHTML+='<label>Order ID <input id="lid"></label><label>Repayment (paise) <input id="repay" type="number"></label>'+btn('record','Record repayment');bind('record',async()=>{await api('/owner/ledger/repay','POST',{order_id:val('lid'),amount_paise:Number(val('repay'))});await panel(x)})}
if(x==='Backups'){items.innerHTML+=btn('backup','Create database backup');bind('backup',async()=>{await api('/owner/backups','POST');await panel(x)})}
if(x==='Payments'){items.innerHTML+='<label>Order ID <input id="oid"></label><label>Method <select id="method"><option>Cash</option><option>UPI</option><option>Udhar</option><option>Other</option></select></label><label>Amount in paise <input id="amount" type="number"></label><label>Reference <input id="ref"></label>'+btn('verify','Record verified payment');bind('verify',async()=>{await api('/owner/payments','POST',{order_id:val('oid'),method:val('method'),amount_paise:Number(val('amount')),reference:val('ref')});await panel(x)})}
}
run(async()=>{if(mode==='customer')await customer();else if(token){try{await dashboard()}catch(e){token='';sessionStorage.removeItem('ownerToken');login()}}else login()})();

