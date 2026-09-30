// Integrated NEXUS identity bootstrap.
// The Bot has no login/logout UI of its own; it uses the Firebase session already
// established for the NEXUS account and keeps all server state scoped by that UID.
globalThis.NEXUS_BOT_UID=null;
globalThis.NEXUS_BOT_ID_TOKEN=async()=>{
  const user=globalThis.firebase?.auth()?.currentUser;
  if(!user)throw new Error('Sessão NEXUS indisponível.');
  return user.getIdToken();
};
const nexusBotFirebaseConfig={
  apiKey:"AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc",
  authDomain:"nexus-binary.firebaseapp.com",
  projectId:"nexus-binary",
  appId:"1:1033962537197:web:4f7184c224017315d8cce4"
};
try{
  if(!globalThis.firebase?.apps?.length)firebase.initializeApp(nexusBotFirebaseConfig);
  const auth=firebase.auth();
  auth.setPersistence(firebase.auth.Auth.Persistence.LOCAL).then(()=>auth.onAuthStateChanged(async user=>{
    if(!user){
      // No Bot login screen: render the UI instead of leaving a blank page.
      carregar();
      document.body.classList.add('bot-authenticated');
      return;
    }
    try{
      const token=await user.getIdToken();
      const response=await fetch('/api/auth/me',{headers:{Authorization:'Bearer '+token},cache:'no-store'});
      if(!response.ok)return;
      const me=await response.json();
      if(me.uid!==user.uid)return;
      globalThis.NEXUS_BOT_UID=me.uid;
      carregar();
      document.body.classList.add('bot-authenticated');
      if(user.refreshToken){
        void fetch('/api/auth/cloud-session',{
          method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},
          body:JSON.stringify({refresh_token:user.refreshToken}),cache:'no-store'
        }).catch(()=>{});
      }
      void syncCloudBotState();
      void enableStopPush();
    }catch(_){
      // Authentication/network failure must not blank the integrated Bot shell.
      carregar();
      document.body.classList.add('bot-authenticated');
    }
  }));
}catch(_){}
