"""Las pruebas de interfaz (jsdom) no pueden saltarse EN SILENCIO en el CI.

Las tres pruebas de página (Store, Game Center, Centro de control) llevan `skipUnless(jsdom_available())`,
que está bien en una máquina cualquiera, pero en el CI jsdom no estaba instalado: se saltaban siempre, y la
del Centro de control llevó semanas rota (esperaba 15 tarjetas; desde el parche de idioma hay 16) sin que
ningún job se pusiera rojo. Ahora el workflow instala jsdom y estas pruebas vigilan que siga siendo así:

  - el workflow tiene el paso de jsdom, con versión exacta, sin scripts de instalación y con NODE_PATH
    exportado para el paso de pruebas (esto corre en cualquier máquina);
  - dentro de GitHub Actions, jsdom TIENE que poder cargarse (si el paso se rompe, falla en vez de saltarse).
"""
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "validate-configs.yml"


class WorkflowInstallsJsdom(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text(encoding="utf-8")
        match = re.search(r"- name: Instalar jsdom.*?\n(?=\s*(?:#.*\n\s*)*- name: )", self.text, re.S)
        self.assertIsNotNone(match, "falta el paso «Instalar jsdom» en validate-configs.yml")
        self.step = match.group(0)

    def test_the_version_is_exact_and_scripts_are_off(self):
        self.assertRegex(self.step, r"jsdom@\d+\.\d+\.\d+\b")
        self.assertIn("--ignore-scripts", self.step)

    def test_node_path_is_exported_for_the_test_step(self):
        self.assertIn('NODE_PATH=$RUNNER_TEMP/ui-tests/node_modules" >> "$GITHUB_ENV"', self.step)
        self.assertIn("--prefix \"$RUNNER_TEMP/ui-tests\"", self.step)

    def test_it_runs_before_the_tests_that_need_it(self):
        self.assertLess(self.text.index("Instalar jsdom"), self.text.index("unittest discover"))


@unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") == "true", "solo en GitHub Actions")
class JsdomIsAvailableInCI(unittest.TestCase):
    def test_jsdom_resolves_so_the_ui_tests_do_not_skip(self):
        node = shutil.which("node")
        self.assertTrue(node, "no hay node en el runner")
        res = subprocess.run([node, "-e", "require.resolve('jsdom')"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, "jsdom no se carga en el CI: las pruebas de interfaz se saltarían\n" + res.stderr)


if __name__ == "__main__":
    unittest.main()
