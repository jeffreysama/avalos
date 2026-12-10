"""La Store ya no esconde por qué falla una instalación (dic 2026).

El caso real: instalar Steam abortaba con

    error: failed to commit transaction (conflicting files)
    lsb-release: /etc/lsb-release exists in filesystem

pero la tarjeta solo volvía al botón «Install»: el mensaje de pacman quedaba en el log de la ventana de
detalles y nadie lo veía. Ahora el backend saca el motivo (`failure_reason`) y lo manda en el evento `finish`;
la tarjeta lo muestra (tests/test_store_ui.py prueba esa mitad con jsdom). Aquí: el backend.
Correr:  python3 -m unittest tests.test_store_failures -v
"""
import importlib.machinery
import importlib.util
import subprocess
import sys
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "scripts" / "avalos-store"

CONFLICT = [
    "resolving dependencies...",
    "looking for conflicting packages...",
    "(26/26) checking for file conflicts",
    "error: failed to commit transaction (conflicting files)",
    "lsb-release: /etc/lsb-release exists in filesystem",
    "Errors occurred, no packages were upgraded.",
]


def load_store():
    loader = importlib.machinery.SourceFileLoader("avalos_store_failures_under_test", str(STORE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"webview": types.ModuleType("webview")}):
        loader.exec_module(module)
    return module


class FailureReason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = load_store()

    def reason(self, lines, **kw):
        return self.store.failure_reason(lines, **kw)

    def test_the_real_steam_conflict_names_the_file(self):
        self.assertEqual(self.reason(CONFLICT),
                         "failed to commit transaction (conflicting files) — lsb-release: /etc/lsb-release exists in filesystem")

    def test_a_missing_package_is_one_short_line(self):
        self.assertEqual(self.reason(["error: target not found: nopkg"]), "target not found: nopkg")

    def test_dependency_errors_keep_their_detail_line(self):
        out = ["error: failed to prepare transaction (could not satisfy dependencies)",
               ":: unable to satisfy dependency 'foo' required by bar"]
        self.assertEqual(self.reason(out), "failed to prepare transaction (could not satisfy dependencies) — "
                                           ":: unable to satisfy dependency 'foo' required by bar")

    def test_a_pacman_lock_keeps_the_hint(self):
        out = ["error: failed to init transaction (unable to lock database)",
               "error: could not lock database: File exists",
               "  if you're sure a package manager is not already running, you can remove /var/lib/pacman/db.lck"]
        self.assertIn("could not lock database: File exists", self.reason(out))
        self.assertIn("db.lck", self.reason(out))

    def test_the_last_error_wins_and_warnings_are_not_detail(self):
        out = ["error: first problem", "some line", "error: second problem", "warning: ignored", "error: third"]
        self.assertEqual(self.reason(out), "third")
        self.assertEqual(self.reason(["error: second problem", "warning: ignored"]), "second problem")

    def test_the_helpers_own_message_is_a_reason(self):
        self.assertEqual(self.reason(["avalos-store-helper: la app «x» no está en el catálogo"]),
                         "la app «x» no está en el catálogo")

    def test_flatpak_style_errors_work_too(self):
        self.assertEqual(self.reason(["Installing…", "error: Failed to install org.x.App: No such ref"]),
                         "Failed to install org.x.App: No such ref")

    def test_a_hung_process_is_reported_as_such(self):
        line = "sin salida por 180s — se mató el proceso (colgado)."
        self.assertEqual(self.reason(["Downloading…", line]), line)

    def test_nothing_recognizable_gives_an_empty_reason(self):
        self.assertEqual(self.reason([]), "")
        self.assertEqual(self.reason(["downloading foo", "installing foo", ""]), "")

    def test_a_long_reason_is_clipped_with_an_ellipsis(self):
        out = self.reason(["error: " + "x" * 500], limit=60)
        self.assertEqual(len(out), 60)
        self.assertTrue(out.endswith("…"))


class QuietPipes(unittest.TestCase):
    """_stream no cierra proc.stdout (lo recoge el GC): en los tests solo es ruido de ResourceWarning."""
    __test__ = False

    def setUp(self):
        manager = warnings.catch_warnings()
        manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        warnings.simplefilter("ignore", ResourceWarning)


