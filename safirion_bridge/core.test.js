import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {Bridge,netResult,validateOrder} from './core.js';
const A='a'.repeat(64),B='b'.repeat(64),NOW=1800000000000;
function setup(t,{badMode=false,profit=18,instrumentPayout=80,balanceTypes=null,catalogDelayMs=0,earlyMs=0,ticker='EURUSD-OTC',activeOtc=String(ticker).toUpperCase().includes('OTC'),availableProducts=['binary','digital','blitz'],failOrder=false}={}) {
  const directory=mkdtempSync(join(tmpdir(),'safirion-test-'));t.after(()=>rmSync(directory,{recursive:true,force:true}));
  const calls=[],shutdowns=[],wallStart=Date.now(),clock=()=>NOW-earlyMs+(Date.now()-wallStart);
  const factory=async email=>{
    let listener;const bid=email==='a'?11:22,uid=email==='a'?101:202,positions=[];
    const instance=shutdowns.length;shutdowns.push(0);
    const instrument={expiredAt:new Date(NOW+60000),profitPercent:()=>instrumentPayout};
    const exactInstruments=[60,300].map(seconds=>({expiredAt:new Date(NOW+seconds*1000),profitPercent:()=>instrumentPayout}));
    const active={id:1,activeId:1,ticker,isSuspended:false,profitCommissionPercent:20,canBeBoughtAt:()=>true,
      instruments:async()=>{if(catalogDelayMs)await new Promise(resolve=>setTimeout(resolve,catalogDelayMs));return {getAvailableForBuyAt:at=>at.getTime()>=NOW?exactInstruments:[]};}};
    const place=(amount,direction,balance)=>{calls.push({email,amount,balance:balance.id,direction});if(failOrder)return Promise.reject(new Error('broker order response lost'));const order={id:123,activeId:1,price:amount};
      const position={status:'closed',balanceId:bid,activeId:1,orderIds:[123],invest:amount,closeProfit:profit};positions.push(position);listener?.(position);return Promise.resolve(order);};
    const sdk={shutdown:async()=>{shutdowns[instance]++;},currentTime:()=>new Date(clock()),
      actives:async()=>({getActive:async id=>({id,isOtc:activeOtc,currencyLeftSide:String(ticker).slice(0,3),currencyRightSide:String(ticker).slice(3,6)})}),
      wsConnectionState:async()=>({subscribeOnStateChanged(){}}),
      balances:async()=>({getBalances:()=> (balanceTypes||[badMode?'real':'demo']).map((type,index)=>({id:bid+index,type,isMargin:false,amount:100,userId:uid}))}),
      positions:async()=>({getAllPositions:()=>positions,getPositionsHistory:()=>({getPositions:()=>[]}),subscribeOnUpdatePosition:f=>{listener=f;},unsubscribeOnUpdatePosition:()=>{listener=null;}}),
      binaryOptions:async()=>({getActives:()=>[{...active,instruments:async()=>({getAvailableForBuyAt:()=>[{expiredAt:new Date(NOW+900000),profitPercent:()=>80}]})}],buy:(i,d,amount,balance)=>place(amount,d,balance)}),
      turboOptions:async()=>({getActives:()=>availableProducts.includes('binary')?[active]:[],buy:(i,d,amount,balance)=>place(amount,d,balance)}),
      digitalOptions:async()=>({getUnderlyingsAvailableForTradingAt:()=>availableProducts.includes('digital')?[active]:[],buySpotStrike:(i,d,amount,balance)=>place(amount,d,balance)}),
      blitzOptions:async()=>({getActives:()=>availableProducts.includes('blitz')?[{...active,expirationTimes:[60,300]}]:[],buy:(a,d,seconds,amount,balance)=>place(amount,d,balance)})};
    return sdk;
  };
  const bridge=new Bridge(factory,{directory,now:clock,pollMs:1});
  return {bridge,calls,directory,factory,shutdowns};
}
function order(id='1'.repeat(32),expiration=1){return {request_id:id,mode:'demo',asset:'EURUSD-OTC',direction:'call',amount:10,expiration,operation_type:'Binária',expires_at:NOW/1000+expiration*60,min_payout:.8};}
async function done(bridge,id,req){for(let i=0;i<50;i++){const r=bridge.orderStatus(id,req);if(r.state!=='pending')return r;await new Promise(r=>setTimeout(r,2));}assert.fail('pending');}
test('two customers have independent accounts, balances and identical request IDs',async t=>{
 const {bridge,calls}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});await bridge.connect(B,{email:'b',password:'test',mode:'demo'});
 const req=order();bridge.order(A,req);bridge.order(B,req);
 assert.equal((await done(bridge,A,req.request_id)).result.profit,8);assert.equal((await done(bridge,B,req.request_id)).result.profit,8);
 assert.deepEqual(calls.map(x=>x.balance).sort(),[11,22]);await bridge.disconnect(A);assert.equal(bridge.status(B).connected,true);
});
test('duplicate delivery and service restart never send a second order',async t=>{
 const {bridge,calls,directory,factory}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});const req=order();bridge.order(A,req);bridge.order(A,req);await done(bridge,A,req.request_id);
 const recovered=new Bridge(factory,{directory});assert.equal(recovered.order(A,req).state,'done');assert.equal(calls.length,1);
 assert.throws(()=>bridge.order(A,{...req,amount:20}),/Identificador/);assert.throws(()=>bridge.orderStatus(B,req.request_id),/desconhecida/);
});
test('switching DEMO and REAL closes the previous Safirion session before opening the next',async t=>{
 const {bridge,shutdowns}=setup(t,{balanceTypes:['demo','real']});
 bridge.realEnabled=true;
 await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 assert.equal(bridge.status(A).mode,'demo');
 await bridge.connect(A,{email:'a',password:'test',mode:'real'});
 assert.equal(shutdowns[0],1);
 assert.equal(bridge.status(A).connected,true);
 assert.equal(bridge.status(A).mode,'real');
 await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 assert.equal(shutdowns[1],1);
 assert.equal(bridge.status(A).mode,'demo');
});
test('no fallback from demo to real',async t=>{const {bridge}=setup(t,{badMode:true});await assert.rejects(bridge.connect(A,{email:'a',password:'test',mode:'demo'}));assert.equal(bridge.status(A).connected,false);});
test('real mode is gated on server',async t=>{const {bridge}=setup(t);await assert.rejects(bridge.connect(A,{email:'a',password:'test',mode:'real'}),/REAL bloqueado/);});
test('refreshes broker time after asynchronous instrument catalog loading',async t=>{
 const {bridge,calls}=setup(t,{earlyMs:150,catalogDelayMs:250});
 await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('e'.repeat(32));bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(calls.length,1);
});
test('missing exact asset or expiry blocks submission',async t=>{
 const {bridge,calls}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 for(const [i,extra] of [{asset:'EURUSD'},{expires_at:NOW/1000+64}].entries()){
 const req={...order(String(i+1).repeat(32)),...extra};bridge.order(A,req);assert.equal((await done(bridge,A,req.request_id)).state,'error');}
 assert.equal(calls.length,0);
});
test('zero or unavailable payout metadata never blocks a valid Safirion instrument',async t=>{
 for(const instrumentPayout of [0,NaN]){
  const {bridge,calls}=setup(t,{instrumentPayout});
  await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
  const req=order(instrumentPayout===0?'2'.repeat(32):'3'.repeat(32));
  bridge.order(A,req);
  assert.equal((await done(bridge,A,req.request_id)).state,'done');
  assert.equal(calls.length,1);
 }
});
test('result cannot belong to another account/order; refund is zero net',()=>{
 const o={id:9,activeId:1,price:10},p={status:'closed',balanceId:11,orderIds:[9],activeId:1,invest:10,closeProfit:10};
 assert.equal(netResult(p,o,22),null);assert.equal(netResult({...p,orderIds:[8]},o,11),null);
 assert.deepEqual(netResult(p,o,11),{order_id:9,profit:0,win:false,draw:true});
 assert.equal(netResult({...p,closeProfit:0},o,11).profit,-10);
 assert.throws(()=>netResult({...p,invest:12},o,11),/incompatível/);
});
test('binary, digital, turbo and blitz product names are accepted; unknown products are rejected',()=>{
 for(const operation_type of ['Binária','Digital','Turbo','Blitz']) validateOrder({...order(),operation_type,min_payout:0});
 validateOrder({...order(),amount:2.3});assert.throws(()=>validateOrder({...order(),amount:NaN}));
 assert.throws(()=>validateOrder({...order(),operation_type:'CFD'}));
});
test('short OTC binary expiry is resolved from the Turbo instrument catalog',async t=>{
 const {bridge}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const quote=await bridge.payout(A,'EURUSD-OTC','Binária',1,NOW/1000+60);
 assert.equal(quote.payout,.8);assert.equal(quote.expires_at,NOW/1000+60);
});
test('OTC ticker matching ignores broker punctuation differences without dropping the OTC suffix',async t=>{
 const {bridge}=setup(t,{ticker:'AUDUSD_OTC'});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const quote=await bridge.payout(A,'AUD/USD-OTC','Binária',1,NOW/1000+60);
 assert.equal(quote.payout,.8);assert.equal(quote.expires_at,NOW/1000+60);
});
test('OTC ticker without suffix is matched only when Safirion canonical metadata confirms OTC',async t=>{
 const {bridge}=setup(t,{ticker:'AUDUSD',activeOtc:true});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const quote=await bridge.payout(A,'AUD/USD-OTC','Binária',1,NOW/1000+60);
 assert.equal(quote.expires_at,NOW/1000+60);
});
test('OTC lookup never falls back to the regular-market version of the same pair',async t=>{
 const {bridge}=setup(t,{ticker:'AUDUSD',activeOtc:false});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 await assert.rejects(bridge.payout(A,'AUD/USD-OTC','Binária',1,NOW/1000+60),/indisponível/);
});
test('digital and blitz use their own Safirion product APIs',async t=>{
 const {bridge}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const digital=await bridge.payout(A,'EURUSD-OTC','Digital',1,NOW/1000+60);
 const blitz=await bridge.payout(A,'EURUSD-OTC','Blitz',1,NOW/1000+60);
 assert.equal(digital.payout,.8);assert.equal(blitz.payout,.8);
 assert.equal(digital.operation_type,'digital');assert.equal(blitz.operation_type,'blitz');
});


