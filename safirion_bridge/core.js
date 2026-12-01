import {mkdirSync, readFileSync, writeFileSync, renameSync, openSync, fsyncSync, closeSync} from 'node:fs';
import {join} from 'node:path';

export class BridgeError extends Error {
  constructor(message, status=503) { super(message); this.status=status; }
}
export async function bounded(promise, ms, message='Safirion sem resposta') {
  let timer;
  try { return await Promise.race([promise,new Promise((_,reject)=>{timer=setTimeout(()=>reject(new BridgeError(message)),ms);})]); }
  finally { clearTimeout(timer); }
}
export function normalize(value) { return String(value||'').toUpperCase().replace(/[^A-Z0-9]/g,''); }
export function normalizeOperationType(value) {
  const type=String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim();
  if(['binaria','binary'].includes(type))return 'binary';
  if(['digital','digital option','opcao digital','opcoes digitais'].includes(type))return 'digital';
  if(type==='turbo')return 'turbo';
  if(type==='blitz')return 'blitz';
  return null;
}
export function validateOrder(b) {
  if (!b || !/^[a-f0-9]{32}$/.test(b.request_id||'') || !['demo','real'].includes(b.mode) ||
      !['call','put'].includes(b.direction) || ![1,5].includes(b.expiration) ||
      !Number.isFinite(b.amount) || b.amount<=0 || Math.abs(Math.round(b.amount*100)-b.amount*100)>1e-7 ||
      !Number.isInteger(b.expires_at) ||
      typeof b.asset!=='string' || !b.asset || b.asset.length>80 || !normalizeOperationType(b.operation_type))
    throw new BridgeError('Ordem Safirion inválida ou tipo de opção não suportado',422);
}
export function netResult(position, order, balanceId) {
  if (position.status!=='closed' || position.balanceId!==balanceId ||
      !Array.isArray(position.orderIds) || !position.orderIds.includes(order.id)) return null;
  if (position.activeId!==order.activeId || !Number.isFinite(position.invest) ||
      Math.abs(position.invest-order.price)>.001 || !Number.isFinite(position.closeProfit))
    throw new BridgeError('Resultado Safirion incompatível com a ordem; confira o histórico');
  const profit=Math.round((position.closeProfit-position.invest)*100)/100;
  return {order_id:order.id,profit,win:profit>0,draw:profit===0};
}
export class Bridge {
  constructor(factory,{directory,realEnabled=false,now=()=>Date.now(),pollMs=250}={}) {
    this.factory=factory;this.directory=directory;this.realEnabled=realEnabled;this.now=now;this.pollMs=pollMs;
    this.accounts=new Map();mkdirSync(directory,{recursive:true,mode:0o700});
  }
  account(id) {
    if (!/^[a-f0-9]{64}$/.test(id)) throw new BridgeError('Identidade inválida',422);
    if (!this.accounts.has(id)) {
      let records={};
      try { records=JSON.parse(readFileSync(join(this.directory,id+'.json'),'utf8')); }
      catch(e) { if(e.code!=='ENOENT')throw new BridgeError('Registro de ordens indisponível'); }
      for(const r of Object.values(records)) if(r.state==='pending') {
        r.state='uncertain';r.error='Serviço reiniciado com ordem pendente; confira o histórico antes de operar';
      }
      this.accounts.set(id,{id,records,sdk:null,busy:false,connected:false,mode:'demo',last_error:null});
    }
    return this.accounts.get(id);
  }
  save(a) {
    const path=join(this.directory,a.id+'.json'),tmp=path+'.tmp';
    writeFileSync(tmp,JSON.stringify(a.records),{mode:0o600});
    const fd=openSync(tmp,'r');try{fsyncSync(fd);}finally{closeSync(fd);}renameSync(tmp,path);
  }
  checkReal(mode) { if(mode==='real'&&!this.realEnabled)throw new BridgeError('Modo REAL bloqueado no servidor'); }
  status(id) { const a=this.account(id);return {broker:'SAFIRION',connected:!!a.connected,ready:!!a.sdk,mode:a.mode,last_error:a.last_error}; }
  async connect(id,b) {
    const a=this.account(id);this.checkReal(b.mode);
    if(!['demo','real'].includes(b.mode)||typeof b.email!=='string'||!b.email||b.email.length>320||
       typeof b.password!=='string'||!b.password||b.password.length>1024)throw new BridgeError('Dados de conexão inválidos',422);
    if(a.busy)throw new BridgeError('Aguarde a operação Safirion atual',409);
    a.busy=true;let candidate=null,expired=false,stage='sdk_create';
    try {
      // A Safirion account accepts one authenticated SDK session per login.
      // Close the previous mode before opening the next one; otherwise a DEMO
      // session can remain active and make the REAL login fail as "session active".
      // The selected balance is still verified below against the requested mode.
      if(a.sdk) {
        const previous=a.sdk;
        a.sdk=null;a.connected=false;a.balance=null;a.positions=null;
        await bounded(Promise.resolve().then(()=>previous.shutdown()),5000,
          'A sessão Safirion anterior não foi encerrada; a troca de conta foi cancelada');
      }
      const creation=this.factory(b.email,b.password).then(sdk=>{candidate=sdk;if(expired){void sdk.shutdown().catch(()=>{});throw new BridgeError('Conexão expirada');}return sdk;});
      const sdk=await bounded(creation,35000,'Conexão Safirion não confirmada; confira login e verificações da conta');
      stage='balances';
      const balances=await bounded(sdk.balances(),8000);
      stage='balance_selection';
      const availableBalances=balances.getBalances();
      const matching=availableBalances.filter(x=>String(x.type).toLowerCase()===b.mode);
      if(matching.length!==1) {
        console.error('[SAFIRION_BALANCE_TYPES]',JSON.stringify({requested:b.mode,balances:availableBalances.map(x=>({type:String(x.type),isMargin:!!x.isMargin}))}));
        throw new BridgeError('A Safirion não informou uma conta única no modo solicitado');
      }
      const balance=matching[0];
      if(!Number.isFinite(balance.amount))throw new BridgeError('Saldo Safirion inválido');
      stage='positions';
      const positions=await bounded(sdk.positions(),8000);
      stage='websocket_state';
      const connection=await bounded(sdk.wsConnectionState(),5000,'Estado WebSocket Safirion não respondeu');
      if(!connection || typeof connection.subscribeOnStateChanged!=='function')throw new BridgeError('Estado WebSocket Safirion inválido');
      // Bind state changes to this exact instance, so an old account cannot update a new login.
      connection.subscribeOnStateChanged(state=>{if(a.sdk===sdk)a.connected=state==='connected';});
      if(a.sdk)void a.sdk.shutdown().catch(()=>{});
      Object.assign(a,{sdk,balance,turbo:null,positions,mode:b.mode,connected:true,last_error:null});
      return this.status(id);
    } catch(e) {
      expired=true;if(candidate)void candidate.shutdown().catch(()=>{});
      const detail=String(e?.message||e?.name||'unknown').replace(/[\r\n\t]/g,' ').slice(0,180);
      console.error('[SAFIRION_CONNECT_FAIL]',JSON.stringify({stage,name:String(e?.name||'Error').slice(0,60),detail}));
      a.last_error='Não foi possível conectar a Safirion; confira os dados e eventual verificação da conta';
      throw new BridgeError(a.last_error);
    } finally {a.busy=false;}
  }
  async disconnect(id) {
    const a=this.account(id);if(a.busy)throw new BridgeError('Aguarde a operação Safirion atual',409);
    const sdk=a.sdk;a.sdk=null;a.connected=false;
    if(sdk)await bounded(sdk.shutdown(),5000);
    return {ok:true};
  }
  require(id) {const a=this.account(id);if(!a.sdk||!a.connected)throw new BridgeError('Safirion desconectada');return a;}
  balance(id) {const a=this.require(id);if(!Number.isFinite(a.balance.amount))throw new BridgeError('Saldo Safirion indisponível');return {balance:a.balance.amount,mode:a.mode};}
  async resolveOption(a,asset,type,expiration,expiresAt) {
    const requested=normalizeOperationType(type);
    if(!requested)throw new BridgeError('Tipo de opção não suportado pela Safirion',422);
    // For NEXUS binary signals, use the first product that confirms the exact
    // OTC asset and expiry. For M1/M5 the SDK represents short binary contracts
    // through its Turbo facade; the user-facing operation remains Binária.
    const priority=requested==='binary'?['binary','digital','blitz']:[requested];
    const failures=[];
    for(const candidate of priority) {
      try {
        const resolved=await this.resolveOptionSingle(a,asset,candidate,expiration,expiresAt);
        return {...resolved,requestedKind:requested,fallbackUsed:candidate!==requested};
      } catch(e) {
        failures.push(`${candidate.toUpperCase()}: ${String(e?.message||'indisponível').slice(0,150)}`);
      }
    }
    throw new BridgeError(`Ativo ${normalize(asset)} sem vencimento M${expiration} disponível em Binárias, Digital ou Blitz na Safirion. ${failures.join(' | ')}`);
  }
  async resolveOptionSingle(a,asset,type,expiration,expiresAt) {
    const kind=type,code=normalize(asset),now=a.sdk.currentTime();
    if(!kind)throw new BridgeError('Tipo de opção não suportado pela Safirion',422);
    if(kind==='blitz') {
      const api=await bounded(a.sdk.blitzOptions(),5000),source=api.getActives();
      let matches=source.filter(x=>normalize(x.ticker)===code);
      // Some product catalogs omit the OTC suffix. Resolve the broker's
      // canonical active metadata and require the same currency pair + OTC flag.
      if(!matches.length&&typeof a.sdk.actives==='function') {
        const catalog=await bounded(a.sdk.actives(),5000);
        const resolved=await Promise.all(source.map(async active=>{
          const rawId=active.activeId??active.id,id=typeof rawId==='number'?rawId:Number(rawId);
          if(!Number.isSafeInteger(id)||id<=0)return {active,canonical:null};
          try{return {active,canonical:await catalog.getActive(id)};}catch{return {active,canonical:null};}
        }));
        matches=resolved.filter(({canonical})=>{
          if(!canonical)return false;
          const pair=normalize(String(canonical.currencyLeftSide||'')+String(canonical.currencyRightSide||''));
          const requestedPair=code.replace(/OTC$/,'');
          const requestedOtc=code.endsWith('OTC');
          const canonicalOtc=canonical.isOtc??canonical.is_otc??canonical.otc;
          return pair===requestedPair&&typeof canonicalOtc==='boolean'&&canonicalOtc===requestedOtc;
        }).map(({active})=>active);
      }
      if(matches.length!==1)throw new BridgeError(`Ativo ${code} indisponível em Blitz na Safirion`);
      const active=matches[0],seconds=expiration*60,quoteNow=a.sdk.currentTime();
      if(active.isSuspended||!active.canBeBoughtAt(quoteNow))throw new BridgeError(`Ativo ${code} fechado na Safirion`);
      const times=Array.isArray(active.expirationTimes)?active.expirationTimes.map(Number):[];
      if(!times.includes(seconds))throw new BridgeError(`Expiração de ${expiration} minuto(s) não oferecida em Blitz para ${code}`);
      const exactExpiry=quoteNow.getTime()+seconds*1000;
      if(Math.abs(exactExpiry-expiresAt*1000)>1500)
        throw new BridgeError('O horário programado não corresponde ao vencimento Blitz solicitado');
      const payout=Number.isFinite(active.profitCommissionPercent)?(100-active.profitCommissionPercent)/100:NaN;
      return {kind,api,active,instrument:null,payout,expiresAt:exactExpiry};
    }
    // Safirion/Quadcode separates short M1/M5 binary contracts into Turbo.
    // The signal remains BINARY at the NEXUS layer; only the SDK product catalog
    // changes so we can resolve the exact short expiry instead of querying the
    // long-term Binary catalog (which starts at 15 minutes for OTC assets).
    const sdkProduct=kind==='binary'&&[1,5].includes(expiration)?'turbo':kind;
    const api=await bounded(sdkProduct==='digital'?a.sdk.digitalOptions():sdkProduct==='binary'?a.sdk.binaryOptions():a.sdk.turboOptions(),5000);
    const source=kind==='digital'?api.getUnderlyingsAvailableForTradingAt(now):api.getActives();
    let matches=source.filter(x=>normalize(x.ticker)===code);
    // The Turbo/Binary SDK catalog can omit the OTC suffix from its ticker.
    // Resolve the candidate's canonical active metadata and require BOTH
    // currency sides and the broker's isOtc flag to match. Never cross-match
    // an OTC signal to a regular-market instrument (or vice versa).
    if(!matches.length&&typeof a.sdk.actives==='function') {
      const catalog=await bounded(a.sdk.actives(),5000);
      const resolved=await Promise.all(source.map(async instrumentActive=>{
        const rawId=instrumentActive.activeId??instrumentActive.id;
        const id=typeof rawId==='number'?rawId:Number(rawId);
        if(!Number.isSafeInteger(id)||id<=0)return {instrumentActive,canonical:null};
        try{return {instrumentActive,canonical:await catalog.getActive(id)};}
        catch{return {instrumentActive,canonical:null};}
      }));
      matches=resolved.filter(({canonical})=>{
        if(!canonical)return false;
        const pair=normalize(String(canonical.currencyLeftSide||'')+String(canonical.currencyRightSide||''));
        const requestedPair=code.replace(/OTC$/,'');
        const requestedOtc=code.endsWith('OTC');
        const canonicalOtc=canonical.isOtc??canonical.is_otc??canonical.otc;
        return pair===requestedPair&&typeof canonicalOtc==='boolean'&&canonicalOtc===requestedOtc;
      }).map(({instrumentActive})=>instrumentActive);
    }
    if(matches.length!==1) {
      console.warn('[SAFIRION_ACTIVE_LOOKUP]',JSON.stringify({
        requested:code,kind,count:source.length,
        returned:source.slice(0,100).map(x=>({
          ticker:x?.ticker??null,symbol:x?.symbol??null,name:x?.name??null,
          id:x?.id??null,activeId:x?.activeId??null,isOtc:x?.isOtc??x?.is_otc??null
        }))
      }));
      throw new BridgeError(`Ativo ${code} indisponível em ${kind} na Safirion`);
    }
    const active=matches[0];
    if(active.isSuspended)throw new BridgeError(`Ativo ${code} fechado na Safirion`);
    const instruments=await bounded(active.instruments(),5000);
    // Catalog loading is asynchronous and may cross the scheduled entry minute.
    // Use the broker clock AFTER the catalog is ready; the earlier timestamp can
    // be one second before entry and produce an empty M1/M5 expiry list.
    const quoteNow=a.sdk.currentTime();
    if(active.isSuspended||(typeof active.canBeBoughtAt==='function'&&!active.canBeBoughtAt(quoteNow)))
      throw new BridgeError(`Ativo ${code} fechado na Safirion`);
    const available=instruments.getAvailableForBuyAt(quoteNow);
    const instrument=available.find(x=>x.expiredAt instanceof Date&&Math.abs(x.expiredAt.getTime()-expiresAt*1000)<=1500);
    if(!instrument) {
      const offered=available.map(x=>x.expiredAt instanceof Date?Math.floor(x.expiredAt.getTime()/1000):null).filter(Number.isInteger);
      console.warn('[SAFIRION_EXPIRY_UNAVAILABLE]',JSON.stringify({kind,asset:code,requested:expiresAt,queriedAt:Math.floor(quoteNow.getTime()/1000),offered:offered.slice(0,12)}));
      throw new BridgeError(`Vencimento M${expiration} indisponível para ${code} em ${kind.toUpperCase()} na Safirion`);
    }
    // Payout is informational only. The exact active + instrument expiry
    // above determine tradability; absent/invalid payout must not block an
    // already approved NEXUS signal from reaching the broker.
    let payout=null;
    try {
      const rawPayout=Number(instrument.profitPercent())/100;
      if(Number.isFinite(rawPayout)&&rawPayout>=0&&rawPayout<=1)payout=rawPayout;
    } catch { /* missing payout metadata does not make the instrument untradable */ }
    return {kind,api,active,instrument,payout,expiresAt:instrument.expiredAt.getTime()};
  }
  async payout(id,asset,type,expiration=1,expiresAt) {
    const a=this.require(id),when=Number.isInteger(expiresAt)?expiresAt:Math.floor(a.sdk.currentTime().getTime()/1000)+expiration*60;
    const option=await this.resolveOption(a,asset,type,expiration,when);
    return {payout:option.payout,expires_at:Math.floor(option.expiresAt/1000),operation_type:option.kind};
  }
  order(id,b) {
    validateOrder(b);const a=this.account(id),old=a.records[b.request_id];
    if(old) {
      if(JSON.stringify(old.request)!==JSON.stringify(b))throw new BridgeError('Identificador de ordem já utilizado',409);
      return this.publicRecord(old);
    }
    this.require(id);this.checkReal(b.mode);
    if(a.mode!==b.mode)throw new BridgeError('Tipo de conta Safirion diferente do solicitado',409);
    if(a.busy)throw new BridgeError('Aguarde a operação Safirion atual',409);
    // Persist admission BEFORE sending. Never replay accepted requests on transport failure/restart.
    a.busy=true;const r={state:'pending',request:b,created:this.now()};a.records[b.request_id]=r;
    try{this.save(a);}catch(e){delete a.records[b.request_id];a.busy=false;throw new BridgeError('Falha ao registrar a ordem; nada enviado');}
    void this.execute(a,b,r);return this.publicRecord(r);
  }
  publicRecord(r) {const {request,...result}=r;return result;}
  orderStatus(id,requestId) {
    const r=this.account(id).records[requestId];if(!r)throw new BridgeError('Ordem desconhecida; não reenvie automaticamente',404);
    return this.publicRecord(r);
  }
  async execute(a,b,r) {
    let submitted=false,listener=null;
    try {
      // The short M1/M5 catalogs may publish the exact contract only at the
      // scheduled entry boundary. Wait briefly instead of rejecting too early.
      const entryAt=b.expires_at*1000-b.expiration*60000;
      const beforeEntry=entryAt-a.sdk.currentTime().getTime();
      if(beforeEntry>0) {
        if(beforeEntry>3000)throw new BridgeError('Sinal recebido antes da janela de execução');
        await new Promise(resolve=>setTimeout(resolve,beforeEntry+75));
      }
      const now=a.sdk.currentTime();
      if(Math.abs(now.getTime()-this.now())>5000)throw new BridgeError('Relógio Safirion fora de sincronia');
      const ttl=b.expires_at*1000-now.getTime();
      if(ttl<=0||ttl>(b.expiration*60+3)*1000||ttl<(b.expiration*60-10)*1000)throw new BridgeError('Horário da entrada expirado');
      const option=await this.resolveOption(a,b.asset,b.operation_type,b.expiration,b.expires_at);
      if(Math.abs(option.expiresAt-b.expires_at*1000)>1500)
        throw new BridgeError('A Safirion não confirmou o vencimento exato solicitado');
      if(this.balance(a.id).balance<b.amount)throw new BridgeError('Saldo Safirion insuficiente');
      const observed=[];listener=p=>{observed.push(p);if(observed.length>100)observed.shift();};
      a.positions.subscribeOnUpdatePosition(listener);
      this.require(a.id);this.checkReal(b.mode);submitted=true;
      // A modalidade fica registrada para auditoria. If the selected buy call
      // becomes ambiguous, mark it uncertain; never submit a second product.
      r.product=option.kind;
      r.fallback_used=option.fallbackUsed===true;
      const order=await bounded(option.kind==='digital'
        ?option.api.buySpotStrike(option.instrument,b.direction,b.amount,a.balance)
        :option.kind==='blitz'
          ?option.api.buy(option.active,b.direction,b.expiration*60,b.amount,a.balance)
          :option.api.buy(option.instrument,b.direction,b.amount,a.balance),
        10000,'Ordem sem confirmação; confira o histórico Safirion');
      if(!Number.isInteger(order.id)||order.id<=0)throw new BridgeError('Ordem sem identificação válida');
      r.order_id=order.id;this.save(a);
      const deadline=b.expires_at*1000+90000;
      while(this.now()<deadline) {
        const candidates=[...observed,...a.positions.getAllPositions(),...a.positions.getPositionsHistory().getPositions()];
        for(const p of candidates) {
          const result=netResult(p,order,a.balance.id);
          if(result){r.result=result;r.state='done';this.save(a);return;}
        }
        await new Promise(resolve=>setTimeout(resolve,this.pollMs));
      }
      throw new BridgeError('Resultado Safirion pendente; confira o histórico');
    } catch(e) {
      r.state=submitted?'uncertain':'error';
      r.error=e instanceof BridgeError?e.message:'Falha na comunicação Safirion; confira o histórico';
      a.last_error=r.error;try{this.save(a);}catch{a.connected=false;}
    } finally {if(listener)a.positions.unsubscribeOnUpdatePosition(listener);a.busy=false;}
  }
}
