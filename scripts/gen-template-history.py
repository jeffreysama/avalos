#!/usr/bin/env python3
"""Mantiene configs/TEMPLATE-HISTORY.sha256: el sha256 de TODAS las versiones que ha tenido cada plantilla de usuario.

AvalOS Doctor lo usa para reconocer una config que sigue siendo una plantilla vieja (nadie la tocó) y ofrecer la actual.
Una config que no aparece aquí se considera editada y no se toca, así que olvidar una versión solo deja de ofrecerla.

  gen-template-history.py          añade las versiones del historial de git y las del árbol de trabajo (nunca quita)
  gen-template-history.py --check  falla si la versión actual de alguna plantilla no está registrada

Correrlo al cambiar cualquiera de TEMPLATES (tests/test_user_configs.py lo exige) y antes de `--release`.
"""
import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = "configs/TEMPLATE-HISTORY.sha256"
# Las mismas que USER_CONFIGS de avalos-doctor (una prueba lo vigila).
TEMPLATES = (
    "hyprland/hyprland_conf_lua.template",
    "hyprland/hypridle.conf",
    "hyprland/hyprlock.conf",
    "waybar/config.jsonc",
    "waybar/style.css",
    "mako/config",
    "kitty/kitty.conf",
    "rofi/config.rasi",
    "rofi/powermenu.sh",
    "mangohud/MangoHud.conf",
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_history(root: Path) -> set:
    """{(sha256, plantilla)} del archivo; vacío si todavía no existe."""
    try:
        text = (root / OUTPUT).read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    return {tuple(line.split(None, 1)) for line in text.splitlines() if line.strip() and not line.startswith("#")}


def current_versions(root: Path) -> set:
    return {(_sha((root / "configs" / t).read_bytes()), t) for t in TEMPLATES}


def git_versions(root: Path) -> set:
    """Cada contenido que ha tenido cada plantilla en el historial (siguiendo renombrados)."""
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout

    found = set()
    for template in TEMPLATES:
        log = git("log", "--follow", "--diff-filter=AMR", "--name-only", "--format=%x00%H", "--", f"configs/{template}")
        for entry in log.split(b"\x00")[1:]:
            commit, *paths = [line for line in entry.decode("utf-8").splitlines() if line.strip()]
            for path in paths:
                found.add((_sha(git("show", f"{commit}:{path}")), template))
    return found


def render(versions: set) -> str:
    head = ("# Generado por scripts/gen-template-history.py. No editar a mano.\n"
            "# sha256 de cada versión que ha tenido cada plantilla de usuario (rutas relativas a configs/).\n")
    return head + "".join(f"{sha}  {template}\n" for sha, template in sorted(versions, key=lambda v: (v[1], v[0])))


def main(argv=None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="solo comprobar que las versiones actuales están")
    args = ap.parse_args(argv)
    old = read_history(root)
    if args.check:
        missing = sorted(t for _sha_, t in current_versions(root) - old)
        if missing:
            print("faltan en " + OUTPUT + ": " + ", ".join(missing) + "\ncorre scripts/gen-template-history.py")
            return 1
        print(f"ok: {len(TEMPLATES)} plantillas registradas ({len(old)} versiones)")
        return 0
    new = old | current_versions(root) | git_versions(root)
    (root / OUTPUT).write_text(render(new), encoding="utf-8")
    print(f"escrito: {OUTPUT} ({len(new)} versiones, {len(new - old)} nuevas)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
