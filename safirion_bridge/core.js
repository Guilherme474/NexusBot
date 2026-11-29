import {mkdirSync, readFileSync, writeFileSync, renameSync, openSync, fsyncSync, closeSync} from 'node:fs';
import {join} from 'node:path';

export class BridgeError extends Error {
  constructor(message, status=503) { super(message); this.status=status; }
}
export async function bounded(promise, ms, message='corretora sem resposta') {
  let timer;
  try { return await Promise.race([promise,new Promise((_,reject)=>{timer=setTimeout(()=>reject(new BridgeError(message)),ms);})]); }
  finally { clearTimeout(timer); }
}
export function normalize(value) { return String(value||'').toUpperCase().replace(/[ /]/g,''); }
export function validateOrder(b) {
  if (!b || !/^[a-f0-9]{32}$/.test(b.request_id||'') || !['demo','real'].includes(b.mode) ||
      !['call','put'].includes(b.direction) || ![1,5].includes(b.expiration) ||
      !Number.isFinite(b.amount) || b.amount<=0 || Math.abs(Math.round(b.amount*100)-b.amount*100)>1e-7 ||
      !Number.isInteger(b.expires_at) || !Number.isFinite(b.min_payout) || b.min_payout<=0 || b.min_payout>1 ||
      typeof b.asset!=='string' || !b.asset || b.asset.length>80) throw new BridgeError('Ordem corretora inválida',422);
  if (!['binária','binaria','binary','turbo'].includes(String(b.operation_type).toLowerCase()))
    throw new BridgeError('corretora: este conector aceita sinais de opções binárias M1/M5',422);
}
export function netResult(position, order, balanceId) {
  if (position.status!=='closed' || position.balanceId!==balanceId ||
      !Array.isArray(position.orderIds) || !position.orderIds.includes(order.id)) return null;
  if (position.activeId!==order.activeId || !Number.isFinite(position.invest) ||
      Math.abs(position.invest-order.price)>.001 || !Number.isFinite(position.closeProfit))
    throw new BridgeError('Resultado corretora incompatível com a ordem; confira o histórico');
  const profit=Math.round((position.closeProfit-position.invest)*100)/100;
  return {order_id:order.id,profit,win:profit>0,draw:profit===0};
}
export class Bridge {
  constructor(factory,{directory,realEnabled=false,now=()=>Date.now(),pollMs=250,brokerName='SAFIRION'}={}) {
    this.factory=factory;this.directory=directory;this.realEnabled=realEnabled;this.now=now;this.pollMs=pollMs;this.brokerName=brokerName;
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
  status(id) { const a=this.account(id);return {broker:this.brokerName,connected:!!a.connected,ready:!!a.sdk,mode:a.mode,last_error:a.last_error}; }
  async connect(id,b) {
    const a=this.account(id);this.checkReal(b.mode);
    if(!['demo','real'].includes(b.mode)||typeof b.email!=='string'||!b.email||b.email.length>320||
       typeof b.password!=='string'||!b.password||b.password.length>1024)throw new BridgeError('Dados de conexão inválidos',422);
    if(a.busy)throw new BridgeError('Aguarde a operação corretora atual',409);
    a.busy=true;let candidate=null,expired=false,stage='sdk_create';
    try {
      const creation=this.factory(b.email,b.password).then(sdk=>{candidate=sdk;if(expired){void sdk.shutdown().catch(()=>{});throw new BridgeError('Conexão expirada');}return sdk;});
      const sdk=await bounded(creation,35000,'Conexão corretora não confirmada; confira login e verificações da conta');
      stage='balances';
      const balances=await bounded(sdk.balances(),8000);
      stage='balance_selection';
      const availableBalances=balances.getBalances();
      const matching=availableBalances.filter(x=>String(x.type).toLowerCase()===b.mode&&!x.isMargin);
      if(matching.length!==1) {
        console.error('[NEXUS_BALANCE_TYPES]',JSON.stringify({requested:b.mode,balances:availableBalances.map(x=>({type:String(x.type),isMargin:!!x.isMargin}))}));
        throw new BridgeError('A corretora não informou uma conta única no modo solicitado');
      }
      const balance=matching[0];
      if(!Number.isFinite(balance.amount))throw new BridgeError('Saldo corretora inválido');
      stage='turbo_options';
      const turbo=await bounded(sdk.turboOptions(),8000);
      stage='positions';
      const positions=await bounded(sdk.positions(),8000);
      stage='websocket_state';
      const connection=await bounded(sdk.wsConnectionState(),5000,'Estado WebSocket corretora não respondeu');
      if(!connection || typeof connection.subscribeOnStateChanged!=='function')throw new BridgeError('Estado WebSocket corretora inválido');
      // Bind state changes to this exact instance, so an old account cannot update a new login.
      connection.subscribeOnStateChanged(state=>{if(a.sdk===sdk)a.connected=state==='connected';});
      if(a.sdk)void a.sdk.shutdown().catch(()=>{});
      Object.assign(a,{sdk,balance,turbo,positions,mode:b.mode,connected:true,last_error:null});
      return this.status(id);
    } catch(e) {
      expired=true;if(candidate)void candidate.shutdown().catch(()=>{});
      const detail=String(e?.message||e?.name||'unknown').replace(/[\r\n\t]/g,' ').slice(0,180);
      console.error('[SAFIRION_CONNECT_FAIL]',JSON.stringify({stage,name:String(e?.name||'Error').slice(0,60),detail}));
      a.last_error='Não foi possível conectar a corretora; confira os dados e eventual verificação da conta';
      throw new BridgeError(a.last_error);
    } finally {a.busy=false;}
  }
  async disconnect(id) {
    const a=this.account(id);if(a.busy)throw new BridgeError('Aguarde a operação corretora atual',409);
    const sdk=a.sdk;a.sdk=null;a.connected=false;
    if(sdk)await bounded(sdk.shutdown(),5000);
    return {ok:true};
  }
  require(id) {const a=this.account(id);if(!a.sdk||!a.connected)throw new BridgeError('corretora desconectada');return a;}
  balance(id) {const a=this.require(id);if(!Number.isFinite(a.balance.amount))throw new BridgeError('Saldo corretora indisponível');return {balance:a.balance.amount,mode:a.mode};}
  active(a,asset) {
    const code=normalize(asset),matches=a.turbo.getActives().filter(x=>normalize(x.ticker)===code);
    if(matches.length!==1)throw new BridgeError(`Ativo ${code} indisponível na corretora`);
    const active=matches[0],now=a.sdk.currentTime();
    if(active.isSuspended||!active.canBeBoughtAt(now))throw new BridgeError(`Ativo ${code} fechado na corretora`);
    return active;
  }
  payout(id,asset,type) {
    if(!['binária','binaria','binary','turbo'].includes(String(type).toLowerCase()))throw new BridgeError('corretora: use opções binárias M1/M5');
    const a=this.require(id),active=this.active(a,asset),payout=(100-active.profitCommissionPercent)/100;
    if(!Number.isFinite(payout)||payout<=0||payout>1)throw new BridgeError('Payout corretora indisponível');
    return {payout};
  }
  order(id,b) {
    validateOrder(b);const a=this.account(id),old=a.records[b.request_id];
    if(old) {
      if(JSON.stringify(old.request)!==JSON.stringify(b))throw new BridgeError('Identificador de ordem já utilizado',409);
      return this.publicRecord(old);
    }
    this.require(id);this.checkReal(b.mode);
    if(a.mode!==b.mode)throw new BridgeError('Tipo de conta corretora diferente do solicitado',409);
    if(a.busy)throw new BridgeError('Aguarde a operação corretora atual',409);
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
      const active=this.active(a,b.asset);
      const instruments=await bounded(active.instruments(),5000);
      const now=a.sdk.currentTime();
      if(Math.abs(now.getTime()-this.now())>5000)throw new BridgeError('Relógio corretora fora de sincronia');
      const ttl=b.expires_at*1000-now.getTime();
      if(ttl<=0||ttl>(b.expiration*60+3)*1000||ttl<(b.expiration*60-10)*1000)throw new BridgeError('Horário da entrada expirado');
      const instrument=instruments.getAvailableForBuyAt(now).find(x=>x.expiredAt.getTime()===b.expires_at*1000);
      if(!instrument)throw new BridgeError('Vencimento do sinal indisponível na corretora');
      if(instrument.profitPercent()/100+1e-9<b.min_payout)throw new BridgeError('Payout corretora caiu antes da entrada');
      if(this.balance(a.id).balance<b.amount)throw new BridgeError('Saldo corretora insuficiente');
      const observed=[];listener=p=>{observed.push(p);if(observed.length>100)observed.shift();};
      a.positions.subscribeOnUpdatePosition(listener);
      this.require(a.id);this.checkReal(b.mode);submitted=true;
      const order=await bounded(a.turbo.buy(instrument,b.direction,b.amount,a.balance),10000,'Ordem sem confirmação; confira o histórico corretora');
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
      throw new BridgeError('Resultado corretora pendente; confira o histórico');
    } catch(e) {
      r.state=submitted?'uncertain':'error';
      r.error=e instanceof BridgeError?e.message:'Falha na comunicação corretora; confira o histórico';
      a.last_error=r.error;try{this.save(a);}catch{a.connected=false;}
    } finally {if(listener)a.positions.unsubscribeOnUpdatePosition(listener);a.busy=false;}
  }
}
