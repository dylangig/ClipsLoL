# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules
import flet_video

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / 'src'
ASSETS = ROOT / 'assets'

flet_datas = collect_data_files('flet')
flet_desktop_datas, flet_desktop_binaries, flet_desktop_hiddenimports = collect_all('flet_desktop')
playwright_datas, playwright_binaries, playwright_hiddenimports = collect_all('playwright')
tzdata_datas = collect_data_files('tzdata')
fw_datas = collect_data_files('faster_whisper')
yt_dlp_datas = collect_data_files('yt_dlp')
yt_dlp_hidden = collect_submodules('yt_dlp')

_COMMON_HIDDEN = [
    'generador_copy', 'generador_portada', 'generador_miniatura_yt',
    'publicador', 'pub_metadata', 'pub_portada', 'pub_youtube', 'pub_tiktok',
    'subir_video_largo', 'titulos_ia', 'banco_estilo', 'ia_clientes',
    'detector_jugadas', 'detector_ritmo', 'detector_fps_audio', 'detector_valorant', 'render_graficos', 'config_utils', 'transcripcion', 'lol_logger',
    'radar_camara', 'subtitulos_ass', 'compilador', 'gameplay_largo', 'perfiles_juego', 'cache_analisis', 'habilidades_hud', 'psutil',
    'tzdata', 'zoneinfo',
    'google.oauth2.credentials', 'google_auth_oauthlib.flow',
    'google.auth.transport.requests', 'googleapiclient.discovery', 'googleapiclient.http',
] + yt_dlp_hidden
_COMMON_EXCLUDES = ['tkinter', 'matplotlib', 'scipy', 'pandas', 'PyQt5', 'PyQt6', 'IPython']

a = Analysis(
    [str(SRC / 'gui.py')],
    pathex=[str(SRC)],
    binaries=flet_desktop_binaries,
    datas=[
        (str(Path(flet_video.__file__).resolve().parent), 'flet_video'),
        (str(ASSETS / 'logos'), 'assets/logos'),
        (str(ASSETS / 'logos'), 'fuente/assets/logos'),
        (str(ASSETS / 'fonts'), 'assets/fonts'),
        (str(ASSETS / 'fonts'), 'fuente/assets/fonts'),
        (str(ASSETS / 'kira_logo.png'), 'assets'),
        (str(ASSETS / 'icono.ico'), 'assets'),
    ] + fw_datas + tzdata_datas + flet_datas + flet_desktop_datas + yt_dlp_datas,
    hiddenimports=_COMMON_HIDDEN + [
        'ui', 'ui.tema', 'ui.procesar', 'ui.galeria', 'ui.publicador', 'ui.videos_largos', 'ui.biblioteca',
        'ui.estadisticas', 'ui.config', 'ui.onboarding',
    ] + flet_desktop_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_COMMON_EXCLUDES,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ClipsLoL',
    icon=str(ASSETS / 'icono.ico'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

# Motor unificado (comparte el mismo _internal/ que ClipsLoL.exe -> ~227 MB menos y arranque instantáneo)
a_motor = Analysis(
    [str(SRC / 'main.py')],
    pathex=[str(SRC)],
    binaries=playwright_binaries,
    datas=playwright_datas + tzdata_datas + fw_datas + yt_dlp_datas + [
        (str(ASSETS / 'logos'), 'assets/logos'),
        (str(ASSETS / 'logos'), 'fuente/assets/logos'),
        (str(ASSETS / 'fonts'), 'assets/fonts'),
        (str(ASSETS / 'fonts'), 'fuente/assets/fonts'),
    ],
    hiddenimports=_COMMON_HIDDEN + playwright_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=_COMMON_EXCLUDES,
    noarchive=False,
    optimize=0,
)
pyz_motor = PYZ(a_motor.pure)

exe_motor = EXE(
    pyz_motor,
    a_motor.scripts,
    [],
    exclude_binaries=True,
    name='motor',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    exe_motor,
    a_motor.binaries,
    a_motor.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ClipsLoL',
)
