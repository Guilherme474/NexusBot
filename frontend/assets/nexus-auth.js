// Uses the same Firebase project and accounts as NEXUS Binary.
// Only the signed token is sent to the Bot; the NEXUS password goes to Firebase.
globalThis.NEXUS_BOT_UID=null;
const nexusBotFirebaseConfig={
  apiKey:"AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc",
  authDomain:"nexus-binary.firebaseapp.com",
  projectId:"nexus-binary",
  appId:"1:1033962537197:web:4f7184c224017315d8cce4"
};
const botGate=document.getElementById('botAuthGate');
const botAuthMessage=document.getElementById('botAuthMessage');
function botAuthError(message){botAuthMessage.textContent=message;botGate.hidden=false;document.body.classList.remove('bot-authenticated');}
globalThis.NEXUS_BOT_ID_TOKEN=async()=>{
  const user=globalThis.firebase?.auth()?.currentUser;
  if(!user)throw new Error('Entre com sua conta NEXUS.');
  return user.getIdToken();
};
try{
  if(!globalThis.firebase?.apps?.length)firebase.initializeApp(nexusBotFirebaseConfig);
  const auth=firebase.auth();
  auth.setPersistence(firebase.auth.Auth.Persistence.LOCAL).then(()=>{
    auth.onAuthStateChanged(async user=>{
      if(!user){botAuthError('Entre com sua conta NEXUS para abrir o Bot.');return;}
      try{
        const token=await user.getIdToken();
        const response=await fetch('/api/auth/me',{headers:{Authorization:'Bearer '+token},cache:'no-store'});
        if(!response.ok)throw new Error(response.status===403?'Sua conta NEXUS não tem acesso ativo.':'Não foi possível validar seu acesso NEXUS.');
        const me=await response.json();
        if(me.uid!==user.uid)throw new Error('Identidade NEXUS não conferiu.');
        if(!user.refreshToken)throw new Error('Não foi possível preparar a sessão do Bot na nuvem.');
        const cloud=await fetch('/api/auth/cloud-session',{
          method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},
          body:JSON.stringify({refresh_token:user.refreshToken}),cache:'no-store'
        });
        if(!cloud.ok&&cloud.status!==503)throw new Error('Não foi possível preparar a sessão do Bot na nuvem.');
        // A sessão Firebase/NEXUS já foi validada por /api/auth/me. Uma indisponibilidade
        // temporária ao renovar a sessão cloud não deve devolver o usuário à tela de login.
        if(globalThis.NEXUS_BOT_UID && globalThis.NEXUS_BOT_UID!==me.uid){location.reload();return;}
        globalThis.NEXUS_BOT_UID=me.uid;
        carregar();
        botGate.hidden=true;
        document.body.classList.add('bot-authenticated');
        void syncCloudBotState();
        void enableStopPush();
      }catch(error){botAuthError(error.message||'Falha ao verificar acesso NEXUS.');}
    });
  }).catch(()=>botAuthError('Não foi possível iniciar o login NEXUS.'));
  document.getElementById('botAuthForm').addEventListener('submit',async e=>{
    e.preventDefault();
    botAuthError('Validando sua conta NEXUS…');
    try{
      await auth.signInWithEmailAndPassword(
        document.getElementById('botAuthEmail').value.trim(),
        document.getElementById('botAuthPassword').value);
      document.getElementById('botAuthPassword').value='';
    }catch(error){botAuthError('Login não confirmado. Verifique e-mail e senha da sua conta NEXUS.');}
  });
  document.getElementById('botSwitchAccount').addEventListener('click',async()=>{
    await auth.signOut();
    location.reload();
  });
  const accountMenuBtn=document.getElementById('accountMenuBtn');
  const accountMenuPopover=document.getElementById('accountMenuPopover');
  accountMenuBtn?.addEventListener('click',e=>{
    e.stopPropagation();
    const open=!accountMenuPopover.hidden;
    accountMenuPopover.hidden=open;
    accountMenuBtn.setAttribute('aria-expanded',String(!open));
  });
  document.addEventListener('click',()=>{if(accountMenuPopover){accountMenuPopover.hidden=true;accountMenuBtn?.setAttribute('aria-expanded','false');}});
  accountMenuPopover?.addEventListener('click',e=>e.stopPropagation());
  const accountMenuBtn=document.getElementById('accountMenuBtn');
  const accountMenuPopover=document.getElementById('accountMenuPopover');
  accountMenuBtn?.addEventListener('click',e=>{
    e.stopPropagation();
    const open=!accountMenuPopover.hidden;
    accountMenuPopover.hidden=open;
    accountMenuBtn.setAttribute('aria-expanded',String(!open));
  });
  document.addEventListener('click',()=>{if(accountMenuPopover){accountMenuPopover.hidden=true;accountMenuBtn?.setAttribute('aria-expanded','false');}});
  accountMenuPopover?.addEventListener('click',e=>e.stopPropagation());
  document.getElementById('botLogout').addEventListener('click',async()=>{
    await auth.signOut();
    location.reload();
  });
}catch(error){botAuthError('Autenticação NEXUS indisponível no momento.');}
