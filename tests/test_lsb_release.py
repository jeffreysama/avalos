"""/etc/lsb-release con la identidad AvalOS SIN romper Steam (reporte de un tester, dic 2026).

El síntoma: instalar Steam desde la Store no hacía nada visible. La causa, con pacman a mano:

    error: failed to commit transaction (conflicting files)
    lsb-release: /etc/lsb-release exists in filesystem

Steam depende del paquete `lsb-release`, que trae /etc/lsb-release. El instalador escribía ese archivo (la
identidad AvalOS) SIN que el paquete estuviera instalado, o sea sin dueño, y pacman nunca pisa un archivo
que no es suyo: aborta la transacción entera.

El arreglo tiene cuatro piezas, y este archivo vigila que sigan juntas:
  1. el paquete lsb-release va en la lista base del instalador (el archivo nace con dueño);
  2. un hook de pacman (configs/pacman/avalos-lsb-release.hook) vuelve a poner la identidad AvalOS cada vez
     que el paquete se instala o se actualiza (el paquete trae el archivo de Arch) — patrón de EndeavourOS;
  3. para instalaciones ya hechas, el helper de la Store y `apply-system` pasan UN `--overwrite etc/lsb-release`
     fijo (ni globs ni nada que venga de fuera) y `sync-system-files` lleva el hook a /etc/pacman.d/hooks;
  4. el contenido que escribe el instalador y el que deja el hook son EXACTAMENTE el mismo.

Se comprobó además a mano con un pacman 6.0.2 real sobre un root de prueba (conflicto reproducido; con el
overwrite instala; el hook corre en PostTransaction; tras actualizar el paquete la identidad vuelve; el
hook es idempotente). Aquí quedan las partes que no necesitan root ni pacman. Correr:
python3 -m unittest tests.test_lsb_release -v
"""
import ast
import importlib.machinery
import importlib.util
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from avalos_installer.system import locale as installer_locale  # noqa: E402
from avalos_installer.system import pacstrap  # noqa: E402

HOOK = ROOT / "configs" / "pacman" / "avalos-lsb-release.hook"
UPDATE_HELPER = ROOT / "scripts" / "avalos-update-helper"
# El archivo que trae el paquete lsb-release de Arch 2.0.r* (3 líneas, con comillas, SIN LSB_VERSION). Un primer
# borrador de este test usó la forma vieja del archivo (con LSB_VERSION=1.4) y pasaba sin ser la real; lo
# delató el `cat` de un AvalOS de verdad tras correr el hook.
ARCH_STOCK = 'DISTRIB_ID="Arch"\nDISTRIB_RELEASE="rolling"\nDISTRIB_DESCRIPTION="Arch Linux"\n'
# Forma antigua del mismo archivo (EndeavourOS la veía así): el hook también tiene que dejarla bien.
ARCH_STOCK_OLD = 'LSB_VERSION=1.4\nDISTRIB_ID=Arch\nDISTRIB_RELEASE=rolling\nDISTRIB_DESCRIPTION="Arch Linux"\n'
HOOK_DEST = "/etc/pacman.d/hooks/avalos-lsb-release.hook"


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


def load_update_helper():
    loader = importlib.machinery.SourceFileLoader("avalos_update_helper_lsb_test", str(UPDATE_HELPER))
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


