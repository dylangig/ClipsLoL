# -*- mode: python ; coding: utf-8 -*-


from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / 'src'
ASSETS = ROOT / 'assets'

playwright_datas, playwright_binaries, playwright_hiddenimports = collect_all('playwright')
tzdata_datas = collect_data_files('tzdata')

a = Analysis(
    [str(SRC / 'main.py')],
    pathex=[str(SRC)],
    binaries=playwright_binaries,
    datas=playwright_datas + tzdata_datas + collect_data_files('faster_whisper') + collect_data_files('yt_dlp') + [
        (str(ASSETS / 'logos'), 'assets/logos'),
        (str(ASSETS / 'logos'), 'fuente/assets/logos'),
        (str(ASSETS / 'fonts'), 'assets/fonts'),
        (str(ASSETS / 'fonts'), 'fuente/assets/fonts'),
    ],
    hiddenimports=[
        'publicador',
        'pub_metadata',
        'pub_portada',
        'pub_youtube',
        'pub_tiktok',
        'generador_copy',
        'generador_portada',
        'titulos_ia',
        'banco_estilo',
        'radar_camara',
        'subtitulos_ass',
        'compilador',
        'ia_clientes',
        'detector_jugadas',
        'detector_ritmo',
        'detector_fps_audio',
        'detector_valorant',
        'render_graficos',
        'config_utils',
        'transcripcion',
        'lol_logger',
        'perfiles_juego',
        'cache_analisis',
        'habilidades_hud',
        'tzdata',
        'zoneinfo',
        'google.oauth2.credentials',
        'google_auth_oauthlib.flow',
        'google.auth.transport.requests',
        'googleapiclient.discovery',
        'googleapiclient.http',
    ] + playwright_hiddenimports + collect_submodules('yt_dlp'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas', 'PyQt5', 'PyQt6', 'IPython'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='motor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
