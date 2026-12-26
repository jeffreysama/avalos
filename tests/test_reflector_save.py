"""reflector.timer renueva de verdad la lista de mirrors y no pierde el mirror de respaldo.

Lo que se vio en un AvalOS real (dic 2026): reflector.service no pasa ninguna opción en la línea de comandos, las lee
todas de /etc/xdg/reflector/reflector.conf, y el instalador dejaba ese archivo sin `--save`. El temporizador corría
cada semana, imprimía la lista y /etc/pacman.d/mirrorlist no cambiaba. Con `--save` aparece el segundo problema:
reflector reescribe la lista entera y se pierde el mirror de respaldo (multilib completo) que añade el instalador. Lo
repone un drop-in de reflector.service (configs/systemd/avalos-reflector-fallback.conf). Este archivo vigila que:
  1. el instalador escribe reflector.conf con --save sobre la misma lista que toca el drop-in, y deja el drop-in;
  2. el drop-in corre después de reflector, añade el respaldo una sola vez y deja $repo y $arch tal cual;
  3. `sync-system-files` lo lleva a las instalaciones ya hechas y entra al manifiesto;
  4. la guía manual escribe exactamente lo mismo.

Se comprobó además a mano, con el filtro de llamadas al sistema de reflector.service (@system-service sin @resources
ni @privileged) y `sh` = bash, que el comando termina bien: ese filtro mata con SIGSYS a quien pida algo prohibido.
Aquí quedan las partes que no necesitan root ni systemd. Correr: python3 -m unittest tests.test_reflector_save -v
"""
import ast
import importlib.machinery
import importlib.util
import inspect
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import translations  # noqa: E402
from avalos_installer.core.config import MIRROR_COUNTRIES  # noqa: E402
from avalos_installer.desktop import hyprland as installer_hypr  # noqa: E402

DROPIN = ROOT / "configs" / "systemd" / "avalos-reflector-fallback.conf"
DROPIN_SRC = "configs/systemd/avalos-reflector-fallback.conf"
DROPIN_DEST = "/etc/systemd/system/reflector.service.d/avalos-fallback.conf"
MIRRORLIST = "/etc/pacman.d/mirrorlist"
RESPALDO = "Server = https://mirror.rackspace.com/archlinux/$repo/os/$arch"
LANGS = ("en", "es", "zh", "ja")


