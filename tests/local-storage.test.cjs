const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');

test('browser storage excludes account history and broker credentials',()=>{
  const entries=new Map();
  const context={
    document:{getElementById:()=>({checked:true})},
    localStorage:{getItem:key=>entries.get(key)||null,setItem:(key,value)=>entries.set(key,value)},
    NEXUS_BOT_UID:'alice',STORE_KEY:'nexus_bot_v2',storageOk:true,renderTudo:()=>{}
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../frontend/assets/app2.js'),'utf8'),context);
  entries.set('nexus_bot_v2:alice',JSON.stringify({v:4,campos:{brokerEmail:'private@example.test',soundOn:true},
    contas:{real:{trades:[{id:'private-history'}]}}}));
  context.carregar();
  const data=JSON.parse(entries.get('nexus_bot_v2:alice'));
  assert.deepEqual(Object.keys(data).sort(),['soundOn','v']);
  assert.equal(data.soundOn,true);
  assert.equal(entries.get('nexus_bot_v2:bob'),undefined);
});
