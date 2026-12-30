"""AvalOS Doctor pone al día las configs antiguas que el usuario nunca tocó, y ninguna otra.

El actualizador nunca escribe en ~/.config, así que una instalación se quedaba para siempre con las plantillas del día
que se instaló. El doctor reconoce esas copias intactas con configs/TEMPLATE-HISTORY.sha256 (el sha256 de cada versión
que ha tenido cada plantilla) y, solo si el usuario lo pide, pone la actual guardando copia. Aquí se vigila que:
  1. solo se toca lo que es exactamente una versión antigua (en hyprland.lua, sin contar teclado ni bloque de GPU);
  2. lo editado, los enlaces de dotfiles y lo que falla se quedan como estaban;
  3. lo que escribe el instalador de verdad se reconoce como al día;
  4. el historial viaja a los sistemas instalados y está al día.
Correr: python3 -m unittest tests.test_user_configs -v
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from avalos_installer.desktop import hyprland as installer_hypr  # noqa: E402
from avalos_installer.system.aur import write_user_mangohud_config  # noqa: E402

LANGS = ("en", "es", "zh", "ja")
HISTORY = "TEMPLATE-HISTORY.sha256"
GPU_AMD = '-- AVALOS_GPU_ENV_START\nhl.env("AMD_VULKAN_ICD",    "RADV")\n-- AVALOS_GPU_ENV_END'
GPU_INTEL = '-- AVALOS_GPU_ENV_START\nhl.env("LIBVA_DRIVER_NAME", "iHD")\nhl.env("VDPAU_DRIVER",      "va_gl")\n-- AVALOS_GPU_ENV_END'
NODE = shutil.which("node")


def load_script(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def jsdom_available():
    return bool(NODE) and subprocess.run([NODE, "-e", "require.resolve('jsdom')"], capture_output=True).returncode == 0


def template(name, version):
    if name.startswith("hyprland/hyprland_conf"):
        return f'-- {version}\n%%GPU_ENV%%\nhl.config({{ input = {{ kb_layout = "%%KEYMAP%%", }} }})\n'
    return f"# {name} {version}\n"


class Case(unittest.TestCase):
    """Un ~/.config y unas plantillas de mentira: la «old» está en el historial y la «new» es la actual."""

    def setUp(self):
        self.doc = load_script(ROOT / "scripts" / "avalos-doctor", "avalos_doctor_user_configs")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.config, self.templates, self.state = self.tmp / ".config", self.tmp / "templates", self.tmp / "state"
        self.config.mkdir()
        lines = []
        for _rel, name in self.doc.USER_CONFIGS:
            path = self.templates / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(template(name, "new"), encoding="utf-8")
            lines += [f"{hashlib.sha256(template(name, v).encode()).hexdigest()}  {name}" for v in ("old", "new")]
        (self.templates / HISTORY).write_text("# comentario\n" + "\n".join(lines) + "\n", encoding="utf-8")
        for attr, value in (("CONFIG_DIR", self.config), ("TEMPLATES_DIR", self.templates), ("STATE_DIR", self.state)):
            patcher = mock.patch.object(self.doc, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def mine(self, name, version, kb="latam", gpu=GPU_AMD):
        """Lo que tendría el usuario: la plantilla tal cual, o rellenada como la deja el instalador."""
        return template(name, version).replace("%%GPU_ENV%%", gpu).replace("%%KEYMAP%%", kb)

    def put(self, rel, text):
        path = self.config / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def install(self, version, **kw):
        for rel, name in self.doc.USER_CONFIGS:
            self.put(rel, self.mine(name, version, **kw))

    def snapshot(self):
        return {rel: (self.config / rel).read_text(encoding="utf-8") for rel, _n in self.doc.USER_CONFIGS}

    @property
    def rels(self):
        return [rel for rel, _name in self.doc.USER_CONFIGS]


class Check(Case):
    def test_current_configs_need_nothing(self):
        self.install("new")
        self.assertEqual(self.doc.chk_user_configs(), ("ok", "d-configs-ok", {"current": 10, "edited": 0}, None))

    def test_old_untouched_configs_are_listed_and_offered(self):
        self.install("old")
        self.assertEqual(self.doc.chk_user_configs(),
                         ("warn", "d-configs-old", {"files": ", ".join(self.rels)}, "fix-configs"))

    def test_without_template_data_or_configs_it_says_so(self):
        self.assertEqual(self.doc.chk_user_configs()[:2], ("skip", "d-configs-none"))
        self.install("old")
        (self.templates / HISTORY).unlink()
        self.assertEqual(self.doc.chk_user_configs()[:2], ("skip", "d-configs-nodata"))
        before = self.snapshot()
        self.assertEqual(self.doc.fix_configs()[::2], ([], []))
        self.assertEqual(self.snapshot(), before)

    def test_the_report_carries_the_button_in_every_language(self):
        self.install("old")
        only = [c for c in self.doc.CHECKS if c[0] == "user-configs"]
        self.assertEqual(only[0][1:3], ("avalos", self.doc.chk_user_configs))
        with mock.patch.object(self.doc, "CHECKS", only):
            for lang in LANGS:
                with self.subTest(lang=lang):
                    (finding,) = self.doc.run_checks(lang, network=False)["findings"]
                    table = self.doc.STRINGS[lang]
                    self.assertEqual(finding["action"], {"fix": "configs", "label": table["a-fix-configs"]})
                    self.assertIn("waybar/style.css", finding["detail"])
                    self.assertEqual(finding["title"], table["t-user-configs"])


class Fix(Case):
    def test_it_writes_the_current_template_and_keeps_a_copy(self):
        self.install("old")
        (self.config / "rofi/scripts/powermenu.sh").chmod(0o755)
        before = self.snapshot()
        updated, backup, failed = self.doc.fix_configs()
        self.assertEqual((updated, failed), (self.rels, []))
        self.assertEqual(backup.parent, self.state / "config-backups")
        for rel, name in self.doc.USER_CONFIGS:
            with self.subTest(rel=rel):
                self.assertEqual((self.config / rel).read_text(encoding="utf-8"), self.mine(name, "new"))
                self.assertEqual((backup / rel).read_text(encoding="utf-8"), before[rel])
        self.assertEqual((self.config / "rofi/scripts/powermenu.sh").stat().st_mode & 0o777, 0o755)
        self.assertEqual(list(self.config.rglob("*.avalos-tmp")), [])
        self.assertEqual(self.doc.fix_configs()[::2], ([], []), "la segunda vez no hay nada que hacer")
        self.assertEqual(self.doc.chk_user_configs()[0], "ok")

    def test_edited_files_are_never_touched(self):
        for rel, name in self.doc.USER_CONFIGS:
            self.put(rel, self.mine(name, "old") + "# mío\n")
        before = self.snapshot()
        self.assertEqual(self.doc.chk_user_configs(), ("ok", "d-configs-ok", {"current": 0, "edited": 10}, None))
        self.assertEqual(self.doc.fix_configs()[::2], ([], []))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists(), "sin cambios no se crea ni la carpeta de copias")

    def test_hyprland_keeps_your_gpu_block_and_keyboard(self):
        rel, name = self.doc.USER_CONFIGS[0]
        self.assertEqual(rel, "hypr/hyprland.lua")
        self.put(rel, self.mine(name, "old", kb="us,es", gpu=GPU_INTEL))
        self.assertEqual(self.doc.fix_configs()[0], [rel])
        self.assertEqual((self.config / rel).read_text(encoding="utf-8"),
                         self.mine(name, "new", kb="us,es", gpu=GPU_INTEL))

    def test_a_hyprland_without_that_shape_is_left_alone(self):
        rel, name = self.doc.USER_CONFIGS[0]
        ok = self.mine(name, "old")
        cases = {
            "sin marcadores de GPU": ok.replace("-- AVALOS_GPU_ENV_START\n", ""),
            "dos teclados": ok + '-- kb_layout = "de"\n',
            "línea propia": ok + 'hl.bind("SUPER + Z", nada)\n',
            "no es UTF-8": None,
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                path = self.put(rel, text or "")
                if text is None:
                    path.write_bytes(b"\xff\xfe kb_layout")
                before = path.read_bytes()
                self.assertEqual(self.doc.chk_user_configs()[2], {"current": 0, "edited": 1})
                self.assertEqual(self.doc.fix_configs()[0], [])
                self.assertEqual(path.read_bytes(), before)

    def test_dotfile_links_are_left_alone(self):
        dotfiles = self.tmp / "dotfiles"
        (dotfiles / "waybar").mkdir(parents=True)
        linked_file = dotfiles / "mako.conf"
        linked_file.write_text(template("mako/config", "old"), encoding="utf-8")
        (dotfiles / "waybar" / "style.css").write_text(template("waybar/style.css", "old"), encoding="utf-8")
        (self.config / "mako").mkdir()
        (self.config / "mako" / "config").symlink_to(linked_file)
        (self.config / "waybar").symlink_to(dotfiles / "waybar")           # la carpeta entera enlazada
        self.assertEqual(self.doc.fix_configs()[0], [])
        self.assertTrue((self.config / "mako" / "config").is_symlink())
        self.assertEqual(linked_file.read_text(encoding="utf-8"), template("mako/config", "old"))
        self.assertEqual((dotfiles / "waybar" / "style.css").read_text(encoding="utf-8"),
                         template("waybar/style.css", "old"))

    def test_a_failed_write_leaves_the_file_as_it_was(self):
        self.put("mako/config", template("mako/config", "old"))
        with mock.patch.object(self.doc.os, "replace", side_effect=OSError("disco lleno")):
            updated, _backup, failed = self.doc.fix_configs()
        self.assertEqual((updated, failed), ([], ["mako/config"]))
        self.assertEqual((self.config / "mako/config").read_text(encoding="utf-8"), template("mako/config", "old"))
        self.assertEqual(list(self.config.rglob("*.avalos-tmp")), [])
        msg = self.doc.fix_configs_message(self.doc.STRINGS["es"], (updated, _backup, failed))
        self.assertIn("No se pudo actualizar: mako/config", msg)

    def test_with_sudo_the_file_does_not_end_up_owned_by_root(self):
        path = self.put("mako/config", template("mako/config", "old"))
        st, calls = path.stat(), []
        with (mock.patch.object(self.doc.os, "geteuid", return_value=0),
              mock.patch.object(self.doc.os, "chown", side_effect=lambda p, u, g: calls.append((Path(p).name, u, g)))):
            self.assertEqual(self.doc.fix_configs()[0], ["mako/config"])
        self.assertEqual(calls, [("config.avalos-tmp", st.st_uid, st.st_gid)])

    def test_the_window_and_the_console_say_what_happened(self):
        self.doc.LANG = "es"
        self.put("mako/config", template("mako/config", "old"))
        answer = self.doc.DoctorAPI().fix_configs()
        self.assertTrue(answer["ok"])
        self.assertIn("Actualizadas: mako/config", answer["msg"])
        self.assertIn("config-backups", answer["msg"])

        def cli():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = self.doc.main(["--fix-configs", "--lang", "es"])
            return code, out.getvalue().strip()

        self.assertEqual(cli(), (0, "No había nada que actualizar."))
        self.put("mako/config", template("mako/config", "old"))
        code, out = cli()
        self.assertEqual(code, 0)
        self.assertIn("Actualizadas: mako/config", out)
        (self.templates / HISTORY).unlink()
        self.assertEqual(cli(), (1, self.doc.STRINGS["es"]["d-configs-nodata"]))

    def test_the_texts_exist_in_the_four_languages_with_the_same_fields(self):
        keys = ("t-user-configs", "d-configs-ok", "d-configs-old", "d-configs-none", "d-configs-nodata",
                "a-fix-configs", "a-fix-confirm", "configs-fixed", "configs-failed", "configs-nothing")
        for key in keys:
            fields = [sorted(f for f in self.doc.re.findall(r"\{(\w+)\}", self.doc.STRINGS[lang][key])) for lang in LANGS]
            self.assertEqual(fields, [fields[0]] * 4, key)


class Consistency(unittest.TestCase):
    """Entre archivos: doctor, generador, instalador y sync hablan de lo mismo."""

    def setUp(self):
        self.doc = load_script(ROOT / "scripts" / "avalos-doctor", "avalos_doctor_consistency")
        self.gen = load_script(ROOT / "scripts" / "gen-template-history.py", "gen_template_history_under_test")

    def test_the_doctor_and_the_generator_list_the_same_templates(self):
        self.assertEqual([name for _rel, name in self.doc.USER_CONFIGS], list(self.gen.TEMPLATES))

    def test_every_current_template_is_registered(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.gen.main(["--check"])
        self.assertEqual(code, 0, out.getvalue())

    def test_templates_and_history_reach_installed_systems(self):
        helper = (ROOT / "scripts" / "avalos-update-helper").read_text(encoding="utf-8")
        sync = load_script(ROOT / "scripts" / "gen-sync-manifest.py", "gen_sync_manifest_history")
        for name in (HISTORY, *self.gen.TEMPLATES):
            with self.subTest(name=name):
                dest = f"{self.doc.TEMPLATES_DIR}/{name}"
                self.assertIn(f'("configs/{name}", "{dest}", 0o644)', helper)
                self.assertIn(f"configs/{name}", sync.RUTAS)

    def test_what_the_real_installer_writes_is_seen_as_up_to_date(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        target = Path(tmp.name)

        class Session:
            def write_file(self, path, content):
                dest = target / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")

            def t(self, key, **kw):
                return key

            def log(self, *a, **kw):
                pass

            def run_chroot(self, *a, **kw):
                pass

            def chown_r(self, *a, **kw):
                pass

        read_config = lambda name: (ROOT / "configs" / name).read_text(encoding="utf-8")   # noqa: E731
        with (mock.patch.object(installer_hypr, "MOUNT_ROOT", target),
              mock.patch.object(installer_hypr, "read_config", side_effect=read_config)):
            installer_hypr.configure_hyprland(Session(), "ana", {"vendor": "intel"}, "la-latin1", "es")
        (target / "etc").mkdir(exist_ok=True)
        (target / "etc" / "passwd").write_text(f"ana:x:{os.getuid()}:{os.getgid()}::/home/ana:/bin/bash\n",
                                               encoding="utf-8")
        write_user_mangohud_config(target, "ana", read_config("mangohud/MangoHud.conf"))
        with (mock.patch.object(self.doc, "CONFIG_DIR", target / "home" / "ana" / ".config"),
              mock.patch.object(self.doc, "TEMPLATES_DIR", ROOT / "configs")):
            history = self.doc._template_history()
            states = {rel: self.doc._config_state(rel, name, history)[0] for rel, name in self.doc.USER_CONFIGS}
        self.assertEqual(states, {rel: "current" for rel, _name in self.doc.USER_CONFIGS})


class Generator(unittest.TestCase):
    """Sobre un repositorio de git de mentira, sin la configuración de git de la máquina."""

    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("no hay git")
        self.gen = load_script(ROOT / "scripts" / "gen-template-history.py", "gen_template_history_git")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in self.gen.TEMPLATES:
            self.write(name, "uno")
        self.git("init", "-q")
        self.commit()

    def write(self, name, text):
        path = self.repo / "configs" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{name} {text}\n", encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "c")

    def run_gen(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.gen.main(list(args), root=self.repo)

    def has(self, name, text):
        content = f"{name} {text}\n".encode()
        line = f"{hashlib.sha256(content).hexdigest()}  {name}\n"
        return line in (self.repo / self.gen.OUTPUT).read_text(encoding="utf-8")

    def test_it_collects_every_version_and_never_forgets_one(self):
        self.write("mako/config", "dos")
        self.commit()
        self.write("mako/config", "tres")                              # sin commit: la del árbol también cuenta
        self.assertEqual(self.run_gen(), 0)
        for version in ("uno", "dos", "tres"):
            self.assertTrue(self.has("mako/config", version), version)
        shutil.rmtree(self.repo / ".git")                              # historial reescrito o clon sin él
        self.git("init", "-q")
        self.commit()
        self.assertEqual(self.run_gen(), 0)
        self.assertTrue(self.has("mako/config", "uno"), "lo ya registrado no se pierde")

    def test_check_fails_until_a_changed_template_is_registered(self):
        self.run_gen()
        self.assertEqual(self.run_gen("--check"), 0)
        self.write("waybar/style.css", "nueva")
        self.assertEqual(self.run_gen("--check"), 1)
        self.run_gen()
        self.assertEqual(self.run_gen("--check"), 0)


PAGE_TEST = r"""
const {JSDOM} = require('jsdom');
const fs = require('fs');
const calls = [], failures = [];
const check = (ok, what) => { if (!ok) failures.push(what); };
let fixed = false;
const finding = {id: 'user-configs', gname: 'AvalOS', title: 'Configs', detail: 'waybar/style.css'};
const report = () => ({findings: [fixed ? {...finding, status: 'ok', action: null}
                                        : {...finding, status: 'warn', action: {fix: 'configs', label: 'Actualizar'}}],
                       summary: {ok: fixed ? 1 : 0, info: 0, skip: 0, warn: fixed ? 0 : 1, fail: 0}});
