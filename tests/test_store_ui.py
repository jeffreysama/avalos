"""Front-end de avalos-store (la página que dibuja pywebview).

Dos niveles, igual que el Centro de control y el Game Center: comprobación de sintaxis del JavaScript donde
haya `node` (los runners de GitHub lo traen) y una prueba de humo con jsdom si está disponible: un fallo de
instalación tiene que verse en la tarjeta (motivo, Reintentar, Ver log) en los cuatro idiomas.
En local:  cd /tmp && npm install jsdom && NODE_PATH=/tmp/node_modules python3 -m unittest tests.test_store_ui
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "scripts" / "avalos-store"
NODE = shutil.which("node")
UI_TEST = ROOT / "tests" / "js" / "store_ui.js"
LANGS = ("en", "es", "zh", "ja")


def load_store():
    loader = importlib.machinery.SourceFileLoader("avalos_store_ui_under_test", str(STORE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"webview": types.ModuleType("webview")}):
        loader.exec_module(module)
    return module


STORE_MODULE = load_store()


def render(lang):
    return (STORE_MODULE._build_html()
            .replace("LANG_PLACEHOLDER", lang)
            .replace("TITLE_PLACEHOLDER", STORE_MODULE.STRINGS[lang]["title"].split("— ", 1)[-1]))


def jsdom_available():
    if not NODE:
        return False
    return subprocess.run([NODE, "-e", "require.resolve('jsdom')"], capture_output=True, env=os.environ).returncode == 0


def catalog_app(app_id):
    # El catálogo real del repo (en una instalación lo deja la sync junto a la Store; aquí CATALOG sale vacío).
    catalog = json.loads((ROOT / "configs" / "avalos-store-catalog.json").read_text(encoding="utf-8"))
    return next(a for a in catalog if a["id"] == app_id)


@unittest.skipUnless(NODE, "falta node")
class JavaScriptSyntax(unittest.TestCase):
    def test_the_page_script_parses_in_every_language(self):
        for lang in LANGS:
            script = re.search(r"<script>(.*)</script>", render(lang), re.S).group(1)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "page.js"
                path.write_text(script, encoding="utf-8")
                res = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"{lang}: {res.stderr}")


class Strings(unittest.TestCase):
    NEW = ("status_failed_install", "status_failed_uninstall", "btn_retry", "btn_view_log",
           "btn_install_flatpak", "status_installing_flatpak", "err_flatpak_install")

    def test_the_page_only_uses_strings_that_exist_in_every_language(self):
        used = set(re.findall(r"\bT\.([a-z_]+)\b", render("en")))
        for lang in LANGS:
            missing = sorted(k for k in used if k not in STORE_MODULE.STRINGS[lang])
            self.assertEqual(missing, [], f"{lang}: la página usa T.<clave> que no existen")

    def test_the_new_strings_exist_and_are_translated(self):
        for key in self.NEW:
            values = {lang: STORE_MODULE.STRINGS[lang][key] for lang in LANGS}
            self.assertTrue(all(values.values()), key)
            self.assertEqual(len(set(values.values())), 4, f"{key}: algún idioma quedó sin traducir {values}")


@unittest.skipUnless(jsdom_available(), "falta jsdom (npm install jsdom; NODE_PATH)")
class Smoke(unittest.TestCase):
    def test_a_failed_install_is_visible_on_the_card_in_every_language(self):
        for lang in LANGS:
            with self.subTest(lang=lang), tempfile.TemporaryDirectory() as tmp:
                page = Path(tmp) / f"page-{lang}.html"
                page.write_text(render(lang), encoding="utf-8")
                data = Path(tmp) / "data.json"
                data.write_text(json.dumps({"strings": STORE_MODULE.STRINGS[lang],
                                            "apps": [catalog_app("steam"), catalog_app("lutris"),
                                                     catalog_app("duckstation"), catalog_app("flatpak")]}), encoding="utf-8")
                res = subprocess.run([NODE, str(UI_TEST), str(page), str(data), lang],
                                     capture_output=True, text=True, timeout=180)
                self.assertEqual(res.returncode, 0, f"{lang}:\n{res.stdout[-1500:]}\n{res.stderr[-500:]}")
                self.assertIn("TODO OK", res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
