"""Script CLI para publicar una release de ClipsLoL en GitHub Releases.

Uso:
    python fuente/publicar_release.py v1.0.0 --notas "Primera release"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

FUENTE_DIR = Path(__file__).resolve().parent.parent
RAIZ_DIR = FUENTE_DIR.parent
UPDATER_PATH = FUENTE_DIR / "src" / "updater.py"
CREAR_PAQUETE_PATH = Path(__file__).resolve().parent / "crear_paquete_tester.py"
ZIP_PATH = RAIZ_DIR / "kira_clips.zip"


def actualizar_app_version(tag: str) -> str:
    """Actualiza APP_VERSION en fuente/updater.py si difiere de la versión indicada."""
    version = tag.strip().lstrip("vV")
    texto = UPDATER_PATH.read_text(encoding="utf-8")
    nuevo_texto, n = re.subn(
        r'^APP_VERSION\s*=\s*"[^"]*"',
        f'APP_VERSION = "{version}"',
        texto,
        count=1,
        flags=re.MULTILINE,
    )
    if n and nuevo_texto != texto:
        UPDATER_PATH.write_text(nuevo_texto, encoding="utf-8")
        print(f"[publicar_release] APP_VERSION actualizado a {version}")
        print("[publicar_release] AVISO: recordá recompilar ClipsLoL.spec antes de publicar si cambió APP_VERSION.")
    return version


def obtener_repo() -> str:
    texto = UPDATER_PATH.read_text(encoding="utf-8")
    m = re.search(r'^GITHUB_REPO\s*=\s*"([^"]*)"', texto, flags=re.MULTILINE)
    return (m.group(1) if m else "dylangig/ClipsLoL").strip("/")


def regenerar_paquete() -> Path:
    print("[publicar_release] Regenerando kira_clips.zip...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    subprocess.run([sys.executable, str(CREAR_PAQUETE_PATH)], check=True, creationflags=flags)
    if not ZIP_PATH.exists():
        raise FileNotFoundError(f"No se generó {ZIP_PATH}")
    return ZIP_PATH


def publicar_con_gh(tag: str, notas: str, zip_path: Path, repo: str) -> None:
    cmd = [
        "gh",
        "release",
        "create",
        tag,
        str(zip_path),
        "--repo",
        repo,
        "--title",
        tag,
        "--notes",
        notas,
    ]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    subprocess.run(cmd, check=True, creationflags=flags)


def publicar_con_api(tag: str, notas: str, zip_path: Path, repo: str, token: str) -> None:
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = json.dumps(
        {
            "tag_name": tag,
            "name": tag,
            "body": notas,
            "draft": False,
            "prerelease": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "ClipsLoL-Release-CLI",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        release_data = json.loads(resp.read().decode("utf-8"))

    upload_url = release_data["upload_url"].split("{")[0] + f"?name={zip_path.name}"
    zip_bytes = zip_path.read_bytes()
    req_up = urllib.request.Request(
        upload_url,
        data=zip_bytes,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "ClipsLoL-Release-CLI",
            "Content-Type": "application/zip",
        },
    )
    with urllib.request.urlopen(req_up, timeout=120) as resp:
        resp.read()


def main() -> int:
    parser = argparse.ArgumentParser(description="Publicar release de ClipsLoL en GitHub.")
    parser.add_argument("tag", help="Tag de la release (ej: v1.0.0)")
    parser.add_argument("--notas", default="", help="Notas de la release")
    args = parser.parse_args()

    tag = args.tag if args.tag.startswith(("v", "V")) else f"v{args.tag}"
    actualizar_app_version(tag)
    zip_path = regenerar_paquete()
    repo = obtener_repo()

    if shutil.which("gh"):
        print(f"[publicar_release] Publicando {tag} en {repo} con gh CLI...")
        publicar_con_gh(tag, args.notas, zip_path, repo)
    else:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not token:
            raise RuntimeError("No se encontró 'gh' CLI ni la variable de entorno GITHUB_TOKEN.")
        print(f"[publicar_release] Publicando {tag} en {repo} vía API REST de GitHub...")
        publicar_con_api(tag, args.notas, zip_path, repo, token)

    print(f"[publicar_release] Release {tag} publicada correctamente.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
