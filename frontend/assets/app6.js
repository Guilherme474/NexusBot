// ---------- 6) Execução única: PRACTICE e REAL usam a mesma máquina de estados ----------
async function executarPerna({s,contaModo,valor,nivel}){const c=cfg(),ct=contas[contaModo];const g=verificarGates(contaModo,{manual:false});if(g)throw Object.assign(new Error(g.motivo),{gate:g});// NEXUS Binary already validated this signal's payout. Execution must not
// re-check or veto it here; payout metadata is not an order prerequisite.
const pay=null;if(valor>stats(ct).disponivel)throw new Error(`Saldo insuficiente para ${nivel===0?'entrada':`G${nivel}`}`);const id=gerarId();idsEnviados.add(id);ct.lastEntryTs=agora();log('info',`${nivel===0?'EXECUTANDO ENTRADA':`EXECUTANDO G${nivel}`} • ${s.pair} ${s.direction} • ${brl(valor)}`);const ordem=await comTimeout(corretora.comprar({id,par:s.pair,direcao:s.direction,valor,expiracao:s.expiry,operationType:s.operationType}),10000);log('info',`AGUARDANDO RESULTADO${nivel?` G${nivel}`:''} • ${s.pair}`);const r=await corretora.resultado({orderId:ordem.order_id,par:s.pair,valor,expiracao:s.expiry,operationType:s.operationType});return {id,valor,pay,win:r.win,profit:+Number(r.lucro).toFixed(2),orderId:ordem.order_id};}
async function executarCicloNexus(s,contaModo){const c=cfg(),ct=contas[contaModo];try{await garantirSessaoCorretora(contaModo);const g=verificarGates(contaModo,{manual:false});if(g){log('warn',`SINAL BLOQUEADO PELAS REGRAS: ${g.motivo}.`);if(g.fatal)desligarModo(contaModo,`Bot desligado: ${g.motivo}`);return false;}const base=valorEntradaEfetiva(c,ct);const legs=[];let valor=base,nivel=0,resultado=null;while(true){const perdasCiclo=Math.abs(legs.filter(x=>!x.win).reduce((a,x)=>a+x.profit,0));if(valor>+(stats(ct).disponivel-perdasCiclo).toFixed(2)){log('warn',`${nivel===0?'Entrada':`G${nivel}`} não executado: saldo disponível insuficiente.`);break;}resultado=await executarPerna({s,contaModo,valor,nivel});legs.push(resultado);if(resultado.win)break;if(nivel>=c.recoveryLevel)break;nivel++;valor=+(valor*c.galeMultiplier).toFixed(2);}const profit=+legs.reduce((a,x)=>a+x.profit,0).toFixed(2);const win=!!resultado?.win;const galeLevel=Math.max(0,legs.length-1);const trade={id:legs[0]?.id||gerarId(),ts:agora(),conta:contaModo,origem:'NEXUS',pair:s.pair,direction:s.direction,time:s.time,expiry:s.expiry,operationType:s.operationType,amount:base,g1:galeLevel>=1,g1Amount:galeLevel>=1?legs[1].valor:0,g2:false,g2Amount:0,galeLevel,status:win?'WIN':'LOSS',profit,legs:legs.map((x,i)=>({level:i,amount:x.valor,orderId:x.orderId,win:x.win,profit:x.profit}))};ct.trades.unshift(trade);const rotulo=win?(galeLevel?`WIN G${galeLevel}`:'WIN'):'LOSS';log(win?'ok':'warn',`${rotulo} • ${s.pair} ${s.direction} • ${profit>=0?'+':''}${brl(profit)}`);bip(win?'ok':'entrada');posTrade(contaModo);return true;}catch(e){const msg=e?.message||String(e);log('err',`Execução interrompida (${s.pair}): ${msg}.`);if(/timeout|sem resposta|desconect/i.test(msg))desligarModo(contaModo,'Bot desligado: execução sem confirmação.');salvar();renderTudo();return false;}}
function desligarModo(m,motivo=''){if(m==='real')autoRealArmado=false;else autoDemoAtivo=false;fila=[];if(motivo)log('err',motivo);renderTudo();}
function executarDemo(s,opts={}){return executarCicloNexus(normalizarSinalNexus(s),'demo');}
async function prepareCurrentRealOrder(){try{const s=normalizarSinalNexus(sinal);await garantirSessaoCorretora('real');preparar_ordem_real({par:s.pair,direcao:s.direction,valor:valorEntradaEfetiva(cfg(),contas.real),horario:s.time,expiracao:s.expiry,operationType:s.operationType,origem:'NEXUS',execucao:'MANUAL'});}catch(e){log('err',e.message);alert(e.message);}}
function preparar_ordem_real(payload){ordem_real_preparada={...payload};usuario_confirmou=false;if(payload.execucao==='AUTOMATICA')return;const st=stats(contas.real);$('modalPair').textContent=payload.par;const d=$('modalDirection');d.textContent=payload.direcao;d.style.color=payload.direcao==='CALL'?'var(--green)':'var(--red)';const pct=st.balance>0?(payload.valor/st.balance*100).toFixed(1).replace('.',','):'—';$('modalAmount').textContent=`${brl(payload.valor)} (${pct}% do saldo)`;$('modalTime').textContent=payload.horario;$('modalExpiry').textContent=payload.expiracao;$('confirmModal').classList.add('show');}
async function confirmRealOrder(){const o=ordem_real_preparada;usuario_confirmou=true;$('confirmModal').classList.remove('show');ordem_real_preparada=null;if(!o)return false;const s={pair:o.par,direction:o.direcao,time:o.horario,expiry:o.expiracao,operationType:o.operationType||'Binária'};return executarCicloNexus(s,'real');}
function cancelRealOrder(){usuario_confirmou=false;ordem_real_preparada=null;$('confirmModal').classList.remove('show');}
async function executar_ordem_real(){const o=ordem_real_preparada;if(!o)return false;ordem_real_preparada=null;return executarCicloNexus({pair:o.par,direction:o.direcao,time:o.horario,expiry:o.expiracao,operationType:o.operationType||'Binária'},'real');}
function conferido(id){const t=contas.real.trades.find(x=>x.id===id);if(!t)return;t.status='CONFERIDA';log('info',`Ordem ${t.pair} marcada como conferida na corretora.`);salvar();renderTudo();}
function toggleAutoReal(el){if(el&&!el.checked){desarmar('Bot automático desligado.');return;}if(modo!=='real'){if(el)el.checked=false;alert('Mude para o MODO REAL para ligar o bot automático.');return;}const g=verificarGates('real',{manual:true});if(g&&g.fatal){if(el)el.checked=false;alert(g.motivo);return;}armar();}
function armar(){autoRealArmado=true;avisoBot='';fila=[];const c=cfg();log('ok',`Bot automático LIGADO: entrada ${brl(c.entryAmount)}, Stop Win ${brl(c.stopWin)}, Stop Loss ${brl(c.stopLoss)}.`);bip('ok');renderTudo();}
function desarmar(motivo,alerta=false){autoRealArmado=false;fila=[];avisoBot=motivo||'';if(motivo)log(alerta?'err':'info',motivo);if(alerta)bip('alerta');renderTudo();}
let cloudStatePromise=null;
function syncCloudBotState(){
  if(cloudStatePromise)return cloudStatePromise;
  cloudStatePromise=readCloudBotState().finally(()=>{cloudStatePromise=null;});
  return cloudStatePromise;
}
async function readCloudBotState(){
  try{
    const dateParts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Sao_Paulo',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());const datePart=t=>dateParts.find(x=>x.type===t)?.value||'';const todayIso=datePart('year')+'-'+datePart('month')+'-'+datePart('day');const archiveDate=String(globalThis.NEXUS_BOT_HISTORY_DATE||todayIso);
    const statePath=archiveDate?('/api/state?session_date='+encodeURIComponent(archiveDate)):'/api/state';
    const s=await adapterFetch(statePath,{timeout:5000});
    if(typeof hidratarContaCloud==='function')hidratarContaCloud(s);
    cloudStatus=s;
    cloudSessions=Array.isArray(s?.sessions)?s.sessions:[];
    if(typeof syncPendingSessionPrompt==='function')syncPendingSessionPrompt();
    autoRealArmado=s?.config?.mode==='real'&&!!s.enabled;
    autoDemoAtivo=s?.config?.mode!=='real'&&!!s.enabled;
    const d=s?.last_signal_decision||{};
    const temSinal=!!s?.enabled&&!!s?.last_signal&&!!d?.at;
    if(temSinal){
      sinal=normalizarSinalNexus(s.last_signal);
      veredito=d.queued?{ok:true}:(d.reason&&d.reason!=='sinal duplicado'?{ok:false,reason:d.reason}:null);
    }else{
      sinal={pair:'---',direction:'---',time:'--:--',expiry:'---',operationType:'Binária'};
      veredito=null;
    }
    const cloudTrades=Array.isArray(s?.history)?s.history:[];
    const ct=contas[s?.config?.mode==='real'?'real':'demo'];
    if(ct){
      ct.trades=cloudTrades.map(h=>{
        const sig=h.signal||{},legs=Array.isArray(h.legs)?h.legs:[],galeLevel=Math.max(0,legs.length-1);
        return {id:h.id||gerarId(),ts:(Number(h.ts)||agora()*.001)*1000,conta:h.mode||s.config.mode,origem:'NEXUS',
          pair:sig.pair||'—',direction:sig.direction||'—',time:sig.time||'—',expiry:sig.expiry||'M1',
          operationType:sig.operationType||'Binária',amount:Number(legs[0]?.amount||0),
          g1:galeLevel>=1,g1Amount:galeLevel>=1?Number(legs[1]?.amount||0):0,
          g2:galeLevel>=2,g2Amount:galeLevel>=2?Number(legs[2]?.amount||0):0,
          galeLevel,status:String(h.result||'').startsWith('WIN')?'WIN':h.result==='DRAW'?'DRAW':'LOSS',profit:Number(h.profit||0),legs};
      });
    }
    renderTudo();
    return s;
  }catch(e){return null;}
}
async function enviarConfigCloud(){
  const c=cfg();
  return adapterFetch('/api/config',{method:'PUT',body:{
    mode:modo,market:c.signalMarket,timeframe:c.signalTimeframe,h1_retest_m1:c.h1RetestM1,h1_retest_m5:c.h1RetestM5,
    entry_amount:c.entryAmount,entry_mode:c.entryMode,entry_percent:c.entryPercent,min_payout:c.minPayout,gale_level:c.recoveryLevel,
    gale_multiplier:c.galeMultiplier,loss_recovery_pct:c.lossRecoveryPct,
    stop_win:c.stopWin,stop_loss:c.stopLoss,post_loss_mode:c.postLossMode,max_recovery_cycles:c.maxRecoveryCycles
  },timeout:7000});
}
async function salvarConfiguracoesCloud(){
  const btn=$('saveConfigBtn');
  try{
    if(btn){btn.disabled=true;btn.textContent='SALVANDO...';}
    salvar();
    const r=await enviarConfigCloud();
    if(r?.config){
      const x=r.config;
      if($('signalMarket'))$('signalMarket').value=x.market;
      if($('signalTimeframe'))$('signalTimeframe').value=x.timeframe;
      if($('h1RetestM1'))$('h1RetestM1').value=String(!!x.h1_retest_m1);if($('h1RetestM5'))$('h1RetestM5').value=String(!!x.h1_retest_m5);
      if($('entryAmount'))$('entryAmount').value=x.entry_amount;if($('entryMode'))$('entryMode').value=x.entry_mode||'FIXED';if($('entryPercent'))$('entryPercent').value=x.entry_percent||1;
      if($('minPayout'))$('minPayout').value=x.min_payout;
      if($('recoveryLevel'))$('recoveryLevel').value=x.gale_level;
      if($('galeMultiplier'))$('galeMultiplier').value=x.gale_multiplier;
      if($('lossRecoveryPct'))$('lossRecoveryPct').value=x.loss_recovery_pct;
      if($('stopWin'))$('stopWin').value=x.stop_win;
      if($('stopLoss'))$('stopLoss').value=x.stop_loss;
      if($('postLossMode'))$('postLossMode').value=x.post_loss_mode||'OFF';
      if($('maxRecoveryCycles'))$('maxRecoveryCycles').value=String(x.max_recovery_cycles||0);
      syncSignalMarket();syncSignalTimeframe();syncH1Retest();syncEntryMode();syncStopModes();syncRecoveryLevel();syncMaxRecoveryCycles();syncPostLossMode();salvar();renderTudo();
    }
    log('ok','Configurações salvas no NEXUS Cloud.');
    if(btn)btn.textContent='CONFIGURAÇÕES SALVAS';
    setTimeout(()=>{if(btn)btn.textContent='SALVAR CONFIGURAÇÕES';},1800);
  }catch(e){
    log('err',`Falha ao salvar configurações: ${e.message}`);
    alert(`Não foi possível salvar as configurações: ${e.message}`);
  }finally{if(btn)btn.disabled=false;}
}
let nexusBotToggleBusy=false;
async function toggleBotExecutor(){
  if(nexusBotToggleBusy)return;
  nexusBotToggleBusy=true;
  const button=$('botToggleBtn');
  if(button){button.disabled=true;button.textContent='AGUARDE...';}
  try{
    // Reuse the latest state already synchronized by the panel. Avoid an
    // extra network round-trip before the user can stop an active Bot.
    let cloud=cloudStatus;
    if(!cloud){
      cloud=await adapterFetch('/api/state',{timeout:5000});
      cloudStatus=cloud;
    }
    const ligado=!!cloud?.enabled;
    if(ligado){
      // Stop is idempotent and clears pending signals server-side. Reflect the
      // user's command immediately; state reconciliation follows in background.
      autoRealArmado=false;autoDemoAtivo=false;fila=[];
      renderTudo();
      await adapterFetch('/api/stop',{method:'POST',timeout:7000});
      log('info','BOT desligado manualmente no NEXUS Cloud.');
      void syncCloudBotState();
      return;
    }
    if(['ENVIANDO_ORDEM','ORDEM_RESULTADO'].includes(cloud?.execution?.stage)){
      throw new Error('Existe uma ordem anterior sem confirmação. Confira o histórico na corretora. Aguarde a expiração antes de liberar uma nova ativação; o resultado não será presumido.');
    }
    if(typeof globalThis.NEXUS_BOT_ENSURE_CLOUD_SESSION!=='function')throw new Error('Atualize a página para validar a sessão Cloud.');
    await globalThis.NEXUS_BOT_ENSURE_CLOUD_SESSION();

    // Connect/switch the broker first. The API activates the isolated profile
    // for this exact broker login and DEMO/REAL mode.
    await garantirSessaoCorretora(modo);
    const activeCloud=await adapterFetch('/api/state',{timeout:5000});
    let action='auto';
    const hasPreviousSession=!!activeCloud?.session_id;
    if(activeCloud?.session_status==='STOP_WIN'||activeCloud?.session_status==='STOP_LOSS'){
      const result=activeCloud.session_status==='STOP_WIN'?'STOP WIN':'STOP LOSS';
      if(!confirm('A sessão '+modo.toUpperCase()+' anterior atingiu '+result+'.\n\nDeseja iniciar uma nova sessão independente?'))return;
      action='new';
    }else if(hasPreviousSession&&activeCloud?.session_status!=='IDLE'){
      const reason=activeCloud.session_status==='RECOVERY_LIMIT'?'O limite de ciclos de recuperação foi atingido.':'Existe uma sessão '+modo.toUpperCase()+' anterior.';
      action=confirm(reason+'\n\nDeseja continuar essa sessão, mantendo histórico, resultado acumulado e recuperação?\n\nOK = continuar. Cancelar = iniciar uma sessão nova.')?'continue':'new';
    }

    const localCfg=cfg();
    const saved=await enviarConfigCloud();
    const savedCfg=saved?.config||{};
    if(savedCfg.entry_mode!==localCfg.entryMode||Math.abs(Number(savedCfg.entry_amount)-Number(localCfg.entryAmount))>.001){
      throw new Error('O NEXUS Cloud não confirmou o tipo/valor da entrada. BOT não ativado.');
    }
    if(localCfg.entryMode==='PERCENT'&&Math.abs(Number(savedCfg.entry_percent)-Number(localCfg.entryPercent))>.0001){
      throw new Error('O NEXUS Cloud não confirmou a porcentagem da entrada. BOT não ativado.');
    }
    const r=await adapterFetch('/api/start',{method:'POST',body:{action},timeout:7000});
    autoRealArmado=modo==='real'&&!!r.enabled;
    autoDemoAtivo=modo==='demo'&&!!r.enabled;
    fila=[];
    log('ok',`BOT ${modo.toUpperCase()} LIGADO NO NEXUS Cloud.`);
    bip('ok');
    cloudStatus={...(cloudStatus||{}),...r,enabled:!!r.enabled};
    void syncCloudBotState();
  }catch(e){
    log('err',`Não foi possível ativar o BOT: ${e.message}`);
    alert(`Não foi possível ativar o BOT: ${e.message}`);
  }finally{
    nexusBotToggleBusy=false;
    if(button)button.disabled=false;
    renderTudo();
  }
}
async function setMode(m){
  if(m===modo)return;
  const cloud=await adapterFetch('/api/state',{timeout:5000}).catch(()=>null);
  if(cloud?.enabled){alert('Desative o BOT antes de trocar entre DEMO e REAL.');return;}
  try{
    // Switch the broker connection and server-side session profile immediately,
    // so the panel shows the selected mode's own history before Bot activation.
    await garantirSessaoCorretora(m);
    modo=m;autoRealArmado=false;autoDemoAtivo=false;usuario_confirmou=false;
    ordem_real_preparada=null;fila=[];avisoBot='';
    salvar();await syncCloudBotState();renderTudo();
  }catch(e){
    alert('Não foi possível trocar para '+m.toUpperCase()+': '+(e?.message||e));
  }
}
function closeResetSessionModal(){const m=$('resetSessionModal');if(m){m.classList.remove('open');m.setAttribute('aria-hidden','true');}}
function resetSession(){const m=$('resetSessionModal');if(m){m.classList.add('open');m.setAttribute('aria-hidden','false');}}
async function confirmResetSession(){
  closeResetSessionModal();
  try{
    if(modo==='real'){
      const r=await adapterFetch('/api/session/reset-real',{method:'POST',timeout:7000});
      autoRealArmado=false;fila=[];
      if(Number.isFinite(Number(r?.broker_balance)))contas.real.initial=Number(r.broker_balance);
      log('info','Sessão REAL zerada. Novo saldo inicial: '+brl(Number(r?.broker_balance||0))+'.');
    }else{
      await adapterFetch('/api/session/reset-demo',{method:'POST',timeout:7000});
      contas.demo=novaConta(Math.max(0,num('initialBalance',0)));
      autoDemoAtivo=false;fila=[];
      log('info','Sessão DEMO zerada.');
    }
    salvar();await syncCloudBotState();
  }catch(e){alert(e.message);}
}
function setAba(a){abaAtual=a;renderTabs();}
let menuAba='sessao';
function renderMenu(){for(const[id,a]of[['paneSessao','sessao'],['paneConfig','config']])$(id).style.display=menuAba===a?'block':'none';for(const[id,a]of[['navSessao','sessao'],['navAjustes','config']]){const el=$(id);if(el)el.classList.toggle('active',menuAba===a);}const nb=$('navBot');if(nb)nb.classList.remove('active');}
function navegarBot(){fecharMenu();for(const id of['navSessao','navRegistros','navAjustes']){const el=$(id);if(el)el.classList.remove('active');}const nb=$('navBot');if(nb)nb.classList.add('active');void syncCloudBotState();}
function navegarAba(a){menuAba=a;renderMenu();$('drawer').classList.add('show');travarScroll(true);const db=$('drawerBody');if(db)db.scrollTop=0;void syncCloudBotState();}
function travarScroll(v){const b=document.body;if(b&&b.style)b.style.overflow=v?'hidden':'';}
function abrirMenu(aba){if(aba)menuAba=aba;renderMenu();$('drawer').classList.add('show');travarScroll(true);}
function fecharMenu(){$('drawer').classList.remove('show');travarScroll(false);}
function fecharMenuFora(e){if(e.target===$('drawer'))fecharMenu();}
function setMenuAba(a){menuAba=a;renderMenu();$('drawerBody').scrollTop=0;}
function onCfg(){const ini=Math.max(0,num('initialBalance',0));for(const m of['demo','real'])if(contas[m].trades.length===0)contas[m].initial=ini;salvar();renderTudo();}
function exportarCSV(){const linhas=[['id','data','conta','origem','par','direcao','horario','expiracao','valor','g1','valor_g1','status','lucro']];const csv=linhas.map(l=>l.join(';')).join('\n');const blob=new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=`nexus_bot_${diaHoje()}.csv`;document.body.appendChild(a);a.click();a.remove();log('info','Histórico exportado em CSV.');}
function tick(){processarFila();tickN++;if(tickN%4!==0)return;const t=agora(),c=cfg();if(diaAtual!==diaHoje()){if(autoRealArmado)desarmar('Virada do dia: bot desligado por segurança.',true);contas.demo=novaConta(Math.max(0,num('initialBalance',0)));contas.real=novaConta(Math.max(0,num('initialBalance',0)));diaAtual=diaHoje();sinaisVistos.clear();log('info','Novo dia: sessões reiniciadas.');salvar();renderTudo();}if(tickN%20===0){atualizarConexao();}renderNotice();}
// Navigation bridge for the NEXUS Binary embedded shell.
window.addEventListener('message',function(e){
  const d=e&&e.data;if(!d||d.type!=='NEXUS_BOT_NAV')return;
  if(d.target==='bot')navegarBot();
  else if(d.target==='sessao'||d.target==='config')navegarAba(d.target);
  else if(d.target==='refresh')void syncCloudBotState();
});

