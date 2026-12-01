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
export function validateOrder(b) {
  if (!b || !/^[a-f0-9]{32}$/.test(b.request_id||'') || !['demo','real'].includes(b.mode) ||
      !['call','put'].includes(b.direction) || ![1,5].includes(b.expiration) ||
      !Number.isFinite(b.amount) || b.amount<=0 || Math.abs(Math.round(b.amount*100)-b.amount*100)>1e-7 ||
      !Number.isInteger(b.expires_at) ||
      typeof b.asset!=='string' || !b.asset || b.asset.length>80) throw new BridgeError('Ordem Safirion inválida',422);
  if (!['binária','binaria','binary','turbo'].includes(String(b.operation_type).toLowerCase()))
    throw new BridgeError('Safirion: este conector aceita sinais de opções binárias M1/M5',422);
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
      this.accounts.set(id,{id,records,sdk:null,binaryOptions:null,digitalOptions:null,blitzOptions:null,busy:false,connected:false,mode:'demo',last_error:null});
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
    a.busy=true;let candidate=null,expired=false;
    try {
      const creation=this.factory(b.email,b.password).then(sdk=>{candidate=sdk;if(expired){void sdk.shutdown().catch(()=>{});throw new BridgeError('Conexão expirada');}return sdk;});
      const sdk=await bounded(creation,35000,'Conexão Safirion não confirmada; confira login e verificações da conta');
      const balances=await bounded(sdk.balances(),8000);
      const matching=balances.getBalances().filter(x=>x.type===b.mode&&!x.isMargin);
      if(matching.length!==1)throw new BridgeError('A Safirion não informou uma conta única no modo solicitado');
      const balance=matching[0];
      if(!Number.isFinite(balance.amount))throw new BridgeError('Saldo Safirion inválido');
      const [binaryOptions,digitalOptions,blitzOptions,positions]=await Promise.all([
        bounded(sdk.binaryOptions(),8000),
        bounded(sdk.digitalOptions(),8000),
        bounded(sdk.blitzOptions(),8000),
        bounded(sdk.positions(),8000)
      ]);
      const connection=await sdk.wsConnectionState();
      // Bind state changes to this exact instance, so an old account cannot update a new login.
      connection.subscribeOnStateChanged(state=>{if(a.sdk===sdk)a.connected=state==='connected';});
      if(a.sdk)void a.sdk.shutdown().catch(()=>{});
      Object.assign(a,{sdk,balance,binaryOptions,digitalOptions,blitzOptions,positions,mode:b.mode,connected:true,last_error:null});
      return this.status(id);
    } catch(e) {
      expired=true;if(candidate)void candidate.shutdown().catch(()=>{});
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
  active(options,asset,now) {
    const code=normalize(asset),matches=options.getActives().filter(x=>normalize(x.ticker)===code);
    const active=matches.find(x=>!x.isSuspended&&x.canBeBoughtAt(now));
    return active||null;
  }
  async timedInstrument(options,asset,expiresAt,now) {
    const active=this.active(options,asset,now);
    if(!active)return null;
    const instruments=await bounded(active.instruments(),5000);
    return instruments.getAvailableForBuyAt(now).find(x=>x.expiredAt.getTime()===expiresAt*1000)||null;
  }
  async digitalUnderlying(a,asset,now) {
    const code=normalize(asset),underlyings=a.digitalOptions.getUnderlyingsAvailableForTradingAt(now);
    const actives=await bounded(a.sdk.actives(),5000);
    for(const underlying of underlyings) {
      let active=null;
      try { active=await actives.getActive(underlying.activeId); } catch {}
      const ticker=underlying.ticker||underlying.symbol||active?.ticker||active?.name||'';
      if(normalize(ticker)===code)return underlying;
    }
    return null;
  }
  async availableOrder(a,b,now) {
    const expiry=b.expires_at;
    const binary=await this.timedInstrument(a.binaryOptions,b.asset,expiry,now).catch(()=>null);
    if(binary)return {product:'BINARY',submit:()=>a.binaryOptions.buy(binary,b.direction,b.amount,a.balance)};
    const underlying=await this.digitalUnderlying(a,b.asset,now).catch(()=>null);
    if(underlying) {
      const instruments=await bounded(underlying.instruments(),5000).catch(()=>null);
      const instrument=instruments?.getAvailableForBuyAt(now).find(x=>x.expiredAt.getTime()===expiry*1000);
      if(instrument)return {product:'DIGITAL',submit:()=>a.digitalOptions.buySpotStrike(instrument,b.direction,b.amount,a.balance)};
    }
    const blitzActive=this.active(a.blitzOptions,b.asset,now);
    const remainingSeconds=Math.round((expiry*1000-now.getTime())/1000);
    if(blitzActive&&Array.isArray(blitzActive.expirationTimes)&&blitzActive.expirationTimes.some(x=>Number(x)===remainingSeconds)) {
      return {product:'BLITZ',submit:()=>a.blitzOptions.buy(blitzActive,b.direction,remainingSeconds,b.amount,a.balance)};
    }
    throw new BridgeError(`Ativo ${normalize(b.asset)} sem vencimento M${b.expiration} disponível em Binárias, Digital ou Blitz na Safirion`);
  }
  payout(id,asset,type) {
    const a=this.require(id),now=a.sdk.currentTime();
    const active=this.active(a.binaryOptions,asset,now);
    if(!active)throw new BridgeError(`Ativo ${normalize(asset)} indisponível em Binárias na Safirion`);
    const payout=(100-active.profitCommissionPercent)/100;
    if(!Number.isFinite(payout)||payout<0||payout>1)throw new BridgeError('Payout Safirion retornado em formato inválido');
    return {payout};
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
      // NEXUS schedules the worker one second before the displayed entry minute.
      // Safirion does not expose that minute's binary instrument until the entry
      // boundary, so wait briefly before checking the active/instrument catalog.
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
      if(this.balance(a.id).balance<b.amount)throw new BridgeError('Saldo Safirion insuficiente');
      const observed=[];listener=p=>{observed.push(p);if(observed.length>100)observed.shift();};
      a.positions.subscribeOnUpdatePosition(listener);
      this.require(a.id);this.checkReal(b.mode);
      const selected=await this.availableOrder(a,b,now);
      r.product=selected.product;
      // Once a buy method is called, never try another product automatically:
      // a timeout/rejection may still mean the broker accepted the first order.
      submitted=true;
      const order=await bounded(selected.submit(),10000,'Ordem sem confirmação; confira o histórico Safirion');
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