test('binary signal falls back to Digital when the exact M5 Turbo/Binary instrument is absent',async t=>{
 const {bridge,calls}=setup(t,{availableProducts:['digital']});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('d'.repeat(32),5);bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(result.product,'digital');assert.equal(result.fallback_used,true);assert.equal(calls.length,1);
});
test('binary signal falls back to Blitz only after Binary and Digital are unavailable for exact M5',async t=>{
 const {bridge,calls}=setup(t,{availableProducts:['blitz']});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('f'.repeat(32),5);bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(result.product,'blitz');assert.equal(result.fallback_used,true);assert.equal(calls.length,1);
});
test('binary remains the first choice when more than one product is available',async t=>{
 const {bridge,calls}=setup(t,{availableProducts:['binary','digital','blitz']});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('9'.repeat(32),5);bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(result.product,'binary');assert.equal(result.fallback_used,false);assert.equal(calls.length,1);
});

test('does not try Digital or Blitz after the first buy call becomes ambiguous',async t=>{
 const {bridge,calls}=setup(t,{availableProducts:['binary','digital','blitz'],failOrder:true});
 await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('8'.repeat(32),5);bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'uncertain');assert.equal(result.product,'binary');assert.equal(calls.length,1);
});
test('concurrent account switches cannot change pending order ownership',async t=>{
 const {bridge}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});bridge.account(A).busy=true;
 await assert.rejects(bridge.connect(A,{email:'b',password:'test',mode:'demo'}),/Aguarde/);await assert.rejects(bridge.disconnect(A),/Aguarde/);
});
