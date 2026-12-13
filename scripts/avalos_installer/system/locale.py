"""
system/locale.py — configuración regional (timezone, locale, keymap),
identidad del sistema (hostname, os-release, GRUB_DISTRIBUTOR), password
de root, y los hooks de mkinitcpio necesarios para arrancar sobre Btrfs
(+ grub-btrfs-overlayfs si el bootloader es GRUB). Corresponde al paso
"config" de _run_instalacion en skill_instalar_usb.py (líneas 4257-4459).

Dos comentarios originales se dejaron completos porque documentan bugs
sutiles ya resueltos: por qué os-release se escribe ANTES de grub (10_linux
de grub-mkconfig lo lee una sola vez al generar el menú), y por qué
GRUB_DISTRIBUTOR en /etc/default/grub —no os-release— es lo que realmente
controla el título "Arch Linux" que aparecía en el menú de GRUB.

Cambios de forma (no de lógica): `self.X` → `session.X` / `ctx.X`.
`kernel_pkg` (antes `self._kernel_pkg`, fijado durante pacstrap) se recibe
como parámetro — es el valor que ahora devuelve
system.pacstrap.run_pacstrap(). Todos los identificadores → inglés.
"""

from __future__ import annotations

import re

from avalos_installer.core.buildstamp import build_id
from avalos_installer.core.config import MOUNT_ROOT, VCONSOLE_TO_XKB, AVALOS_REPO, read_config
from avalos_installer.core.context import InstallContext
from avalos_installer.core.session import InstallSession

# Identidad AvalOS en /etc/lsb-release. Es EXACTAMENTE lo que deja el hook avalos-lsb-release.hook al
# aplicarlo sobre el archivo REAL de Arch (tests/test_lsb_release.py lo comprueba): si cambias uno, cambia el
# otro. El archivo de Arch ya no trae LSB_VERSION y el release va entre comillas; se confirmó con un `cat`
# en un AvalOS real después de que corriera el hook.
LSB_RELEASE_CONTENT = """\
DISTRIB_ID=AvalOS
DISTRIB_RELEASE="rolling"
DISTRIB_CODENAME=avalos
DISTRIB_DESCRIPTION="AvalOS"
"""
# Hook de pacman (data en configs/, igual que el resto: sale de /usr/share/avalos/configs en la ISO).
LSB_HOOK_CONFIG = "pacman/avalos-lsb-release.hook"
LSB_HOOK_TARGET = "etc/pacman.d/hooks/avalos-lsb-release.hook"


def write_lsb_identity(session: InstallSession) -> None:
    """/etc/lsb-release con la identidad AvalOS + el hook que la conserva.

    /etc/lsb-release lo posee el paquete lsb-release (está en BASE_PKGS): aquí solo se le pone la identidad
    AvalOS. El hook la vuelve a poner cuando el paquete se actualice, porque el paquete trae el archivo de
    Arch y lo pisaría. Sin paquete dueño, instalar Steam fallaba (conflicting files). Sin el hook en el live
    no hay fallback embebido (principio del proyecto): se avisa y el archivo queda con la identidad igual.
    """
    session.write_file("etc/lsb-release", LSB_RELEASE_CONTENT)
    hook = read_config(LSB_HOOK_CONFIG)
    if hook:
        session.write_file(LSB_HOOK_TARGET, hook)
    else:
        session.log(session.t("log-lsb-hook-missing"), "warn")


# Par de hooks de pacman que conserva /usr/lib/os-release (lo posee `filesystem`, que lo pisaría al actualizarse).
# No hay contenido que mantener en sincronía con write_os_release: los hooks guardan el archivo que haya (BUILD_ID
# incluido) y lo devuelven tal cual (tests/test_os_release_hook.py). Data en configs/, igual que el hook de lsb-release.
OS_RELEASE_HOOKS = (
    ("pacman/avalos-os-release-save.hook", "etc/pacman.d/hooks/avalos-os-release-save.hook"),
    ("pacman/avalos-os-release-restore.hook", "etc/pacman.d/hooks/avalos-os-release-restore.hook"),
)


def write_os_release_hooks(session: InstallSession) -> None:
    """Los dos hooks que conservan la identidad AvalOS de /usr/lib/os-release cuando pacman actualiza `filesystem`.

    El archivo lo posee `filesystem` (por eso `pacman -Qkk filesystem` lo marca como modificado, y es lo esperado):
    sin los hooks, la primera actualización del paquete lo reemplaza por el de Arch. Sin los hooks en el live no hay
    fallback embebido (principio del proyecto): se avisa del que falte y el archivo queda con la identidad igual.
    """
    for config, target in OS_RELEASE_HOOKS:
        hook = read_config(config)
        if hook:
            session.write_file(target, hook)
        else:
            session.log(session.t("log-os-release-hook-missing", hook=config), "warn")


