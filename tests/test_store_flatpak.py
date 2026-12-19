"""«Flatpak no está instalado» se arregla desde la tienda (dic 2026).

En un AvalOS sin Flatpak (el doctor lo marca SKIP) instalar una app de Flathub fallaba con «Flatpak is not installed»
y un botón Reintentar que fallaba igual. Ahora:

  1. el catálogo trae una entrada «flatpak» (paquete de pacman, categoría utils), así que se instala como cualquier
     otra app y el helper con privilegios la acepta: ese helper solo instala lo que está en el catálogo;
  2. el evento «finish» de ese fallo lleva needs="flatpak" y la tarjeta cambia Reintentar por «Instalar Flatpak»;
     al terminar bien reintenta la app sola (esa parte de la página la prueban tests/js/store_ui.js y
     tests/test_store_ui.py con jsdom).

Aquí: el catálogo, el backend y su encaje con el log y el aviso de fallo del 0034.
Correr: python3 -m unittest tests.test_store_flatpak -v
"""
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "scripts" / "avalos-store"
HELPER = ROOT / "scripts" / "avalos-store-helper"
CATALOG_FILE = ROOT / "configs" / "avalos-store-catalog.json"
FLATPAK_APP = {"id": "duckstation", "name": "DuckStation", "source": "flatpak", "package": "org.duckstation.DuckStation"}


def load(path, name, **stubs):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        loader.exec_module(module)
    return module


class Catalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
        cls.entry = next(a for a in cls.catalog if a["id"] == "flatpak")
        cls.helper = load(HELPER, "avalos_store_helper_flatpak_under_test")

    def test_ids_are_unique(self):
        ids = [a["id"] for a in self.catalog]
        self.assertEqual(len(ids), len(set(ids)))

    def test_it_is_a_pacman_utility_for_the_flatpak_package(self):
        e = self.entry
        self.assertEqual((e["source"], e["package"], e["category"], e["exec"]), ("pacman", "flatpak", "utils", "flatpak"))

    def test_the_privileged_helper_accepts_its_id_and_package(self):
        self.assertTrue(self.helper._APP_ID_RE.fullmatch(self.entry["id"]))
        self.assertTrue(self.helper._PKG_RE.fullmatch(self.entry["package"]))

    def test_it_is_described_in_english_and_spanish_and_warns_about_logging_back_in(self):
        for field in ("short_desc", "long_desc"):
            for lang in ("en", "es"):
                self.assertTrue(self.entry[field][lang].strip(), (field, lang))
        self.assertIn("log out and back in", self.entry["long_desc"]["en"])
        self.assertIn("cierra sesión y vuelve a entrar", self.entry["long_desc"]["es"])

    def test_there_are_flatpak_apps_that_depend_on_it(self):
        self.assertTrue([a for a in self.catalog if a["source"] == "flatpak"])


class Backend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = load(STORE, "avalos_store_flatpak_under_test", webview=types.ModuleType("webview"))

    def setUp(self):
        manager = warnings.catch_warnings()
        manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        warnings.simplefilter("ignore", ResourceWarning)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def api(self, **kw):
        api = self.store.StoreAPI(**kw)
        api.window = mock.Mock()
        return api

    def packet(self, api):
        js = api.window.evaluate_js.call_args[0][0]
        return json.loads(js[js.index("(") + 1:js.rindex(")")])

    def test_without_the_flatpak_binary_the_failure_asks_for_flatpak(self):
        api = self.api()
        with mock.patch.object(self.store.shutil, "which", return_value=None), mock.patch.object(api, "_finish") as finish:
            api._do_install(FLATPAK_APP)
        finish.assert_called_once_with("duckstation", "install", False, self.store.T["err_noflatpak"], needs="flatpak")

    def test_other_flatpak_failures_do_not_ask_for_it(self):
        api = self.api()
        real_popen = subprocess.Popen
        with mock.patch.object(self.store.shutil, "which", return_value="/usr/bin/flatpak"), \
             mock.patch.object(api, "_ensure_flathub"), \
             mock.patch.object(self.store.subprocess, "Popen",
                               side_effect=lambda cmd, **kw: real_popen(["sh", "-c", "echo 'error: no such ref'; exit 1"], **kw)), \
             mock.patch.object(api, "_finish") as finish:
            api._do_install(FLATPAK_APP)
        (call,) = finish.call_args_list
        self.assertFalse(call.args[2])
        self.assertNotIn("needs", call.kwargs, "con Flatpak instalado, Reintentar sí sirve")

    def test_the_finish_event_carries_needs_and_defaults_to_empty(self):
        api = self.api()
        api._finish("duckstation", "install", False, "m", needs="flatpak")
        self.assertEqual(self.packet(api)["needs"], "flatpak")
        api._finish("duckstation", "install", False, "m")
        self.assertEqual(self.packet(api)["needs"], "")

    def test_the_flatpak_entry_installs_through_the_normal_pacman_path(self):
        entry = next(a for a in json.loads(CATALOG_FILE.read_text(encoding="utf-8")) if a["id"] == "flatpak")
        self.assertEqual(self.store.privileged_pacman_cmd("install", entry, helper=sys.executable),
                         ["pkexec", sys.executable, "install", "flatpak"], "con el helper: se le pasa el id, nunca el paquete")
        self.assertEqual(self.store.privileged_pacman_cmd("install", entry, helper="/no/existe"),
                         ["pkexec", "/usr/bin/pacman", "-S", "--noconfirm", "--needed", "--", "flatpak"])

    def test_the_missing_flatpak_failure_is_logged_and_notified_like_any_other(self):
        calls = []
        log = self.store.StoreLog(Path(self.tmp.name) / "store.log")
        api = self.api(log_file=log, notify_failures=True)
        with mock.patch.object(self.store.shutil, "which", return_value=None), \
             mock.patch.object(self.store, "app_by_id", lambda i: {"id": i, "name": "DuckStation"}), \
             mock.patch.object(self.store.subprocess, "run",
                               lambda cmd, **kw: calls.append(list(cmd)) or types.SimpleNamespace(returncode=0, stderr="")):
            api._do_install(FLATPAK_APP)
        self.assertEqual(self.packet(api)["needs"], "flatpak")
        self.assertTrue(calls[0][-1].endswith("\n" + self.store.T["err_noflatpak"]))
        text = log.path.read_text(encoding="utf-8")
        self.assertIn("install: FAILED — " + self.store.T["err_noflatpak"], text)


if __name__ == "__main__":
    unittest.main()
