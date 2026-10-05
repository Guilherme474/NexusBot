// The embedded Bot requests the current signed identity from its official parent.
// Firebase persistence belongs to each origin; never assume cross-domain storage.
globalThis.NEXUS_BOT_UID=null;
globalThis.NEXUS_BOT_TOKEN=null;
(function(){
  const PARENT_ORIGIN='https://nexusbinary.up.railway.app';
  const LOGIN_REQUIRED='Abra o Bot pela sua conta NEXUS Binary conectada.';
  if(window.parent!==window){
    let pending=null;
    function finish(error,data){
      const request=pending;if(!request)return;
      pending=null;clearTimeout(request.timeout);clearInterval(request.retry);
      if(error){globalThis.NEXUS_BOT_UID=null;request.reject(new Error(error));return;}
      globalThis.NEXUS_BOT_UID=data.uid;request.resolve(data.token);
    }
    window.addEventListener('message',function(event){
      if(event.origin!==PARENT_ORIGIN||event.source!==window.parent)return;
      const data=event.data;
      if(!pending||data?.type!=='NEXUS_BOT_AUTH_RESPONSE'||data.requestId!==pending.id)return;
      if(data.error){finish(LOGIN_REQUIRED);return;}
      if(typeof data.uid!=='string'||!data.uid||typeof data.token!=='string'||!data.token){finish(LOGIN_REQUIRED);return;}
      finish(null,data);
    });
    globalThis.NEXUS_BOT_TOKEN=function(){
      if(pending)return pending.promise;
      let resolve,reject;
      const promise=new Promise(function(ok,fail){resolve=ok;reject=fail;});
      const id=crypto.randomUUID();
      const request=pending={id,promise,resolve,reject};
      const send=()=>window.parent.postMessage({type:'NEXUS_BOT_AUTH_REQUEST',requestId:id},PARENT_ORIGIN);
      request.timeout=setTimeout(()=>finish(LOGIN_REQUIRED),5000);
      request.retry=setInterval(send,300);
      send();return promise;
    };
    return;
  }
  // Preserve direct-page behavior for an existing Firebase login on this origin.
  try{
    const config={apiKey:'AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc',authDomain:'nexus-binary.firebaseapp.com',projectId:'nexus-binary',appId:'1:1033962537197:web:4f7184c224017315d8cce4'};
    if(!firebase.apps.length)firebase.initializeApp(config);
    const auth=firebase.auth();
    let resolved=false,readyResolve;
    const ready=new Promise(resolve=>{readyResolve=resolve;});
    auth.onAuthStateChanged(user=>{globalThis.NEXUS_BOT_UID=user?user.uid:null;if(!resolved){resolved=true;readyResolve();}});
    globalThis.NEXUS_BOT_TOKEN=async function(){
      if(!resolved)await ready;
      const user=auth.currentUser;
      if(!user)throw new Error(LOGIN_REQUIRED);
      globalThis.NEXUS_BOT_UID=user.uid;return user.getIdToken();
    };
  }catch(_){globalThis.NEXUS_BOT_TOKEN=async function(){throw new Error(LOGIN_REQUIRED);};}
})();
