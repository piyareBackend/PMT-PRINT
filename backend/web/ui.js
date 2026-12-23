'use strict';
(()=>{
const app=document.querySelector('#app'),err=document.querySelector('#error'),mode=document.body.dataset.mode;
let token=sessionStorage.getItem(mode+'Token')||'',files=[],selected=new Set(),cfg={},current='Orders',quoteResult=null,activeOrder=null;
let watchTimer=null,lastSeenOrder='',watchBusy=false;
const $=id=>document.getElementById(id),val=id=>$(id)?.value??'';
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function api(path,method='GET',body,raw=false){const h={};if(token)h.Authorization='Bearer '+token;if(body&&!raw)h['Content-Type']='application/json';const r=await fetch('/api/v1'+path,{method,headers:h,body:body?(raw?body:JSON.stringify(body)):undefined});const t=await r.text();let d={};try{d=t?JSON.parse(t):{}}catch{}if(!r.ok)throw Error(d.detail||t||('HTTP '+r.status));return d}
async function blob(path){const r=await fetch('/api/v1'+path,{headers:{Authorization:'Bearer '+token}});if(!r.ok)throw Error('File preview is unavailable');return r.blob()}
function run(fn){return async e=>{e?.preventDefault();err.textContent='';try{await fn(e)}catch(x){err.textContent=x.message}}}
const btn=(id,t)=>'<button type="button" id="'+id+'">'+t+'</button>';
const field=(id,label,type='text',v='')=>'<label>'+label+'<input id="'+id+'" type="'+type+'" value="'+esc(v)+'"></label>';
document.querySelector('#theme').onclick=()=>document.body.classList.toggle('dark');
function status(v){return '<span class="pill">'+esc(v)+'</span>'}
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const localFileCache=new Map();
async function waitForIce(pc){
 if(pc.iceGatheringState==="complete")return;
 await new Promise((resolve,reject)=>{
  const timeout=setTimeout(()=>reject(Error("WebRTC ICE gathering timed out.")),45000);
  pc.addEventListener("icegatheringstatechange",()=>{
   if(pc.iceGatheringState==="complete"){clearTimeout(timeout);resolve()}
  });
 });
}
async function upload(file){
 const max=500*1024*1024;
 if(file.size<=0||file.size>max)throw Error("Each file must be between 1 byte and 500 MiB.");
 const transfer=await api("/direct-transfers","POST",{name:file.name,size:file.size});
 const id=transfer.id;
 const pc=new RTCPeerConnection({iceServers:[
  {urls:"stun:stun.cloudflare.com:3478"},
  {urls:"stun:stun.l.google.com:19302"}
 ]});
 const channel=pc.createDataChannel("pmt-print-file",{ordered:true});
 channel.binaryType="arraybuffer";
 channel.bufferedAmountLowThreshold=256*1024;
 try{
  const openPromise=new Promise((resolve,reject)=>{
   const timeout=setTimeout(()=>reject(Error("Shop agent did not open a direct connection. Check PMT-PRINT Agent.")),120000);
   channel.addEventListener("open",()=>{clearTimeout(timeout);resolve()},{once:true});
   channel.addEventListener("error",()=>{clearTimeout(timeout);reject(Error("Direct file channel failed."))},{once:true});
   pc.addEventListener("connectionstatechange",()=>{
    if(pc.connectionState==="failed"){clearTimeout(timeout);reject(Error("Direct connection failed. This network may require a TURN relay."))}
   });
  });
  const offer=await pc.createOffer();
  await pc.setLocalDescription(offer);
  await waitForIce(pc);
  await api("/direct-transfers/"+id+"/signals","POST",{type:"offer",sdp:pc.localDescription.sdp});
  let cursor=0,answered=false;
  const deadline=Date.now()+120000;
  while(!answered&&Date.now()<deadline){
   const signals=await api("/direct-transfers/"+id+"/signals?after="+cursor);
   for(const row of signals){
    cursor=Math.max(cursor,row.id);
    if(row.message.type==="answer"){
     await pc.setRemoteDescription({type:"answer",sdp:row.message.sdp});
     answered=true;break;
    }
    if(row.message.type==="error")throw Error(row.message.message||"Shop agent connection error");
   }
   if(!answered){
    const state=await api("/direct-transfers/"+id);
    if(state.status==="Failed")throw Error(state.error||"Shop PC could not receive the file");
    await sleep(250);
   }
  }
  if(!answered)throw Error("No answer from shop PC. Keep the agent online and retry.");
  await openPromise;
  const saved=new Promise((resolve,reject)=>{
   const timeout=setTimeout(()=>reject(Error("Shop PC did not confirm that the file was saved.")),180000);
   channel.addEventListener("message",e=>{
    try{
     const message=JSON.parse(e.data);
     if(message.type==="stored"){clearTimeout(timeout);resolve(message)}
     if(message.type==="error"){clearTimeout(timeout);reject(Error(message.message||"Shop agent rejected the file"))}
    }catch{}
   });
   channel.addEventListener("close",()=>{clearTimeout(timeout);reject(Error("Direct connection closed before save confirmation."))},{once:true});
  });
  channel.send(JSON.stringify({type:"start",transferId:id,name:file.name,size:file.size}));
  const chunkSize=64*1024;
  for(let offset=0;offset<file.size;offset+=chunkSize){
   while(channel.bufferedAmount>2*1024*1024){
    await new Promise(resolve=>channel.addEventListener("bufferedamountlow",resolve,{once:true}));
   }
   const chunk=await file.slice(offset,Math.min(file.size,offset+chunkSize)).arrayBuffer();
   channel.send(chunk);
   const progress=document.getElementById("progress");
   if(progress)progress.value=100*Math.min(file.size,offset+chunkSize)/file.size;
   const label=document.getElementById("progress-label");
   if(label)label.textContent="Direct transfer · "+progress.value.toFixed(1)+"%";
  }
  channel.send(JSON.stringify({type:"finish"}));
  const receipt=await saved;
  localFileCache.set(receipt.file_id,file);
  return {id:receipt.file_id,name:file.name,size:file.size};
 }finally{
  try{channel.close()}catch{}
  try{pc.close()}catch{}
 }
}
function orderBody(){return {file_ids:files.filter(f=>selected.has(f.id)).map(f=>f.id),pages:Number(val('pages')),copies:Number(val('copies')),color:val('color')==='1',duplex:$('duplex').checked,payment:val('pay'),paper_size:val('paper'),pages_per_sheet:Number(val('pps')),special_paper:$('special').checked,coupon_code:val('coupon').trim(),page_range:val('range'),customer_name:val('customer-name').trim(),customer_phone:val('customer-phone').trim()}}
async function customer(){
 if(!token){token=(await api('/customer/session','POST')).token;sessionStorage.setItem('customerToken',token)}
 cfg=await api('/customer/config');const retentionLabel=cfg.retention_minutes?cfg.retention_minutes+' minute(s)':cfg.retention_hours+' hour(s)';files=await api('/uploads');files.forEach(f=>selected.add(f.id));
 app.innerHTML='<section><p class="pill">PIYARE MOBILE TELECOM · SELF-SERVICE</p><h1>Print your documents</h1><p class="muted">'+esc(cfg.shop)+' · Upload, preview, configure and submit. No account required.</p><p class="muted">Files transfer directly to the paired shop PC over WebRTC. They are not uploaded to cloud file storage. The shop PC and PMT-PRINT Agent must be online.</p></section><div class="grid"><section><h2>01 · Your documents</h2><div id="drop" class="drop"><p>Choose or drop PDF, image or Office files</p><input id="upload" type="file" multiple accept=".pdf,.png,.jpg,.jpeg,.webp,.doc,.docx,.pptx,.xlsx,.txt"></div>'+btn('send','Upload selected files')+'<progress id="progress" max="100" value="0"></progress><p id="progress-label" class="muted">No upload in progress.</p><div id="files"></div></section><section><h2>02 · Print settings</h2>'+field('pages','Total pages','number',1)+field('copies','Copies','number',1)+field('customer-name','Your name (optional)')+field('customer-phone','Mobile number (optional)','tel')+'<label>Colour mode<select id="color"><option value="0">Black & white</option><option value="1">Colour</option></select></label><label>Paper size<select id="paper"><option>A4</option><option>A3</option><option>A5</option><option>Letter</option></select></label><label>Pages per sheet<select id="pps"><option value="1">1 page per sheet</option><option value="2">2 pages per sheet</option><option value="4">4 pages per sheet</option></select></label><label><input type="checkbox" id="duplex"> Double-sided printing</label><label><input type="checkbox" id="special"> Special paper</label>'+field('range','Page range (example: 1-3,5)')+field('coupon','Coupon code')+'<label>Payment method<select id="pay"><option>Cash</option><option>UPI</option><option>Split</option><option>Udhar</option></select></label><p class="muted">Final price is calculated by the shop server. Payment is not confirmed until staff checks the receipt or collects cash.</p><h2 id="total">Calculate your price</h2><div id="breakdown"></div>'+btn('quote','Calculate price')+btn('order','Place order')+'</section></div><section><h2>03 · Track your orders</h2><div id="orders"></div></section>';
 showFiles();
 $('send').onclick=run(async()=>{const chosen=[...$('upload').files];if(!chosen.length)throw Error('Choose at least one file.');$('progress').value=0;for(const f of chosen){await upload(f)}files=await api('/uploads');$('progress-label').textContent='Files safely received by the shop PC.';selected=new Set(files.map(f=>f.id));showFiles();$('upload').value='';await quote()});
 $('drop').ondragover=e=>{e.preventDefault();$('drop').classList.add('drag')};$('drop').ondragleave=()=> $('drop').classList.remove('drag');
 $('drop').ondrop=e=>{e.preventDefault();$('drop').classList.remove('drag');const input=$('upload');const dt=new DataTransfer();[...e.dataTransfer.files].forEach(f=>dt.items.add(f));input.files=dt.files};
 $('quote').onclick=run(quote);['pages','copies','color','duplex','paper','pps','special','coupon'].forEach(id=>$(id).onchange=run(quote));
 $('order').onclick=run(async()=>{if(!selected.size)throw Error('Upload and select at least one file.');if(!quoteResult)await quote();const body=orderBody();body.idempotency_key=(crypto.randomUUID?crypto.randomUUID():Date.now()+'-'+Math.random().toString(36).slice(2));const o=await api('/orders','POST',body);activeOrder=o.id;await orders();if(body.payment==='UPI'||body.payment==='Split')await showQr(o.id);});
 await orders();
}
function showFiles(){
 const root=$('files');if(!root)return;
 root.innerHTML=files.map(f=>'<section><label><input type="checkbox" data-select="'+esc(f.id)+'" '+(selected.has(f.id)?'checked':'')+'> '+esc(f.name)+'</label><p class="muted">'+Math.ceil(f.size/1024)+' KB</p><div class="actions"><button data-preview="'+esc(f.id)+'">Preview</button><button data-delete="'+esc(f.id)+'">Remove</button></div></section>').join('')||'<p class="muted">No files uploaded yet.</p>';
 root.querySelectorAll('[data-select]').forEach(b=>b.onchange=()=>{b.checked?selected.add(b.dataset.select):selected.delete(b.dataset.select);quoteResult=null});
 root.querySelectorAll('[data-delete]').forEach(b=>b.onclick=run(async()=>{await api('/uploads/'+b.dataset.delete,'DELETE');selected.delete(b.dataset.delete);files=await api('/uploads');showFiles();quoteResult=null}));
 root.querySelectorAll('[data-preview]').forEach(b=>b.onclick=run(async()=>{const f=files.find(x=>x.id===b.dataset.preview);const ext=f.name.split('.').pop().toLowerCase();const data=localFileCache.get(f.id);if(!data)throw Error('This document is stored only on the shop PC. Preview it on the device that uploaded it. Remote preview would require sending a copy back over the network.');const url=URL.createObjectURL(data),area=document.createElement('section'),close=document.createElement('button');close.textContent='Close preview';close.onclick=()=>{URL.revokeObjectURL(url);area.remove()};area.append(close);let el;if(['png','jpg','jpeg','webp'].includes(ext)){el=document.createElement('img');el.alt=f.name}else{el=document.createElement('iframe');el.title='Document preview'}el.src=url;el.style='width:100%;height:65vh;border:0';area.append(el);b.closest('section').after(area)}));
}
async function quote(){if(!selected.size){$('total').textContent='Select files to calculate';return}const p=await api('/checkout/quote','POST',orderBody());quoteResult=p;$('total').textContent='₹'+Number(p.total).toFixed(2);$('breakdown').innerHTML='<p>Subtotal: ₹'+(p.subtotal_paise/100).toFixed(2)+'</p><p>Discounts: −₹'+((p.duplex_discount_paise+p.bulk_discount_paise+p.coupon_discount_paise)/100).toFixed(2)+'</p><p>Additional charges: ₹'+((p.duplex_extra_paise+p.special_paper_paise+p.service_charge_paise)/100).toFixed(2)+'</p>'+(p.minimum_applied?'<p>Minimum order charge applied.</p>':'')}
async function orders(){
 const a=await api('/orders'),root=$('orders');if(!root)return;
 root.innerHTML=a.map(o=>'<section>'+status(o.status)+'<p><b>'+esc(o.id)+'</b></p><h2>₹'+Number(o.price.total).toFixed(2)+'</h2><p class="muted">'+new Date(o.created*1000).toLocaleString()+'</p><div class="actions"><button data-track="'+esc(o.id)+'">Refresh status</button>'+(o.config.payment==='UPI'||o.config.payment==='Split'?'<button data-qr="'+esc(o.id)+'">Show UPI QR</button>':'')+'<button data-receipt="'+esc(o.id)+'">Receipt</button>'+'</div><div id="order-'+esc(o.id)+'"></div></section>').join('')||'<p class="muted">Orders you place will appear here.</p>';
 root.querySelectorAll('[data-track]').forEach(b=>b.onclick=run(async()=>{const o=await api('/orders/'+b.dataset.track);$('order-'+b.dataset.track).textContent='Latest status: '+o.status}));
 root.querySelectorAll('[data-qr]').forEach(b=>b.onclick=run(()=>showQr(b.dataset.qr)));
 root.querySelectorAll('[data-receipt]').forEach(b=>b.onclick=run(async()=>{const r=await fetch('/api/v1/orders/'+b.dataset.receipt+'/receipt',{headers:{Authorization:'Bearer '+token}});if(!r.ok)throw Error('Receipt unavailable');const u=URL.createObjectURL(await r.blob());window.open(u,'_blank','noopener')}));
}
async function showQr(oid){const data=await blob('/orders/'+oid+'/upi-qr'),url=URL.createObjectURL(data),root=$('order-'+oid)||app;let box=document.createElement('section'),img=document.createElement('img'),p=document.createElement('p');img.src=url;img.width=220;img.alt='UPI payment QR';p.textContent='Scan and pay the exact displayed amount. Keep your bank receipt; staff must verify the payment before printing.';box.append(img,p);root.append(box)}
async function ownerWatch(){
 if(mode!=='owner'||!token||watchBusy)return;
 watchBusy=true;
 try{
  const rows=await api('/owner/orders');
  const newest=rows[0]?.id||'';
  if(newest&&lastSeenOrder&&newest!==lastSeenOrder&&'Notification' in window&&Notification.permission==='granted'){
   new Notification('PMT-PRINT · New order',{body:'A print order is waiting for approval.'});
  }
  lastSeenOrder=newest;
  if(current==='Orders')await panel('Orders');
 }catch{}finally{watchBusy=false}
}
function login(){app.innerHTML='<section><p class="pill">PRIVATE OWNER ACCESS</p><h1>Owner sign in</h1>'+field('pw','Owner password','password')+btn('login','Sign in')+'</section>';$('login').onclick=run(async()=>{token=(await api('/owner/login','POST',{password:val('pw')})).token;sessionStorage.setItem('ownerToken',token);await dashboard()})}
const tabs=['Orders','Files','Payments','Reports','Settings','Rates','Queue','Printers','Staff','Agents','Transfers','Google Sheets','QR Code','Ledger','Expenses','Backups','Logout'];
async function dashboard(){const r=await api('/owner/reports');app.innerHTML='<section><p class="pill">PRIVATE OWNER WORKSPACE</p><h1>Business overview</h1><p class="muted">Management, payments, team and print operations.</p><div class="actions"><button id="enableNotifications" type="button">Enable order notifications</button></div></section><div class="grid"><section>Orders<h2>'+r.orders+'</h2></section><section>Verified receipts<h2>₹'+(r.verified_receipts_paise/100).toFixed(2)+'</h2></section><section>Credit issued<h2>₹'+(r.udhar_paise/100).toFixed(2)+'</h2></section><section>Expenses<h2>₹'+(r.expenses_paise/100).toFixed(2)+'</h2></section></div><nav>'+tabs.map(x=>btn('nav'+x,x)).join('')+'</nav><div id="panel"></div>';for(const x of tabs){$('nav'+x).onclick=run(async()=>{if(x==='Logout'){token='';sessionStorage.removeItem('ownerToken');login()}else await panel(x)})}$('enableNotifications').onclick=run(async()=>{if(!('Notification' in window))throw Error('This browser does not support notifications. Keep the owner dashboard open for live updates.');const permission=await Notification.requestPermission();if(permission!=='granted')throw Error('Notification permission was not granted. Live dashboard updates still work while this page is open.');new Notification('PMT-PRINT notifications enabled',{body:'New orders will notify this device while the dashboard is active.'})});await panel(current);const baseline=await api('/owner/orders');lastSeenOrder=baseline[0]?.id||'';if(watchTimer)clearInterval(watchTimer);watchTimer=setInterval(ownerWatch,2500);}
async function panel(x){
 current=x;tabs.forEach(t=>$('nav'+t)?.classList.toggle('active',t===x));
 const panelRoot=$('panel');
 if(x==='Google Sheets'){
  const d=await api('/owner/sheets');
  panelRoot.innerHTML='<section><h2>Google Sheets business records</h2><p class="muted">Optional free record mirror. Orders, customer contact details entered at checkout, files metadata, payments, Udhar, repayments, refunds, expenses and history sync here. Original print files and file contents never leave the shop PC.</p><p><b>Status:</b> '+(d.configured?'Configured':'Not configured')+'</p><p>Last sync: '+esc(d.last_sync||'Never')+'</p>'+(d.spreadsheet_url?'<p><a href="'+esc(d.spreadsheet_url)+'" target="_blank" rel="noopener">Open linked spreadsheet</a></p>':'')+(d.last_error?'<p style="color:#c33">Last error: '+esc(d.last_error)+'</p>':'')+'<h3>Apps Script Web App URL</h3>'+field('sheet-url','Google Apps Script /exec URL','url',d.webhook_url||'')+'<h3>Shared secret</h3>'+field('sheet-secret','Paste a random secret and keep the same value in Apps Script Project Settings','text')+'<div class="actions">'+btn('make-sheet-secret','Generate secret')+btn('copy-sheet-secret','Copy secret')+btn('save-sheet-config','Save connection')+btn('sync-sheet-now','Sync now')+'</div><p class="muted">One-time setup: create a Google Sheet, paste the repository file google-sheets/Code.gs into Extensions → Apps Script, set Script Property PMT_SHEETS_SECRET to the exact shared secret, deploy as a Web App executing as you, and copy the /exec URL here. Set access to Anyone; the secret protects the endpoint.</p></section>';
  $('make-sheet-secret').onclick=()=>{const bytes=crypto.getRandomValues(new Uint8Array(40));$('sheet-secret').value=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('')};
  $('copy-sheet-secret').onclick=run(async()=>{const secret=val('sheet-secret').trim();if(!secret)throw Error('Generate a secret first.');await navigator.clipboard.writeText(secret)});\n  $('save-sheet-config').onclick=run(async()=>{await api('/owner/sheets','PUT',{webhook_url:val('sheet-url').trim(),shared_secret:val('sheet-secret').trim()});await panel('Google Sheets')});
  $('sync-sheet-now').onclick=run(async()=>{const result=await api('/owner/sheets/sync','POST',{});if(result.spreadsheet_url)window.open(result.spreadsheet_url,'_blank','noopener');await panel('Google Sheets')});
  return
 }
 if(x==='QR Code'){
 const d=await api('/owner/qr/config');panelRoot.innerHTML='<h3>Customer access QR codes</h3><p>Public URL: '+esc(d.public_url||'Not configured')+'</p>'+btn('publicQR','Generate public QR')+'<div id="publicImage"></div><p>Local LAN URL: '+esc(d.lan_url||'Not configured')+'</p>'+btn('lanQR','Generate local QR')+'<div id="lanImage"></div><p class="muted">The LAN QR works only while the customer phone can reach the shop PC on the same local network. The public QR requires internet.</p>';
 for(const mode of ['public','lan'])$(mode==='public'?'publicQR':'lanQR').onclick=run(async()=>{const image=await blob('/owner/qr?mode='+mode),url=URL.createObjectURL(image),box=$(mode==='public'?'publicImage':'lanImage');box.innerHTML='';const img=document.createElement('img');img.src=url;img.alt=mode+' customer QR';img.width=240;const a=document.createElement('a');a.href=url;a.download='pmt-print-'+mode+'.png';a.textContent='Download '+mode+' QR';box.append(img,a)});return}
 const path={Orders:'/owner/orders',Files:'/owner/files',Payments:'/owner/payments',Reports:'/owner/reports',Settings:'/settings',Rates:'/owner/rates',Queue:'/owner/jobs',Printers:'/owner/printers',Staff:'/owner/staff',Agents:'/owner/agents',Transfers:'/owner/direct-transfers',Ledger:'/owner/ledger',Expenses:'/owner/expenses',Backups:'/owner/backups'}[x];
 const d=await api(path),p=$('panel');p.innerHTML='<section><h2>'+x+'</h2><div id="items"></div></section>';const i=$('items');
 if(x==='Transfers'){i.innerHTML=d.map(t=>'<section>'+status(t.status)+'<p><b>'+esc(t.name)+'</b> · '+(t.size/1048576).toFixed(2)+' MiB</p><p class="muted">'+esc(t.id)+' · '+new Date(t.created*1000).toLocaleString()+'</p>'+(t.local_filename?'<small>PC file: '+esc(t.local_filename)+'</small>':'')+(t.error?'<p class="muted">'+esc(t.error)+'</p>':'')+'</section>').join('')||'No direct transfers yet';return}
 if(x==='Files'){i.innerHTML=d.map(f=>'<section><b>'+esc(f.name)+'</b><p class="muted">'+esc(f.id)+' · '+(f.size/1048576).toFixed(2)+' MiB</p><button data-file-delete="'+esc(f.id)+'">Delete from shop PC</button></section>').join('')||'No files';i.querySelectorAll('[data-file-delete]').forEach(b=>b.onclick=run(async()=>{if(!confirm('Queue deletion of this local file? The PC agent will remove it when online.'))return;await api('/owner/files/'+b.dataset.fileDelete,'DELETE');await panel('Files')}));return}
 if(x==='Settings'||x==='Rates'){i.innerHTML='<textarea id="edit" rows="18">'+esc(JSON.stringify(d,null,2))+'</textarea>'+btn('save','Save changes');$('save').onclick=run(async()=>{await api(path,'PUT',JSON.parse(val('edit')));await panel(x)});return}
 if(x==='Staff'){
 i.innerHTML='<h3>Team accounts</h3>'+d.staff.map(a=>'<section><b>'+esc(a.display_name)+'</b><p>'+esc(a.username)+' · '+(a.enabled?'Enabled':'Disabled')+'</p><small>'+esc(a.permissions.join(', '))+'</small><button data-staff="'+a.id+'" data-enabled="'+(!a.enabled)+'">'+(a.enabled?'Disable':'Enable')+'</button></section>').join('')+'<h3>Create staff account</h3>'+field('suser','Username')+field('sname','Display name')+field('spass','Temporary password','password')+'<div id="permissions">'+d.available_permissions.map(p=>'<label><input type="checkbox" data-perm="'+p+'"> '+p+'</label>').join('')+'</div>'+btn('createStaff','Create account');
 $('createStaff').onclick=run(async()=>{const permissions=[...document.querySelectorAll('[data-perm]:checked')].map(n=>n.dataset.perm);await api('/owner/staff','POST',{username:val('suser'),display_name:val('sname'),password:val('spass'),permissions});await panel(x)});
 i.querySelectorAll('[data-staff]').forEach(b=>b.onclick=run(async()=>{await api('/owner/staff/'+b.dataset.staff,'PATCH',{enabled:b.dataset.enabled==='true'});await panel(x)}));return}
 if(x==='Agents'){
 i.innerHTML='<h3>Paired local print agents</h3>'+d.map(a=>'<section><b>'+esc(a.name)+'</b><p>'+esc(a.platform)+' · '+a.status+'</p><small>'+esc(a.printers.join(', '))+'</small>'+(a.enabled?'<button data-agent="'+a.id+'">Disable agent</button>':' · Disabled')+'</section>').join('')+btn('pairAgent','Generate one-time pairing code')+'<div id="pairing"></div>';
 $('pairAgent').onclick=run(async()=>{const a=await api('/owner/agents/pairing','POST');$('pairing').innerHTML='<section><b>Pairing code — expires in 10 minutes</b><pre>'+esc(a.pairing_code)+'</pre><p>Run on the shop PC:</p><pre>python pmt_print_agent.py --backend-url YOUR_API_URL --pair-code '+esc(a.pairing_code)+' --printer "PRINTER QUEUE NAME"</pre></section>'});
 i.querySelectorAll('[data-agent]').forEach(b=>b.onclick=run(async()=>{if(!confirm('Disable this agent?'))return;await api('/owner/agents/'+b.dataset.agent+'/disable','POST');await panel(x)}));return}
 if(x==='Orders'){i.innerHTML=d.map(o=>'<section>'+status(o.status)+'<p><b>'+esc(o.id)+'</b> · ₹'+Number(o.price.total).toFixed(2)+'</p><p class="muted">'+new Date(o.created*1000).toLocaleString()+' · Received ₹'+((o.payments_total_paise||0)/100).toFixed(2)+'</p><p>'+esc(o.config.customer_name||'Customer details not provided')+(o.config.customer_phone?' · '+esc(o.config.customer_phone):'')+'</p><p>'+((o.files||[]).map(f=>esc(f.name)+' ('+(f.size/1048576).toFixed(1)+' MiB)').join(' · ')||'No file metadata')+'</p><div class="actions">'+(o.status==='Awaiting owner approval'?'<button data-order="'+o.id+'" data-status="Approved">Approve</button>':'')+(o.status==='Approved'?'<button data-order="'+o.id+'" data-status="Queued">Queue for printer</button>':'')+(o.status==='Awaiting owner approval'||o.status==='Approved'||o.status==='Queued'?'<button data-order="'+o.id+'" data-status="Cancelled">Cancel</button>':'')+(['Printing','Needs operator review','Submitted'].includes(o.status)?'<button data-complete="'+o.id+'">Confirm printed</button>':'')+'<button data-invoice="'+o.id+'">Receipt</button></div></section>').join('')||'No orders';i.querySelectorAll('[data-order]').forEach(b=>b.onclick=run(async()=>{await api('/owner/orders/'+b.dataset.order+'/status','POST',{status:b.dataset.status});await panel(x)}));i.querySelectorAll('[data-complete]').forEach(b=>b.onclick=run(async()=>{if(!confirm('Confirm you inspected the printer output and the order is physically complete?'))return;await api('/owner/orders/'+b.dataset.complete+'/complete','POST');await panel(x)}));i.querySelectorAll('[data-invoice]').forEach(b=>b.onclick=()=>window.open('/api/v1/owner/invoices/'+b.dataset.invoice,'_blank'));return}
 i.innerHTML='<pre>'+esc(JSON.stringify(d,null,2))+'</pre>';
 if(x==='Backups'){i.innerHTML+=btn('backup','Create database snapshot')+'<p>Use the offline restore tool for a full filesystem backup; database snapshots alone do not contain uploaded files.</p>';$('backup').onclick=run(async()=>{await api('/owner/backups','POST');await panel(x)})}
 if(x==='Payments'){
 i.innerHTML+='<h3>Record received payment</h3>'+field('oid','Order ID')+'<label>Method<select id="method"><option>Cash</option><option>UPI</option><option>Udhar</option><option>Other</option></select></label>'+field('amount','Amount (₹)','number')+field('ref','Bank transaction reference / note')+btn('verify','Record manually verified payment')+'<h3>Record refund already sent</h3>'+field('rid','Original payment ID')+field('refundamount','Refund amount (₹)','number')+field('refundref','Refund reference / bank transaction ID')+btn('refund','Record manual refund');
 $('verify').onclick=run(async()=>{const key=crypto.randomUUID?crypto.randomUUID():String(Date.now())+Math.random();await api('/owner/payments','POST',{order_id:val('oid'),method:val('method'),amount_paise:Math.round(Number(val('amount'))*100),reference:val('ref'),idempotency_key:key});await panel(x)});
 $('refund').onclick=run(async()=>{if(!confirm('Confirm the money has already been returned to the customer?'))return;const key=crypto.randomUUID?crypto.randomUUID():String(Date.now())+Math.random();await api('/owner/refunds','POST',{payment_id:val('rid'),amount_paise:Math.round(Number(val('refundamount'))*100),reference:val('refundref'),idempotency_key:key});await panel(x)});
 }
 if(x==='Expenses'){
 i.innerHTML='<h3>Shop expenses</h3>'+d.map(e=>'<section><b>'+esc(e.description)+'</b><p>₹'+(e.amount_paise/100).toFixed(2)+' · '+new Date(e.created*1000).toLocaleString()+'</p></section>').join('')+'<h3>Record expense</h3>'+field('expdesc','Description')+field('expamount','Amount (₹)','number')+btn('addExpense','Save expense');
 $('addExpense').onclick=run(async()=>{await api('/owner/expenses','POST',{description:val('expdesc'),amount_paise:Math.round(Number(val('expamount'))*100)});await panel(x)});return}
 if(x==='Reports'){
 i.innerHTML='<pre>'+esc(JSON.stringify(d,null,2))+'</pre>'+btn('exportReport','Download orders CSV');
 $('exportReport').onclick=run(async()=>{const r=await fetch('/api/v1/owner/export',{headers:{Authorization:'Bearer '+token}});if(!r.ok)throw Error('Report export failed');const url=URL.createObjectURL(await r.blob());const a=document.createElement('a');a.href=url;a.download='pmt-print-orders.csv';a.click();URL.revokeObjectURL(url)});return}
 if(x==='Ledger'){i.innerHTML+=field('lid','Order ID')+field('repay','Repayment (₹)','number')+btn('record','Record repayment');$('record').onclick=run(async()=>{await api('/owner/ledger/repay','POST',{order_id:val('lid'),amount_paise:Math.round(Number(val('repay'))*100)});await panel(x)})}
}
run(async()=>{if(mode==='customer')await customer();else if(token){try{await dashboard()}catch{token='';sessionStorage.removeItem('ownerToken');login()}}else login()})();
})();