// Prueba de humo del front-end de avalos-store con jsdom (sin navegador).
//   node store_ui.js <pagina.html> <datos.json> <idioma>      (jsdom en NODE_PATH)
// <datos.json> = {strings: {...}, apps: [...]} que arma tests/test_store_ui.py.
// Una línea "ok: ..." por comprobación; sale con 1 en la primera que falle.
const fs = require('fs');
const { JSDOM } = require('jsdom');

const [, , file, dataFile, lang] = process.argv;
const html = fs.readFileSync(file, 'utf8');
const DATA = JSON.parse(fs.readFileSync(dataFile, 'utf8'));
const STR = DATA.strings;
const tick = () => new Promise((r) => setTimeout(r, 15));
function check(cond, what) { if (!cond) { console.log('FALLA: ' + what); process.exit(1); } console.log('ok: ' + what); }

const REASON = 'failed to commit transaction (conflicting files) — lsb-release: /etc/lsb-release exists in filesystem';

async function boot(installed) {
  const calls = []; const errors = [];
  const api = {
    list: async () => JSON.stringify({ apps: DATA.apps, installed, strings: STR, lang, has_flatpak: true, has_aur_helper: 'yay', default_category: 'all' }),
    refresh_installed: async () => JSON.stringify({ installed }),
    get_icon: async () => JSON.stringify({ ok: false }),
    details: async () => JSON.stringify({ ok: false }),
    install: async (id) => { calls.push(['install', id]); return JSON.stringify({ ok: true }); },
    uninstall: async (id) => { calls.push(['uninstall', id]); return JSON.stringify({ ok: true }); },
    launch: async (id) => { calls.push(['launch', id]); return JSON.stringify({ ok: true }); },
  };
  const dom = new JSDOM(html, { runScripts: 'dangerously', pretendToBeVisual: true, beforeParse(w) {
    w.addEventListener('error', (e) => errors.push(String(e.error || e.message)));
    w.pywebview = { api };
    w.confirm = () => true;
  } });
  const w = dom.window; const d = w.document;
  w.dispatchEvent(new w.Event('pywebviewready')); await tick(); await tick();
  const card = (name) => Array.from(d.querySelectorAll('.card')).find((c) => c.querySelector('h3').textContent === name);
  const emit = async (packet) => { w.avalosStore.onBackendEvent(packet); await tick(); };
  return { w, d, calls, errors, card, emit };
}

(async () => {
  const [steam, lutris] = DATA.apps;     // steam: pacman, no instalado · lutris: pacman, instalado
  const p = await boot([lutris.id]);
  check(p.errors.length === 0, 'la página carga sin errores de JavaScript');
  let c = p.card(steam.name);
  check(c && !c.querySelector('.err-note'), 'sin fallo: la tarjeta no tiene nota de error');
  check(c.querySelector('.btn-primary').textContent === STR.btn_install, 'sin fallo: el botón dice Instalar');

  // ── un fallo de instalación se VE ───────────────────────────────────────
  await p.emit({ appId: steam.id, event: 'log', message: 'error: failed to commit transaction (conflicting files)' });
  await p.emit({ appId: steam.id, event: 'finish', action: 'install', ok: false, message: STR.err_install, external: false, reason: REASON });
  c = p.card(steam.name);
  check(!!c.querySelector('.err-note'), 'fallo: aparece la nota de error en la tarjeta');
  check(c.querySelector('.err-title').textContent.includes(STR.status_failed_install), 'fallo: el título dice qué falló (instalar)');
  check(c.querySelector('.err-reason').textContent === REASON, 'fallo: el motivo de pacman está en la tarjeta');
  check(c.querySelector('.err-reason').title === REASON, 'fallo: el motivo completo va también en el tooltip');
  check(c.querySelector('.err-log').textContent === STR.btn_view_log, 'fallo: hay un enlace para ver el log');
  check(c.querySelector('.btn-primary').textContent === STR.btn_retry, 'fallo: el botón pasa a Reintentar');

  // ── el log se abre con un clic ──────────────────────────────────────────
  c.querySelector('.err-log').click(); await tick();
  check(p.d.getElementById('modalOverlay').classList.contains('open'), 'Ver log: abre la ventana de detalles');
  check(p.d.querySelector('pre.log').textContent.includes('conflicting files'), 'Ver log: ahí está la salida de pacman');
  p.d.querySelector('.modal-close').click(); await tick();

  // ── reintentar ─────────────────────────────────────────────────────────
  p.card(steam.name).querySelector('.btn-primary').click(); await tick();
  check(JSON.stringify(p.calls.at(-1)) === JSON.stringify(['install', steam.id]), 'Reintentar: vuelve a pedir la instalación');
  c = p.card(steam.name);
  check(!c.querySelector('.err-note') && !!c.querySelector('.progress-row'), 'Reintentar: la nota desaparece y sale «instalando»');

  // ── sin motivo reconocible: solo el título, no se repite el mensaje genérico ──
  await p.emit({ appId: steam.id, event: 'finish', action: 'install', ok: false, message: STR.err_install, external: false, reason: '' });
  c = p.card(steam.name);
  check(!!c.querySelector('.err-title') && !c.querySelector('.err-reason'), 'sin motivo: título sí, motivo no (no repite «revisa el log»)');

  // ── un mensaje específico (no genérico) sí se muestra, aunque no haya motivo ──
  await p.emit({ appId: steam.id, event: 'finish', action: 'install', ok: false, message: STR.err_noflatpak, external: false, reason: '' });
  check(p.card(steam.name).querySelector('.err-reason').textContent === STR.err_noflatpak, 'mensaje específico: se muestra como motivo');

  // ── la salida de pacman es TEXTO, nunca HTML ───────────────────────────
  const evil = '<img src=x onerror="window.__pwned=1"><b>x</b>';
  await p.emit({ appId: steam.id, event: 'finish', action: 'install', ok: false, message: STR.err_install, external: false, reason: evil });
  const why = p.card(steam.name).querySelector('.err-reason');
  check(why.textContent === evil && why.children.length === 0 && !p.w.__pwned, 'HTML en el motivo: se escapa como texto');

  // ── fallo al desinstalar una app instalada ─────────────────────────────
  await p.emit({ appId: lutris.id, event: 'finish', action: 'uninstall', ok: false, message: STR.err_uninstall, external: false, reason: 'target not found: lutris' });
  c = p.card(lutris.name);
  check(c.querySelector('.err-title').textContent.includes(STR.status_failed_uninstall), 'desinstalar: el título dice «desinstalar»');
  check(c.querySelector('.err-reason').textContent === 'target not found: lutris', 'desinstalar: muestra el motivo');
  check(!!c.querySelector('.installed-row') && c.querySelectorAll('.installed-row .btn').length === 2, 'desinstalar: siguen Abrir y Desinstalar (la app sigue instalada)');

  // ── éxito: la nota se va ───────────────────────────────────────────────
  await p.emit({ appId: steam.id, event: 'finish', action: 'install', ok: true, message: 'ok', external: false, reason: '' });
  c = p.card(steam.name);
  check(!c.querySelector('.err-note') && !!c.querySelector('.installed-row'), 'éxito: sin nota de error y con sus botones de app instalada');
  check(p.errors.length === 0, 'ningún error de JavaScript durante toda la prueba');
  console.log('TODO OK');
})();