def write_os_release(session: InstallSession) -> None:
    """/etc/os-release de AvalOS. BUILD_ID es el build de la ISO con la que se instaló (el sello del CI, ver
    core/buildstamp.py), o «rolling» si la ISO no trae sello; Fastfetch lo muestra en su línea OS."""
    build = build_id() or "rolling"
    session.write_file("etc/os-release", f"""\
NAME="AvalOS"
PRETTY_NAME="AvalOS"
ID=avalos
ID_LIKE=arch
BUILD_ID={build}
ANSI_COLOR="38;2;122;162;247"
HOME_URL="https://github.com/{AVALOS_REPO}"
DOCUMENTATION_URL="https://wiki.archlinux.org"
LOGO=avalos-logo
""")


def configure_locale(session: InstallSession, ctx: InstallContext, kernel_pkg: str) -> bool:
    session.step("config", "active")
    session.status(session.t("status-configuring-system"))
    session.log(session.t("log-section-system-config"), "step")

    session.run_chroot(["ln", "-sf", f"/usr/share/zoneinfo/{ctx.timezone}", "/etc/localtime"])
    session.run_chroot(["hwclock", "--systohc"])

    loc = ctx.locale
    loc_gen = f"{loc} UTF-8"
    keymap = ctx.keymap

    loc_gen_extra = "en_US.UTF-8 UTF-8"

    extra_locales = [loc_gen, loc_gen_extra]
    if loc.startswith("zh_") and "zh_CN.UTF-8 UTF-8" not in extra_locales:
        extra_locales.append("zh_CN.UTF-8 UTF-8")

    locale_gen_path = MOUNT_ROOT / "etc" / "locale.gen"
    if locale_gen_path.exists():
        txt = locale_gen_path.read_text()
        for loc_entry in extra_locales:
            txt = txt.replace(f"#{loc_entry}", loc_entry)
            txt = txt.replace(f"# {loc_entry}", loc_entry)
            if loc_entry not in txt:
                txt += f"\n{loc_entry}\n"
        locale_gen_path.write_text(txt)
    else:
        session.log(session.t("log-localegen-missing"), "warn")
        locale_gen_path.parent.mkdir(parents=True, exist_ok=True)
        locale_gen_path.write_text("\n".join(extra_locales) + "\n")

    # FIX: en al menos una instalación real, locale-gen falló para
    # es_SV.UTF-8 puntualmente con "cannot open locale definition file
    # `es_SV': No such file or directory", mientras en_US.UTF-8 sí
    # generaba bien — faltaba el archivo fuente en
    # /usr/share/i18n/locales/es_SV (parte del paquete glibc) en ESE
    # chroot puntual. es_SV es un locale real y válido (está en
    # SUPPORTED upstream de glibc), así que esto es extracción
    # incompleta de glibc, no un locale inválido — causa de fondo
    # todavía sin confirmar. Se verifica el archivo fuente ANTES de
    # generar y, si falta, se reextrae SOLO usr/share/i18n/locales/
    # desde el propio .pkg.tar.zst de glibc que ya está en la cache de
    # pacstrap — más seguro que reinstalar glibc entero a mitad de
    # instalación.
    i18n_locales_dir = MOUNT_ROOT / "usr" / "share" / "i18n" / "locales"
    missing_defs = []
    for loc_entry in extra_locales:
        base = loc_entry.split(".")[0]
        if base not in missing_defs and not (i18n_locales_dir / base).exists():
            missing_defs.append(base)
    if missing_defs:
        session.log(
            f"  [WARN] faltan definiciones de locale en glibc: "
            f"{', '.join(missing_defs)} — reextrayendo desde la cache de pacman",
            "warn",
        )
        session.run_chroot([
            "bash", "-c",
            "f=(/var/cache/pacman/pkg/glibc-*.pkg.tar.zst); "
            "[ -e \"${f[0]}\" ] && bsdtar -xf \"${f[0]}\" -C / usr/share/i18n/locales/"
        ])

    # Antes esto se llamaba sin capturar rc/output: si locale-gen
    # fallaba (o generaba todo MENOS el locale pedido) quedaba en
    # silencio total -- nada en el log, nada en pantalla -- y recien
    # te enterabas con "setlocale: cannot change locale" ya en el
    # sistema instalado y arrancado, sin ninguna pista de a que paso
    # apuntar. El texto que arma loc_gen/extra_locales de arriba
    # ya se verifico a mano contra un locale.gen real de Arch y
    # contra locale-gen real (genera "es_SV.UTF-8... done" limpio),
    # asi que si esto llega a fallar en un run concreto el problema
    # esta en ESTE chroot puntual, no en la logica -- por eso vale
    # la pena verificar explicitamente en vez de asumir.
    rc_locgen, out_locgen = session.run_chroot(["locale-gen"])
    if rc_locgen != 0:
        session.log(session.t("log-localegen-failed", loc=loc, rc=rc_locgen,
                               out=out_locgen.strip()[-300:]), "err")
    else:
        rc_check, out_check = session.run_chroot(["locale", "-a"])
        loc_norm = loc.replace("-", "").lower()
        if loc_norm not in out_check.replace("-", "").lower():
            session.log(session.t("log-localegen-verify-fail", loc=loc,
                                   out=out_locgen.strip()[-300:]), "err")
        else:
            session.log(session.t("log-localegen-verify-ok", loc=loc), "ok")

    (MOUNT_ROOT / "etc" / "locale.conf").write_text(f"LANG={loc}\n")
    (MOUNT_ROOT / "etc" / "vconsole.conf").write_text(f"KEYMAP={keymap}\n")
    xkb_layout = VCONSOLE_TO_XKB.get(keymap, keymap)
    xorg_kbd_dir = MOUNT_ROOT / "etc" / "X11" / "xorg.conf.d"
    xorg_kbd_dir.mkdir(parents=True, exist_ok=True)
    (xorg_kbd_dir / "00-keyboard.conf").write_text(
        "Section \"InputClass\"\n"
        "    Identifier \"system-keyboard\"\n"
        "    MatchIsKeyboard \"yes\"\n"
        f"    Option \"XkbLayout\" \"{xkb_layout}\"\n"
        "EndSection\n"
    )
    session.log(session.t("log-locale-keymap", loc=loc, keymap=keymap), "ok")
    (MOUNT_ROOT / "etc" / "hostname").write_text(ctx.hostname + "\n")
    (MOUNT_ROOT / "etc" / "hosts").write_text(
        f"127.0.0.1   localhost\n::1         localhost\n127.0.1.1   {ctx.hostname}.localdomain {ctx.hostname}\n"
    )

    # os-release/lsb-release ANTES de grub (paso siguiente): el
    # 10_linux de grub-mkconfig lee NAME/PRETTY_NAME de os-release UNA
    # sola vez, al generar grub.cfg, y hornea ese texto en las
    # entradas del menu. Antes esto se escribia recien en el paso
    # 'hypr' (el ULTIMO paso, dentro de configure_hyprland) -- para
    # ese momento grub-mkconfig ya habia corrido dos veces (bootloader
    # + snapper/grub-btrfs) contra el os-release de fabrica de Arch,
    # asi que el menu quedaba diciendo "Arch Linux" para siempre por
    # mas que el archivo en si ya dijera AvalOS.
    write_os_release(session)
    write_os_release_hooks(session)
    write_lsb_identity(session)

    # BUG-FIX (GRUB siempre decia "Arch Linux"): GRUB_DISTRIBUTOR en
    # /etc/default/grub -- NO /etc/os-release -- es lo que el
    # 10_linux de grub-mkconfig usa para armar el titulo de cada
    # entrada del menu (literalmente "${GRUB_DISTRIBUTOR} Linux").
    # De fabrica el paquete grub de Arch trae esa linea fija en
    # "Arch" (o resuelta via `lsb_release`; antes ese binario ni estaba
    # instalado aca y caia al fallback "Arch Linux"). Escribir
    # os-release antes de grub-mkconfig (arriba) NUNCA iba a arreglar
    # esto porque 10_linux ni lo lee para este proposito -- son dos
    # mecanismos totalmente separados. Se pisa aca, antes de CUALQUIER
    # grub-mkconfig, y sin condicionar a usb_mode: si hay GRUB
    # tiene que decir AvalOS sea instalacion a disco o a USB.
    grub_default_early = MOUNT_ROOT / "etc" / "default" / "grub"
    if grub_default_early.exists():
        try:
            gd_txt = grub_default_early.read_text()
            gd_txt, n_distrib = re.subn(
                r'^GRUB_DISTRIBUTOR=.*$',
                'GRUB_DISTRIBUTOR="AvalOS"',
                gd_txt,
                flags=re.MULTILINE,
            )
            if n_distrib == 0:
                gd_txt += '\nGRUB_DISTRIBUTOR="AvalOS"\n'
            grub_default_early.write_text(gd_txt)
            session.log(session.t("log-grub-distributor-set"), "ok")
        except OSError as e:
            session.log(session.t("log-grub-distributor-fail", e=e), "warn")

    rc_pw, out_pw = session.run_chroot_stdin(f"root:{ctx.password}\n", ["chpasswd"])
    if rc_pw != 0:
        session.log(session.t("log-chpasswd-root-fail", rc=rc_pw, out=out_pw), "err")
        session.step("config", "error")
        session.error_step(session.t("err-chpasswd-failed", usuario="root"))
        session.clean_mounts()
        return False

    if not ctx.usb_mode:
        mkinit_path = MOUNT_ROOT / "etc" / "mkinitcpio.conf"
        if mkinit_path.exists():
            mkinit_txt = mkinit_path.read_text()

            if "btrfs" not in mkinit_txt:
                mkinit_txt = re.sub(
                    r'^(HOOKS=\([^)]*)\bfilesystems\b',
                    r'\1btrfs filesystems',
                    mkinit_txt,
                    flags=re.MULTILINE
                )
                mkinit_path.write_text(mkinit_txt)
                session.log(session.t("log-mkinitcpio-btrfs-added"), "ok")
            else:
                session.log(session.t("log-mkinitcpio-btrfs-present"), "ok")

            mkinit_txt = mkinit_path.read_text()
            if ("grub-btrfs-overlayfs" not in mkinit_txt
                    and ctx.bootloader == "grub"):
                mkinit_txt = re.sub(
                    r'^(HOOKS=\([^)]*)\bfsck\b',
                    r'\1fsck grub-btrfs-overlayfs',
                    mkinit_txt,
                    flags=re.MULTILINE
                )
                mkinit_path.write_text(mkinit_txt)
                session.log(session.t("log-mkinitcpio-overlayfs-added"), "ok")

        grub_default = MOUNT_ROOT / "etc" / "default" / "grub"
        if grub_default.exists():
            grub_txt = grub_default.read_text()
            grub_btrfs_additions = []
            if "GRUB_BTRFS_OVERRIDE_BOOT_PARTITION_DETECTION" not in grub_txt:
                grub_btrfs_additions.append(
                    "GRUB_BTRFS_OVERRIDE_BOOT_PARTITION_DETECTION=true"
                )
            if "GRUB_DISABLE_OS_PROBER" not in grub_txt:
                grub_btrfs_additions.append("GRUB_DISABLE_OS_PROBER=false")
            if grub_btrfs_additions:
                grub_txt += "\n# AvalOS Btrfs snapshot support\n"
                grub_txt += "\n".join(grub_btrfs_additions) + "\n"
                grub_default.write_text(grub_txt)
                session.log(session.t("log-grub-btrfs-configured"), "ok")

    # mkinitcpio -P procesa TODOS los .preset que encuentre en
    # mkinitcpio.d/, no solo el del kernel instalado. Si quedó un
    # preset huérfano apuntando a un vmlinuz que no existe (ej.
    # 'linux.preset' -> /boot/vmlinuz-linux, cuando lo único
    # instalado es linux-avalos), falla con "must be readable" —
    # no rompe la transacción de pacman, pero ensucia el log y no
    # debería estar ahí. Se deja solo el preset del kernel real.
    presets_dir = MOUNT_ROOT / "etc" / "mkinitcpio.d"
    if presets_dir.is_dir():
        valid_preset = f"{kernel_pkg}.preset"
        for p in presets_dir.glob("*.preset"):
            if p.name != valid_preset:
                try:
                    p.unlink()
                    session.log(session.t("log-mkinitcpio-stray-preset-removed", preset=p.name), "warn")
                except OSError as e:
                    session.log(session.t("log-mkinitcpio-stray-preset-error", preset=p.name, e=e), "warn")

    rc_initcpio, out_initcpio = session.run_chroot(["mkinitcpio", "-P"])
    # Antes el rc se descartaba: si mkinitcpio fallaba (hook inexistente, preset borrado
    # de más...) la instalación terminaba "con éxito" en un sistema que no arranca. El
    # initramfs del pacstrap puede seguir ahí aunque -P falle (sin los hooks nuevos, pero
    # normalmente booteable), así que rc != 0 con imagen presente solo avisa; sin imagen
    # es fatal.
    initramfs_img = MOUNT_ROOT / "boot" / f"initramfs-{kernel_pkg}.img"
    if rc_initcpio != 0:
        session.log(f"[ERR] mkinitcpio -P rc={rc_initcpio}: {out_initcpio.strip()[-500:]}", "err")
    if not initramfs_img.exists():
        session.step("config", "error")
        session.error_step(session.t("err-initramfs-failed"))
        session.clean_mounts()
        return False
    session.step("config", "done", "locale · timezone · hostname · initramfs · btrfs-hook"
                 if not ctx.usb_mode else "locale · timezone · hostname · initramfs")
    return True
