// The embedded Bot requests the current signed identity from its official parent.
// Firebase persistence belongs to each origin; never assume cross-domain storage.
globalThis.NEXUS_BOT_UID=null;
globalThis.NEXUS_BOT_TOKEN=null;
globalThis.NEXUS_BOT_ENSURE_CLOUD_SESSION=null;
function nexusSetUser(uid){if(globalThis.NEXUS_BOT_UID!==uid){globalThis.NEXUS_BOT_UID=uid;globalThis.NEXUS_BOT_RESET_UI?.();}}
(function(){
  const PARENT_ORIGINS=new Set([
    'https://nexusbinary.up.railway.app',
    'https://nexusbinary-web-production.up.railway.app',
    'https://nexusbinary-web-production-750bbaa3.up.railway.app'
  ]);
  // Resolve the parent from referrer/ancestorOrigins. Some Android/PWA
  // webviews omit document.referrer for cross-origin iframes, so fall back
  // to the explicit allowlist and validate every response by origin + source.
  function resolveParentOrigins(){
    const candidates=[];
    try{const origin=new URL(document.referrer).origin;if(origin)candidates.push(origin);}catch(_){}
    try{
      const ancestors=window.location?.ancestorOrigins;
      if(ancestors)for(let i=0;i<ancestors.length;i++)candidates.push(ancestors[i]);
    }catch(_){}
    const trusted=[...new Set(candidates.filter(origin=>PARENT_ORIGINS.has(origin)))];
    return trusted.length?trusted:[...PARENT_ORIGINS];
  }
  const TARGET_PARENT_ORIGINS=resolveParentOrigins();
  const LOGIN_REQUIRED='Abra o Bot pela sua conta NEXUS Binary conectada.';
  function authBridgeError(code){
    if(code==='login_required')return LOGIN_REQUIRED;
    if(code==='session_unavailable')return 'A sessão Cloud não foi disponibilizada pelo Nexus Binary. Reabra o Nexus e entre novamente na sua conta.';
    if(code==='auth_unavailable')return 'O Nexus Binary não conseguiu validar sua autenticação. Atualize o Nexus e entre novamente.';
    return 'O Nexus Binary não respondeu à validação de acesso do Bot. Abra o Bot pela aba dentro do Nexus Binary.';
  }
  async function registerCloudSession(identity){
    if(!identity?.token||typeof identity.refreshToken!=='string'||identity.refreshToken.length<20)throw new Error('Sessão Cloud indisponível. Entre novamente na conta NEXUS.');
    const response=await fetch('/api/auth/cloud-session',{method:'POST',credentials:'same-origin',headers:{Authorization:'Bearer '+identity.token,'Content-Type':'application/json'},body:JSON.stringify({refresh_token:identity.refreshToken}),signal:AbortSignal.timeout(15000)});
    if(!response.ok)throw new Error('Não foi possível validar a sessão Cloud do Bot. Entre novamente na conta NEXUS.');
    const data=await response.json();if(data?.cloud_session!==true)throw new Error('Sessão Cloud não confirmada.');
    return true;
  }
  if(window.parent!==window){
    let pending=null;
    function finish(error,data){
      const request=pending;if(!request)return;
      pending=null;clearTimeout(request.timeout);clearInterval(request.retry);
      if(error){nexusSetUser(null);request.reject(new Error(error));return;}
      nexusSetUser(data.uid);request.resolve(request.cloudSession?data:data.token);
    }
    window.addEventListener('message',function(event){
      if(!PARENT_ORIGINS.has(event.origin)||event.source!==window.parent)return;
      const data=event.data;
      if(!pending||data?.type!=='NEXUS_BOT_AUTH_RESPONSE'||data.requestId!==pending.id)return;
      if(data.error){finish(authBridgeError(data.error));return;}
      if(typeof data.uid!=='string'||!data.uid||typeof data.token!=='string'||!data.token){finish('O Nexus Binary respondeu sem os dados de autenticação necessários. Atualize o Nexus e tente novamente.');return;}
      finish(null,data);
    });
    function requestIdentity(cloudSession=false){
      if(pending){if(pending.cloudSession===cloudSession)return pending.promise;return pending.promise.then(()=>requestIdentity(cloudSession));}
      let resolve,reject;
      const promise=new Promise(function(ok,fail){resolve=ok;reject=fail;});
      const id=crypto.randomUUID();
      const request=pending={id,promise,resolve,reject,cloudSession};
      const send=()=>{
        const message={type:'NEXUS_BOT_AUTH_REQUEST',requestId:id,cloudSession};
        for(const origin of TARGET_PARENT_ORIGINS){
          try{window.parent.postMessage(message,origin);}catch(_){}
        }
      };
      request.timeout=setTimeout(()=>finish('Tempo esgotado ao validar a conta no Nexus Binary. Feche e abra novamente a aba do Bot dentro do Nexus.'),8000);
      request.retry=setInterval(send,400);
      send();return promise;
    };
    globalThis.NEXUS_BOT_TOKEN=()=>requestIdentity(false);
    globalThis.NEXUS_BOT_ENSURE_CLOUD_SESSION=async()=>registerCloudSession(await requestIdentity(true));
    return;
  }
  // Preserve direct-page behavior for an existing Firebase login on this origin.
  try{
    const config={apiKey:'AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc',authDomain:'nexus-binary.firebaseapp.com',projectId:'nexus-binary',appId:'1:1033962537197:web:4f7184c224017315d8cce4'};
    if(!firebase.apps.length)firebase.initializeApp(config);
    const auth=firebase.auth();
    let resolved=false,readyResolve;
    const ready=new Promise(resolve=>{readyResolve=resolve;});
    auth.onAuthStateChanged(user=>{nexusSetUser(user?user.uid:null);if(!resolved){resolved=true;readyResolve();}});
    globalThis.NEXUS_BOT_ENSURE_CLOUD_SESSION=async function(){
      if(!resolved)await ready;
      const user=auth.currentUser;if(!user)throw new Error(LOGIN_REQUIRED);
      const token=await user.getIdToken();
      if(auth.currentUser!==user)throw new Error(LOGIN_REQUIRED);
      return registerCloudSession({token,refreshToken:user.refreshToken});
    };
    globalThis.NEXUS_BOT_TOKEN=async function(){
      if(!resolved)await ready;
      const user=auth.currentUser;
      if(!user)throw new Error(LOGIN_REQUIRED);
      nexusSetUser(user.uid);return user.getIdToken();
    };
  }catch(_){globalThis.NEXUS_BOT_TOKEN=async function(){throw new Error(LOGIN_REQUIRED);};}
})();

