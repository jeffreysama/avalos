"""/usr/lib/os-release con la identidad AvalOS sobrevive a la actualización del paquete `filesystem`.

Lo que se vio en un AvalOS real (dic 2026): /usr/lib/os-release —el archivo al que apunta /etc/os-release— lo posee
el paquete `filesystem`, y el instalador lo reescribe con la identidad AvalOS. `pacman -Qkk filesystem` ya lo marca
como modificado (fecha, tamaño y SHA256 distintos). Un archivo de un paquete que no está en su `backup=()` se
reemplaza sin avisar cuando el paquete se actualiza: la primera actualización de `filesystem` dejaría el sistema
diciendo «Arch Linux» (ID=arch) en fastfetch, en todo lo que detecta la distro y en los ajustes.

El arreglo son dos hooks de pacman (configs/pacman/avalos-os-release-{save,restore}.hook): uno guarda el archivo en
PreTransaction y el otro lo devuelve en PostTransaction. A diferencia del hook de lsb-release NO reescriben líneas
del archivo de Arch (no hay que adivinar su forma, y eso ya salió caro una vez): guardan el archivo de AvalOS tal
cual y lo devuelven, así que BUILD_ID y todo lo demás quedan idénticos. Este archivo vigila que sigan juntos:
  1. los dos hooks disparan con `filesystem` y con nada más, uno antes y otro después, y ninguno puede abortar;
  2. guardar y restaurar devuelve el archivo byte a byte; sobre un archivo que no es de AvalOS no hacen nada;
  3. el instalador deja los dos hooks y escribe la línea `ID=avalos` exacta que ellos buscan;
  4. `sync-system-files` los lleva a /etc/pacman.d/hooks (instalaciones ya hechas) y entran al manifiesto;
  5. la guía manual lleva exactamente los mismos archivos.

Se comprobó además a mano con un pacman 6.0.2 real sobre un root de prueba: sin hooks, actualizar `filesystem`
devuelve el archivo de Arch; con ellos el de AvalOS (con su BUILD_ID) sobrevive a actualizar, a reinstalar la misma
versión y a una segunda actualización; sobre un archivo de Arch no se inventa nada; una copia ajena no se restaura y
una copia de AvalOS que quedó de una transacción abortada se aplica sola. Aquí quedan las partes que no necesitan
root ni pacman. Correr: python3 -m unittest tests.test_os_release_hook -v
"""
import ast
import importlib.machinery
import importlib.util
import inspect
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from avalos_installer.system import locale as installer_locale  # noqa: E402

HOOK_DIR = ROOT / "configs" / "pacman"
HOOKS = {"save": HOOK_DIR / "avalos-os-release-save.hook", "restore": HOOK_DIR / "avalos-os-release-restore.hook"}
UPDATE_HELPER = ROOT / "scripts" / "avalos-update-helper"
MANIFEST_GENERATOR = ROOT / "scripts" / "gen-sync-manifest.py"
LIVE = "/usr/lib/os-release"
SAVED = "/run/avalos-os-release.saved"
BUILD = "2026.12.01-abc1234"
# Contenido de ejemplo de un archivo de Arch: los hooks NO dependen de su forma (no lo leen ni lo reescriben).
ARCH_STOCK = ('NAME="Arch Linux"\nPRETTY_NAME="Arch Linux"\nID=arch\nBUILD_ID=rolling\nANSI_COLOR="38;2;23;147;209"\n'
              'HOME_URL="https://archlinux.org/"\nLOGO=archlinux-logo\n')


def parse_hook(text):
    """Hook de pacman → {sección: [(clave, valor), ...]}. Las claves se repiten (Operation), por eso listas."""
    out, section = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            out.setdefault(section, [])
            continue
        key, _, value = line.partition("=")
        out[section].append((key.strip(), value.strip()))
    return out


def values(hook, section, key):
    return [v for k, v in hook[section] if k == key]


