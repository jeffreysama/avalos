"""La tienda deja un log en disco y avisa con una notificación cuando algo falla (dic 2026).

Tras el parche que mostró el motivo del fallo en la tarjeta (tests/test_store_failures.py) quedaban dos huecos: el log
del modal vive en memoria y la tarjeta solo se ve con la ventana abierta y a la vista. Ahora:

  1. ~/.local/state/avalos/store.log (o $XDG_STATE_HOME/avalos): una línea por evento con fecha, nivel y app,
     permisos 0600 (carpetas nuevas 0700), rotación a store.log.1 al llegar a 512 KiB, sin secuencias ANSI ni barras de
     progreso (solo el último redibujado de cada \\r) y a prueba de errores de disco y de hilos;
  2. un aviso de escritorio (notify-send, urgencia critical = el rojo del tema de mako) cuando una instalación o una
     desinstalación falla, con el motivo que ya muestra la tarjeta, escapado y detrás de «--».

Los dos efectos los enciende solo main(): StoreAPI() a secas —las pruebas— no escribe en el log real ni lanza avisos.
Aquí todo ocurre en carpetas temporales y con subprocess.run falso. Correr: python3 -m unittest tests.test_store_log -v
"""
import importlib.machinery
import importlib.util
import inspect
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "scripts" / "avalos-store"

CONFLICT_SCRIPT = ("printf '%s\\n' 'resolving dependencies...' "
                   "'error: failed to commit transaction (conflicting files)' "
                   "'lsb-release: /etc/lsb-release exists in filesystem' "
                   "'Errors occurred, no packages were upgraded.'; exit 1")
LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d (INFO |WARN |ERROR) (\S+): (.*)$")


def load_store():
    loader = importlib.machinery.SourceFileLoader("avalos_store_log_under_test", str(STORE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"webview": types.ModuleType("webview")}):
        loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = load_store()

    def setUp(self):
        manager = warnings.catch_warnings()      # _stream no cierra proc.stdout: en pruebas solo es ruido
        manager.__enter__()
        self.addCleanup(manager.__exit__, None, None, None)
        warnings.simplefilter("ignore", ResourceWarning)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "state" / "avalos" / "store.log"

    def lines(self, path=None):
        return Path(path or self.path).read_text(encoding="utf-8").splitlines()


class LogLines(Base):
    def test_a_progress_bar_keeps_only_its_last_redraw(self):
        text = "(1/1) installing x [#       ]  10%\r(1/1) installing x [####    ]  55%\r(1/1) installing x [########] 100%"
        self.assertEqual(self.store._log_lines(text), ["(1/1) installing x [########] 100%"])

    def test_carriage_returns_at_the_end_do_not_lose_the_line(self):
        self.assertEqual(self.store._log_lines("hola\r"), ["hola"])
        self.assertEqual(self.store._log_lines("hola\r\nchau"), ["hola", "chau"])

    def test_ansi_sequences_and_control_characters_are_removed(self):
        self.assertEqual(self.store._log_lines("\x1b[1;31merror:\x1b[0m algo\x07\x00"), ["error: algo"])
        self.assertEqual(self.store._log_lines("\x1b]0;título\x07ok"), ["ok"])
        self.assertEqual(self.store._log_lines("a\x1b[Kb\x1b[2Jc"), ["abc"])

    def test_blank_lines_are_dropped_and_multiline_messages_are_split(self):
        self.assertEqual(self.store._log_lines("a\n\n  \nb"), ["a", "b"])
        self.assertEqual(self.store._log_lines(""), [])
        self.assertEqual(self.store._log_lines("\r\r"), [])

    def test_long_lines_are_clipped_with_an_ellipsis(self):
        (out,) = self.store._log_lines("x" * 600)
        self.assertEqual(len(out), self.store.STORE_LOG_LINE_MAX)
        self.assertTrue(out.endswith("…"))

    def test_tabs_survive(self):
        self.assertEqual(self.store._log_lines("a\tb"), ["a\tb"])


class StateDir(Base):
    def test_defaults_to_dot_local_state(self):
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(Path, "home", return_value=self.root):
            os.environ.pop("XDG_STATE_HOME", None)
            self.assertEqual(self.store.store_state_dir(), self.root / ".local" / "state" / "avalos")
            self.assertEqual(self.store.StoreLog().path, self.root / ".local" / "state" / "avalos" / "store.log")

    def test_an_absolute_xdg_state_home_is_honoured(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "estado")}):
            self.assertEqual(self.store.store_state_dir(), self.root / "estado" / "avalos")

    def test_a_relative_xdg_state_home_is_ignored_as_the_spec_says(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "relativa/ruta"}), \
             mock.patch.object(Path, "home", return_value=self.root):
            self.assertEqual(self.store.store_state_dir(), self.root / ".local" / "state" / "avalos")

    def test_the_default_limit_is_512_kib(self):
        self.assertEqual(self.store.STORE_LOG_LIMIT, 512 * 1024)
        self.assertEqual(self.store.StoreLog(self.path).limit, 512 * 1024)


