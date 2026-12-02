// ---------- 2) Utilidades ----------
const $ = id => document.getElementById(id);
function parseInitialBalance(value){
  let s=String(value??'').trim().replace(/^R\$\s*/i,'').replace(/\s/g,'');
  if(!s)return NaN;
  if(s.includes(',')){
    if(!/^(?:\d+|\d{1,3}(?:\.\d{3})+),\d{1,2}$/.test(s))return NaN;
    s=s.replace(/\./g,'').replace(',','.');
  }else if(/^\d{1,3}(?:\.\d{3})+$/.test(s)){
    s=s.replace(/\./g,'');
  }else if(!/^\d+(?:\.\d{1,2})?$/.test(s))return NaN;
  return Number(s);
}
const initialBalanceInput=$('initialBalance');
if(initialBalanceInput){initialBalanceInput.type='text';initialBalanceInput.inputMode='decimal';}
const num = (id, d=0) => { const v = id==='initialBalance'?parseInitialBalance($(id).value):parseFloat($(id).value); return Number.isFinite(v) ? v : d; };
const chk = id => !!$(id).checked;
const txt = id => String($(id).value || '').trim();
// O relógio visual e a contagem regressiva seguem diretamente o relógio
// do aparelho. Timestamps continuam sendo epoch, portanto não há conversão
// manual de fuso nem dependência do relógio do servidor/Railway.
const agora = () => Date.now();
async function sincronizarRelogioServidor(){ return true; }
const pad = n => String(n).padStart(2,'0');
const brl = v => Number(v || 0).toLocaleString('pt-BR',{style:'currency',currency:'BRL'});
const sleep = ms => new Promise(r => setTimeout(r, ms));
function hhmm(ts){ const d = new Date(ts); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; }
function hhmmss(ts){ const d = new Date(ts); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; }
function diaHoje(){ const d = new Date(agora()); return `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}`; }
function fmtDur(ms){const s=Math.floor(Math.max(0,ms)/1000);const h=Math.floor(s/3600),m=Math.floor(s%3600/60),ss=s%60;return h?`${h}h${pad(m)}m`:`${pad(m)}:${pad(ss)}`;}
function gerarId(){ return `NXS-${Date.now().toString(36)}-${Math.random().toString(36).slice(2,7)}`; }
function comTimeout(promessa, ms){return new Promise((res,rej)=>{const t=setTimeout(()=>rej(Object.assign(new Error('timeout'),{timeout:true})),ms);promessa.then(v=>{clearTimeout(t);res(v);},e=>{clearTimeout(t);rej(e);});});}
function payoutSim(){ return cfg().payout; }
function setPostLossMode(value){const el=$('postLossMode');if(!el)return;const allowed=['OFF','W1','W2','W3','ADVANCED'];el.value=allowed.includes(value)?value:'OFF';syncPostLossMode();salvar();renderTudo();}
function syncPostLossMode(){const el=$('postLossMode');if(!el)return;const value=el.value||'OFF';document.querySelectorAll('#postLossModeSegment [data-postloss]').forEach(b=>b.classList.toggle('active',b.dataset.postloss===value));}
function setMaxRecoveryCycles(value){const el=$('maxRecoveryCycles');if(!el)return;el.value=String(Math.max(0,Math.min(5,Math.floor(Number(value)||0))));syncMaxRecoveryCycles();salvar();renderTudo();}
function syncMaxRecoveryCycles(){const el=$('maxRecoveryCycles');if(!el)return;const value=Math.max(0,Math.min(5,Math.floor(Number(el.value)||0)));document.querySelectorAll('#maxRecoveryCyclesSegment [data-cycles]').forEach(b=>b.classList.toggle('active',Number(b.dataset.cycles)===value));}
function setRecoveryLevel(level){const el=$('recoveryLevel');if(!el)return;el.value=String(Math.max(0,Math.min(1,Number(level)||0)));syncRecoveryLevel();salvar();renderTudo();}
function syncRecoveryLevel(){const el=$('recoveryLevel');if(!el)return;const level=Math.max(0,Math.min(1,Number(el.value)||0));document.querySelectorAll('#recoverySegment [data-level]').forEach(b=>b.classList.toggle('active',Number(b.dataset.level)===level));}
function setSignalTimeframe(value){const allowed=['M1','M5','AMBOS'];const tf=allowed.includes(value)?value:'AMBOS';$('signalTimeframe').value=tf;syncSignalTimeframe();salvar();renderTudo();}
function syncSignalTimeframe(){const el=$('signalTimeframe');if(!el)return;const tf=['M1','M5','AMBOS'].includes(el.value)?el.value:'AMBOS';el.value=tf;document.querySelectorAll('#timeframeSegment [data-timeframe]').forEach(b=>b.classList.toggle('active',b.dataset.timeframe===tf));}
function setH1Retest(tf){const id=tf==='M5'?'h1RetestM5':'h1RetestM1',el=$(id);if(!el)return;el.value=el.value==='true'?'false':'true';syncH1Retest();salvar();renderTudo();}
function syncH1Retest(){for(const tf of ['M1','M5']){const el=$('h1Retest'+tf);const active=el?.value==='true';document.querySelectorAll('#h1RetestSegment [data-h1-retest]').forEach(b=>{if(b.dataset.h1Retest===tf)b.classList.toggle('active',active);});}}
function setStopMode(kind,value){const cap=kind==='win'?'Win':'Loss',mode=value==='PERCENT'?'PERCENT':'VALUE';const el=$('stop'+cap+'Mode');if(el)el.value=mode;syncStopModes();salvar();renderTudo();}
function syncStopModes(){for(const kind of ['win','loss']){const cap=kind==='win'?'Win':'Loss',mode=txt('stop'+cap+'Mode')==='PERCENT'?'PERCENT':'VALUE';document.querySelectorAll(`.stop-mode-row [data-stop="${kind}"]`).forEach(b=>b.classList.toggle('active',b.dataset.mode===mode));const vw=$('stop'+cap+'ValueWrap'),pw=$('stop'+cap+'PercentWrap');if(vw)vw.style.display=mode==='VALUE'?'flex':'none';if(pw)pw.style.display=mode==='PERCENT'?'flex':'none';}}
function setEntryMode(value){const mode=value==='PERCENT'?'PERCENT':'FIXED';const el=$('entryMode');if(el)el.value=mode;syncEntryMode();salvar();renderTudo();}
function syncEntryMode(){const el=$('entryMode');if(!el)return;const mode=el.value==='PERCENT'?'PERCENT':'FIXED';el.value=mode;document.querySelectorAll('#entryModeSegment [data-entry-mode]').forEach(b=>b.classList.toggle('active',b.dataset.entryMode===mode));const fixed=$('fixedEntryField'),pct=$('percentEntryRow');if(fixed)fixed.style.display=mode==='FIXED'?'block':'none';if(pct)pct.style.display=mode==='PERCENT'?'block':'none';}
function setSignalMarket(value){const market=value==='MERCADO'?'MERCADO':'OTC';$('signalMarket').value=market;syncSignalMarket();salvar();renderTudo();}
function syncSignalMarket(){const el=$('signalMarket');if(!el)return;const market=el.value==='MERCADO'?'MERCADO':'OTC';el.value=market;document.querySelectorAll('#marketSegment [data-market]').forEach(b=>b.classList.toggle('active',b.dataset.market===market));}
function valorEntradaEfetiva(c,ct){const st=stats(ct);const prejuizo=Math.max(0,-st.result);if(!prejuizo||c.lossRecoveryPct<=0)return c.entryAmount;const pay=Math.max(.01,Number(cloudStatus?.execution?.payout)||.01);const extra=(prejuizo*(c.lossRecoveryPct/100))/pay;return +(c.entryAmount+extra).toFixed(2);}
function cfg(){const recoveryLevel=Math.max(0,Math.min(1,num('recoveryLevel',1))),initial=Math.max(0,num('initialBalance',0)),stopWinMode=txt('stopWinMode')==='PERCENT'?'PERCENT':'VALUE',stopLossMode=txt('stopLossMode')==='PERCENT'?'PERCENT':'VALUE',stopWinPercent=Math.max(0,Math.min(100,num('stopWinPercent',0))),stopLossPercent=Math.max(0,Math.min(100,num('stopLossPercent',0))),stopWin=stopWinMode==='PERCENT'?initial*stopWinPercent/100:Math.max(0,num('stopWin',0)),stopLoss=stopLossMode==='PERCENT'?initial*stopLossPercent/100:Math.max(0,num('stopLoss',0));return {entryAmount:Math.max(1,num('entryAmount',10)),entryMode:txt('entryMode')==='PERCENT'?'PERCENT':'FIXED',entryPercent:Math.max(.01,Math.min(100,num('entryPercent',1))),galeMultiplier:Math.max(1,num('galeMultiplier',2.2)),stopWin,stopLoss,stopWinMode,stopLossMode,stopWinPercent,stopLossPercent,recoveryLevel,lossRecoveryPct:Math.max(0,Math.min(100,num('lossRecoveryPct',0))),g1:recoveryLevel>=1,g2:false,minPayout:Math.max(0,num('minPayout',0)),signalMarket:txt('signalMarket')||'OTC',signalTimeframe:txt('signalTimeframe')||'AMBOS',h1RetestM1:txt('h1RetestM1')==='true',h1RetestM5:txt('h1RetestM5')==='true',postLossMode:txt('postLossMode')||'OFF',maxRecoveryCycles:Math.max(0,Math.min(5,Math.floor(num('maxRecoveryCycles',0)))),sound:chk('soundOn')};}
function stats(ct){const feitas=ct.trades.filter(t=>t.status==='WIN'||t.status==='LOSS').slice().reverse();let res=0,peak=0,dd=0,gw=0,gl=0,wins=0,losses=0,seqW=0,seqL=0,bestW=0,worstL=0;const curve=[0];for(const t of feitas){res=+(res+t.profit).toFixed(2);if(t.status==='WIN'){wins++;gw+=t.profit;seqW++;seqL=0;bestW=Math.max(bestW,seqW);}else{losses++;gl+=-t.profit;seqL++;seqW=0;worstL=Math.max(worstL,seqL);}peak=Math.max(peak,res);dd=Math.max(dd,peak-res);curve.push(res);}let lossStreak=0;for(const t of ct.trades){if(t.ts<=ct.streakResetTs)break;if(t.status==='LOSS')lossStreak++;else if(t.status==='WIN')break;}const abertas=ct.trades.filter(t=>t.status==='ABERTA');const reservado=abertas.reduce((a,t)=>a+t.amount,0);const balance=+(ct.initial+res).toFixed(2);return {n:ct.trades.length,feitas:feitas.length,wins,losses,result:res,peak,dd,pf:gl>0?gw/gl:(gw>0?Infinity:0),winRate:feitas.length?wins/feitas.length*100:0,balance,disponivel:+(balance-reservado).toFixed(2),abertas:abertas.length,reservado,lossStreak,bestW,worstL,curve,seq:seqW>0?`${seqW}W`:(seqL>0?`${seqL}L`:'—')};}
function log(tipo,msg){eventos.unshift({ts:agora(),tipo,msg});if(eventos.length>300)eventos.pop();if(abaAtual==='eventos')renderTabs();}
let audioCtx=null;
function bip(tipo){try{if(!cfg().sound)return;audioCtx=audioCtx||new(globalThis.AudioContext||globalThis.webkitAudioContext)();const seq=tipo==='alerta'?[[880,.16],[660,.16],[880,.26]]:tipo==='ok'?[[660,.1],[880,.16]]:[[520,.08]];let t=audioCtx.currentTime;for(const[f,d]of seq){const o=audioCtx.createOscillator(),g=audioCtx.createGain();o.frequency.value=f;g.gain.value=.05;o.connect(g);g.connect(audioCtx.destination);o.start(t);o.stop(t+d);t+=d+.04;}}catch(e){}}
// Keep only a harmless preference locally; account data comes from the signed Cloud session.
function storageKeyUsuario(){const uid=globalThis.NEXUS_BOT_UID;return uid?STORE_KEY+':'+uid:null;}
function salvar(){try{const key=storageKeyUsuario();if(key)localStorage.setItem(key,JSON.stringify({v:5,soundOn:!!document.getElementById('soundOn')?.checked}));}catch(e){storageOk=false;}}
function carregar(){try{const key=storageKeyUsuario();if(!key)return;const d=JSON.parse(localStorage.getItem(key)||'{}');const soundOn=d.soundOn??d.campos?.soundOn??true;const el=document.getElementById('soundOn');if(el)el.checked=!!soundOn;localStorage.setItem(key,JSON.stringify({v:5,soundOn:!!soundOn}));localStorage.removeItem?.(STORE_KEY);}catch(e){}}
let nexusUiUid=null;
function limparContaLocal(render=true){nexusUiUid=null;cloudStatus=null;cloudSessions=[];contas.demo=novaConta(1000);contas.real=novaConta(1000);eventos.length=0;fila=[];autoRealArmado=false;autoDemoAtivo=false;conn.ok=false;conn.ts=Date.now();for(const id of ['brokerEmail','brokerPassword','brokerSelect'])if($(id))$(id).value='';if(render)renderTudo();}
globalThis.NEXUS_BOT_RESET_UI=limparContaLocal;
function hidratarContaCloud(s){const uid=globalThis.NEXUS_BOT_UID;if(!uid||nexusUiUid===uid)return;if(!s||!s.config||typeof s.config!=='object')throw new Error('O Cloud respondeu sem a configuração da conta.');limparContaLocal(false);nexusUiUid=uid;carregar();modo=s.config.mode==='real'?'real':'demo';const fields={stopWinMode:'VALUE',stopLossMode:'VALUE',brokerSelect:s.broker,entryAmount:s.config.entry_amount,entryMode:s.config.entry_mode,entryPercent:s.config.entry_percent,signalMarket:s.config.market,signalTimeframe:s.config.timeframe,h1RetestM1:String(!!s.config.h1_retest_m1),h1RetestM5:String(!!s.config.h1_retest_m5),minPayout:s.config.min_payout,recoveryLevel:s.config.gale_level,galeMultiplier:s.config.gale_multiplier,lossRecoveryPct:s.config.loss_recovery_pct,stopWin:s.config.stop_win,stopLoss:s.config.stop_loss,postLossMode:s.config.post_loss_mode,maxRecoveryCycles:s.config.max_recovery_cycles};for(const [id,value]of Object.entries(fields))if($(id)&&value!==undefined)$(id).value=value;renderBrokerChoices();syncH1Retest();renderTudo();void atualizarConexao();}