def load_script(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def helper_sync_entries():
    tree = ast.parse(UPDATE_HELPER.read_text(encoding="utf-8"))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name == "cmd_sync_system_files":
            for n in ast.walk(fn):
                if (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                        and n.targets[0].id == "manifest" and isinstance(n.value, ast.List)):
                    return [tuple(e.value for e in t.elts) for t in n.value.elts]
    raise AssertionError("no encontré `manifest = [...]` en cmd_sync_system_files")


class Session:
    """Lo mínimo de InstallSession que usan las funciones de system/locale.py."""

    def __init__(self):
        self.written, self.logs = [], []

    def write_file(self, path, content):
        self.written.append((path, content))

    def log(self, txt, cls="info"):
        self.logs.append((txt, cls))

    def t(self, key, **kw):
        return key


def installer_os_release(build):
    s = Session()
    with mock.patch.object(installer_locale, "build_id", lambda: build):
        installer_locale.write_os_release(s)
    ((path, content),) = s.written
    assert path == "etc/os-release"
    return content


class HookFiles(unittest.TestCase):
    def setUp(self):
        self.hooks = {k: parse_hook(p.read_text(encoding="utf-8")) for k, p in HOOKS.items()}

    def test_both_fire_on_install_and_upgrade_of_filesystem_only(self):
        for kind, hook in self.hooks.items():
            with self.subTest(hook=kind):
                self.assertEqual(sorted(values(hook, "Trigger", "Operation")), ["Install", "Upgrade"])
                self.assertEqual(values(hook, "Trigger", "Type"), ["Package"])
                self.assertEqual(values(hook, "Trigger", "Target"), ["filesystem"])

    def test_one_runs_before_the_transaction_and_the_other_after(self):
        self.assertEqual(values(self.hooks["save"], "Action", "When"), ["PreTransaction"])
        self.assertEqual(values(self.hooks["restore"], "Action", "When"), ["PostTransaction"])

    def test_neither_can_abort_the_transaction(self):
        for kind, hook in self.hooks.items():
            with self.subTest(hook=kind):
                self.assertEqual(values(hook, "Action", "AbortOnFail"), [], "un fallo aquí nunca debe impedir actualizar")

    def test_exec_is_an_absolute_sh_script_over_the_two_fixed_paths_with_absolute_tools(self):
        for kind, hook in self.hooks.items():
            with self.subTest(hook=kind):
                (exec_line,) = values(hook, "Action", "Exec")
                argv = shlex.split(exec_line)
                self.assertEqual(argv[:2], ["/usr/bin/sh", "-c"])
                self.assertEqual(len(argv), 3)
                script = argv[2]
                self.assertIn(LIVE, script)
                self.assertIn(SAVED, script)
                for tool in ("/usr/bin/grep", "/usr/bin/install"):
                    self.assertIn(tool, script)
        self.assertIn("/usr/bin/rm -f " + SAVED, shlex.split(values(self.hooks["restore"], "Action", "Exec")[0])[2])


class HookBehaviour(unittest.TestCase):
    """Corre el script REAL de cada hook con las dos rutas fijas cambiadas por las de un directorio temporal."""

    def setUp(self):
        for tool in ("/usr/bin/sh", "/usr/bin/grep", "/usr/bin/install", "/usr/bin/rm"):
            if not os.access(tool, os.X_OK):
                self.skipTest(f"no hay {tool}")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.live = Path(self.tmp.name) / "os-release"
        self.saved = Path(self.tmp.name) / "os-release.saved"

    def run_hook(self, kind):
        hook = parse_hook(HOOKS[kind].read_text(encoding="utf-8"))
        (exec_line,) = values(hook, "Action", "Exec")
        script = shlex.split(exec_line)[2].replace(LIVE, str(self.live)).replace(SAVED, str(self.saved))
        res = subprocess.run(["/usr/bin/sh", "-c", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stderr, "", "sin ruido en la salida de pacman")
        return res

    def pacman_replaces_the_file(self):
        self.live.write_text(ARCH_STOCK, encoding="utf-8")

    def test_save_then_restore_brings_back_the_exact_file_after_pacman_replaced_it(self):
        avalos = installer_os_release(BUILD)
        self.live.write_text(avalos, encoding="utf-8")
        self.run_hook("save")
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), avalos)
        self.assertFalse(self.saved.exists(), "la copia se borra al restaurar")

    def test_the_build_id_survives_and_so_does_the_file_without_a_stamp(self):
        for build, linea in ((BUILD, f"BUILD_ID={BUILD}\n"), (None, "BUILD_ID=rolling\n")):
            with self.subTest(build=build):
                avalos = installer_os_release(build)
                self.assertIn(linea, avalos)
                self.live.write_text(avalos, encoding="utf-8")
                self.run_hook("save")
                self.pacman_replaces_the_file()
                self.run_hook("restore")
                self.assertEqual(self.live.read_text(encoding="utf-8"), avalos)

    def test_a_hand_edited_avalos_file_comes_back_as_it_was(self):
        editado = installer_os_release(BUILD) + "# retocado a mano\nVARIANT=\"test\"\n"
        self.live.write_text(editado, encoding="utf-8")
        self.run_hook("save")
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), editado)

    def test_what_the_installer_writes_has_the_exact_line_the_hooks_look_for(self):
        for build in (BUILD, None):
            self.assertIn("\nID=avalos\n", "\n" + installer_os_release(build),
                          "si el instalador cambia esa línea (comillas, etc.), los hooks dejan de proteger el archivo")

    def test_the_saved_copy_is_world_readable_but_not_writable_by_others(self):
        self.live.write_text(installer_os_release(BUILD), encoding="utf-8")
        self.run_hook("save")
        self.assertEqual(stat.S_IMODE(self.saved.stat().st_mode), 0o644)
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.assertEqual(stat.S_IMODE(self.live.stat().st_mode), 0o644)

    def test_nothing_is_saved_when_the_current_file_is_not_avalos(self):
        self.pacman_replaces_the_file()
        self.run_hook("save")
        self.assertFalse(self.saved.exists())

    def test_only_an_exact_ID_line_counts_as_avalos(self):
        for contenido in ('ID_LIKE=avalos\nID=arch\n', "ID=avalos-fork\n", "XID=avalos\n", 'ID="avalos"\n', "# ID=avalos\n"):
            with self.subTest(contenido=contenido):
                self.live.write_text(contenido, encoding="utf-8")
                self.run_hook("save")
                self.assertFalse(self.saved.exists())

    def test_a_missing_live_file_is_not_an_error(self):
        self.run_hook("save")
        self.assertFalse(self.saved.exists())

    def test_restore_without_a_saved_copy_does_nothing(self):
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), ARCH_STOCK)
        self.assertFalse(self.saved.exists())

    def test_restore_ignores_and_removes_a_saved_copy_that_is_not_avalos(self):
        self.saved.write_text(ARCH_STOCK.replace("rolling", "viejo"), encoding="utf-8")
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), ARCH_STOCK)
        self.assertFalse(self.saved.exists())

    def test_restore_is_idempotent(self):
        avalos = installer_os_release(BUILD)
        self.live.write_text(avalos, encoding="utf-8")
        self.run_hook("save")
        self.pacman_replaces_the_file()
        self.run_hook("restore")
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), avalos)

    def test_a_leftover_avalos_copy_from_an_aborted_transaction_repairs_an_arch_file(self):
        avalos = installer_os_release(BUILD)
        self.saved.write_text(avalos, encoding="utf-8")
        self.pacman_replaces_the_file()
        self.run_hook("save")      # el archivo actual es de Arch: no pisa la copia buena
        self.run_hook("restore")
        self.assertEqual(self.live.read_text(encoding="utf-8"), avalos)

    def test_a_second_save_replaces_the_previous_copy(self):
        self.saved.write_text(installer_os_release("2026.01.01-viejo"), encoding="utf-8")
        nuevo = installer_os_release(BUILD)
        self.live.write_text(nuevo, encoding="utf-8")
        self.run_hook("save")
        self.assertEqual(self.saved.read_text(encoding="utf-8"), nuevo)


