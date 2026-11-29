/* Events-ia — preferencias del usuario: tema (claro/oscuro) e idioma (es/en).
 *
 * Se carga en <head> de forma síncrona para aplicar el tema ANTES de pintar
 * (sin destello). El idioma base del código es español; en inglés se traduce
 * la interfaz al vuelo con un diccionario (window.EV_I18N_EN, i18n-en.js):
 *   - textos de la página y atributos placeholder/title/aria-label,
 *   - contenido que se renderiza después (MutationObserver),
 *   - confirm()/alert()/prompt() y document.title.
 * No se traducen datos capturados por usuarios: textareas, inputs de texto,
 * ni nada dentro de [translate="no"] / .notranslate.
 */
(function () {
  'use strict';
  const root = document.documentElement;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) { /* modo privado */ } },
  };

  // ── Tema ───────────────────────────────────────────────────────
  const native = root.getAttribute('data-native') || 'light';
  function applyTheme(t) {
    if (t === 'light' || t === 'dark') root.setAttribute('data-theme', t);
    else root.removeAttribute('data-theme');
  }
  function currentTheme() { return root.getAttribute('data-theme') || native; }
  applyTheme(store.get('ev_theme'));

  // ── Idioma ─────────────────────────────────────────────────────
  function detectLang() {
    const q = new URLSearchParams(location.search).get('lang');
    if (q === 'es' || q === 'en') return q;
    const saved = store.get('ev_lang');
    if (saved === 'es' || saved === 'en') return saved;
    const nav = (navigator.languages && navigator.languages[0]) || navigator.language || 'es';
    return /^es\b/i.test(nav) ? 'es' : 'en';
  }
  let lang = detectLang();
  root.setAttribute('lang', lang);

  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'CODE', 'PRE', 'NOSCRIPT', 'SVG']);
  const ATTRS = ['placeholder', 'title', 'aria-label'];
  const originals = new WeakMap();      // nodo de texto -> texto original (es)
  const attrOriginals = new WeakMap();  // elemento -> {attr: original}
  let busy = false;

  function dict() { return window.EV_I18N_EN || { phrases: {}, patterns: [] }; }

  /** Traduce una frase completa (sin espacios alrededor). Devuelve null si no hay traducción. */
  function lookup(core) {
    const d = dict();
    if (Object.prototype.hasOwnProperty.call(d.phrases, core)) return d.phrases[core];
    // Prefijo de símbolos/emoji ("✓ Guardado", "📅 Agenda")
    const pre = core.match(/^([^\p{L}\p{N}¿¡]+)([\s\S]+)$/u);
    if (pre) { const t = lookup(pre[2]); if (t != null) return pre[1] + t; }
    // Sufijo de puntuación ("Nombre:", "Cargando...", "Email *")
    const suf = core.match(/^([\s\S]+?)(\s*[:…*.!?]+|\.\.\.)$/u);
    if (suf && suf[1] !== core) { const t = lookup(suf[1]); if (t != null) return t + suf[2]; }
    for (const [re, fn] of d.patterns) {
      const m = core.match(re);
      if (m) return typeof fn === 'function' ? fn(...m) : core.replace(re, fn);
    }
    return null;
  }

  function tr(text) {
    if (lang !== 'en' || text == null) return text;
    const s = String(text);
    const m = s.match(/^(\s*)([\s\S]*?)(\s*)$/);
    if (!m[2]) return s;
    const t = lookup(m[2]);
    return t == null ? s : m[1] + t + m[3];
  }

  function skipped(el) {
    for (let n = el; n && n !== root; n = n.parentElement) {
      if (SKIP_TAGS.has(n.tagName) || n.isContentEditable) return true;
      if (n.getAttribute && (n.getAttribute('translate') === 'no' || n.classList.contains('notranslate'))) return true;
    }
    return false;
  }

  function translateTextNode(node) {
    const p = node.parentElement;
    if (!p || skipped(p)) return;
    const orig = originals.has(node) ? originals.get(node) : node.nodeValue;
    if (lang === 'en') {
      const t = tr(orig);
      if (t !== orig) { originals.set(node, orig); if (node.nodeValue !== t) node.nodeValue = t; }
    } else if (originals.has(node)) {
      if (node.nodeValue !== orig) node.nodeValue = orig;
    }
  }

  function attrSkipped(el) {
    // Los atributos (placeholder, title) de <textarea>/<code> sí se traducen;
    // su CONTENIDO no (puede ser dato del usuario o código).
    return !!el.closest('[translate="no"], .notranslate, script, style') || el.isContentEditable;
  }

  function translateAttrs(el) {
    if (attrSkipped(el)) return;
    let saved = attrOriginals.get(el);
    const attrs = ATTRS.slice();
    if (el.tagName === 'INPUT' && /^(button|submit|reset)$/i.test(el.type)) attrs.push('value');
    for (const a of attrs) {
      if (!el.hasAttribute(a)) continue;
      const cur = el.getAttribute(a);
      const orig = saved && a in saved ? saved[a] : cur;
      if (lang === 'en') {
        const t = tr(orig);
        if (t !== orig) {
          if (!saved) { saved = {}; attrOriginals.set(el, saved); }
          saved[a] = orig;
          if (cur !== t) el.setAttribute(a, t);
        }
      } else if (saved && a in saved && cur !== orig) {
        el.setAttribute(a, orig);
      }
    }
  }

  function walk(node) {
    if (node.nodeType === 3) { translateTextNode(node); return; }
    if (node.nodeType !== 1) return;
    translateAttrs(node);
    if (SKIP_TAGS.has(node.tagName)) return;
    const it = document.createTreeWalker(node, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = it.nextNode())) {
      if (n.nodeType === 3) translateTextNode(n); else translateAttrs(n);
    }
  }

  function translateAll() {
    busy = true;
    try { walk(document.documentElement); fillSlots(); } finally { busy = false; }
  }

  const observer = new MutationObserver(muts => {
    if (busy) return;
    busy = true;
    try {
      for (const m of muts) {
        if (m.type === 'characterData') translateTextNode(m.target);
        else if (m.type === 'attributes') translateAttrs(m.target);
        else m.addedNodes.forEach(walk);
      }
      fillSlots();
    } finally { busy = false; }
  });

  // Diálogos nativos
  ['alert', 'confirm', 'prompt'].forEach(fn => {
    const orig = window[fn].bind(window);
    window[fn] = (msg, ...rest) => orig(tr(msg), ...rest);
  });

  // ── Selector (tema + idioma) ───────────────────────────────────
  function widgetHTML() {
    const dark = currentTheme() === 'dark';
    const tTheme = lang === 'en' ? (dark ? 'Switch to light mode' : 'Switch to dark mode')
                                 : (dark ? 'Cambiar a modo claro' : 'Cambiar a modo oscuro');
    const tLang = lang === 'en' ? 'Cambiar a español' : 'Switch to English';
    return `<button type="button" data-ev-theme title="${tTheme}" aria-label="${tTheme}">${dark ? '☀️' : '🌙'}</button>` +
           `<button type="button" data-ev-lang title="${tLang}" aria-label="${tLang}">${lang === 'en' ? 'ES' : 'EN'}</button>`;
  }
  function renderWidget(el) { el.innerHTML = widgetHTML(); el.dataset.evFilled = lang + currentTheme(); }
  function fillSlots() {
    // Si la página ya trae su propio hueco, el selector flotante sobra.
    if (document.querySelector('[data-ev-prefs]:not([data-floating])')) {
      document.querySelectorAll('[data-ev-prefs][data-floating]').forEach(el => el.remove());
    }
    document.querySelectorAll('[data-ev-prefs]').forEach(el => {
      if (el.dataset.evFilled !== lang + currentTheme()) renderWidget(el);
    });
  }
  function mountFloating() {
    if (document.querySelector('[data-ev-prefs]') || !document.body) return;
    const el = document.createElement('div');
    el.className = 'ev-prefs ev-prefs--floating';
    el.setAttribute('data-ev-prefs', '');
    el.setAttribute('data-floating', '');
    el.setAttribute('translate', 'no');
    document.body.appendChild(el);
  }
  document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('[data-ev-theme],[data-ev-lang]');
    if (!b) return;
    if (b.hasAttribute('data-ev-theme')) EvPrefs.setTheme(currentTheme() === 'dark' ? 'light' : 'dark');
    else EvPrefs.setLang(lang === 'en' ? 'es' : 'en');
  });

  window.EvPrefs = {
    get lang() { return lang; },
    get theme() { return currentTheme(); },
    /** Locale para fechas/números según el idioma elegido. */
    locale() { return lang === 'en' ? 'en-US' : 'es-MX'; },
    tr,
    setTheme(t) { store.set('ev_theme', t); applyTheme(t); fillSlots(); },
    setLang(l) {
      lang = l === 'en' ? 'en' : 'es';
      store.set('ev_lang', lang);
      root.setAttribute('lang', lang);
      translateAll();
      // Las fechas ya pintadas usan el locale anterior: la página puede volver a
      // pintar su vista (preventDefault); si no lo hace, se recarga.
      const ev = new CustomEvent('ev:lang', { detail: lang, cancelable: true });
      if (document.dispatchEvent(ev)) location.reload();
    },
  };
  window.t = tr;

  function start() {
    // Las páginas con un hueco propio (data-ev-prefs) lo usan; si no, flotante.
    setTimeout(mountFloating, 0);
    translateAll();
    observer.observe(document.documentElement, {
      subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS.concat('value'),
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
