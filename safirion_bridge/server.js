import http from 'node:http';
import {timingSafeEqual} from 'node:crypto';
import {ClientSdk,LoginPasswordAuthMethod} from '@quadcode-tech/client-sdk-js';
import {Bridge,BridgeError} from './core.js';

const token=process.env.SAFIRION_BRIDGE_TOKEN;
if(!token||token.length<32)throw new Error('SAFIRION_BRIDGE_TOKEN obrigatório (mínimo 32 caracteres)');
const bridge=new Bridge((email,password)=>ClientSdk.create(
  'wss://ws.trade.safirion.com/echo/websocket',605,
  new LoginPasswordAuthMethod('https://api.trade.safirion.com',email,password)),{
  directory:process.env.SAFIRION_DATA_DIR||'/data/safirion',
  realEnabled:process.env.NEXUS_ENABLE_REAL==='true'
});
function authorized(value='') {
  const expected=Buffer.from('Bearer '+token),actual=Buffer.from(value);
  return expected.length===actual.length&&timingSafeEqual(expected,actual);
}
async function body(req) {
  let text='';for await(const chunk of req){text+=chunk;if(text.length>8192)throw new BridgeError('Requisição muito grande',413);}
  try{return JSON.parse(text);}catch{throw new BridgeError('JSON inválido',400);}
}
http.createServer(async(req,res)=>{
  res.setHeader('Content-Type','application/json');res.setHeader('Cache-Control','no-store');
  try {
    const url=new URL(req.url,'http://localhost');
    if(url.pathname==='/health'&&req.method==='GET'){res.end(JSON.stringify({ok:true,service:'NEXUS Safirion Bridge',version:'1.0.0'}));return;}
    if(!authorized(req.headers.authorization))throw new BridgeError('Acesso não autorizado',401);
    const m=url.pathname.match(/^\/v1\/accounts\/([a-f0-9]{64})\/(connect|disconnect|status|balance|payout|order)(?:\/([a-f0-9]{32}))?$/);
    if(!m)throw new BridgeError('Rota inexistente',404);
    const [,id,action,requestId]=m;let result;
    if(action==='connect'&&req.method==='POST')result=await bridge.connect(id,await body(req));
    else if(action==='disconnect'&&req.method==='POST')result=await bridge.disconnect(id);
    else if(action==='status'&&req.method==='GET')result=bridge.status(id);
    else if(action==='balance'&&req.method==='GET')result=bridge.balance(id);
    else if(action==='payout'&&req.method==='GET')result=await bridge.payout(id,url.searchParams.get('asset'),url.searchParams.get('operation_type'),Number(url.searchParams.get('expiration')||1),Number(url.searchParams.get('expires_at'))||undefined);
    else if(action==='order'&&requestId&&req.method==='GET')result=bridge.orderStatus(id,requestId);
    else if(action==='order'&&!requestId&&req.method==='POST')result=bridge.order(id,await body(req));
    else throw new BridgeError('Método não permitido',405);
    res.end(JSON.stringify(result));
  }catch(e){res.statusCode=e instanceof BridgeError?e.status:503;res.end(JSON.stringify({detail:e instanceof BridgeError?e.message:'Serviço Safirion indisponível'}));}
}).listen(Number(process.env.PORT||8080),'::');