class DocsAndConfigs(unittest.TestCase):
    def test_the_manual_install_guide_ships_these_exact_files(self):
        guide = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
        for kind, path in HOOKS.items():
            with self.subTest(hook=kind):
                marker = f"cat > /etc/pacman.d/hooks/{path.name} << 'EOF'\n"
                self.assertEqual(guide.count(marker), 1)
                block = guide.split(marker, 1)[1].split("\nEOF\n", 1)[0] + "\n"
                self.assertEqual(block, path.read_text(encoding="utf-8"),
                                 f"docs/INSTALL.md y configs/pacman/{path.name} se desincronizaron")


class InstallerWiring(unittest.TestCase):
    def test_the_pair_is_the_two_files_in_configs_and_lands_where_pacman_reads_hooks(self):
        self.assertEqual(installer_locale.OS_RELEASE_HOOKS, (
            ("pacman/avalos-os-release-save.hook", "etc/pacman.d/hooks/avalos-os-release-save.hook"),
            ("pacman/avalos-os-release-restore.hook", "etc/pacman.d/hooks/avalos-os-release-restore.hook"),
        ))
        for cfg, _ in installer_locale.OS_RELEASE_HOOKS:
            self.assertTrue((ROOT / "configs" / cfg).is_file(), cfg)

    def test_both_hooks_are_written_into_the_target(self):
        textos = {cfg: (ROOT / "configs" / cfg).read_text(encoding="utf-8") for cfg, _ in installer_locale.OS_RELEASE_HOOKS}
        s = Session()
        with mock.patch.object(installer_locale, "read_config", side_effect=lambda name: textos[name]):
            installer_locale.write_os_release_hooks(s)
        self.assertEqual(s.written, [(target, textos[cfg]) for cfg, target in installer_locale.OS_RELEASE_HOOKS])
        self.assertEqual(s.logs, [])

    def test_a_live_missing_one_hook_warns_but_still_writes_the_other(self):
        s = Session()
        with mock.patch.object(installer_locale, "read_config",
                               side_effect=lambda name: None if name.endswith("save.hook") else "x\n"):
            installer_locale.write_os_release_hooks(s)
        self.assertEqual([p for p, _ in s.written], ["etc/pacman.d/hooks/avalos-os-release-restore.hook"], "sin fallback embebido")
        self.assertEqual(s.logs, [("log-os-release-hook-missing", "warn")])

    def test_configure_locale_installs_the_hooks(self):
        self.assertIn("write_os_release_hooks(session)", inspect.getsource(installer_locale.configure_locale))

    def test_the_warning_exists_in_the_four_languages_and_names_the_hook(self):
        import translations
        for lang in ("en", "es", "zh", "ja"):
            with self.subTest(lang=lang):
                self.assertIn("{hook}", translations.TRANSLATIONS[lang]["log-os-release-hook-missing"])


class SyncAndManifest(unittest.TestCase):
    def test_the_sync_ships_both_hooks_to_where_pacman_reads_them(self):
        entries = {src: (dest, mode) for src, dest, mode in helper_sync_entries()}
        for path in HOOKS.values():
            dest = f"/etc/pacman.d/hooks/{path.name}"
            self.assertEqual(entries[f"configs/pacman/{path.name}"], (dest, 0o644))
        for cfg, target in installer_locale.OS_RELEASE_HOOKS:
            self.assertEqual("/" + target, f"/etc/pacman.d/hooks/{Path(cfg).name}", "instalador y sync apuntan al mismo archivo")

    def test_both_hooks_are_in_the_routes_of_the_sync_manifest(self):
        rutas = load_script(MANIFEST_GENERATOR, "gen_sync_manifest_os_release_test").RUTAS
        for path in HOOKS.values():
            self.assertIn(f"configs/pacman/{path.name}", rutas)


if __name__ == "__main__":
    unittest.main()