class StoreLogFile(Base):
    def log(self, **kw):
        return self.store.StoreLog(self.path, **kw)

    def test_a_line_has_timestamp_level_app_and_text(self):
        log = self.log()
        log.write("steam", "hola", "warn")
        log.write("steam", "mal", "error")
        log.write("x", "bien")
        parsed = [LINE.match(ln) for ln in self.lines()]
        self.assertTrue(all(parsed), self.lines())
        self.assertEqual([m.groups() for m in parsed],
                         [("WARN ", "steam", "hola"), ("ERROR", "steam", "mal"), ("INFO ", "x", "bien")])

    def test_it_appends_instead_of_overwriting(self):
        self.log().write("a", "uno")
        self.log().write("a", "dos")
        self.assertEqual([LINE.match(ln).group(3) for ln in self.lines()], ["uno", "dos"])

    def test_the_file_and_every_new_folder_are_private(self):
        self.log().write("a", "x")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        for folder in (self.path.parent, self.path.parent.parent):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700, folder)

    def test_an_existing_file_with_loose_permissions_is_tightened(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("viejo\n", encoding="utf-8")
        self.path.chmod(0o644)
        self.log().write("a", "x")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(self.lines()[0], "viejo")

    def test_the_log_rotates_at_the_limit_keeping_one_old_file(self):
        log = self.log(limit=400)
        for n in range(60):
            log.write("a", f"linea numero {n:03d} con algo de relleno para pesar")
        names = sorted(p.name for p in self.path.parent.iterdir())
        self.assertEqual(names, ["store.log", "store.log.1"], "solo el actual y un .1: el anterior se descarta")
        old = self.path.with_name("store.log.1")
        self.assertGreaterEqual(old.stat().st_size, 400)
        self.assertLess(self.path.stat().st_size, 400 + 200)
        self.assertEqual(stat.S_IMODE(old.stat().st_mode), 0o600)
        self.assertIn("059", self.lines()[-1], "lo más nuevo queda en el archivo actual")
        self.assertNotIn("linea numero 000", self.path.read_text(encoding="utf-8") + old.read_text(encoding="utf-8"),
                         "tras varias rotaciones lo más viejo se pierde")

    def test_a_symlinked_log_is_not_followed(self):
        target = self.root / "ajeno.txt"
        target.write_text("intacto\n", encoding="utf-8")
        self.path.parent.mkdir(parents=True)
        self.path.symlink_to(target)
        self.log().write("a", "no debe llegar al destino")
        self.assertEqual(target.read_text(encoding="utf-8"), "intacto\n")

    def test_disk_errors_are_swallowed(self):
        blocker = self.root / "archivo"
        blocker.write_text("soy un archivo, no una carpeta", encoding="utf-8")
        self.store.StoreLog(blocker / "avalos" / "store.log").write("a", "x")       # no debe lanzar
        self.store.StoreLog(self.root / "no-existe" / ".." / ".." / "x").write("a", "x")

    def test_text_that_cannot_be_encoded_is_replaced_not_raised(self):
        self.log().write("a", "a\udcffb")
        self.assertIn(b"a?b", self.path.read_bytes())

    def test_empty_messages_write_nothing(self):
        self.log().write("a", "\r\n \x1b[K")
        self.assertFalse(self.path.exists())

    def test_threads_do_not_interleave_lines(self):
        log = self.log()

        def worker(i):
            for n in range(40):
                log.write(f"app{i}", f"hilo {i} mensaje {n}")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        got = sorted(LINE.match(ln).group(2, 3) for ln in self.lines())          # LINE.match falla si hay una línea rota
        self.assertEqual(got, sorted((f"app{i}", f"hilo {i} mensaje {n}") for i in range(8) for n in range(40)))


class WiringBase(Base):
    def api(self, **kw):
        api = self.store.StoreAPI(**kw)
        api.window = mock.Mock()
        return api

    def fake_run(self, returncode=0, stderr="", raises=None):
        calls = []

        def run(cmd, **kw):
            calls.append(list(cmd))
            if raises:
                raise raises
            return types.SimpleNamespace(returncode=returncode, stdout="", stderr=stderr)

        patcher = mock.patch.object(self.store.subprocess, "run", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        names = mock.patch.object(self.store, "app_by_id", lambda i: {"id": i, "name": "Steam"} if i == "steam" else None)
        names.start()
        self.addCleanup(names.stop)
        return calls


class DiskLogWiring(WiringBase):
    def test_log_events_go_to_the_page_and_to_the_disk_log(self):
        api = self.api(log_file=self.store.StoreLog(self.path))
        api._log("steam", "Steam: starting install…")
        self.assertEqual([LINE.match(ln).group(2, 3) for ln in self.lines()], [("steam", "Steam: starting install…")])
        self.assertIn("avalosStore.onBackendEvent", api.window.evaluate_js.call_args[0][0])

    def test_by_default_nothing_is_written_and_nothing_is_notified(self):
        calls = self.fake_run()
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "estado")}):
            api = self.api()
            api._log("steam", "hola")
            api._finish("steam", "install", False, "m", reason="r")
        self.assertEqual(calls, [])
        self.assertFalse((self.root / "estado").exists())

    def test_a_good_finish_is_logged_and_does_not_notify(self):
        calls = self.fake_run()
        api = self.api(log_file=self.store.StoreLog(self.path), notify_failures=True)
        api._finish("steam", "install", True, "Steam installed")
        api._finish("steam", "install", True, "x", external=True)
        self.assertEqual([LINE.match(ln).group(1, 3) for ln in self.lines()],
                         [("INFO ", "install: ok"), ("INFO ", "install: ok (en la terminal)")])
        self.assertEqual(calls, [])

    def test_a_failed_finish_is_logged_as_an_error_with_its_reason(self):
        self.fake_run()
        api = self.api(log_file=self.store.StoreLog(self.path))
        api._finish("steam", "install", False, self.store.T["err_install"], reason="target not found: steam")
        (line,) = self.lines()
        self.assertEqual(LINE.match(line).group(1, 3), ("ERROR", "install: FAILED — target not found: steam"))

    def test_without_a_reason_the_specific_message_is_logged_but_not_the_generic_one(self):
        api = self.api(log_file=self.store.StoreLog(self.path))
        api._finish("x", "install", False, "pkexec is not available")
        api._finish("x", "uninstall", False, self.store.T["err_uninstall"])
        self.assertEqual([LINE.match(ln).group(3) for ln in self.lines()],
                         ["install: FAILED — pkexec is not available", "uninstall: FAILED"])

    def test_main_switches_both_on(self):
        self.assertIn("StoreAPI(log_file=StoreLog(), notify_failures=True)", inspect.getsource(self.store.main))

    def test_the_flags_default_to_off_even_without_running_init(self):
        api = self.store.StoreAPI.__new__(self.store.StoreAPI)         # así lo construyen otras pruebas
        self.assertIsNone(api.log_file)
        self.assertFalse(api.notify_failures)
        api._persist("a", "x")                                           # sin log_file no hace nada y no falla


