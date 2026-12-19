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
  // steam: pacman, no instalado · lutris: pacman, instalado · duck: Flatpak · flat: la entrada «flatpak» (pacman)
  const [steam, lutris, duck, flat] = DATA.apps;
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
  // ── Flatpak no está instalado: la tarjeta ofrece instalarlo y reintenta sola ──────────────────────
  const NOFLATPAK = { appId: duck.id, event: 'finish', action: 'install', ok: false, message: STR.err_noflatpak, external: false, reason: '', needs: 'flatpak' };
  await p.emit(NOFLATPAK);
  c = p.card(duck.name);
  check(c.querySelector('.err-reason').textContent === STR.err_noflatpak, 'sin Flatpak: la nota dice que Flatpak no está instalado');
  check(c.querySelector('.btn-primary').textContent === STR.btn_install_flatpak, 'sin Flatpak: el botón pasa a «Instalar Flatpak» (no a Reintentar)');
  const n0 = p.calls.length;
  c.querySelector('.btn-primary').click(); await tick();
  check(p.calls.length === n0 + 1 && JSON.stringify(p.calls.at(-1)) === JSON.stringify(['install', flat.id]), 'Instalar Flatpak: pide instalar la entrada «flatpak» del catálogo, no la app');
  c = p.card(duck.name);
  check(!c.querySelector('.err-note') && c.querySelector('.progress-row').textContent.includes(STR.status_installing_flatpak), 'mientras tanto la app dice «Instalando Flatpak primero…»');
  check(!!p.card(flat.name).querySelector('.progress-row'), 'y la tarjeta de Flatpak muestra su propio progreso');
  await p.emit({ appId: flat.id, event: 'log', message: '(1/3) installing flatpak' });
  p.w.openModal(duck.id); await tick();
  check(p.d.querySelector('pre.log').textContent.includes('installing flatpak'), 'el log de la app recibe también la salida de la instalación de Flatpak');
  p.d.querySelector('.modal-close').click(); await tick();
  const n1 = p.calls.length;
  await p.emit({ appId: flat.id, event: 'finish', action: 'install', ok: true, message: 'ok', external: false, reason: '' });
  check(p.calls.length === n1 + 1 && JSON.stringify(p.calls.at(-1)) === JSON.stringify(['install', duck.id]), 'Flatpak listo: la app se reintenta sola');
  c = p.card(duck.name);
  check(!!c.querySelector('.progress-row') && !c.querySelector('.err-note') && !c.querySelector('.progress-row').textContent.includes(STR.status_installing_flatpak), 'la app pasa a «instalando» normal');
  check(!!p.card(flat.name).querySelector('.installed-row'), 'la tarjeta de Flatpak queda como instalada');
  p.w.openModal(duck.id); await tick();
  check(p.d.querySelector('pre.log').textContent.includes('installing flatpak'), 'al reintentar, el log conserva lo que dijo la instalación de Flatpak');
  p.d.querySelector('.modal-close').click(); await tick();

  // ── si Flatpak no se puede instalar: no se reintenta nada y se ve por qué ────────────────────────
  const q = await boot([lutris.id]);
  await q.emit(NOFLATPAK);
  q.card(duck.name).querySelector('.btn-primary').click(); await tick();
  const q0 = q.calls.length;
  await q.emit({ appId: flat.id, event: 'finish', action: 'install', ok: false, message: STR.err_install, external: false, reason: 'failed retrieving file' });
  check(q.calls.length === q0, 'Flatpak falla: no se reintenta la app');
  c = q.card(duck.name);
  check(c.querySelector('.err-reason').textContent === STR.err_flatpak_install + ' — failed retrieving file', 'Flatpak falla: la app muestra qué falló y por qué');
  check(c.querySelector('.btn-primary').textContent === STR.btn_retry, 'Flatpak falla: el botón vuelve a Reintentar');

  // ── dos apps esperando a Flatpak: se pide una sola vez y las dos se reintentan ───────────────────
  const r = await boot([lutris.id]);
  await r.emit(NOFLATPAK); await r.emit({ ...NOFLATPAK, appId: steam.id });
  r.card(duck.name).querySelector('.btn-primary').click(); await tick();
  r.card(steam.name).querySelector('.btn-primary').click(); await tick();
  check(r.calls.filter((x) => x[1] === flat.id).length === 1, 'dos apps esperando: Flatpak se pide una sola vez');
  const r0 = r.calls.length;
  await r.emit({ appId: flat.id, event: 'finish', action: 'install', ok: true, message: 'ok', external: false, reason: '' });
  check(r.calls.slice(r0).map((x) => x[1]).sort().join() === [duck.id, steam.id].sort().join(), 'Flatpak listo: las dos apps se reintentan');

  // ── Flatpak ya instalado (p. ej. por fuera): un fallo viejo ofrece Reintentar, no instalarlo otra vez ──
  const u = await boot([lutris.id, flat.id]);
  await u.emit(NOFLATPAK);
  check(u.card(duck.name).querySelector('.btn-primary').textContent === STR.btn_retry, 'Flatpak ya instalado: el botón es Reintentar');
  check(p.errors.length === 0 && q.errors.length === 0 && r.errors.length === 0 && u.errors.length === 0, 'Flatpak: ningún error de JavaScript');

  check(p.errors.length === 0, 'ningún error de JavaScript durante toda la prueba');
  console.log('TODO OK');
  process.exit(0);   // las páginas con una instalación «en curso» dejan su sondeo vivo: se sale a mano
})();