class StreamTail(QuietPipes):
    __test__ = True

    @classmethod
    def setUpClass(cls):
        cls.store = load_store()

    def run_stream(self, script, **kw):
        api = self.store.StoreAPI()
        proc = subprocess.Popen(["sh", "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        tail = []
        rc = api._stream("steam", proc, tail=tail, **kw)
        return rc, tail

    def test_the_output_is_collected_and_the_exit_code_kept(self):
        rc, tail = self.run_stream("echo uno; echo 'error: dos'; exit 3")
        self.assertEqual(rc, 3)
        self.assertEqual(tail, ["uno", "error: dos"])

    def test_the_tail_is_bounded(self):
        rc, tail = self.run_stream("i=0; while [ $i -lt 200 ]; do echo line$i; i=$((i+1)); done")
        self.assertEqual(rc, 0)
        self.assertEqual(len(tail), 60)
        self.assertEqual(tail[-1], "line199")

    def test_a_hung_process_leaves_its_reason_in_the_tail(self):
        rc, tail = self.run_stream("sleep 30", idle_timeout=0.5)
        self.assertEqual(rc, 124)
        self.assertEqual(self.store.failure_reason(tail), "sin salida por 0.5s — se mató el proceso (colgado).")

    def test_without_a_tail_nothing_changes(self):
        api = self.store.StoreAPI()
        proc = subprocess.Popen(["sh", "-c", "echo hola"], stdout=subprocess.PIPE, text=True)
        self.assertEqual(api._stream("steam", proc), 0)


class FinishEvent(QuietPipes):
    """_do_install / _do_uninstall con un proceso de mentira: qué razón sale en `finish`."""

    __test__ = True

    @classmethod
    def setUpClass(cls):
        cls.store = load_store()

    def run_flow(self, method, app, script):
        api = self.store.StoreAPI()
        real_popen = subprocess.Popen
        with mock.patch.object(self.store.shutil, "which", side_effect=lambda n: "/usr/bin/" + n), \
             mock.patch.object(self.store.subprocess, "Popen",
                               side_effect=lambda cmd, **kw: real_popen(["sh", "-c", script], **kw)), \
             mock.patch.object(api, "_ensure_flathub"), \
             mock.patch.object(api, "_notify") as notify, \
             mock.patch.object(api, "_finish") as finish:
            getattr(api, method)(app)
        return finish, notify

    PACMAN_APP = {"id": "steam", "name": "Steam", "source": "pacman", "package": "steam"}
    FLATPAK_APP = {"id": "x", "name": "X", "source": "flatpak", "package": "org.x.App"}
    CONFLICT_SCRIPT = "printf '%s\\n' " + " ".join("'" + ln + "'" for ln in CONFLICT) + "; exit 1"

    def test_a_failed_pacman_install_carries_the_pacman_reason(self):
        finish, notify = self.run_flow("_do_install", self.PACMAN_APP, self.CONFLICT_SCRIPT)
        finish.assert_called_once_with(
            "steam", "install", False, self.store.T["err_install"],
            reason="failed to commit transaction (conflicting files) — lsb-release: /etc/lsb-release exists in filesystem")
        notify.assert_not_called()

    def test_a_good_install_has_no_reason_and_notifies(self):
        finish, notify = self.run_flow("_do_install", self.PACMAN_APP, "echo todo bien")
        finish.assert_called_once_with("steam", "install", True, self.store.T["done_install"].format(name="Steam"), reason="")
        notify.assert_called_once()

    def test_a_failed_flatpak_install_carries_the_flatpak_reason(self):
        finish, _ = self.run_flow("_do_install", self.FLATPAK_APP, "echo 'error: No remote refs found'; exit 1")
        finish.assert_called_once_with("x", "install", False, self.store.T["err_install"], reason="No remote refs found")

    def test_a_failed_removal_carries_the_reason_too(self):
        finish, _ = self.run_flow("_do_uninstall", self.PACMAN_APP,
                                  "echo 'error: target not found: steam'; exit 1")
        finish.assert_called_once_with("steam", "uninstall", False, self.store.T["err_uninstall"],
                                       reason="target not found: steam")

    def test_a_failure_without_a_recognizable_line_falls_back_to_the_generic_message(self):
        finish, _ = self.run_flow("_do_install", self.PACMAN_APP, "echo nada util; exit 2")
        finish.assert_called_once_with("steam", "install", False, self.store.T["err_install"], reason="")

    def test_the_finish_event_sent_to_the_page_includes_the_reason(self):
        api = self.store.StoreAPI()
        api.window = mock.Mock()
        api._finish("steam", "install", False, "m", reason="porque sí")
        js = api.window.evaluate_js.call_args[0][0]
        self.assertIn('"reason": "porque s\\u00ed"', js)


if __name__ == "__main__":
    unittest.main()
