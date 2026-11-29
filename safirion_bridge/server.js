import http from 'node:http';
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
  avalon:{name:'AVALON',prefix:'AVALON'},
  polarium:{name:'POLARIUM',prefix:'POLARIUM'},
  shiver:{name:'SHIVER BROKER',prefix:'SHIVER'},
  broker10:{name:'BROKER 10',prefix:'BROKER10'}
});
const quadcodeBridges=new Map();
function brokerConfig(code){
  const item=QUADCODE_BROKERS[code];
  if(!item)throw new BridgeError('Corretora não suportada',404);
  const apiBase=process.env[item.prefix+'_API_URL'];
  const websocket=process.env[item.prefix+'_WS_URL'];
  const platformId=Number(process.env[item.prefix+'_PLATFORM_ID']);
  let api,ws;
  try{api=new URL(apiBase);ws=new URL(websocket);}catch{throw new BridgeError('Integração '+item.name+' pendente: configure '+item.prefix+'_API_URL, '+item.prefix+'_WS_URL e '+item.prefix+'_PLATFORM_ID',503);}
  if(api.protocol!=='https:'||ws.protocol!=='wss:'||!Number.isInteger(platformId)||platformId<=0)
    throw new BridgeError('Configuração inválida para '+item.name+': use HTTPS, WSS e PLATFORM_ID numérico',503);
  return {...item,apiBase,websocket,platformId};
}
function getQuadcodeBridge(code){
  if(!quadcodeBridges.has(code)){
    const config=brokerConfig(code);
    const directory=(process.env.QUADCODE_DATA_DIR||'/data/quadcode')+'/'+code;
    const instance=new Bridge((email,password)=>ClientSdk.create(
      config.websocket,config.platformId,
      new LoginPasswordAuthMethod(config.apiBase,email,password)),{
      directory,realEnabled,brokerName:config.name
    });
    quadcodeBridges.set(code,instance);
  }
  return quadcodeBridges.get(code);
}
function authorized(value=''){
  const expected=Buffer.from('Bearer '+token),actual=Buffer.from(value);
  return expected.length===actual.length&&timingSafeEqual(expected,actual);
}
async function body(req){
  let text='';for await(const chunk of req){text+=chunk;if(text.length>8192)throw new BridgeError('Requisição muito grande',413);}
  try{return JSON.parse(text);}catch{throw new BridgeError('JSON inválido',400);}
}
async function dispatch(bridge,id,action,requestId,url,req){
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
  try{
    const url=new URL(req.url,'http://localhost');
    if(url.pathname==='/health'&&req.method==='GET'){
      const configured=Object.fromEntries(Object.entries(QUADCODE_BROKERS).map(([code,item])=>{
        const ready=!!(process.env[item.prefix+'_API_URL']&&process.env[item.prefix+'_WS_URL']&&
          Number.isInteger(Number(process.env[item.prefix+'_PLATFORM_ID']))&&Number(process.env[item.prefix+'_PLATFORM_ID'])>0);
        return [code,{configured:ready,display_name:item.name}];
      }));
      res.end(JSON.stringify({ok:true,service:'NEXUS Multi-Broker Bridge',version:'2.1.0',
        brokers:['Safirion',...Object.values(QUADCODE_BROKERS).map(x=>x.name)],quadcode:configured}));
      return;
    }
    if(!authorized(req.headers.authorization))throw new BridgeError('Acesso não autorizado',401);
    const legacy=url.pathname.match(/^\\/v1\\/accounts\\/([a-f0-9]{64})\\/(connect|disconnect|status|balance|payout|order)(?:\\/([a-f0-9]{32}))?$/);
    const multi=url.pathname.match(/^\\/v1\\/(avalon|polarium|shiver|broker10)\\/accounts\\/([a-f0-9]{64})\\/(connect|disconnect|status|balance|payout|order)(?:\\/([a-f0-9]{32}))?$/);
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