class FailureNotification(WiringBase):
    def finish_failed(self, calls_kw=None, **kw):
        calls = self.fake_run(**(calls_kw or {}))
        api = self.api(log_file=self.store.StoreLog(self.path), notify_failures=True)
        args = dict(app_id="steam", action="install", message=self.store.T["err_install"],
                    reason="failed to commit transaction (conflicting files) — lsb-release: /etc/lsb-release exists in filesystem")
        args.update(kw)
        api._finish(args["app_id"], args["action"], False, args["message"], reason=args["reason"])
        return calls, api

    def test_the_command_is_critical_for_15_seconds_with_options_before_the_double_dash(self):
        calls, _ = self.finish_failed()
        ((cmd,),) = [(c,) for c in calls]
        head = self.store.T["notify_failed_install"].format(name="Steam")
        self.assertEqual(cmd[:7], ["notify-send", "-u", "critical", "-t", "15000", "-i", "dialog-error"])
        self.assertEqual(cmd[7], "--")
        self.assertEqual(cmd[8], "AvalOS Store")
        self.assertEqual(cmd[9], head + "\nfailed to commit transaction (conflicting files) — "
                                         "lsb-release: /etc/lsb-release exists in filesystem")
        self.assertEqual(len(cmd), 10)

    def test_the_body_is_escaped_and_a_leading_dash_cannot_become_an_option(self):
        calls, _ = self.finish_failed(reason="-u low <b>negrita</b> & <a href=x>")
        (cmd,) = calls
        self.assertLess(cmd.index("--"), cmd.index("AvalOS Store"), "todo lo de fuera va después del «--»")
        body = cmd[-1]
        self.assertNotIn("<", body)
        self.assertIn("-u low &lt;b&gt;negrita&lt;/b&gt; &amp; &lt;a href=x&gt;", body)

    def test_a_specific_message_stands_in_for_a_missing_reason_but_the_generic_one_does_not(self):
        calls, _ = self.finish_failed(reason="", message="pkexec is not available")
        self.assertTrue(calls[0][-1].endswith("\npkexec is not available"))
        calls, _ = self.finish_failed(reason="", message=self.store.T["err_install"])
        self.assertEqual(calls[0][-1], self.store.T["notify_failed_install"].format(name="Steam"))

    def test_a_removal_has_its_own_wording(self):
        calls, _ = self.finish_failed(action="uninstall", message=self.store.T["err_uninstall"], reason="target not found: steam")
        self.assertEqual(calls[0][-1], self.store.T["notify_failed_uninstall"].format(name="Steam") + "\ntarget not found: steam")

    def test_an_app_missing_from_the_catalog_is_named_by_its_id(self):
        calls, _ = self.finish_failed(app_id="rara", reason="")
        self.assertEqual(calls[0][-1], self.store.T["notify_failed_install"].format(name="rara"))

    def test_a_missing_notify_send_is_logged_and_never_raised(self):
        _, _ = self.finish_failed(calls_kw={"raises": FileNotFoundError("notify-send")})
        texts = [LINE.match(ln).group(1, 3) for ln in self.lines()]
        self.assertIn(("WARN ", "notify-send: notify-send"), texts)
        self.assertEqual(texts[0][0], "ERROR", "el fallo de la instalación queda anotado antes que el del aviso")

    def test_a_timeout_is_logged_and_never_raised(self):
        self.finish_failed(calls_kw={"raises": subprocess.TimeoutExpired("notify-send", 5)})
        self.assertTrue(any("WARN " in ln and "notify-send" in ln for ln in self.lines()))

    def test_a_notify_send_that_exits_with_an_error_is_logged(self):
        self.finish_failed(calls_kw={"returncode": 1, "stderr": "Could not connect: Connection refused\n"})
        self.assertTrue(any(ln.endswith("notify-send rc=1: Could not connect: Connection refused") for ln in self.lines()))

    def test_the_page_still_gets_its_finish_event_first(self):
        _, api = self.finish_failed()
        self.assertIn('"event": "finish"', api.window.evaluate_js.call_args[0][0])

    def test_the_wording_exists_in_the_four_languages(self):
        self.assertEqual(sorted(self.store.STRINGS), ["en", "es", "ja", "zh"])
        for lang, table in self.store.STRINGS.items():
            for key in ("notify_failed_install", "notify_failed_uninstall"):
                with self.subTest(lang=lang, key=key):
                    self.assertIn("{name}", table[key])
                    self.assertEqual(table[key].format(name="Steam").count("Steam"), 1)


