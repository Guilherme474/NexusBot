// ---------- 7) Interface ----------
function renderConexao(){const dot=$('connDot'),tx=$('connectionText'),broker=$('brokerSelect')?$('brokerSelect').value:'';atualizarCorretoraCabecalho(conn.ok&&broker?broker.toUpperCase():'SEM CONEXÃO');if(!conn.ts){dot.className='dot warn';tx.textContent='Conectando…';return;}if(!conn.ok){dot.className='dot off';tx.textContent='Sem conexão';return;}dot.className='dot';tx.textContent=`Online • ${conn.lat} ms`;}
function renderBanner(){const real=modo==='real';$('demoModeBtn').classList.toggle('active',!real);$('realModeBtn').classList.toggle('active',real);const botLigado=real?autoRealArmado:autoDemoAtivo;const botBtn=$('botToggleBtn');if(botBtn){botBtn.textContent=botLigado?'DESATIVAR BOT':'ATIVAR BOT';botBtn.className=botLigado?'btn btn-danger':'btn btn-primary';}const b=$('acctBanner');if(b){b.className=`acct ${real?'real':'demo'}`;b.hidden=true;}if($('acctTitle'))$('acctTitle').textContent='';if($('acctSub'))$('acctSub').textContent='';if($('storageNote'))$('storageNote').style.display='none';}
function renderSinal(){const c=cfg(),st=stats(conta()),ligado=!!cloudStatus?.enabled;if(!ligado){$('pairValue').textContent='---';const dir=$('directionValue');dir.textContent='---';dir.className='direction';$('timeValue').textContent='--:--';$('expiryValue').textContent='---';$('payoutValue').textContent='--';$('entryValueLabel').textContent='---';$('g1Chip').innerHTML='GALE: <b>---</b>';return;}$('pairValue').textContent=sinal.pair;const dir=$('directionValue');dir.textContent=sinal.direction;dir.className=`direction ${sinal.direction==='CALL'?'call':'put'}`;$('timeValue').textContent=sinal.time;$('expiryValue').textContent=sinal.expiry;const pay=cloudStatus?.execution?.payout;$('payoutValue').textContent=Number.isFinite(Number(pay))?`${Math.round(Number(pay)*100)}%`:'--';const realBalance=cloudStatus?.broker_balance,displayBalance=modo==='real'&&realBalance!==null&&realBalance!==undefined&&Number.isFinite(Number(realBalance))?Number(realBalance):modo==='real'?0:st.balance;const pct=displayBalance>0?(c.entryAmount/displayBalance*100).toFixed(1).replace('.',','):'—';$('entryValueLabel').textContent=`${brl(c.entryAmount)} (${pct}%)`;$('g1Chip').innerHTML=`GALE: <b>${c.g2?'ATÉ G2':(c.g1?'ATÉ G1':'DESATIVADO')}</b>`;}
function renderVeredito(){const v=$('verdict'),ce=cloudStatus?.execution,st=String(cloudStatus?.status||'');if(ce){const stage=String(ce.stage||''),level=Number(ce.level||0);if(stage==='FINALIZADO'){const label=String(ce.result||st).toUpperCase();v.className=label.startsWith('WIN')?'verdict ok':'verdict no';v.textContent=label;return;}if(['ENVIANDO_ORDEM','ORDEM_RESULTADO'].includes(stage)){if(!cloudStatus?.enabled){v.className='verdict no';v.textContent='ORDEM SEM CONFIRMAÇÃO • CONFIRA NA CORRETORA';return;}v.className='verdict ok';v.textContent=level>0?'EXECUTANDO GALE '+level:'EXECUTANDO ENTRADA';return;}}if(st.startsWith('SINAL BLOQUEADO')){v.className='verdict no';v.textContent=st.replace('SINAL BLOQUEADO PELAS REGRAS','SINAL BLOQUEADO');return;}if(st.startsWith('SINAL RECEBIDO')){v.className='verdict wait';v.textContent=st;return;}if(st.startsWith('ERRO DE EXECUÇÃO')){v.className='verdict no';v.textContent=st;return;}v.className='verdict wait';v.textContent=cloudStatus?.enabled?'AGUARDANDO SINAL DO NEXUS':'BOT DESATIVADO';}
function renderSessao(){const resetBtn=document.getElementById('resetSessionBtn');if(resetBtn)resetBtn.style.display='';const c=cfg(),st=stats(conta()),initial=Math.max(.01,conta().initial||num('initialBalance',1000)),realBalance=cloudStatus?.broker_balance,hasRealBalance=realBalance!==null&&realBalance!==undefined&&Number.isFinite(Number(realBalance));$('balanceStat').textContent=modo==='real'?(hasRealBalance?brl(Number(realBalance)):'—'):brl(st.balance);const r=$('resultStat');r.textContent=`${st.result>0?'+':''}${brl(st.result)}`;r.className=`v ${st.result>=0?'positive':'negative'}`;$('resultPctStat').textContent=`${st.result>0?'+':''}${(st.result/initial*100).toFixed(2).replace('.',',')}%`;$('winsStat').textContent=st.wins;$('lossStat').textContent=st.losses;$('stopProgressText').textContent=`Stop Win: ${brl(c.stopWin)}`;$('stopLossText').textContent=`Stop Loss: ${brl(c.stopLoss)}`;const base=st.result>=0?(c.stopWin||1):(c.stopLoss||1),bar=$('sessionProgress');bar.style.width=`${Math.min(100,Math.max(0,Math.abs(st.result)/base*100))}%`;bar.style.background=st.result>=0?'linear-gradient(90deg,var(--cyan),var(--green))':'linear-gradient(90deg,var(--red),#ff8792)';const done=conta().trades.filter(t=>t.status==='WIN'||t.status==='LOSS');$('directStat').textContent=done.filter(t=>(t.galeLevel||0)===0&&!t.g1).length;$('g1Stat').textContent=done.filter(t=>(t.galeLevel||(t.g1?1:0))===1).length;$('g2Stat').textContent=done.filter(t=>(t.galeLevel||0)===2||t.g2).length;}
function itemTrade(t){const g1=t.galeLevel===2||t.g2?` • G2 ${brl(t.g2Amount)}`:(t.g1?` • G1 ${brl(t.g1Amount)}`:'');const sign=t.profit>0?'+':'';let res,cls;if(t.status==='WIN'){res=`WIN<br>${sign}${brl(t.profit)}`;cls='win';}else if(t.status==='LOSS'){res=`LOSS<br>${sign}${brl(t.profit)}`;cls='loss';}else if(t.status==='DRAW'){res='DRAW<br>'+brl(t.profit);cls='wait';}else if(t.status==='ABERTA'){res='ABERTA<br>aguardando';cls='wait';}else if(t.status==='INCERTA'){res=`SEM RESPOSTA<br><button class="btn btn-ghost mini" onclick="conferido('${t.id}')">JÁ CONFERI</button>`;cls='inc';}else{res='CONFERIDA';cls='wait';}return `<div class="trade"><div class="trade-main"><div class="trade-line"><span class="trade-pair">${t.pair}</span><span class="trade-dir ${t.direction==='CALL'?'call':'put'}">${t.direction}</span></div><div class="trade-meta">${t.origem} • ${t.time} • ${t.expiry} • Entrada ${brl(t.amount)}${g1}</div></div><div class="trade-result ${cls}">${res}</div></div>`;}
function tradeCloudParaUI(h){const sig=h.signal||{},legs=Array.isArray(h.legs)?h.legs:[],galeLevel=Math.max(0,legs.length-1);return {id:h.id||'',ts:Number(h.ts||0)*1000,origem:'NEXUS',pair:sig.pair||'—',direction:sig.direction||'—',time:sig.time||'—',expiry:sig.expiry||'M1',amount:Number(legs[0]?.amount||0),g1:galeLevel>=1,g1Amount:Number(legs[1]?.amount||0),g2:galeLevel>=2,g2Amount:Number(legs[2]?.amount||0),galeLevel,status:String(h.result||'').startsWith('WIN')?'WIN':h.result==='DRAW'?'DRAW':'LOSS',profit:Number(h.profit||0)};}
let historyRenderKey='';
let historyRenderMode='';
function historyTodayIso(){
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Sao_Paulo',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
  const part=type=>parts.find(x=>x.type===type)?.value||'';
  return part('year')+'-'+part('month')+'-'+part('day');
}
let historyArchiveDateFilter=String(globalThis.NEXUS_BOT_HISTORY_DATE||historyTodayIso());
globalThis.NEXUS_BOT_HISTORY_DATE=historyArchiveDateFilter;
function historyDateIso(value){
  const m=String(value||'').match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
  if(m)return `${m[3]}-${m[2]}-${m[1]}`;
  const t=Date.parse(value);return Number.isFinite(t)?new Date(t).toISOString().slice(0,10):'';
}
async function setHistoryArchiveDate(value){
  historyArchiveDateFilter=String(value||historyTodayIso());
  globalThis.NEXUS_BOT_HISTORY_DATE=historyArchiveDateFilter;
  const picker=$('historyArchiveDate');if(picker)picker.value=historyArchiveDateFilter;
  historyRenderKey='';
  if(cloudStatePromise)await cloudStatePromise.catch(()=>null);
  await syncCloudBotState();
  renderTabs(true);
}
function renderTabs(force=false){
  const picker=$('historyArchiveDate');if(picker&&picker.value!==historyArchiveDateFilter)picker.value=historyArchiveDateFilter;
  const ct=conta(),body=$('tabBody');
  if(historyRenderMode!==modo){historyRenderMode=modo;historyRenderKey='';force=true;}
  const isToday=historyArchiveDateFilter===historyTodayIso();
  const liveTrades=modo==='real'?(Array.isArray(cloudStatus?.history)?cloudStatus.history:[]):(Array.isArray(ct.trades)?ct.trades:[]);
  const archived=Array.isArray(cloudSessions)?cloudSessions:[];
  const filtered=archived.filter(s=>historyDateIso(s.date)===historyArchiveDateFilter&&s.saved!==false);
  const key=[modo,historyArchiveDateFilter,cloudStatus?.session_id,cloudStatus?.session_status,cloudStatus?.day_profit,
    liveTrades.map(x=>[x.id,x.result||x.status,x.profit,x.ts].join('~')).join(','),
    filtered.map(s=>[s.id,s.status,s.profit,(s.trades||[]).length].join(':')).join('|')].join('::');
  if(!force&&key===historyRenderKey)return;
  historyRenderKey=key;
  const visibleCount=filtered.reduce((n,s)=>n+(Array.isArray(s.trades)?s.trades.length:0),0)+(isToday?liveTrades.length:0);
  $('historyCount').textContent=`${visibleCount} ${visibleCount===1?'entrada':'entradas'}`;
  if(isToday){
    const liveStatus=cloudStatus?.enabled?'EM EXECUÇÃO':String(cloudStatus?.session_status||'PAUSADA').replaceAll('_',' ');
    const visibleTrades=modo==='real'?liveTrades.map(tradeCloudParaUI):liveTrades;
    const archivedHtml=filtered.map((s,i)=>{
      const trades=(s.trades||[]).map(tradeCloudParaUI),n=s.number||Math.max(1,filtered.length-i);
      const status=String(s.status||'ENCERRADA').replaceAll('_',' '),sign=Number(s.profit)>0?'+':'';
      const sessionKey=String(s.id||s.date+'-'+n);
      return `<details class="session-archive" data-session-key="${sessionKey}"><summary><strong>Sessão ${n}</strong><span>${status} • ${sign}${brl(s.profit)}</span></summary><div class="session-archive-content"><div class="history">${trades.length?trades.map(itemTrade).join(''):'<div class="empty">Nenhuma entrada registrada nesta sessão.</div>'}</div><button class="session-delete-btn" type="button" onclick="deleteSavedSession('${sessionKey}',event)">EXCLUIR SESSÃO</button></div></details>`;
    }).join('');
    const currentHtml=`<section class="history-live">
      <div class="history-block-head"><div><div class="card-title">SESSÃO ATUAL</div><small>Operações da sessão em andamento</small></div><span class="status-pill real">${liveStatus}</span></div>
      <div class="history">${visibleTrades.length?visibleTrades.map(itemTrade).join(''):'<div class="empty">Nenhuma operação registrada na sessão atual.</div>'}</div>
    </section>`;
    body.innerHTML=(archivedHtml?'<details class="previous-sessions-group"><summary><div><div class="card-title">SESSÕES ANTERIORES DE HOJE</div><small>Resultados preservados ao iniciar novas sessões</small></div><span class="status-pill real">'+filtered.length+' sessões</span></summary><div class="previous-sessions-content">'+archivedHtml+'</div></details>':'')+currentHtml;
    return;
  }
  const groups={};
  for(const s of filtered){const date=String(s.date||'Data não informada');(groups[date]||(groups[date]=[])).push(s);}
  const savedHtml=Object.entries(groups).map(([date,list])=>`<div class="session-day"><div class="card-title saved-day-title">${date}</div>${list.map((s,i)=>{
    const trades=(s.trades||[]).map(tradeCloudParaUI),n=s.number||Math.max(1,list.length-i);
    const status=String(s.status||'ENCERRADA').replaceAll('_',' '),sign=Number(s.profit)>0?'+':'';
    const sessionKey=String(s.id||date+'-'+n);
    return `<details class="session-archive" data-session-key="${sessionKey}"><summary><strong>Sessão ${n}</strong><span>${status} • ${sign}${brl(s.profit)}</span></summary><div class="session-archive-content"><div class="history">${trades.length?trades.map(itemTrade).join(''):'<div class="empty">Nenhuma entrada registrada nesta sessão.</div>'}</div><button class="session-delete-btn" type="button" onclick="deleteSavedSession('${sessionKey}',event)">EXCLUIR SESSÃO</button></div></details>`;
  }).join('')}</div>`).join('');
  body.innerHTML=savedHtml||'<div class="empty">Nenhuma sessão salva nesta data.</div>';
}
function renderNotice(){const n=$('modeNotice'),linhas=[];let cls='notice';if(avisoBot){cls='notice warning';linhas.push(`<b>${avisoBot}</b>`);}n.style.display=linhas.length?'block':'none';n.className=cls;n.innerHTML=linhas.join('<br>');}
function renderSourceStatus(){const el=document.querySelector('.source-status');if(!el)return;const ligado=!!cloudStatus?.enabled;el.textContent=ligado?'BOT ATIVO':'BOT INATIVO';el.classList.toggle('off',!ligado);}
function renderTudo(){syncSignalMarket();syncEntryMode();syncStopModes();syncRecoveryLevel();syncMaxRecoveryCycles();syncPostLossMode();syncSignalTimeframe();const initialBalance=$('initialBalance'),initialBalanceHint=$('initialBalanceHint'),initialBalanceLabel=$('initialBalanceLabel');if(initialBalanceLabel)initialBalanceLabel.textContent=modo==='real'?'Saldo Real':'Saldo inicial';if(initialBalance){initialBalance.disabled=modo==='real';initialBalance.title=modo==='real'?'Saldo atualizado automaticamente ao iniciar o bot.':'';if(modo==='real')initialBalance.value='';}if(initialBalanceHint)initialBalanceHint.textContent=modo==='real'?'Saldo atualizado automaticamente ao iniciar o bot':'Informe o valor inicial da banca';const sourceMode=$('sourceMode');if(sourceMode)sourceMode.textContent=modo==='real'?'REAL':'DEMO';renderConexao();renderBanner();renderSourceStatus();renderSinal();renderVeredito();renderSessao();renderTabs();renderNotice();}


