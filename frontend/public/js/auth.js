/* Events-ia — sesión con Firebase Authentication.
 * Configuración: en producción la entrega Firebase Hosting en /__/firebase/init.json;
 * en desarrollo se usa /api/config (que además indica el emulador de Auth). */
(function () {
  let ready = null;

  async function loadConfig() {
    try {
      const r = await fetch('/__/firebase/init.json');
      if (r.ok) return { firebase: await r.json() };
    } catch (_) { /* fuera de Firebase Hosting */ }
    const r = await fetch('/api/config');
    if (!r.ok) throw new Error('No se pudo cargar la configuración');
    return r.json();
  }

  function init() {
    if (!ready) {
      ready = loadConfig().then(cfg => {
        firebase.initializeApp(cfg.firebase);
        const auth = firebase.auth();
        if (cfg.authEmulator) auth.useEmulator(cfg.authEmulator, { disableWarnings: true });
        auth.languageCode = 'es';
        // Espera a que Firebase restaure (o no) la sesión guardada.
        return new Promise(resolve => {
          const off = auth.onAuthStateChanged(u => { off(); resolve(auth); });
        });
      });
    }
    return ready;
  }

  const MSG = {
    'auth/invalid-credential': 'Credenciales incorrectas',
    'auth/wrong-password': 'Credenciales incorrectas',
    'auth/user-not-found': 'Credenciales incorrectas',
    'auth/invalid-email': 'Email inválido',
    'auth/user-disabled': 'Usuario desactivado',
    'auth/too-many-requests': 'Demasiados intentos. Espera unos minutos o restablece tu contraseña.',
    'auth/network-request-failed': 'Sin conexión. Revisa tu red.',
    'auth/operation-not-allowed': 'El acceso con correo y contraseña no está activado en Firebase (Authentication → Método de acceso). Tu cuenta ya existe: actívalo e inicia sesión.',
    'auth/configuration-not-found': 'Firebase Authentication no está inicializado en este proyecto.',
  };
  function friendly(e) { return new Error(MSG[e && e.code] || (e && e.message) || 'Error de autenticación'); }

  window.EvAuth = {
    init,
    async currentUser() { return (await init()).currentUser; },
    /** ID token vigente (el SDK lo renueva solo antes de expirar). */
    async token() {
      const u = (await init()).currentUser;
      return u ? u.getIdToken() : null;
    },
    async signIn(email, password) {
      const auth = await init();
      try { await auth.signInWithEmailAndPassword(email, password); } catch (e) { throw friendly(e); }
    },
    async signOut() { const auth = await init(); await auth.signOut(); },
    async resetPassword(email) {
      const auth = await init();
      try { await auth.sendPasswordResetEmail(email); } catch (e) { throw friendly(e); }
    },
  };
})();