class RealFlows(WiringBase):
    """_do_install / _do_uninstall con un proceso de mentira y el _finish y el log de verdad."""

    PACMAN_APP = {"id": "steam", "name": "Steam", "source": "pacman", "package": "steam"}

    def run_flow(self, method, app, script):
        api = self.api(log_file=self.store.StoreLog(self.path))
        real_popen = subprocess.Popen
        with mock.patch.object(self.store.shutil, "which", side_effect=lambda n: "/usr/bin/" + n), \
             mock.patch.object(self.store.subprocess, "Popen",
                               side_effect=lambda cmd, **kw: real_popen(["sh", "-c", script], **kw)):
            getattr(api, method)(app)
        return [LINE.match(ln).groups() for ln in self.lines()]

    def test_a_failed_install_leaves_start_output_and_failure_in_the_log(self):
        rows = self.run_flow("_do_install", self.PACMAN_APP, CONFLICT_SCRIPT)
        texts = [r[2] for r in rows]
        self.assertIn("start install source=pacman package=steam", texts)
        self.assertIn("error: failed to commit transaction (conflicting files)", texts)
        self.assertEqual(rows[-1], ("ERROR", "steam", "install: FAILED — failed to commit transaction (conflicting files)"
                                                      " — lsb-release: /etc/lsb-release exists in filesystem"))

    def test_a_good_install_ends_with_ok(self):
        rows = self.run_flow("_do_install", self.PACMAN_APP, "echo todo bien")
        self.assertEqual([r[2] for r in rows][-2:], ["todo bien", "install: ok"])

    def test_a_removal_is_logged_like_an_install(self):
        rows = self.run_flow("_do_uninstall", self.PACMAN_APP, "echo 'error: target not found: steam'; exit 1")
        self.assertIn("start uninstall source=pacman package=steam", [r[2] for r in rows])
        self.assertEqual(rows[-1][2], "uninstall: FAILED — target not found: steam")

    def test_every_line_the_stream_delivers_is_logged_in_order(self):
        # _stream lee en modo texto: los \r de una barra de progreso ya llegan como líneas separadas (pacman y flatpak
        # no redibujan barras cuando su salida es una tubería), así que el log refleja lo mismo que ve el modal.
        rows = self.run_flow("_do_install", self.PACMAN_APP, "printf 'uno\\ndos\\r\\ntres\\n'")
        texts = [r[2] for r in rows]
        self.assertEqual(texts[texts.index("uno"):texts.index("uno") + 3], ["uno", "dos", "tres"])

if __name__ == "__main__":
    unittest.main()
