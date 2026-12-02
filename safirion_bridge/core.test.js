import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {Bridge,netResult,validateOrder,normalize} from './core.js';
const A='a'.repeat(64),B='b'.repeat(64),NOW=1800000000000;
function setup(t,{badMode=false,profit=18,earlyMs=0,available='BINARY'}={}) {
  const directory=mkdtempSync(join(tmpdir(),'safirion-test-'));t.after(()=>rmSync(directory,{recursive:true,force:true}));
  const calls=[],wallStart=Date.now(),clock=()=>NOW-earlyMs+(Date.now()-wallStart);
  const factory=async email=>{
    let listener;const bid=email==='a'?11:22,uid=email==='a'?101:202,positions=[];
    const active={id:1,ticker:'EURUSD-OTC',isSuspended:false,profitCommissionPercent:20,
      canBeBoughtAt:()=>true,
      instruments:async()=>({getAvailableForBuyAt:now=>[60,300].map(seconds=>({expiredAt:new Date(NOW+seconds*1000),profitPercent:()=>80}))})};
    const makeBuy=product=>(...args)=>{
      const amount=product==='BLITZ'?args[3]:args[2],balance=args[product==='BLITZ'?4:3],direction=args[1];
      calls.push({email,product,amount,balance:balance.id,direction});
      const order={id:123,activeId:1,price:amount};
      const position={status:'closed',balanceId:bid,activeId:1,orderIds:[123],invest:amount,closeProfit:profit};
      positions.push(position);listener?.(position);return order;
    };
    const sdk={shutdown:async()=>{},currentTime:()=>new Date(clock()),
      wsConnectionState:async()=>({subscribeOnStateChanged(){}}),
      balances:async()=>({getBalances:()=>[{id:bid,type:badMode?'real':'demo',isMargin:false,amount:100,userId:uid}]}),
      actives:async()=>({getActive:async()=>({ticker:'EURUSD-OTC'})}),
      binaryOptions:async()=>({getActives:()=>available==='BINARY'?[active]:[],buy:makeBuy('BINARY')}),
      digitalOptions:async()=>({getUnderlyingsAvailableForTradingAt:()=>available==='DIGITAL'?[{activeId:1,ticker:'EURUSD-OTC',instruments:active.instruments}]:[],buySpotStrike:makeBuy('DIGITAL')}),
      blitzOptions:async()=>({getActives:()=>available==='BLITZ'?[{...active,expirationTimes:[60,300]}]:[],buy:makeBuy('BLITZ')}),
      positions:async()=>({getAllPositions:()=>positions,getPositionsHistory:()=>({getPositions:()=>[]}),subscribeOnUpdatePosition:f=>{listener=f;},unsubscribeOnUpdatePosition:()=>{listener=null;}})};
    return sdk;
  };
  const bridge=new Bridge(factory,{directory,now:clock,pollMs:1});
  return {bridge,calls,directory,factory};
}
function order(id='1'.repeat(32),expiration=1){return {request_id:id,mode:'demo',asset:'EURUSD-OTC',direction:'call',amount:10,expiration,operation_type:'Binária',expires_at:NOW/1000+expiration*60,min_payout:.8};}
async function done(bridge,id,req){for(let i=0;i<300;i++){const r=bridge.orderStatus(id,req);if(r.state!=='pending')return r;await new Promise(r=>setTimeout(r,2));}assert.fail('pending');}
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
test('no fallback from demo to real',async t=>{const {bridge}=setup(t,{badMode:true});await assert.rejects(bridge.connect(A,{email:'a',password:'test',mode:'demo'}));assert.equal(bridge.status(A).connected,false);});
test('real mode is gated on server',async t=>{const {bridge}=setup(t);await assert.rejects(bridge.connect(A,{email:'a',password:'test',mode:'real'}),/REAL bloqueado/);});
test('waits for the exact M1 entry boundary before reading available instruments',async t=>{
 const {bridge,calls}=setup(t,{earlyMs:180});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('f'.repeat(32));bridge.order(A,req);
 const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(calls.length,1);
});
test('missing exact asset or expiry blocks submission; payout metadata never gates an approved signal',async t=>{
 const {bridge,calls}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 for(const [i,extra] of [{asset:'EURUSD'},{expires_at:NOW/1000+65}].entries()){
 const req={...order(String(i+1).repeat(32)),...extra};bridge.order(A,req);assert.equal((await done(bridge,A,req.request_id)).state,'error');}
 assert.equal(calls.length,0);
 const approved={...order('3'.repeat(32)),min_payout:.99};bridge.order(A,approved);
 assert.equal((await done(bridge,A,approved.request_id)).state,'done');assert.equal(calls.length,1);
});

test('falls back from Binary to Digital for the exact M5 expiry',async t=>{
 const {bridge,calls}=setup(t,{available:'DIGITAL'});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('d'.repeat(32),5);bridge.order(A,req);const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(result.product,'DIGITAL');assert.equal(calls.length,1);assert.equal(calls[0].product,'DIGITAL');
});
test('falls back from Binary and Digital to Blitz only for the exact M5 duration',async t=>{
 const {bridge,calls}=setup(t,{available:'BLITZ'});await bridge.connect(A,{email:'a',password:'test',mode:'demo'});
 const req=order('e'.repeat(32),5);bridge.order(A,req);const result=await done(bridge,A,req.request_id);
 assert.equal(result.state,'done');assert.equal(result.product,'BLITZ');assert.equal(calls.length,1);assert.equal(calls[0].product,'BLITZ');
});
test('result cannot belong to another account/order; refund is zero net',()=>{
 const o={id:9,activeId:1,price:10},p={status:'closed',balanceId:11,orderIds:[9],activeId:1,invest:10,closeProfit:10};
 assert.equal(netResult(p,o,22),null);assert.equal(netResult({...p,orderIds:[8]},o,11),null);
 assert.deepEqual(netResult(p,o,11),{order_id:9,profit:0,win:false,draw:true});
 assert.equal(netResult({...p,closeProfit:0},o,11).profit,-10);
 assert.throws(()=>netResult({...p,invest:12},o,11),/incompatível/);
});
test('decimal stakes accepted; malformed or non-binary orders rejected',()=>{
 validateOrder({...order(),amount:2.3});assert.throws(()=>validateOrder({...order(),amount:NaN}));assert.throws(()=>validateOrder({...order(),operation_type:'Digital'}));
});
test('concurrent account switches cannot change pending order ownership',async t=>{
 const {bridge}=setup(t);await bridge.connect(A,{email:'a',password:'test',mode:'demo'});bridge.account(A).busy=true;
 await assert.rejects(bridge.connect(A,{email:'b',password:'test',mode:'demo'}),/Aguarde/);await assert.rejects(bridge.disconnect(A),/Aguarde/);
});

test('Safirion symbol matching ignores broker separator differences but preserves OTC identity',()=>{assert.equal(normalize('EUR/USD OTC'),normalize('EURUSD-OTC'));assert.equal(normalize('EUR/USD'),normalize('EURUSD'));assert.notEqual(normalize('EURUSD'),normalize('EURUSD-OTC'));});