class HookFile(unittest.TestCase):
    def setUp(self):
        self.text = HOOK.read_text(encoding="utf-8")
        self.hook = parse_hook(self.text)

    def test_it_fires_on_install_and_upgrade_of_lsb_release_only(self):
        self.assertEqual(sorted(values(self.hook, "Trigger", "Operation")), ["Install", "Upgrade"])
        self.assertEqual(values(self.hook, "Trigger", "Type"), ["Package"])
        self.assertEqual(values(self.hook, "Trigger", "Target"), ["lsb-release"])

    def test_it_runs_after_the_transaction_and_cannot_abort_it(self):
        self.assertEqual(values(self.hook, "Action", "When"), ["PostTransaction"])
        self.assertEqual(values(self.hook, "Action", "AbortOnFail"), [], "AbortOnFail solo existe en PreTransaction")

    def test_exec_is_an_absolute_sed_on_the_one_file(self):
        (exec_line,) = values(self.hook, "Action", "Exec")
        argv = shlex.split(exec_line)
        self.assertEqual(argv[0], "/usr/bin/sed")
        self.assertEqual(argv[-1], "/etc/lsb-release")
        self.assertIn("-i", argv)

    def _run_hook_on(self, content):
        """Corre el Exec REAL del hook (con rutas del temporal) sobre `content`; devuelve lo que queda."""
        sed = shutil.which("sed")
        if not sed:
            self.skipTest("no hay sed")
        (exec_line,) = values(self.hook, "Action", "Exec")
        argv = shlex.split(exec_line)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "lsb-release"
            target.write_text(content, encoding="utf-8")
            argv[0], argv[-1] = sed, str(target)
            res = subprocess.run(argv, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            return target.read_text(encoding="utf-8")

    def test_it_turns_the_arch_file_into_exactly_what_the_installer_writes(self):
        self.assertEqual(self._run_hook_on(ARCH_STOCK), installer_locale.LSB_RELEASE_CONTENT)

    def test_what_a_real_install_showed_after_the_hook_ran(self):
        self.assertEqual(self._run_hook_on(ARCH_STOCK),
                         'DISTRIB_ID=AvalOS\nDISTRIB_RELEASE="rolling"\nDISTRIB_CODENAME=avalos\nDISTRIB_DESCRIPTION="AvalOS"\n')

    def test_the_old_shape_of_the_arch_file_still_ends_up_with_the_identity(self):
        out = self._run_hook_on(ARCH_STOCK_OLD)
        for line in ("DISTRIB_ID=AvalOS", "DISTRIB_CODENAME=avalos", 'DISTRIB_DESCRIPTION="AvalOS"', "LSB_VERSION=1.4"):
            self.assertIn(line + "\n", out)
        self.assertEqual(out.count("DISTRIB_CODENAME"), 1)

    def test_it_is_idempotent(self):
        once = self._run_hook_on(ARCH_STOCK)
        self.assertEqual(self._run_hook_on(once), once)
        self.assertEqual(once.count("DISTRIB_CODENAME"), 1, "sin líneas duplicadas al correrlo dos veces")

    def test_it_leaves_unknown_fields_alone(self):
        out = self._run_hook_on(ARCH_STOCK + "DISTRIB_EXTRA=1\n")
        self.assertIn("DISTRIB_EXTRA=1\n", out)
        self.assertIn("DISTRIB_ID=AvalOS\n", out)

    def test_the_manual_install_guide_ships_this_exact_file(self):
        guide = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
        marker = "cat > /etc/pacman.d/hooks/avalos-lsb-release.hook << 'EOF'\n"
        self.assertEqual(guide.count(marker), 1)
        block = guide.split(marker, 1)[1].split("\nEOF\n", 1)[0] + "\n"
        self.assertEqual(block, self.text, "docs/INSTALL.md y configs/pacman/avalos-lsb-release.hook se desincronizaron")
        self.assertIn("lsb-release \\\n  btrfs-progs", guide, "la guía manual también instala el paquete")


class InstallerWiring(unittest.TestCase):
    class Session:
        def __init__(self):
            self.written, self.logs = [], []

        def write_file(self, path, content):
            self.written.append((path, content))

        def log(self, txt, cls="info"):
            self.logs.append((txt, cls))

        def t(self, key, **kw):
            return key

    def test_the_package_is_in_the_base_set_so_the_file_has_an_owner(self):
        self.assertIn("lsb-release", pacstrap.BASE_PKGS)

    def test_identity_and_hook_are_written_into_the_target(self):
        s = self.Session()
        with mock.patch.object(installer_locale, "read_config", return_value=HOOK.read_text(encoding="utf-8")) as rc:
            installer_locale.write_lsb_identity(s)
        rc.assert_called_once_with("pacman/avalos-lsb-release.hook")
        self.assertEqual(s.written, [("etc/lsb-release", installer_locale.LSB_RELEASE_CONTENT),
                                     ("etc/pacman.d/hooks/avalos-lsb-release.hook", HOOK.read_text(encoding="utf-8"))])
        self.assertEqual(s.logs, [])

    def test_a_live_without_the_hook_warns_but_still_writes_the_identity(self):
        s = self.Session()
        with mock.patch.object(installer_locale, "read_config", return_value=None):
            installer_locale.write_lsb_identity(s)
        self.assertEqual([p for p, _ in s.written], ["etc/lsb-release"], "sin fallback embebido del hook")
        self.assertEqual(s.logs, [("log-lsb-hook-missing", "warn")])

    def test_the_hook_lives_where_the_installer_reads_configs_from(self):
        self.assertTrue((ROOT / "configs" / installer_locale.LSB_HOOK_CONFIG).is_file())

    def test_the_warning_exists_in_the_four_languages(self):
        import translations
        for lang in ("en", "es", "zh", "ja"):
            with self.subTest(lang=lang):
                self.assertIn("pacman/avalos-lsb-release.hook", translations.TRANSLATIONS[lang]["log-lsb-hook-missing"])


class SyncAndHelpers(unittest.TestCase):
    def test_the_sync_ships_the_hook_to_where_pacman_reads_it(self):
        entries = {src: (dest, mode) for src, dest, mode in helper_sync_entries()}
        self.assertEqual(entries["configs/pacman/avalos-lsb-release.hook"], (HOOK_DEST, 0o644))
        self.assertEqual("/" + installer_locale.LSB_HOOK_TARGET, HOOK_DEST, "instalador y sync apuntan al mismo archivo")

    def _apply_system_cmd(self, hold_kernel):
        helper = load_update_helper()
        captured = []
        with mock.patch.object(helper, "_require_root_via_pkexec"), \
             mock.patch.object(helper, "_out"), \
             mock.patch.object(helper, "_instalado_kernel_actual", return_value="eevdf"), \
             mock.patch.object(helper, "_stream", side_effect=lambda cmd, **kw: captured.append(cmd) or 0):
            helper.cmd_apply_system(SimpleNamespace(hold_kernel=hold_kernel))
        (cmd,) = captured
        return cmd

    def test_apply_system_overwrites_only_the_fixed_lsb_release_path(self):
        cmd = self._apply_system_cmd(hold_kernel=False)
        self.assertEqual(cmd, ["pacman", "-Syu", "--noconfirm", "--overwrite", "etc/lsb-release"])

    def test_holding_the_kernel_keeps_the_single_overwrite(self):
        cmd = self._apply_system_cmd(hold_kernel=True)
        self.assertEqual(cmd.count("--overwrite"), 1)
        self.assertEqual(cmd[cmd.index("--overwrite") + 1], "etc/lsb-release")
        self.assertIn("--ignore", cmd)


if __name__ == "__main__":
    unittest.main()
