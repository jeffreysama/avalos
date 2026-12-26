"""Chequeos del Doctor que habrían detectado los fallos de la primera instalación real:
sin agente de polkit corriendo, pkexec falla y ni la tienda ni Actualizar pueden pedir permisos; y el
remoto de Flathub tiene que estar en la configuración del usuario porque la tienda instala con --user."""
import importlib.machinery
import importlib.util
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
LANGS = ("en", "es", "zh", "ja")


def load_doctor():
    loader = importlib.machinery.SourceFileLoader("avalos_doctor_under_test", str(ROOT / "scripts" / "avalos-doctor"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PolkitAgentCheck(unittest.TestCase):
    def setUp(self):
        self.doc = load_doctor()
        self.proc = Path(tempfile.mkdtemp(prefix="avalos-proc-"))
        self.addCleanup(shutil.rmtree, self.proc, True)
        for p in (mock.patch.object(self.doc, "PROC", self.proc),
                  mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1"})):
            p.start()
            self.addCleanup(p.stop)

    def spawn(self, pid, argv):
        d = self.proc / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")

    def test_hyprpolkitagent_started_by_its_real_path_is_found(self):
        self.spawn(311, ["/usr/lib/hyprpolkitagent/hyprpolkitagent"])
        self.assertEqual(self.doc.chk_polkit_agent(), ("ok", "d-polkit-agent-ok", {"name": "hyprpolkitagent"}, None))

    def test_other_well_known_agents_count(self):
        for argv0 in ("/usr/lib/polkit-gnome/polkit-gnome-authentication-agent-1", "/usr/bin/lxqt-policykit-agent",
                      "/usr/lib/polkit-kde-authentication-agent-1"):
            with self.subTest(agent=argv0):
                shutil.rmtree(self.proc)
                self.proc.mkdir()
                self.spawn(9, [argv0])
                self.assertEqual(self.doc.chk_polkit_agent()[0], "ok")

    def test_no_agent_is_a_warning_with_the_fix_in_the_text(self):
        self.spawn(1, ["/usr/bin/Hyprland"])
        self.spawn(2, ["/usr/bin/waybar"])
        status, key, args, action = self.doc.chk_polkit_agent()
        self.assertEqual((status, key), ("warn", "d-polkit-agent-warn"))
        for lang in LANGS:
            self.assertIn("/usr/lib/hyprpolkitagent/hyprpolkitagent", self.doc.STRINGS[lang]["d-polkit-agent-warn"], lang)

    def test_the_bare_name_that_arch_does_not_ship_is_not_confused_with_a_running_agent(self):
        self.spawn(5, ["hyprpolkitagent-notes.txt"])                 # algo que solo se parece
        self.assertEqual(self.doc.chk_polkit_agent()[0], "warn")

    def test_an_agent_of_another_user_does_not_count(self):
        self.spawn(7, ["/usr/lib/hyprpolkitagent/hyprpolkitagent"])
        with mock.patch.object(self.doc.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(self.doc.chk_polkit_agent()[0], "warn")

    def test_without_a_graphical_session_the_check_is_skipped(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.doc.chk_polkit_agent()[:2], ("skip", "d-polkit-agent-skip"))

    def test_unreadable_proc_does_not_crash(self):
        with mock.patch.object(self.doc, "PROC", self.proc / "no-existe"):
            self.assertEqual(self.doc.chk_polkit_agent()[0], "warn")


class AppsCheck(unittest.TestCase):
    """avalos-settings.desktop usa Icon=preferences-system (un icono del tema), pero el chequeo le exigía un
    avalos-settings.svg que el repo nunca tuvo: aviso falso en cualquier instalación. El SVG propio solo hace falta
    si el .desktop lo pide por su nombre."""

    def setUp(self):
        self.doc = load_doctor()
        base = Path(tempfile.mkdtemp(prefix="avalos-apps-"))
        self.addCleanup(shutil.rmtree, base, True)
        self.bin, self.apps, self.icons = base / "bin", base / "apps", base / "icons"
        for d in (self.bin, self.apps, self.icons):
            d.mkdir()
        for p in (mock.patch.object(self.doc, "BIN_DIR", self.bin), mock.patch.object(self.doc, "APPS_DIR", self.apps),
                  mock.patch.object(self.doc, "ICON_DIR", self.icons)):
            p.start()
            self.addCleanup(p.stop)
        for app in self.doc.AVALOS_APPS:
            (self.bin / app).write_text("#!/bin/sh\n")
            (self.bin / app).chmod(0o755)
        for app in self.doc.NEEDS_DESKTOP:
            self.desktop(app, app)
            (self.icons / f"{app}.svg").write_text("<svg/>")

    def desktop(self, app, icon):
        (self.apps / f"{app}.desktop").write_text(f"[Desktop Entry]\nName={app}\nIcon={icon}\n")

    def test_everything_in_place_is_ok(self):
        self.assertEqual(self.doc.chk_apps()[:2], ("ok", "d-apps-ok"))

    def test_an_app_that_uses_a_theme_icon_needs_no_svg_of_its_own(self):
        self.desktop("avalos-settings", "preferences-system")
        (self.icons / "avalos-settings.svg").unlink()
        self.assertEqual(self.doc.chk_apps()[:2], ("ok", "d-apps-ok"))

    def test_an_app_that_asks_for_its_own_icon_still_needs_the_svg(self):
        (self.icons / "avalos-store.svg").unlink()
        status, key, args, _ = self.doc.chk_apps()
        self.assertEqual((status, key), ("warn", "d-apps-warn"))
        self.assertIn("avalos-store.svg", args["missing"])

    def test_the_shipped_settings_desktop_really_uses_a_theme_icon(self):
        text = (ROOT / "configs" / "avalos-settings.desktop").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^Icon=(?!avalos-settings\s*$)\S+")

    def test_a_missing_desktop_file_is_reported(self):
        (self.apps / "avalos-doctor.desktop").unlink()
        status, _, args, _ = self.doc.chk_apps()
        self.assertEqual(status, "warn")
        self.assertIn("avalos-doctor.desktop", args["missing"])

    def test_a_missing_executable_is_reported(self):
        (self.bin / "avalos-wallpaper").unlink()
        status, _, args, _ = self.doc.chk_apps()
        self.assertEqual(status, "warn")
        self.assertIn("avalos-wallpaper", args["missing"])


class FlathubCheck(unittest.TestCase):
    def setUp(self):
        self.doc = load_doctor()
        self.cmds = []

    def run_with(self, rc, out, flatpak=True):
        def fake_run(cmd, timeout=6):
            self.cmds.append(cmd)
            return rc, out
        with mock.patch.object(self.doc, "_run", fake_run), \
                mock.patch.object(self.doc.shutil, "which", lambda n: "/usr/bin/flatpak" if flatpak else None):
            return self.doc.chk_flathub()

    def test_configured_for_the_user(self):
        self.assertEqual(self.run_with(0, "flathub\n")[:2], ("ok", "d-flathub-ok"))
        self.assertEqual(self.cmds, [["flatpak", "remotes", "--user", "--columns=name"]])

    def test_missing_remote_is_informational_because_the_store_adds_it(self):
        self.assertEqual(self.run_with(0, "")[:2], ("info", "d-flathub-info"))
        self.assertEqual(self.run_with(0, "otro-remoto\n")[:2], ("info", "d-flathub-info"))

    def test_a_remote_whose_name_only_contains_flathub_does_not_count(self):
        self.assertEqual(self.run_with(0, "flathub-beta\n")[0], "info")

    def test_no_flatpak_is_skipped_without_running_anything(self):
        self.assertEqual(self.run_with(0, "", flatpak=False)[:2], ("skip", "d-flathub-skip"))
        self.assertEqual(self.cmds, [])

    def test_a_failing_flatpak_is_reported_as_could_not_check(self):
        status, key, args, _ = self.run_with(1, "")
        self.assertEqual((status, key), ("skip", "d-error"))
        self.assertIn("err", args)


class MirrorsCheck(unittest.TestCase):
    """La lista de mirrors avisa a partir de 60 días (antes eran 120 y el mirrorlist de la instalación, con 109, salía
    OK) y dice si lo que falta es el temporizador de reflector, que es lo habitual en una instalación hecha a mano."""

    def setUp(self):
        self.doc = load_doctor()
        self.etc = Path(tempfile.mkdtemp(prefix="avalos-etc-"))
        self.addCleanup(shutil.rmtree, self.etc, True)
        (self.etc / "pacman.d").mkdir()
        self.calls = []
        patcher = mock.patch.object(self.doc, "ETC", self.etc)
        patcher.start()
        self.addCleanup(patcher.stop)

    def listing(self, days):
        f = self.etc / "pacman.d" / "mirrorlist"
        f.write_text("Server = https://example.invalid/$repo/os/$arch\n", encoding="utf-8")
        t = time.time() - days * 86400 - 3600                 # una hora de margen: int(edad) da exactamente «days»
        os.utime(f, (t, t))

    def timer(self, out, rc=0):
        def fake(cmd, timeout=6):
            self.calls.append(list(cmd))
            return rc, out
        patcher = mock.patch.object(self.doc, "_run", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_recent_list_is_ok_without_asking_systemd(self):
        self.listing(7)
        self.timer("enabled\n")
        self.assertEqual(self.doc.chk_mirrors(), ("ok", "d-mirrors-ok", {"days": 7}, None))
        self.assertEqual(self.calls, [])

    def test_the_limit_is_sixty_days(self):
        self.assertEqual(self.doc.MIRRORS_STALE_DAYS, 60)
        self.timer("enabled\n")
        self.listing(60)
        self.assertEqual(self.doc.chk_mirrors()[:2], ("ok", "d-mirrors-ok"))
        self.listing(61)
        self.assertEqual(self.doc.chk_mirrors()[:2], ("warn", "d-mirrors-warn"))

    def test_the_list_a_hand_made_install_keeps_for_months_now_warns(self):
        self.listing(109)
        self.timer("disabled\n")
        self.assertEqual(self.doc.chk_mirrors(), ("warn", "d-mirrors-notimer", {"days": 109}, None))

    def test_a_stale_list_with_the_timer_off_or_missing_says_how_to_turn_it_on(self):
        self.listing(200)
        for out, rc in (("disabled\n", 1), ("masked\n", 1), ("static\n", 0), ("", 1)):
            with self.subTest(state=out.strip() or "not installed"):
                self.timer(out, rc)
                self.assertEqual(self.doc.chk_mirrors()[:2], ("warn", "d-mirrors-notimer"))
        self.assertEqual(self.calls[-1], ["systemctl", "is-enabled", "reflector.timer"])

    def test_a_stale_list_with_the_timer_on_points_at_the_service(self):
        self.listing(200)
        self.timer("enabled\n")
        self.assertEqual(self.doc.chk_mirrors(), ("warn", "d-mirrors-warn", {"days": 200}, None))

    def test_a_missing_list_is_a_failure(self):
        self.timer("enabled\n")
        self.assertEqual(self.doc.chk_mirrors(), ("fail", "d-mirrors-missing", {}, None))

    def conf(self, text):
        d = self.etc / "xdg" / "reflector"
        d.mkdir(parents=True, exist_ok=True)
        (d / "reflector.conf").write_text(text, encoding="utf-8")

    def test_a_stale_list_with_the_timer_on_and_no_save_says_why(self):
        self.listing(100)
        self.timer("enabled\n")
        for text in ("", "--country SV,US\n--latest 10\n--sort rate\n", "# --save /etc/pacman.d/mirrorlist\n",
                     "  #--save /etc/pacman.d/mirrorlist\n--protocol https  # --save\n", "--save-nada /x\n"):
            with self.subTest(conf=text):
                self.conf(text)
                self.assertEqual(self.doc.chk_mirrors(), ("warn", "d-mirrors-nosave", {"days": 100}, None))

    def test_any_form_of_save_points_at_the_service_instead(self):
        self.listing(100)
        self.timer("enabled\n")
        for text in ("--save /etc/pacman.d/mirrorlist\n", "--save=/etc/pacman.d/mirrorlist\n",
                     "--latest 10\n--save\n/etc/pacman.d/mirrorlist\n", "--latest 10 --save /etc/pacman.d/mirrorlist\n",
                     "--country 'sin cerrar\n--save /etc/pacman.d/mirrorlist\n"):
            with self.subTest(conf=text):
                self.conf(text)
                self.assertEqual(self.doc.chk_mirrors()[:2], ("warn", "d-mirrors-warn"))

    def test_a_conf_that_cannot_be_read_is_not_blamed_on_save(self):
        self.listing(100)
        self.timer("enabled\n")
        (self.etc / "xdg" / "reflector" / "reflector.conf").mkdir(parents=True)     # leerlo da OSError
        self.assertEqual(self.doc.chk_mirrors()[:2], ("warn", "d-mirrors-warn"))

    def test_the_timer_being_off_comes_first_and_a_recent_list_needs_nothing(self):
        self.conf("--latest 10\n")
        self.listing(100)
        self.timer("disabled\n")
        self.assertEqual(self.doc.chk_mirrors()[:2], ("warn", "d-mirrors-notimer"))
        self.listing(3)
        self.timer("enabled\n")
        self.assertEqual(self.doc.chk_mirrors()[:2], ("ok", "d-mirrors-ok"))

    def test_the_nosave_text_carries_the_line_to_add_and_the_command(self):
        for lang in LANGS:
            text = self.doc.STRINGS[lang]["d-mirrors-nosave"]
            with self.subTest(lang=lang):
                for needle in ("reflector.timer", "/etc/xdg/reflector/reflector.conf",
                               "--save /etc/pacman.d/mirrorlist", "sudo systemctl start reflector.service"):
                    self.assertIn(needle, text)

    def test_the_texts_exist_in_every_language_with_the_same_placeholders(self):
        for lang in LANGS:
            table = self.doc.STRINGS[lang]
            for key in ("d-mirrors-ok", "d-mirrors-warn", "d-mirrors-notimer", "d-mirrors-nosave"):
                with self.subTest(lang=lang, key=key):
                    self.assertEqual(set(re.findall(r"\{(\w+)\}", table[key])), {"days"})
                    text = table[key].format(days=109)
                    self.assertNotRegex(text, r"[{}]")
                    self.assertIn("109", text)

    def test_the_warnings_name_reflector_and_the_notimer_one_carries_both_commands(self):
        for lang in LANGS:
            table = self.doc.STRINGS[lang]
            with self.subTest(lang=lang):
                self.assertIn("reflector.timer", table["d-mirrors-warn"])
                self.assertIn("systemctl status reflector.service", table["d-mirrors-warn"])
                self.assertIn("sudo systemctl enable --now reflector.timer", table["d-mirrors-notimer"])
                self.assertIn("sudo systemctl start reflector.service", table["d-mirrors-notimer"])


class Registration(unittest.TestCase):
    def setUp(self):
        self.doc = load_doctor()

    def test_new_checks_are_registered_in_their_groups(self):
        table = {cid: (group, fn.__name__, net) for cid, group, fn, net in self.doc.CHECKS}
        self.assertEqual(table["polkit-agent"], ("system", "chk_polkit_agent", False))
        self.assertEqual(table["flathub"], ("packages", "chk_flathub", False))
        self.assertEqual(len(table), len(self.doc.CHECKS))           # sin ids repetidos

    def test_every_check_has_a_title_in_every_language(self):
        for cid, *_ in self.doc.CHECKS:
            for lang in LANGS:
                self.assertIn(f"t-{cid}", self.doc.STRINGS[lang], f"{lang}: falta t-{cid}")

    def test_every_text_key_the_new_checks_can_return_exists_in_every_language(self):
        keys = {"d-polkit-agent-ok", "d-polkit-agent-warn", "d-polkit-agent-skip",
                "d-flathub-ok", "d-flathub-info", "d-flathub-skip", "d-error"}
        for lang in LANGS:
            for key in keys:
                self.assertTrue(self.doc.STRINGS[lang].get(key), f"{lang}: falta {key}")

    def test_placeholders_match_english(self):
        en = self.doc.STRINGS["en"]
        for key in (k for k in en if k.startswith(("d-polkit-agent", "d-flathub"))):
            want = set(re.findall(r"\{(\w+)\}", en[key]))
            for lang in LANGS:
                self.assertEqual(set(re.findall(r"\{(\w+)\}", self.doc.STRINGS[lang][key])), want, f"{lang}:{key}")

    def test_the_engine_runs_the_new_checks_and_renders_them(self):
        """Ida y vuelta por el motor real: cada chequeo nuevo sale en el informe en los 4 idiomas."""
        for lang in LANGS:
            with self.subTest(lang=lang):
                doc = load_doctor()
                with mock.patch.object(doc, "LANG", lang), mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "w"}), \
                        mock.patch.object(doc, "PROC", Path(tempfile.mkdtemp())), \
                        mock.patch.object(doc, "_run", lambda cmd, timeout=6: (0, "")), \
                        mock.patch.object(doc.shutil, "which", lambda n: "/usr/bin/x"):
                    for cid in ("polkit-agent", "flathub"):
                        fn = next(f for i, _g, f, _n in doc.CHECKS if i == cid)
                        status, key, args, _ = fn()
                        text = doc.STRINGS[lang][key].format(**args)
                        self.assertTrue(text.strip())
                        self.assertNotRegex(text, r"[{}]")


if __name__ == "__main__":
    unittest.main(verbosity=2)
