// Silent SSO: reuse the NEXUS Binary Firebase session. No Bot login/logout UI.
globalThis.NEXUS_BOT_UID=null;
globalThis.NEXUS_BOT_TOKEN=null;
(function(){
  try{
    const config={
      apiKey:"AIzaSyDH4y0fNtOOUaLHwIV7lhxuu2nH0Ig1ldc",
      authDomain:"nexus-binary.firebaseapp.com",
      projectId:"nexus-binary",
      appId:"1:1033962537197:web:4f7184c224017315d8cce4"
    };
    if(!firebase.apps.length)firebase.initializeApp(config);
    const auth=firebase.auth();
    let authResolved=false,resolveAuth;
    const authReady=new Promise(function(resolve){resolveAuth=resolve;});
    globalThis.NEXUS_BOT_TOKEN=async function(){
      if(!authResolved)await authReady;
      const user=auth.currentUser;
      if(!user)throw new Error("Abra o Bot pela sua conta NEXUS Binary conectada.");
      globalThis.NEXUS_BOT_UID=user.uid;
      return user.getIdToken();
    };
    auth.onAuthStateChanged(function(user){
      if(!authResolved){authResolved=true;resolveAuth();}
      globalThis.NEXUS_BOT_UID=user?user.uid:null;
    });
  }catch(_){}
})();