def load_script(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def conf_tokens(text):
    """Los argumentos que reflector saca de su .conf: cada línea con shlex, # comenta."""
    return [t for line in text.splitlines() for t in shlex.split(line, comments=True)]


def service_section(text):
    """[(clave, valor)] del drop-in; falla si trae otra sección."""
    out, sections = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            sections.append(line)
            continue
        key, _, value = line.partition("=")
        out.append((key, value))
    assert sections == ["[Service]"], sections
    return out


def exec_start_post():
    (value,) = [v for k, v in service_section(DROPIN.read_text(encoding="utf-8")) if k == "ExecStartPost"]
    return value


class Session:
    """Lo mínimo de InstallSession que usa write_reflector_config."""

    def __init__(self):
        self.written, self.logs = [], []

    def write_file(self, path, content):
        self.written.append((path, content))

    def log(self, txt, cls="info"):
        self.logs.append((txt, cls))

    def t(self, key, **kw):
        return key


class InstallerConf(unittest.TestCase):
    def test_the_options_are_the_previous_ones_plus_save_over_the_mirrorlist(self):
        self.assertEqual(conf_tokens(installer_hypr.reflector_conf_text()), [
            "--save", MIRRORLIST, "--country", MIRROR_COUNTRIES,
            "--latest", "10", "--sort", "rate", "--protocol", "https"])
        self.assertTrue(installer_hypr.reflector_conf_text().endswith("\n"))

    def test_the_doctor_accepts_what_the_installer_writes_and_rejects_what_it_used_to_write(self):
        doctor = load_script(ROOT / "scripts" / "avalos-doctor", "avalos_doctor_reflector")
        with tempfile.TemporaryDirectory() as d:
            conf = Path(d) / "xdg" / "reflector" / "reflector.conf"
            conf.parent.mkdir(parents=True)
            with mock.patch.object(doctor, "ETC", Path(d)):
                conf.write_text(installer_hypr.reflector_conf_text(), encoding="utf-8")
                self.assertIs(doctor._reflector_saves(), True)
                conf.write_text(f"--country {MIRROR_COUNTRIES}\n--latest 10\n--sort rate\n--protocol https\n",
                                encoding="utf-8")
                self.assertIs(doctor._reflector_saves(), False)


class InstallerWiring(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name)
        self.session = Session()

    def write(self, read_config):
        # read_config va sustituido siempre: en un AvalOS real existe /usr/share/avalos/configs
        with (mock.patch.object(installer_hypr, "MOUNT_ROOT", self.target),
              mock.patch.object(installer_hypr, "read_config", side_effect=read_config)):
            installer_hypr.write_reflector_config(self.session)
        return (self.target / "etc" / "xdg" / "reflector" / "reflector.conf").read_text(encoding="utf-8")

    def test_it_writes_the_conf_and_the_drop_in_from_configs(self):
        asked = []

        def read_config(name):
            asked.append(name)
            return (ROOT / "configs" / name).read_text(encoding="utf-8")

        self.assertEqual(self.write(read_config), installer_hypr.reflector_conf_text())
        self.assertEqual(asked, ["systemd/avalos-reflector-fallback.conf"])
        self.assertEqual(self.session.written, [(DROPIN_DEST.lstrip("/"), DROPIN.read_text(encoding="utf-8"))])
        self.assertEqual(self.session.logs, [])

    def test_a_live_without_the_drop_in_warns_and_still_writes_the_conf(self):
        self.assertEqual(self.write(lambda name: None), installer_hypr.reflector_conf_text())
        self.assertEqual(self.session.written, [], "sin fallback embebido")
        self.assertEqual(self.session.logs, [("log-reflector-fallback-missing", "warn")])

    def test_the_desktop_step_calls_it_and_still_enables_the_timer(self):
        src = inspect.getsource(installer_hypr.configure_hyprland)
        self.assertIn("write_reflector_config(session)", src)
        self.assertIn('["systemctl", "enable", "reflector.timer"]', src)

    def test_the_warning_exists_in_the_four_languages_and_names_the_file(self):
        for lang in LANGS:
            with self.subTest(lang=lang):
                self.assertIn("systemd/avalos-reflector-fallback.conf",
                              translations.TRANSLATIONS[lang]["log-reflector-fallback-missing"])


class DropInFile(unittest.TestCase):
    def test_it_only_adds_to_the_service_and_runs_after_reflector_finished(self):
        keys = [k for k, _v in service_section(DROPIN.read_text(encoding="utf-8"))]
        # ni ExecStart ni opciones de aislamiento: el drop-in no relaja nada del servicio de Arch
        self.assertEqual(keys, ["Type", "ExecStartPost"])
        self.assertIn(("Type", "oneshot"), service_section(DROPIN.read_text(encoding="utf-8")))

    def test_the_command_line_is_safe_for_systemd(self):
        value = exec_start_post()
        self.assertEqual(shlex.split(value)[:2], ["/usr/bin/sh", "-c"])
        self.assertEqual(len(shlex.split(value)), 3)
        self.assertNotIn("%", value, "% es un especificador de systemd")
        self.assertNotIn("\\", value)
        self.assertIsNone(re.search(r"(?<!\$)\$(?!\$)", value), "un $ suelto lo sustituye systemd")


class DropInBehaviour(unittest.TestCase):
    """Corre el comando REAL del drop-in, con `$$` → `$` como hace systemd y la lista en un directorio temporal."""

    def setUp(self):
        sh, grep = shutil.which("sh"), shutil.which("grep")
        if not sh or not grep:
            self.skipTest("no hay sh o grep")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sh = sh
        self.bin = Path(tmp.name) / "bin"
        self.bin.mkdir()
        os.symlink(grep, self.bin / "grep")
        self.list = Path(tmp.name) / "mirrorlist"

    def run_drop_in(self):
        script = shlex.split(exec_start_post())[2]
        self.assertIn(MIRRORLIST, script)
        script = script.replace("$$", "$").replace(MIRRORLIST, str(self.list))
        res = subprocess.run([self.sh, "-c", script], capture_output=True, text=True,
                             env={"PATH": str(self.bin), "LC_ALL": "C.UTF-8"})
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, "", ""), "un fallo marcaría el servicio")
        return self.list.read_text(encoding="utf-8")

    def reflector_rewrites(self, text="# Reflector\n\nServer = https://rapido.invalid/$repo/os/$arch\n"):
        self.list.write_text(text, encoding="utf-8")
        return text

    def test_the_fallback_goes_at_the_end_with_literal_pacman_variables(self):
        before = self.reflector_rewrites()
        after = self.run_drop_in()
        self.assertTrue(after.startswith(before), "lo que escribió reflector no se toca")
        self.assertEqual(after.splitlines()[-1], RESPALDO)
        self.assertEqual(after.count("mirror.rackspace.com"), 1)

    def test_a_second_run_adds_nothing(self):
        self.reflector_rewrites()
        first = self.run_drop_in()
        self.assertEqual(self.run_drop_in(), first)

    def test_it_comes_back_after_the_next_rewrite(self):
        self.reflector_rewrites()
        self.run_drop_in()
        self.reflector_rewrites()
        self.assertEqual(self.run_drop_in().splitlines()[-1], RESPALDO)

    def test_a_list_that_already_has_rackspace_is_left_alone(self):
        before = self.reflector_rewrites("Server = https://mirror.rackspace.com/archlinux/$repo/os/$arch\n"
                                         "Server = https://otro.invalid/$repo/os/$arch\n")
        self.assertEqual(self.run_drop_in(), before)

    def test_a_list_without_a_final_newline_does_not_glue_the_lines(self):
        self.reflector_rewrites("Server = https://rapido.invalid/$repo/os/$arch")
        lines = self.run_drop_in().splitlines()
        self.assertEqual(lines[0], "Server = https://rapido.invalid/$repo/os/$arch")
        self.assertEqual(lines[-1], RESPALDO)

    def test_it_is_the_same_mirror_the_installer_appends(self):
        mirrors = (ROOT / "scripts" / "avalos_installer" / "network" / "mirrors.py").read_text(encoding="utf-8")
        self.assertEqual(mirrors.count(f'"{RESPALDO}\\n"'), 2, "las dos ramas de mirrors.py")