let pendingSessionPromptId=null;
function syncPendingSessionPrompt(){
  const pending=(Array.isArray(cloudSessions)?cloudSessions:[]).find(s=>s&&s.saved===false&&['STOP_WIN','STOP_LOSS'].includes(String(s.status||'')));
  if(!pending)return;
  pendingSessionPromptId=String(pending.id||'');
  const modal=$('sessionDecisionModal');
  const status=$('sessionDecisionStatus');
  const profit=$('sessionDecisionProfit');
  if(status)status.textContent=pending.status==='STOP_WIN'?'STOP WIN ATINGIDO':'STOP LOSS ATINGIDO';
  if(profit)profit.textContent=(Number(pending.profit)>0?'+':'')+brl(Number(pending.profit||0));
  if(modal){modal.classList.add('open');modal.setAttribute('aria-hidden','false');}
}
async function decideSessionArchive(action){
  const id=pendingSessionPromptId;if(!id)return;
  const saveBtn=$('saveSessionArchiveBtn'),deleteBtn=$('deleteSessionArchiveBtn');
  if(saveBtn)saveBtn.disabled=true;if(deleteBtn)deleteBtn.disabled=true;
  try{
    if(action==='save')await adapterFetch('/api/session/'+encodeURIComponent(id)+'/save',{method:'POST',timeout:7000});
    else await adapterFetch('/api/session/'+encodeURIComponent(id),{method:'DELETE',timeout:7000});
    pendingSessionPromptId=null;
    const modal=$('sessionDecisionModal');if(modal){modal.classList.remove('open');modal.setAttribute('aria-hidden','true');}
    await syncCloudBotState();
    renderTabs(true);
  }catch(e){alert('Não foi possível '+(action==='save'?'salvar':'excluir')+' a sessão: '+(e?.message||e));}
  finally{if(saveBtn)saveBtn.disabled=false;if(deleteBtn)deleteBtn.disabled=false;}
}

async function deleteSavedSession(sessionId,event){
  if(event){event.preventDefault();event.stopPropagation();}
  if(!sessionId||!confirm('Excluir definitivamente esta sessão e suas operações do histórico?'))return;
  try{
    await adapterFetch('/api/session/'+encodeURIComponent(sessionId),{method:'DELETE',timeout:7000});
    await syncCloudBotState();
    historyRenderKey='';
    renderTabs(true);
  }catch(e){alert('Não foi possível excluir a sessão: '+(e?.message||e));}
}
