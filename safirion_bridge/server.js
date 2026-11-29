import http from 'node:http';
import {join} from 'node:path';
import {timingSafeEqual} from 'node:crypto';
import {ClientSdk,LoginPasswordAuthMethod} from '@quadcode-tech/client-sdk-js';
import {Bridge,BridgeError} from './core.js';

const token=process.env.SAFIRION_BRIDGE_TOKEN;
if(!token||token.length<32)throw new Error('SAFIRION_BRIDGE_TOKEN obrigatório (mínimo 32 caracteres)');
const realEnabled=process.env.NEXUS_ENABLE_REAL==='true';
const safirionBridge=new Bridge((email,password)=>ClientSdk.create(
  'wss://ws.trade.safirion.com/echo/websocket',605,
  new LoginPasswordAuthMethod('https://api.trade.safirion.com',email,password)),{
  directory:process.env.SAFIRION_DATA_DIR||'/data/safirion',
  realEnabled,
  brokerName:'SAFIRION'
});

const QUADCODE_BROKERS=Object.freeze({
  avalon:{name:'AVALON',domain:'avalonbroker.com'},
  polarium:{name:'POLARIUM',domain:'polariumbroker.com'},
  shiver:{name:'SHIVER BROKER',domain:'shiverbroker.com'},
  broker10:{name:'BROKER 10',domain:'broker10.com'}
});
const quadcodeBridges=new Map();
function getQuadcodeBridge(code){
  const config=QUADCODE_BROKERS[code];
  if(!config)throw new BridgeError('Corretora não suportada',404);
  if(!quadcodeBridges.has(code)){
    const apiBase='https://api.trade.'+config.domain;
    const websocket='wss://ws.trade.'+config.domain+'/echo/websocket';
    const directory=join(process.env.QUADCODE_DATA_DIR||'/data/quadcode',code);
    const instance=new Bridge((email,password)=>ClientSdk.create(
      websocket,605,new LoginPasswordAuthMethod(apiBase,email,password)),{
      directory,realEnabled,brokerName:config.name
    });
    quadcodeBridges.set(code,instance);
  }
  return quadcodeBridges.get(code);
}

function authorized(value='') {
  const expected=Buffer.from('Bearer '+token),actual=Buffer.from(value);
  return expected.length===actual.length&&timingSafeEqual(expected,actual);
}
async function body(req) {
  let text='';for await(const chunk of req){text+=chunk;if(text.length>8192)throw new BridgeError('Requisição muito grande',413);}
  try{return JSON.parse(text);}catch{throw new BridgeError('JSON inválido',400);}
}
function dispatch(bridge,id,action,requestId,url,req) {
  if(action==='connect'&&req.method==='POST')return bridge.connect(id,body(req));
  if(action==='disconnect'&&req.method==='POST')return bridge.disconnect(id);
  if(action==='status'&&req.method==='GET')return bridge.status(id);
  if(action==='balance'&&req.method==='GET')return bridge.balance(id);
  if(action==='payout'&&req.method==='GET')return bridge.payout(id,url.searchParams.get('asset'),url.searchParams.get('operation_type'));
  if(action==='order'&&requestId&&req.method==='GET')return bridge.orderStatus(id,requestId);
  if(action==='order'&&!requestId&&req.method==='POST')return body(req).then(payload=>bridge.order(id,payload));
  throw new BridgeError('Método não permitido',405);
}
http.createServer(async(req,res)=>{
  res.setHeader('Content-Type','application/json');res.setHeader('Cache-Control','no-store');
  try {
    const url=new URL(req.url,'http://localhost');
    if(url.pathname==='/health'&&req.method==='GET'){
      res.end(JSON.stringify({ok:true,service:'NEXUS Multi-Broker Bridge',version:'2.0.0',
        brokers:['Safirion','Avalon','Polarium','Shiver Broker','Broker 10']}));
      return;
    }
    if(!authorized(req.headers.authorization))throw new BridgeError('Acesso não autorizado',401);
    const legacy=url.pathname.match(/^\/v1\/accounts\/([a-f0-9]{64})\/(connect|disconnect|status|balance|payout|order)(?:\/([a-f0-9]{32}))?$/);
    const multi=url.pathname.match(/^\/v1\/(avalon|polarium|shiver|broker10)\/accounts\/([a-f0-9]{64})\/(connect|disconnect|status|balance|payout|order)(?:\/([a-f0-9]{32}))?$/);
    let bridge,id,action,requestId;
    if(legacy){bridge=safirionBridge;[,id,action,requestId]=legacy;}
    else if(multi){const [,broker]=multi;bridge=getQuadcodeBridge(broker);[, ,id,action,requestId]=multi;}
    else throw new BridgeError('Rota inexistente',404);
    const result=await dispatch(bridge,id,action,requestId,url,req);
    res.end(JSON.stringify(result));
  }catch(e){
    res.statusCode=e instanceof BridgeError?e.status:503;
    res.end(JSON.stringify({detail:e instanceof BridgeError?e.message:'Serviço da corretora indisponível'}));
  }
}).listen(Number(process.env.PORT||8080),'::');
