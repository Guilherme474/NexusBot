const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
test('overlapping panel refreshes share one request and recover after errors',async()=>{
  let resolve,reject,calls=0,renders=0;
  const ctx={adapterFetch:()=>{calls++;return new Promise((a,b)=>{resolve=a;reject=b})},contas:{demo:{}},
    renderTudo:()=>renders++,window:{addEventListener(){}},normalizarSinalNexus:x=>x};
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../frontend/assets/app6.js'),'utf8'),ctx);
  const first=ctx.syncCloudBotState();
  for(let i=0;i<20;i++)assert.equal(ctx.syncCloudBotState(),first);
  assert.equal(calls,1);
  resolve({config:{mode:'demo'},enabled:false,history:[]});await first;assert.equal(renders,1);
  const failure=ctx.syncCloudBotState();reject(new Error('offline'));assert.equal(await failure,null);
  const retry=ctx.syncCloudBotState();resolve({config:{mode:'demo'},history:[]});await retry;
  assert.equal(calls,3);assert.equal(renders,2);
});
