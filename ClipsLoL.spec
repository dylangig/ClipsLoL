# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files
import flet_video

flet_datas = collect_data_files('flet')
flet_desktop_datas, flet_desktop_binaries, flet_desktop_hiddenimports = collect_all('flet_desktop')


a = Analysis(
    ['gui.py'],
    pathex=['.'],
    binaries=flet_desktop_binaries,
    datas=[
        (str(Path(flet_video.__file__).resolve().parent), 'flet_video'),
        ('assets/logos', 'assets/logos'),
        ('assets/logos', 'fuente/assets/logos'),
    ] + collect_data_files('faster_whisper') + collect_data_files('tzdata') + flet_datas + flet_desktop_datas,
    hiddenimports=[
        'generador_copy', 'generador_portada', 'generador_miniatura_yt',
        'publicador', 'pub_metadata', 'pub_portada', 'pub_youtube', 'pub_tiktok',
        'subir_video_largo', 'titulos_ia', 'banco_estilo', 'ia_clientes',
        'detector_jugadas', 'detector_ritmo', 'render_graficos', 'config_utils', 'transcripcion', 'lol_logger',
        'radar_camara', 'subtitulos_ass', 'compilador', 'gameplay_largo', 'psutil',
        'tzdata', 'zoneinfo',
        'google.oauth2.credentials', 'google_auth_oauthlib.flow',
        'google.auth.transport.requests', 'googleapiclient.discovery', 'googleapiclient.http',
        'ui', 'ui.tema', 'ui.procesar', 'ui.galeria', 'ui.publicador', 'ui.videos_largos', 'ui.biblioteca',
        'ui.estadisticas', 'ui.config',
    ] + flet_desktop_hiddenimports,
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
    [],
    exclude_binaries=True,
    name='ClipsLoL',
    icon='assets/icono.ico',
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
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ClipsLoL',
)
