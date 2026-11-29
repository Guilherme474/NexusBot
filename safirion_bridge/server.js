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

// Tenant-specific endpoints and platform IDs must come from verified platform
// configuration. Never derive them from marketing domains or guess an ID.
const QUADCODE_BROKERS=Object.freeze({
  avalon:{name:'AVALON',prefix:'AVALON'},
  polarium:{name:'POLARIUM',prefix:'POLARIUM'},
  shiver:{name:'SHIVER BROKER',prefix:'SHIVER'},
  broker10:{name:'BROKER 10',prefix:'BROKER10'}
});
const quadcodeBridges=new Map();
function brokerConfig(code){
  const broker=QUADCODE_BROKERS[code];
  if(!broker)throw new BridgeError('Corretora não suportada',404);
  const apiBase=process.env[broker.prefix+'_API_URL'];
  const websocket=process.env[broker.prefix+'_WS_URL'];
  const platformId=Number(process.env[broker.prefix+'_PLATFORM_ID']);
  let api,ws;
  try{api=new URL(apiBase);ws=new URL(websocket);}catch{
    throw new BridgeError('Configuração técnica '+broker.name+' incompleta no servidor',503);
  }
  if(api.protocol!=='https:'||ws.protocol!=='wss:'||!api.hostname||!ws.hostname||
     !Number.isSafeInteger(platformId)||platformId<=0||
     !websocket.endsWith('/echo/websocket')){
    throw new BridgeError('Configuração técnica '+broker.name+' inválida; conexão bloqueada',503);
  }
  return {broker,apiBase:api.toString().replace(/\/$/,''),websocket,platformId};
}
function getQuadcodeBridge(code){
  const config=brokerConfig(code);
  if(!quadcodeBridges.has(code)){
    const directory=join(process.env.QUADCODE_DATA_DIR||'/data/quadcode',code);
    const instance=new Bridge((email,password)=>ClientSdk.create(
      config.websocket,config.platformId,
      new LoginPasswordAuthMethod(config.apiBase,email,password)),{
      directory,realEnabled,brokerName:config.broker.name
    });
    quadcodeBridges.set(code,instance);
  }
  return quadcodeBridges.get(code);
}
function configurationStatus(){
  return Object.fromEntries(Object.entries(QUADCODE_BROKERS).map(([code,broker])=>{
    try{brokerConfig(code);return [code,{configured:true}];}
    catch{return [code,{configured:false}];}
  }));
}

function authorized(value='') {
  const expected=Buffer.from('Bearer '+token),actual=Buffer.from(value);
  return expected.length===actual.length&&timingSafeEqual(expected,actual);
}
async function body(req) {
  let text='';for await(const chunk of req){text+=chunk;if(text.length>8192)throw new BridgeError('Requisição muito grande',413);}
  try{return JSON.parse(text);}catch{throw new BridgeError('JSON inválido',400);}
}
async function dispatch(bridge,id,action,requestId,url,req) {
  if(action==='connect'&&req.method==='POST')return bridge.connect(id,await body(req));
  if(action==='disconnect'&&req.method==='POST')return bridge.disconnect(id);
  if(action==='status'&&req.method==='GET')return bridge.status(id);
  if(action==='balance'&&req.method==='GET')return bridge.balance(id);
  if(action==='payout'&&req.method==='GET')return bridge.payout(id,url.searchParams.get('asset'),url.searchParams.get('operation_type'));
  if(action==='order'&&requestId&&req.method==='GET')return bridge.orderStatus(id,requestId);
  if(action==='order'&&!requestId&&req.method==='POST')return bridge.order(id,await body(req));
  throw new BridgeError('Método não permitido',405);
}
http.createServer(async(req,res)=>{
  res.setHeader('Content-Type','application/json');res.setHeader('Cache-Control','no-store');
  try {
    const url=new URL(req.url,'http://localhost');
    if(url.pathname==='/health'&&req.method==='GET'){
      res.end(JSON.stringify({ok:true,service:'NEXUS Multi-Broker Bridge',version:'2.1.0',
        brokers:{safirion:{configured:true},...configurationStatus()}}));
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
