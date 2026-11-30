(()=>{
  'use strict';
  const API='https://nexus-binary-cloud-production-33faccff.up.railway.app/web-api/notifications';
  const ID='nexusBotNoticeCenter';
  let root=null,items=[],readIds=new Set(),busy=false,timer=null;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function request(path='',method='GET'){
    const token=await globalThis.NEXUS_BOT_TOKEN?.();
    if(!token)throw new Error('Sessão Nexus indisponível');
    const r=await fetch(API+path,{method,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},cache:'no-store'});
    const data=await r.json().catch(()=>({}));
    if(!r.ok)throw new Error(data.error||'Não foi possível carregar os avisos');
    return data;
  }
  function mount(){
    if(root||!document.querySelector('.topbar-right'))return;
    const style=document.createElement('style');style.id='nexus-notice-center-style';style.textContent=`
      .nxb-notice-wrap{position:relative;display:flex;align-items:center;margin-right:8px;z-index:80}
      .nxb-notice-bell{position:relative;width:38px;height:38px;border:1px solid rgba(56,243,164,.35);border-radius:12px;background:rgba(56,243,164,.08);color:#53e6a0;display:grid;place-items:center;cursor:pointer;padding:0}
      .nxb-notice-bell svg{width:19px;height:19px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
      .nxb-notice-count{position:absolute;right:-5px;top:-5px;min-width:17px;height:17px;padding:0 4px;border-radius:20px;background:#ef4444;color:white;font:800 10px/17px system-ui;text-align:center;border:1px solid #080d0b}
      .nxb-notice-panel{display:none;position:absolute;right:0;top:46px;width:min(350px,calc(100vw - 28px));max-height:min(68vh,520px);overflow:auto;background:#080e0c;color:#f4fff8;border:1px solid rgba(56,243,164,.32);border-radius:14px;box-shadow:0 18px 48px rgba(0,0,0,.48);padding:12px}
      .nxb-notice-wrap.open .nxb-notice-panel{display:block}
      .nxb-notice-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:2px 2px 10px;border-bottom:1px solid rgba(255,255,255,.1);font:800 12px system-ui;letter-spacing:.08em}
      .nxb-notice-refresh{border:0;background:transparent;color:#58e7a1;font:700 11px system-ui;cursor:pointer}
      .nxb-notice-item{padding:11px 3px;border-bottom:1px solid rgba(255,255,255,.08)}
      .nxb-notice-item:last-child{border-bottom:0}.nxb-notice-item.unread{border-left:2px solid #38f3a4;padding-left:9px}
      .nxb-notice-title{font:750 13px system-ui;color:#fff;margin-bottom:4px}.nxb-notice-message{font:400 12px/1.45 system-ui;color:#d6e4dc;white-space:pre-wrap;overflow-wrap:anywhere}
      .nxb-notice-meta{font:600 10px system-ui;color:#8ba397;margin-top:7px;text-transform:uppercase}
      .nxb-notice-empty,.nxb-notice-error{padding:20px 8px;text-align:center;font:500 12px/1.5 system-ui;color:#a9bbb1}
      html[data-theme="light"] .nxb-notice-panel{background:#fff;color:#17231c;border-color:#cbded2;box-shadow:0 16px 40px rgba(25,45,35,.2)}
      html[data-theme="light"] .nxb-notice-head{border-color:#e5ece8}html[data-theme="light"] .nxb-notice-item{border-color:#edf1ee}html[data-theme="light"] .nxb-notice-title{color:#17231c}html[data-theme="light"] .nxb-notice-message{color:#405348}html[data-theme="light"] .nxb-notice-meta{color:#718279}
      @media(max-width:520px){.nxb-notice-wrap{margin-right:4px}.nxb-notice-panel{right:-4px}}
    `;
    document.head.appendChild(style);
    root=document.createElement('div');root.id=ID;root.className='nxb-notice-wrap';
    root.innerHTML='<button class="nxb-notice-bell" type="button" aria-label="Central de avisos" aria-expanded="false"><svg viewBox="0 0 24 24"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg><span class="nxb-notice-count" hidden>0</span></button><section class="nxb-notice-panel" aria-label="Central de avisos"><div class="nxb-notice-head"><span>CENTRAL DE AVISOS</span><button class="nxb-notice-refresh" type="button">ATUALIZAR</button></div><div class="nxb-notice-list"><div class="nxb-notice-empty">Carregando avisos…</div></div></section>';
    const host=document.querySelector('.topbar-right');host.insertBefore(root,host.firstChild);
    root.querySelector('.nxb-notice-bell').addEventListener('click',async()=>{const open=root.classList.toggle('open');root.querySelector('.nxb-notice-bell').setAttribute('aria-expanded',String(open));if(open)await refresh();});
    root.querySelector('.nxb-notice-refresh').addEventListener('click',refresh);
    document.addEventListener('click',e=>{if(root&&!root.contains(e.target)){root.classList.remove('open');root.querySelector('.nxb-notice-bell').setAttribute('aria-expanded','false');}});
    render();
  }
  function render(){
    if(!root)return;
    const unread=items.filter(x=>!readIds.has(String(x.id))).length;
    const count=root.querySelector('.nxb-notice-count');count.textContent=unread>99?'99+':String(unread);count.hidden=!unread;
    const list=root.querySelector('.nxb-notice-list');
    if(!items.length){list.innerHTML='<div class="nxb-notice-empty">Nenhum comunicado publicado.</div>';return;}
    list.innerHTML=items.map(x=>{const id=String(x.id),unread=!readIds.has(id),date=Number(x.createdAt||0);return '<article class="nxb-notice-item '+(unread?'unread':'')+'" data-notice="'+esc(id)+'"><div class="nxb-notice-title">'+esc(x.title||'Aviso NEXUS')+'</div><div class="nxb-notice-message">'+esc(x.message||'')+'</div><div class="nxb-notice-meta">'+esc(x.kind||'info')+' · '+(date?new Date(date).toLocaleString('pt-BR'):'')+(unread?' · NÃO LIDO':' · LIDO')+'</div></article>';}).join('');
    list.querySelectorAll('[data-notice]').forEach(el=>el.addEventListener('click',async()=>{const id=el.dataset.notice;if(readIds.has(id))return;try{const r=await request('/'+encodeURIComponent(id)+'/read','POST');readIds.add(id);render();}catch(e){console.warn('NEXUS notice read failed',e);}}));
  }
  async function refresh(){if(busy)return;busy=true;const list=root?.querySelector('.nxb-notice-list');if(list&&!items.length)list.innerHTML='<div class="nxb-notice-empty">Carregando avisos…</div>';try{const d=await request();items=Array.isArray(d.items)?d.items:[];readIds=new Set(Array.isArray(d.readIds)?d.readIds.map(String):[]);render();}catch(e){if(list)list.innerHTML='<div class="nxb-notice-error">'+esc(e.message)+'</div>';console.warn('NEXUS notice center unavailable',e);}finally{busy=false;}}
  function start(){mount();if(!root){setTimeout(start,500);return;}void refresh();if(timer)clearInterval(timer);timer=setInterval(()=>{if(!document.hidden)void refresh();},60000);}
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