class SyncManifestAndGuide(unittest.TestCase):
    def test_the_sync_takes_it_to_the_same_path_as_the_installer(self):
        tree = ast.parse((ROOT / "scripts" / "avalos-update-helper").read_text(encoding="utf-8"))
        (manifest,) = [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                       and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "manifest"
                       and isinstance(n.value, ast.List)]
        entries = {src: (dest, mode) for src, dest, mode in (tuple(e.value for e in t.elts) for t in manifest.elts)}
        self.assertEqual(entries[DROPIN_SRC], (DROPIN_DEST, 0o644))
        self.assertEqual("/" + installer_hypr.REFLECTOR_DROPIN_TARGET, DROPIN_DEST)
        self.assertEqual("configs/" + installer_hypr.REFLECTOR_DROPIN_CONFIG, DROPIN_SRC)
        generator = load_script(ROOT / "scripts" / "gen-sync-manifest.py", "gen_sync_manifest_reflector")
        self.assertIn(DROPIN_SRC, generator.RUTAS)

    def heredoc(self, target):
        guide = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
        marker = f"cat > {target} << 'EOF'\n"
        self.assertEqual(guide.count(marker), 1, target)
        head, rest = guide.split(marker, 1)
        return head, rest.split("\nEOF\n", 1)[0] + "\n"

    def test_the_manual_guide_writes_the_same_two_files(self):
        _head, conf = self.heredoc("/etc/xdg/reflector/reflector.conf")
        self.assertEqual(conf, installer_hypr.reflector_conf_text())
        head, dropin = self.heredoc(DROPIN_DEST)
        self.assertEqual(dropin, DROPIN.read_text(encoding="utf-8"))
        self.assertIn(f"mkdir -p {Path(DROPIN_DEST).parent}\n", head)


if __name__ == "__main__":
    unittest.main(verbosity=2)