const dom = new JSDOM(fs.readFileSync(process.argv[2], 'utf-8'), {runScripts: 'dangerously', beforeParse(w) {
  w.pywebview = {api: {
    run: async () => { calls.push('run'); return report(); },
    fix_configs: async () => { calls.push('fix'); fixed = true; return {ok: true, msg: 'Actualizadas: waybar/style.css'}; },
    open_app: () => calls.push('app'), close() {}, copy_report: async () => ({}),
  }};
}});
const w = dom.window, $ = s => w.document.querySelector(s);
const tick = () => new Promise(r => setTimeout(r, 30));
(async () => {
  w.dispatchEvent(new w.Event('pywebviewready')); await tick();
  const btn = $('button[data-fix]');
  check(btn && btn.textContent === 'Actualizar', 'falta el botón');
  btn.click(); await tick();
  check(calls.join() === 'run' && btn.textContent === 'Confirmar', 'la primera pulsación solo pide confirmar: ' + calls);
  btn.click(); await tick();
  check(calls.join() === 'run,fix,run', 'arregla una vez y vuelve a analizar: ' + calls);
  check($('#toast').textContent.includes('waybar/style.css'), 'no dice qué cambió');
  check(!$('button[data-fix]'), 'el botón sigue ahí');
  console.log(failures.join('\n'));
  process.exit(failures.length ? 1 : 0);
})();
"""


@unittest.skipUnless(jsdom_available(), "falta jsdom (npm install jsdom; NODE_PATH)")
class Page(unittest.TestCase):
    def test_the_button_asks_first_fixes_once_and_checks_again(self):
        doc = load_script(ROOT / "scripts" / "avalos-doctor", "avalos_doctor_page")
        table = doc.STRINGS["es"]
        html = (doc._build_html().replace("LANG_PLACEHOLDER", "es").replace("STR_TITLE", table["title"])
                .replace("STR_SUBTITLE", table["subtitle"])
                .replace("STRINGS_PLACEHOLDER", json.dumps(table, ensure_ascii=False)))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "page.html").write_text(html, encoding="utf-8")
            (Path(d) / "test.js").write_text(PAGE_TEST, encoding="utf-8")
            res = subprocess.run([NODE, str(Path(d) / "test.js"), str(Path(d) / "page.html")],
                                 capture_output=True, text=True, timeout=60, env=os.environ)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
