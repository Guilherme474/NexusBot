const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
test('changing the signed user clears credentials and both histories before hydration',()=>{
 const elements={};const el=id=>elements[id]||(elements[id]={value:'',checked:true});
 const ctx={document:{getElementById:el,querySelectorAll:()=>[]},$:el,NEXUS_BOT_UID:'alice',STORE_KEY:'bot',
   localStorage:{getItem:()=>null,setItem(){},removeItem(){}},renderTudo(){},renderBrokerChoices(){},atualizarConexao:async()=>{},
   contas:{demo:{},real:{}},eventos:[],fila:[],conn:{},novaConta:()=>({trades:[]})};
 vm.createContext(ctx);vm.runInContext(fs.readFileSync(path.join(__dirname,'../frontend/assets/app2.js'),'utf8'),ctx);
 ctx.hidratarContaCloud({broker:'Safirion',config:{mode:'demo',entry_amount:4}});
 el('brokerPassword').value='private';el('brokerEmail').value='alice@example.test';ctx.contas.real.trades=[{id:'alice-order'}];ctx.eventos.push('private-event');
 ctx.NEXUS_BOT_UID='bob';ctx.NEXUS_BOT_RESET_UI();
 assert.equal(el('brokerPassword').value,'');assert.equal(el('brokerEmail').value,'');assert.equal(ctx.contas.real.trades.length,0);assert.equal(ctx.eventos.length,0);
 ctx.hidratarContaCloud({broker:'IQ Option',config:{mode:'demo',entry_amount:9}});
 assert.equal(el('entryAmount').value,9);assert.equal(el('brokerSelect').value,'IQ Option');
});
