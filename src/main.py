# Fallback temprano de streams: pythonw/PyInstaller pueden dejar stdout/stderr en None.
import io as _io_inicial
import sys as _sys_inicial

if _sys_inicial.stdout is None:
    _sys_inicial.stdout = _io_inicial.StringIO()
if _sys_inicial.stderr is None:
    _sys_inicial.stderr = _io_inicial.StringIO()

# Soporte de flag --logger via lol_logger
try:
    import lol_logger
except Exception:
    lol_logger = None

# Interceptación temprana de --logger (antes de Flet o del procesador de VODs).
try:
    if lol_logger is not None and "--logger" in _sys_inicial.argv:
        while "--logger" in _sys_inicial.argv:
            _sys_inicial.argv.remove("--logger")
        lol_logger.main()
        raise SystemExit(0)
except SystemExit:
    raise
except Exception as _e:
    print("logger failed:", _e)
    raise SystemExit(1)

import collections
import json
import os
import re
import subprocess
import sys
import threading
import time
import types as _types
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

# --- Import & re-export the 5 core modules (ordered for dependency resolution) ---
import config_utils
import ia_clientes
import transcripcion
import detector_jugadas
import render_graficos
try:
    import detector_valorant
except Exception:
    detector_valorant = None

try:
    import detector_ritmo
except Exception:  # módulo opcional: sin él no se ajusta el ritmo, el resto sigue igual
    detector_ritmo = None

for _m in (config_utils, ia_clientes, transcripcion, detector_jugadas, render_graficos):
    globals().update({k: getattr(_m, k) for k in dir(_m) if not k.startswith("__")})

# Nunca dejar sys.stdout/sys.stderr en None (pythonw, PyInstaller, consola cerrada).
try:
    _asegurar_streams_estandar()
except Exception:
    pass

# --- Re-export optional companion modules (sin pisar símbolos troncales) ---
_CORE_SYMBOLS_PROTECTED = {
    "BASE_DIR", "CONFIG_PATH", "VOD_DIR", "VODS_DIR", "CLIPS_DIR", "CACHE_DIR",
    "ASSETS_DIR", "PROCESADOS_DIR", "LOGS_DIR", "EVENTOS_LOL_DIR", "EVENTOS_DIR",
    "METRICAS_CLIPS_PATH", "HASHTAGS_TIKTOK", "HASHTAGS_YOUTUBE", "SUBTITULOS_QUEMADOS",
    "_ENV_DIR", "_resolver_base_dir", "_resolver_eventos_lol_dir",
    "registrar_metricas_clip", "registrar_metricas_generado", "registrar_metricas_publicado",
    "obtener_campeon_manual", "resolver_campeon_manual", "campeon_manual_activo",
    "SUBPROCESS_CREATIONFLAGS", "CREATE_NO_WINDOW", "SIN_VENTANA",
}

for _modname in ("publicador", "radar_camara", "titulos_ia", "generador_copy", "generador_portada", "subtitulos_ass"):
    try:
        _m = __import__(_modname)
        globals()[_modname] = _m
        for _k in dir(_m):
            if not _k.startswith("__") and _k != "main" and _k not in _CORE_SYMBOLS_PROTECTED:
                globals()[_k] = getattr(_m, _k)
    except Exception:
        globals().setdefault(_modname, None)


# ------------------------------------------------------------------ Análisis por transcripción + IA (respaldo)
def normalizar_cortes(datos) -> list:
    if not isinstance(datos, list):
        return []
    try:
        cfg_norm = _cargar_config_seguro()
    except Exception:
        cfg_norm = {}
    try:
        score_minimo = float(config_get(cfg_norm, 'score_minimo', SCORE_MINIMO))
    except (TypeError, ValueError):
        score_minimo = float(SCORE_MINIMO)
    try:
        separacion_minima = float(config_get(cfg_norm, 'separacion_minima', SEPARACION_MINIMA))
    except (TypeError, ValueError):
        separacion_minima = float(SEPARACION_MINIMA)
    cortes = []
    for item in datos:
        if not isinstance(item, dict):
            continue
        inicio = a_segundos(item.get('inicio'))
        fin = a_segundos(item.get('fin'))
        titulo = str(item.get('titulo') or '').strip()
        if inicio is None or fin is None or fin <= inicio:
            continue
        razon = str(item.get('razon') or '').strip()
        score = _parsear_score(item.get('score'))
        if score is None:
            score = score_minimo
            print(f"⚠️ Corte sin 'score' válido ('{titulo}') -> se conserva (score asumido {score_minimo:.1f}).")
        score = max(1.0, min(10.0, score))
        cortes.append({
            'inicio': inicio,
            'fin': fin,
            'titulo': titulo or f'momento_{len(cortes) + 1}',
            'razon': razon,
            'score': score,
            'ya_tiene_margen': bool(item.get('ya_tiene_margen', False)),
        })
    cortes_ordenados = sorted(cortes, key=lambda c: c['inicio'])
    cortes_limpios = []
    for corte in cortes_ordenados:
        if cortes_limpios:
            prev = cortes_limpios[-1]
            if corte.get('ya_tiene_margen') and prev.get('ya_tiene_margen'):
                if corte['fin'] <= prev['fin'] + 2.0:
                    print(f"♻️ Descartado corte contenido/duplicado: {corte['inicio']:.1f}-{corte['fin']:.1f} ('{corte.get('titulo')}')")
                    continue
                if corte['inicio'] < prev['fin']:
                    corte['inicio'] = prev['fin']
                    if (corte['fin'] - corte['inicio']) < 6.0:
                        print(f"♻️ Descartado corte tras recorte por solapamiento (< 6.0s): {corte['inicio']:.1f}-{corte['fin']:.1f} ('{corte.get('titulo')}')")
                        continue
            elif corte['inicio'] < prev['fin'] + separacion_minima:
                gap = corte['inicio'] - prev['fin']
                print(f"♻️ Descartado corte repetido/solapado (gap {gap:+.1f}s < {separacion_minima:.0f}s): {corte['inicio']:.1f}-{corte['fin']:.1f} ('{corte.get('titulo')}')")
                continue
        cortes_limpios.append(corte)
    aprobados = []
    for corte in cortes_limpios:
        if corte['score'] >= score_minimo:
            aprobados.append(corte)
        else:
            print(f"🗑️ Descartado por score bajo ({corte['score']:.1f}/10 < {score_minimo:.1f}): '{corte['titulo']}'")
    return aprobados


def _dividir_transcripcion(texto: str, max_chars: int) -> list[str]:
    """Divide la transcripción en fragmentos por líneas (cada línea es una marca [HH:MM:SS])."""
    lineas = texto.splitlines()
    fragmentos: list[str] = []
    actual: list[str] = []
    tam = 0
    for linea in lineas:
        if actual and tam + len(linea) + 1 > max_chars:
            fragmentos.append('\n'.join(actual))
            actual = []
            tam = 0
        actual.append(linea)
        tam += len(linea) + 1
    if actual:
        fragmentos.append('\n'.join(actual))
    return fragmentos or [texto]


def _prompt_cortes(transcripcion_txt: str, fragmento_num: int, fragmento_total: int,
                   perfil_juego: dict | None = None) -> str:
    if perfil_juego is None:
        try:
            import perfiles_juego as _pj
            perfil_juego = _pj.obtener_perfil_juego()
        except Exception:
            perfil_juego = None
    pj = perfil_juego if isinstance(perfil_juego, dict) else {}
    rol_editor = str(pj.get('rol_editor') or 'TikTok/Reels de League of Legends')
    ctx_jugador = str(pj.get('contexto_jugador') or 'GAMEPLAY REAL del jugador (Toplane, rango alto/competitivo)')
    checklist = str(pj.get('checklist') or (
        '- Teamfights y peleas de equipo\n'
        '    - Pentakill, Quadra kill, Triple kill\n'
        '    - Solokills / 1v1 ganados en la línea superior\n'
        '    - Dives bajo torre y sobrevivir a ganks (2v1)\n'
        '    - Tradeos con ventaja y chunks fuertes que obligan al rival a recall\n'
        '    - Robos de objetivo (barón, dragón, heraldo)\n'
        '    - Outplays mecánicos, escapes apretados y rotaciones clave'
    ))
    regla_lobby = str(pj.get('regla_lobby') or (
        'PROHIBIDO CHAMP SELECT/MENÚS: Ignora selecciones de campeones, baneos, pantallas de carga y '
        'charlas en el lobby. Solo acción en la Grieta del Invocador.'
    ))
    ej_razon = str(pj.get('ejemplo_razon') or 'Solokill limpia en la línea superior con reacción de hype.')
    ej_titulo = str(pj.get('ejemplo_titulo') or 'Solokill 1v1 Toplane')

    contexto_ventana = ''
    if fragmento_total > 1:
        contexto_ventana = (
            f'\n    ### CONTEXTO DE FRAGMENTO (IMPORTANTE):\n'
            f'    El VOD completo se analiza en {fragmento_total} fragmentos por ventana de tiempo; '
            f'este es el fragmento {fragmento_num} de {fragmento_total}.\n'
            f'    Analiza SOLO este fragmento y devuelve TODOS sus momentos destacados '
            f'(normalmente entre 3 y 10 en una ventana de ~15 minutos).\n'
            f'    No pares antes de tiempo ni omitas secciones: revisa el fragmento de principio a fin. '
            f'No inventes momentos fuera de este fragmento.'
        )
    return (
        f'\n    Eres un editor de video profesional experto en {rol_editor}.\n'
        f'    Analiza esta transcripción de un stream de Twitch e identifica TODAS las interacciones importantes '
        f'de {ctx_jugador}.\n\n'
        f'    ### OBJETIVO — COBERTURA COMPLETA:\n'
        f'    Devuelve TODOS los momentos destacados, no solo los mejores. Revisa el texto de principio a fin; '
        f'si crees que hay menos momentos de los esperados, revisa de nuevo antes de responder.\n'
        f'    {contexto_ventana}\n'
        f'    ### CHECKLIST de momentos a capturar (todos los que aparezcan):\n'
        f'    {checklist}\n\n'
        f'    ### REGLA DE DENSIDAD (MUY IMPORTANTE):\n'
        f'    NO midas la importancia por la cantidad de texto. Los menús y el chat en cola son '
        f'bloques densos y aburridos de charla; una jugada épica o clutch suelen ser gritos breves con muy '
        f'pocas líneas. Prioriza los picos de emoción (gritos, risas, "vamos", "nooo", exclamaciones) por encima '
        f'de la charla fluida.\n\n'
        f'    ### REGLAS ESTRICTAS:\n'
        f'    1. {regla_lobby} Tampoco repitas el mismo momento en dos clips ni generes clips solapados.\n'
        f'    2. MARCA EL CLÍMAX: Devuelve el tiempo exacto donde ocurre la kill, el robo o el pico de emoción. '
        f'NO agregues segundos de contexto antes o después, el sistema de renderizado lo hará automáticamente.\n'
        f'    3. TIEMPOS: Devuelve "inicio" y "fin" en formato "HH:MM:SS" copiando EXACTAMENTE las marcas de la '
        f'transcripción (sin convertir a segundos).\n'
        f'    4. SCORE OBLIGATORIO: puntúa cada clip del 1 al 10: 7-10 = highlight real que engancha en TikTok; '
        f'4-6 = momento decente pero relleno; 1-3 = charla, menús o gameplay sin gracia.\n\n'
        f'    ### FORMATO DE SALIDA (JSON OBLIGATORIO):\n'
        f'    Incluye los campos "razon" (por qué merece ser clip) y "score" (1-10) en cada item.\n'
        f'    Devuelve ÚNICAMENTE un array JSON válido, sin markdown ni texto explicativo. Ejemplo exacto:\n'
        f'    [\n'
        f'      {{\n'
        f'        "razon": "{ej_razon}",\n'
        f'        "score": 9,\n'
        f'        "inicio": "01:15:30",\n'
        f'        "fin": "01:15:40",\n'
        f'        "titulo": "{ej_titulo}"\n'
        f'      }}\n'
        f'    ]\n\n'
        f'    IMPORTANTE sobre el ejemplo: es SOLO una ilustración del formato. Sus tiempos ("01:15:30") y su '
        f'título son FICTICIOS: NUNCA los copies ni los uses como clip. Si tu fragmento no contiene ningún '
        f'momento real, devuelve [] (array vacío) en lugar de inventar momentos o repetir el ejemplo.\n\n'
        f'    Transcripción del VOD:\n'
        f'    {transcripcion_txt}\n    '
    )


def _pedir_cortes_cohere(transcripcion_txt: str, fragmento_num: int, fragmento_total: int) -> list | None:
    """Pide los cortes a la cadena de IA. Devuelve la lista JSON cruda o None."""
    prompt = _prompt_cortes(transcripcion_txt, fragmento_num, fragmento_total)
    etiqueta = f'frag {fragmento_num}/{fragmento_total}' if fragmento_total > 1 else 'VOD'
    excluir: set[str] = set()
    for intento in (1, 2):
        texto, fuente = _llm_chat(prompt, temperature=0.2, timeout=120.0, etiqueta=etiqueta, excluir=excluir)
        if texto is None:
            break
        if os.environ.get('LLM_DEBUG') or os.environ.get('COHERE_DEBUG'):
            print(f'--- RAW IA [{etiqueta}] {fuente} ({len(texto)} chars) ---\n{texto}\n--- FIN RAW ---')
        datos = extraer_json(texto)
        if datos is not None:
            return datos
        print(f'⚠️ {fuente} ({etiqueta}) no devolvió un JSON válido.' + (' Probando con otro modelo...' if intento == 1 else ''))
        excluir.add(fuente)
    print(f'❌ Ningún proveedor de IA devolvió cortes válidos ({etiqueta}).')
    return None


def _marcas_de_transcripcion(transcripcion_txt: str) -> set[int]:
    """Segundos absolutos de cada marca [HH:MM:SS] presente en la transcripción."""
    marcas: set[int] = set()
    for m in re.finditer(r'\[(\d{1,2}:\d{2}:\d{2})\]', transcripcion_txt):
        seg = a_segundos(m.group(1))
        if seg is not None:
            marcas.add(int(round(seg)))
    return marcas


def _cerca_de_marca(seg: float, marcas: set[int]) -> bool:
    """True si el segundo indicado cae (±3s) sobre una marca real de la transcripción."""
    base = int(round(seg))
    return any((m in marcas for m in range(base - 3, base + 4)))


def _filtrar_tiempos_reales(items: list, marcas: set[int]) -> list:
    """Descarta cortes cuyos tiempos no existen en la transcripción."""
    validos = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if not marcas:
            validos.append(item)
            continue
        inicio = a_segundos(item.get('inicio'))
        fin = a_segundos(item.get('fin'))
        if inicio is None or fin is None:
            print(f"🗑️ Tiempo ilegible: inicio={item.get('inicio')!r} fin={item.get('fin')!r}")
            continue
        if _cerca_de_marca(inicio, marcas) and _cerca_de_marca(fin, marcas):
            validos.append(item)
        else:
            titulo = str(item.get('titulo') or '')
            print(f"🗑️ Tiempo fuera de la transcripción (fabricado): {item.get('inicio')}→{item.get('fin')} '{titulo}'")
    return validos


def obtener_cortes_cohere(transcripcion_txt: str) -> list:
    """Analiza la transcripción por fragmentos y devuelve los cortes normalizados."""
    fragmentos = _dividir_transcripcion(transcripcion_txt, COHERE_CHUNK_CHARS)
    if len(fragmentos) > 1:
        print(f'🧠 Transcripción dividida en {len(fragmentos)} fragmento(s) por ventana de tiempo (~{COHERE_CHUNK_CHARS} chars c/u) para mayor cobertura.')
    items_totales: list = []
    fallos_seguidos = 0
    for i, fragmento in enumerate(fragmentos, start=1):
        items = _pedir_cortes_cohere(fragmento, i, len(fragmentos))
        if items is None:
            fallos_seguidos += 1
            if fallos_seguidos >= 2:
                print('❌ La IA falla repetidamente; se corta el análisis de este VOD para no perder tiempo.')
                break
            continue
        fallos_seguidos = 0
        print(f'📄 Fragmento {i}/{len(fragmentos)}: la IA devolvió {len(items)} corte(s).')
        items_totales.extend(items)
    if not items_totales:
        print('❌ La IA no devolvió ningún corte utilizable.')
        return []
    marcas = _marcas_de_transcripcion(transcripcion_txt)
    items_validos = _filtrar_tiempos_reales(items_totales, marcas)
    descartados = len(items_totales) - len(items_validos)
    if descartados:
        print(f'🗑️ {descartados} corte(s) con tiempos inexistentes descartados antes de normalizar.')
    cortes = normalizar_cortes(items_validos)
    scores = ', '.join((f"{c['score']:.0f}" for c in cortes))
    print(f"✂️ Total tras dedup + filtro (score ≥ {SCORE_MINIMO:.0f}): {len(cortes)} corte(s) [scores: {scores or 'ninguno'}]")
    return cortes


# ------------------------------------------------------------------ Descarga, cola y render FFmpeg
def _resolver_ytdlp_bin() -> str | None:
    """Busca un ejecutable local de yt-dlp (PATH, BASE_DIR o junto al ejecutable)."""
    import shutil as _shutil

    en_path = _shutil.which("yt-dlp")
    if en_path:
        return en_path
    candidatos = [
        Path(BASE_DIR) / "yt-dlp.exe",
        Path(sys.executable).resolve().parent / "yt-dlp.exe",
    ]
    for cand in candidatos:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _args_ytdlp_js_runtime() -> list[str]:
    """Si node/deno están instalados, los habilita para evitar fallos de extracción en YouTube."""
    import shutil as _shutil

    if _shutil.which('deno'):
        return []
    if _shutil.which('node'):
        return ['--js-runtimes', 'node']
    return []


def descargar_vod(url: str, video_path: Path) -> Path:
    if video_path.exists():
        print(f"⚡ El video ya está descargado. Reutilizando '{video_path.name}'.")
        return video_path
    os.makedirs(video_path.parent, exist_ok=True)
    print(f'⏳ Descargando VOD con yt-dlp: {url}')
    try:
        import yt_dlp
    except ImportError:
        exe = _resolver_ytdlp_bin()
        if not exe:
            raise RuntimeError(
                "No se encontró 'yt_dlp' integrado ni 'yt-dlp' en el PATH. "
                "Actualizá Kira Clips o instalá yt-dlp."
            )
        cmd = [
            exe,
            *_args_ytdlp_js_runtime(),
            '-f', 'bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b',
            '--merge-output-format', 'mp4',
            '--no-playlist',
            '--write-info-json',
        ]
        if FFMPEG_PATH:
            cmd += ['--ffmpeg-location', str(Path(FFMPEG_PATH).parent)]
        cmd += ['-o', str(video_path), url]
        subprocess.run(
            cmd,
            check=True,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        return video_path

    ydl_opts = {
        'format': 'bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b',
        'merge_output_format': 'mp4',
        'noplaylist': True,
        'writeinfojson': True,
        'outtmpl': str(video_path),
    }
    if FFMPEG_PATH:
        ydl_opts['ffmpeg_location'] = str(Path(FFMPEG_PATH).parent)
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])
    return video_path


def buscar_srt(video_path: Path, srt_propio: Path = None) -> Path | None:
    if srt_propio is not None and srt_propio.exists():
        return srt_propio
    carpeta = video_path.parent
    stem = video_path.stem
    patrones = [f'{stem}.srt', f'{stem}*.srt', f'*{stem}*.srt']
    for patron in patrones:
        coincidencias = sorted((p for p in carpeta.glob(patron) if p.is_file()))
        if coincidencias:
            return coincidencias[0]
    return None


def entrada_desde_url(url: str) -> dict:
    vid = ""
    try:
        import yt_dlp
    except ImportError:
        exe = _resolver_ytdlp_bin()
        if not exe:
            raise RuntimeError(
                "No se encontró 'yt_dlp' integrado ni 'yt-dlp' en el PATH. "
                "Actualizá Kira Clips o instalá yt-dlp."
            )
        cmd = [
            exe,
            *_args_ytdlp_js_runtime(),
            '--print', '%(id)s',
            '--no-playlist',
            '--skip-download',
            url,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        if proc.returncode != 0:
            raise RuntimeError(f'No se pudo obtener el ID del VOD: {proc.stderr}')
        vid = proc.stdout.strip().splitlines()[0].strip()
    else:
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'noplaylist': True,
            'skip_download': True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        vid = str((info or {}).get('id') or '').strip()
        if not vid:
            raise RuntimeError(f'No se pudo obtener el ID del VOD desde: {url}')
    video_path = VOD_DIR / f'{vid}.mp4'
    srt_path = VOD_DIR / f'{vid}.srt'
    return {'video': video_path, 'srt': srt_path, 'url': url}


def construir_cola(fuente: str) -> list[dict]:
    fuente = fuente.strip()
    if re.match('^https?://', fuente, re.IGNORECASE):
        return [entrada_desde_url(fuente)]
    ruta = Path(fuente)
    if ruta.is_dir():
        videos = sorted(
            (p for p in ruta.rglob('*') if p.is_file() and p.suffix.lower() in {'.mp4', '.mkv', '.webm'}),
            key=lambda p: p.name.lower(),
        )
        videos = [v for v in videos if CLIPS_DIR not in v.parents]
        return [{'video': v, 'srt': None, 'url': None} for v in videos]
    if ruta.is_file():
        return [{'video': ruta, 'srt': None, 'url': None}]
    return []


def _extraer_fecha_vod(video_path: Path | str | None) -> str:
    if video_path is not None:
        p = Path(video_path)
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", p.stem)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        try:
            if p.exists():
                dt = datetime.fromtimestamp(p.stat().st_mtime)
                return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return datetime.now().strftime("%Y-%m-%d")


def _buscar_clip_existente_por_tiempo(
    raiz_vod: Path,
    inicio: float,
    fin: float,
    tol_s: float = 12.0,
) -> Path | None:
    """Devuelve video.mp4 si ya existe un clip en `raiz_vod` que cubre el mismo tramo temporal."""
    if not raiz_vod.is_dir():
        return None
    for sub in sorted(raiz_vod.iterdir()):
        if not sub.is_dir() or not sub.name.startswith('Clip_'):
            continue
        vp = sub / 'video.mp4'
        mp = sub / 'metadata.json'
        if not vp.is_file() or vp.stat().st_size <= 0 or not mp.is_file():
            continue
        try:
            meta = json.loads(mp.read_text(encoding='utf-8'))
            if not isinstance(meta, dict) or meta.get('inicio') is None or meta.get('fin') is None:
                continue
            c_ini = float(meta['inicio'])
            c_fin = float(meta['fin'])
        except Exception:
            continue
        # Coincidencia exacta/cercana o solape significativo (>= 60% del clip más corto)
        if abs(c_ini - inicio) <= tol_s and abs(c_fin - fin) <= tol_s:
            return vp
        solape = min(fin, c_fin) - max(inicio, c_ini)
        dur_min = max(1.0, min(fin - inicio, c_fin - c_ini))
        if solape >= dur_min * 0.6:
            return vp
    return None


def generar_clip_ffmpeg(video_path: Path, corte: dict, indice: int, vod_id: str,
                        subcarpeta_partida: str | None = None) -> Path:
    inicio = max(0.0, float(corte['inicio']))
    fin = max(inicio, float(corte['fin']))
    duracion = max(fin - inicio, 1.0)
    base_titulo = str(corte.get('titulo_corto') or corte.get('titulo') or f'momento_{indice}')
    titulo = re.sub(r'[^\w\-]+', '_', base_titulo)[:60].strip('_')
    titulo = titulo or f'momento_{indice}'
    raiz_vod = CLIPS_DIR / vod_id
    if subcarpeta_partida:
        raiz_vod = raiz_vod / subcarpeta_partida
        try:
            raiz_vod.mkdir(parents=True, exist_ok=True)
            meta_partida_path = raiz_vod / 'metadata.json'
            meta_part = {}
            if meta_partida_path.exists():
                try:
                    cargado_p = json.loads(meta_partida_path.read_text(encoding='utf-8'))
                    if isinstance(cargado_p, dict):
                        meta_part = cargado_p
                except Exception:
                    meta_part = {}
            m_num = re.search(r'(\d+)', str(subcarpeta_partida))
            num_p = int(corte.get('numero_partida') or (int(m_num.group(1)) if m_num else 1))
            champ_p = str(corte.get('champion') or corte.get('campeon') or meta_part.get('campeon') or '').strip()
            fecha_p = str(corte.get('fecha') or meta_part.get('fecha') or _extraer_fecha_vod(video_path))
            meta_part.update({
                'campeon': champ_p,
                'numero_partida': num_p,
                'fecha': fecha_p,
                'game_id': str(corte.get('game_id') or meta_part.get('game_id') or ''),
                'vod_id': str(vod_id),
            })
            meta_partida_path.write_text(json.dumps(meta_part, indent=2, ensure_ascii=False), encoding='utf-8')
        except Exception:
            pass
    carpeta_clip = raiz_vod / f'Clip_{indice:02d}_{titulo}'
    output_path = carpeta_clip / 'video.mp4'
    tmp_path = carpeta_clip / 'video.part.mp4'
    if output_path.exists() and output_path.stat().st_size > 0:
        print(f"⚡ Ya existe el clip '{titulo}', se omite el render.")
        return output_path
    existente_por_tiempo = _buscar_clip_existente_por_tiempo(raiz_vod, inicio, fin)
    if existente_por_tiempo is not None:
        print(
            f"♻️ Ya existe un clip para {inicio:.1f}-{fin:.1f}s ({existente_por_tiempo.parent.name}), "
            f"se omite duplicado '{titulo}'."
        )
        return existente_por_tiempo
    ffmpeg_bin = str(FFMPEG_PATH or 'ffmpeg')
    cfg_render = _cargar_config_seguro()
    encoder = render_graficos._detectar_encoder_video(ffmpeg_bin)
    encoder_args = list(
        render_graficos._ENCODER_ARGS_MAP.get(
            encoder,
            render_graficos._ENCODER_ARGS_MAP.get('libx264', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21']),
        )
    )
    usar_radar = bool(cfg_render.get('camara_dirigida', globals().get('CAMARA_DIRIGIDA', True)))
    try:
        import perfiles_juego as _pj_r
        if not _pj_r.usa_radar_camara(cfg_render):
            usar_radar = False
    except Exception:
        pass
    seguir_dano = bool(cfg_render.get('radar_seguir_dano', globals().get('RADAR_SEGUIR_DANO', True)))
    crop_x_expr = None
    _rc_mod = globals().get('radar_camara')
    if usar_radar and _rc_mod is not None and callable(getattr(_rc_mod, 'obtener_trayectoria_clip', None)):
        try:
            momentos_rel = []
            for _clave_ev in ('ultimo_evento_clave', 'ultimo_evento', 'ultimo_evento_ts',
                              'fin_evento', 'evento_final', 'last_key_event'):
                _val_ev = corte.get(_clave_ev)
                if _val_ev is not None:
                    try:
                        _t_rel = float(_val_ev) - inicio
                        if 0.0 <= _t_rel <= duracion:
                            momentos_rel.append(_t_rel)
                        break
                    except (TypeError, ValueError):
                        pass
            puntos = _rc_mod.obtener_trayectoria_clip(
                video_path, inicio, fin,
                momentos_rel=momentos_rel or None,
                seguir_dano=seguir_dano,
            )
            if puntos:
                crop_x_expr = _rc_mod.trayectoria_a_expresion_ffmpeg(puntos)
                print(f"🎯 Radar de cámara activo ({len(puntos)} puntos clave) para '{titulo}'.")
        except Exception as e_rad:
            print(f"⚠️ Radar de cámara falló en '{titulo}' (usando encuadre estático): {e_rad}")
            crop_x_expr = None
    os.makedirs(carpeta_clip, exist_ok=True)
    fc_base = filtro_ffmpeg(config=cfg_render, crop_x_expr=crop_x_expr)
    wm_png_tmp = None
    extra_inputs = []
    if bool(cfg_render.get('mostrar_watermark', False)) and str(cfg_render.get('nombre_watermark') or '').strip():
        try:
            lay_wm = obtener_layout_activo(cfg_render)
            gp_y_wm = int(lay_wm.get('gameplay_y', 640) or 640)
            wm_cand = carpeta_clip / f'_tmp_wm_{os.getpid()}.png'
            res_wm = render_graficos.generar_watermark_overlay_png(
                cfg_render.get('plataforma_watermark', 'Twitch'),
                cfg_render.get('nombre_watermark', ''),
                wm_cand,
                gameplay_y=gp_y_wm,
                estilo_watermark=cfg_render.get('estilo_watermark'),
            )
            if res_wm and wm_cand.exists():
                wm_png_tmp = wm_cand
                extra_inputs = ['-i', str(wm_png_tmp)]
                fc_base = fc_base.rstrip(';') + ';[vout][1:v]overlay=0:0:format=auto,format=yuv420p[vout_wm]'
                vout_map = '[vout_wm]'
            else:
                vout_map = '[vout]'
        except Exception:
            vout_map = '[vout]'
    else:
        vout_map = '[vout]'

    normalizar_audio = bool(cfg_render.get('normalizar_audio_clips', False))

    def _armar_cmd_clip(args_enc: list[str], nombre_enc: str) -> list[str]:
        pix_fmt_out = 'nv12' if nombre_enc == 'h264_qsv' else 'yuv420p'
        # IMPORTANTE: -ss y -t ANTES de -i video_path acotan la decodificación de la entrada 0
        # (y nunca quedan pegados a extra_inputs como el PNG de watermark), y el segundo -t
        # antes de la salida blinda la duración final del muxer.
        af_args = ['-af', 'loudnorm=I=-14:TP=-1.5:LRA=11'] if normalizar_audio else []
        return [
            ffmpeg_bin, '-y',
            '-ss', f'{inicio:.3f}',
            '-t', f'{duracion:.3f}',
            '-i', str(video_path),
            *extra_inputs,
            '-filter_complex', fc_base,
            '-map', vout_map,
            '-map', '0:a:0?',
            '-t', f'{duracion:.3f}',
            '-ac', '2',
            *af_args,
            '-loglevel', 'error',
            *args_enc,
            '-pix_fmt', pix_fmt_out,
            '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart',
            str(tmp_path),
        ]

    try:
        es_tty = bool(sys.stdout is not None and sys.stdout.isatty())
    except Exception:
        es_tty = False

    timeout_render_s = max(180.0, duracion * 12.0)
    tiempo_inicio_render = time.time()

    def _correr_intento(cmd_intento: list[str]) -> tuple[int, str]:
        uso_cr = False
        siguiente_aviso_s = 10.0
        t0_intento = time.time()
        err_lines: collections.deque[str] = collections.deque(maxlen=80)
        proceso = subprocess.Popen(
            cmd_intento,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        t_err = None
        if getattr(proceso, 'stderr', None) is not None:
            def _drenar_stderr(pipe) -> None:
                try:
                    for raw in iter(pipe.readline, b''):
                        if not raw:
                            break
                        linea = raw.decode('utf-8', errors='replace').rstrip()
                        if linea:
                            err_lines.append(linea)
                except Exception:
                    pass
                finally:
                    try:
                        pipe.close()
                    except Exception:
                        pass

            t_err = threading.Thread(target=_drenar_stderr, args=(proceso.stderr,), daemon=True)
            t_err.start()

        timed_out = False
        try:
            while proceso.poll() is None:
                time.sleep(0.5)
                transcurrido = time.time() - tiempo_inicio_render
                if (time.time() - t0_intento) > timeout_render_s:
                    timed_out = True
                    try:
                        proceso.kill()
                    except Exception:
                        pass
                    break
                if es_tty:
                    try:
                        sys.stdout.write(f"⏱️  Renderizando clip '{titulo}'... {transcurrido:.0f}s\r")
                        sys.stdout.flush()
                        uso_cr = True
                    except Exception:
                        pass
                elif transcurrido >= siguiente_aviso_s:
                    print(f"⏱️  Renderizando clip '{titulo}'... {transcurrido:.0f}s")
                    siguiente_aviso_s = (int(transcurrido) // 10 + 1) * 10.0
            try:
                proceso.wait(timeout=5)
            except Exception:
                pass
            if t_err is not None:
                t_err.join(timeout=2.0)
        finally:
            if uso_cr:
                try:
                    sys.stdout.write('\n')
                    sys.stdout.flush()
                except Exception:
                    pass

        detalle_err = '\n'.join(err_lines).strip()
        if timed_out:
            detalle_err = (detalle_err + f'\nTimeout de render excedido ({timeout_render_s:.0f}s)').strip()
            return (-9, detalle_err)
        rc = proceso.returncode if proceso.returncode is not None else 1
        return (rc, detalle_err)

    cmd = _armar_cmd_clip(encoder_args, encoder)
    try:
        rc, detalle_err = _correr_intento(cmd)
        if rc != 0 and encoder != 'libx264':
            print(f"⚠️ Encoder '{encoder}' falló en '{titulo}' (código {rc}); reintentando con libx264...")
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            fallback_args = list(
                render_graficos._ENCODER_ARGS_MAP.get(
                    'libx264', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21']
                )
            )
            cmd = _armar_cmd_clip(fallback_args, 'libx264')
            rc, detalle_err = _correr_intento(cmd)
        if rc != 0:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            if detalle_err:
                print(f"❌ FFmpeg error en '{titulo}': {detalle_err[-400:]}")
            raise subprocess.CalledProcessError(rc, cmd, stderr=detalle_err)
        os.replace(tmp_path, output_path)
    finally:
        if wm_png_tmp is not None:
            try:
                wm_png_tmp.unlink(missing_ok=True)
            except OSError:
                pass
    tiempo_render = time.time() - tiempo_inicio_render
    print(f"✅ Clip '{titulo}' generado en {tiempo_render:.1f}s")
    return output_path


def crear_subtitulos_clip(srt_path: Path, inicio: float, fin: float, destino: Path, bloques_cache: list = None) -> Path:
    if bloques_cache is not None:
        bloques = bloques_cache
    else:
        with open(srt_path, 'r', encoding='utf-8-sig') as f:
            texto = f.read()
        bloques = _parsear_srt(texto)
    seleccion = [b for b in bloques if b['inicio'] < fin and b['fin'] > inicio]
    lineas_srt = []
    for i, b in enumerate(seleccion, start=1):
        nuevo_inicio = max(b['inicio'] - inicio, 0.0)
        nuevo_fin = max(b['fin'] - inicio, 0.0)
        h1, m1, s1 = (int(nuevo_inicio // 3600), int(nuevo_inicio % 3600 // 60), int(nuevo_inicio % 60))
        ms1 = int(round(nuevo_inicio % 1 * 1000))
        h2, m2, s2 = (int(nuevo_fin // 3600), int(nuevo_fin % 3600 // 60), int(nuevo_fin % 60))
        ms2 = int(round(nuevo_fin % 1 * 1000))
        lineas_srt.append(f"{i}\n{h1:02d}:{m1:02d}:{s1:02d},{ms1:03d} --> {h2:02d}:{m2:02d}:{s2:02d},{ms2:03d}\n{b['texto']}")
    contenido = '\n\n'.join(lineas_srt)
    if contenido:
        contenido += '\n'
    destino.mkdir(parents=True, exist_ok=True)
    ruta_srt = destino / 'subtitulos.srt'
    with open(ruta_srt, 'w', encoding='utf-8') as f:
        f.write(contenido)
    return ruta_srt


def _hashtags_para_perfil_activo() -> str:
    """Devuelve HASHTAGS de LoL o los hashtags_base del perfil activo para Valorant/Otros."""
    try:
        import perfiles_juego as _pj_h
        pj = _pj_h.obtener_perfil_juego(_cargar_config_seguro())
        if pj.get('id') != 'lol':
            tags = [str(t).strip() for t in (pj.get('hashtags_base') or []) if str(t).strip()]
            if tags:
                return ' '.join(tags).lower()
    except Exception:
        pass
    return HASHTAGS


def guardar_metadatos(carpeta_clip: Path, titulo: str, razon: str, corte: dict | None = None) -> Path:
    """Escribe metadata.txt y metadata.json en la carpeta del clip con copy y ganchos para Galería/TikTok/Shorts."""
    meta_path = carpeta_clip / 'metadata.txt'
    razon_limpia = str(razon or '').strip()
    if razon_limpia.lower().startswith('detectado por'):
        razon_limpia = ''
    if not razon_limpia and isinstance(corte, dict):
        razon_limpia = str(corte.get('descripcion') or '').strip()
    razon_limpia = razon_limpia or 'Momento destacado del VOD.'
    hashtags_activos = _hashtags_para_perfil_activo()
    contenido = f'TÍTULO:\n{titulo}\n\nDESCRIPCIÓN / RAZÓN:\n{razon_limpia}\n\nHASHTAGS:\n{hashtags_activos}\n'
    carpeta_clip.mkdir(parents=True, exist_ok=True)
    with open(meta_path, 'w', encoding='utf-8') as f:
        f.write(contenido)
    if isinstance(corte, dict):
        json_path = carpeta_clip / 'metadata.json'
        existente = {}
        if json_path.exists():
            try:
                existente = json.loads(json_path.read_text(encoding='utf-8'))
                if not isinstance(existente, dict):
                    existente = {}
            except Exception:
                existente = {}
        ganchos = corte.get('ganchos') if isinstance(corte.get('ganchos'), list) else existente.get('ganchos', [])
        champ = str(corte.get('champion') or corte.get('campeon') or existente.get('campeon') or '').strip()
        ev_obj = corte.get('evento') if isinstance(corte.get('evento'), dict) else {}
        tipo_ev = str(
            corte.get('tipo_evento') or ev_obj.get('resumen') or ev_obj.get('etiqueta') or existente.get('evento') or ''
        ).strip()
        num_partida_val = corte.get('numero_partida') or existente.get('numero_partida')
        if not num_partida_val:
            m_np = re.search(r'(?:Partida_|Game\s+)(\d+)', carpeta_clip.parent.name, re.IGNORECASE)
            num_partida_val = int(m_np.group(1)) if m_np else 1
        fecha_val = str(corte.get('fecha') or existente.get('fecha') or '').strip()
        if not fecha_val:
            for anc in (carpeta_clip.parent.name, carpeta_clip.parent.parent.name if carpeta_clip.parent.parent else ''):
                m_f = re.search(r'(\d{4}-\d{2}-\d{2})', str(anc))
                if m_f:
                    fecha_val = m_f.group(1)
                    break
        if not fecha_val:
            fecha_val = datetime.now().strftime('%Y-%m-%d')
        gancho_ov = str(
            corte.get('gancho_overlay') or corte.get('texto_portada') or existente.get('gancho_overlay') or ''
        ).strip()
        cta_ov = str(
            corte.get('cta_overlay') or corte.get('cta') or existente.get('cta_overlay') or ''
        ).strip()
        momentos_rel: list[float] | None = None
        raw_moms = corte.get('momentos')
        if isinstance(raw_moms, list) and raw_moms and corte.get('inicio') is not None:
            try:
                ini_c = float(corte.get('inicio'))
                fin_c = float(corte.get('fin')) if corte.get('fin') is not None else None
                dur_c = max(0.0, fin_c - ini_c) if fin_c is not None else None
                calc_moms: list[float] = []
                for t_m in raw_moms:
                    try:
                        rel_m = round(float(t_m) - ini_c, 2)
                    except (TypeError, ValueError):
                        continue
                    if rel_m >= 0.0 and (dur_c is None or rel_m <= dur_c):
                        calc_moms.append(rel_m)
                momentos_rel = sorted(set(calc_moms))
            except (TypeError, ValueError):
                momentos_rel = None
        if momentos_rel is None and isinstance(corte.get('momentos_rel'), list):
            try:
                momentos_rel = [round(float(x), 2) for x in corte['momentos_rel']]
            except (TypeError, ValueError):
                momentos_rel = None
        if momentos_rel is None and isinstance(existente.get('momentos_rel'), list):
            momentos_rel = list(existente['momentos_rel'])
        if momentos_rel is None:
            momentos_rel = []
        payload = {
            **existente,
            'titulo': titulo,
            'titulo_corto': str(corte.get('titulo_corto') or titulo),
            'titulo_yt': str(existente.get('titulo_yt') or titulo),
            'descripcion': razon_limpia,
            'razon': razon_limpia,
            'ganchos': [str(g).strip() for g in (ganchos or []) if str(g).strip()][:3],
            'campeon': champ,
            'champion': champ,
            'campeon_fuente': corte.get('campeon_fuente') or existente.get('campeon_fuente') or '',
            'numero_partida': int(num_partida_val),
            'fecha': fecha_val,
            'evento': tipo_ev,
            'victimas': corte.get('victimas') or ev_obj.get('victimas') or [],
            'asistencias': int(corte.get('asistencias_count') or ev_obj.get('asistencias') or 0),
            'minuto_partida': corte.get('minuto_partida') or '',
            'game_id': str(corte.get('game_id') or existente.get('game_id') or ''),
            'score': corte.get('score'),
            'es_teamfight': bool(corte.get('es_teamfight')),
            'inicio': corte.get('inicio'),
            'fin': corte.get('fin'),
            'momentos_rel': momentos_rel,
            'hashtags': hashtags_activos,
        }
        if isinstance(corte.get('sugerencia_ritmo'), dict):
            payload['sugerencia_ritmo'] = corte['sugerencia_ritmo']
        if gancho_ov:
            payload['gancho'] = gancho_ov
            payload['gancho_overlay'] = gancho_ov
            payload['texto_portada'] = gancho_ov
        if cta_ov:
            payload['cta'] = cta_ov
            payload['cta_overlay'] = cta_ov
        vod_orig_val = str(corte.get('vod_origen') or existente.get('vod_origen') or '').strip()
        if vod_orig_val:
            payload['vod_origen'] = vod_orig_val
        if corte.get('habilidades_casts') is not None:
            payload['habilidades_casts'] = int(corte['habilidades_casts'])
        elif 'habilidades_casts' in existente:
            payload['habilidades_casts'] = existente['habilidades_casts']
        if corte.get('habilidades_aplicadas') is not None:
            payload['habilidades_aplicadas'] = bool(corte['habilidades_aplicadas'])
        elif 'habilidades_aplicadas' in existente:
            payload['habilidades_aplicadas'] = bool(existente['habilidades_aplicadas'])
        try:
            json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')
        except OSError:
            pass
    return meta_path


def cargar_cortes_cache(video_path: Path) -> list | None:
    """Devuelve los cortes guardados de una corrida anterior, o None si no hay caché válida."""
    ruta = video_path.with_suffix('.cortes.json')
    if not ruta.exists():
        return None
    try:
        datos = json.loads(ruta.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    return datos if isinstance(datos, list) and datos else None


def guardar_cortes_cache(video_path: Path, cortes: list) -> None:
    ruta = video_path.with_suffix('.cortes.json')
    try:
        ruta.write_text(json.dumps(cortes, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError as e:
        print(f'⚠️ No se pudo guardar la caché de cortes ({e}).')


# ------------------------------------------------------------------ Helpers de selección, carpetas, visión y duración
def _aplicar_campeon_manual(cortes, config=None):
    manual = obtener_campeon_manual(config)
    if not manual:
        return False
    for c in (cortes or []):
        if isinstance(c, dict):
            c["campeon"] = manual
            c["champion"] = manual
            c["campeon_fuente"] = "manual"
    return True


def _resolver_campeon_unico(cortes):
    if _aplicar_campeon_manual(cortes):
        return
    by_game = {}
    for c in (cortes or []):
        by_game.setdefault(c.get("game_id"), []).append(c)
    for _gid, lst in by_game.items():
        champ = None
        fuente = None
        for c in lst:
            if c.get("campeon"):
                champ = c["campeon"]
                fuente = c.get("campeon_fuente", "vision")
                break
        if champ:
            for c in lst:
                c["campeon"] = champ
                c["campeon_fuente"] = fuente
                c["champion"] = champ


def _grilla_es_gris(ruta):
    try:
        from PIL import Image
        im = Image.open(ruta).convert("RGB")
        pix = list(im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata())
        if not pix:
            return False
        means = [sum(p[ch] for p in pix) / len(pix) for ch in (0, 1, 2)]
        if max(means) - min(means) >= 10:
            return False
        return True
    except Exception:
        return False


def _extraer_grilla(*a, **k):
    return None


def calcular_score_evento(tipo, stolen=False, kills_ventana=0, enemigos_muertos=0, aliados=0, enemigos=0, **kw):
    t = (tipo or "").upper()
    if "BARON" in t:
        base = 7.0 if stolen else 5.0
        base += float(kills_ventana) * 1.2
        if stolen and kills_ventana and kills_ventana >= 3:
            base += 1.0
        return min(10.0, base)
    if "DOUBLE" in t:
        score = 7.0 + float(enemigos) * 0.5 + (3.0 - float(aliados)) * 0.3
        return max(8.6, min(10.0, score))
    return 5.0


def seleccionar_top_clips(clips, top_n=0, score_minimo=6.2, **kw):
    def _sc(c):
        v = c.get("score_vision")
        if v is None:
            v = c.get("score", 0)
        return v if v is not None else 0

    lista = list(clips or [])
    entraron = len(lista)
    filtrados = [c for c in lista if _sc(c) >= score_minimo]
    desc_score = entraron - len(filtrados)
    filtrados.sort(key=_sc, reverse=True)
    tope_eff = int(top_n or 0)
    desc_tope = 0
    if tope_eff > 0 and len(filtrados) > tope_eff:
        desc_tope = len(filtrados) - tope_eff
        filtrados = filtrados[:tope_eff]
    sufijo = ", sin recortes" if (desc_score == 0 and desc_tope == 0) else ""
    print(
        f"🎯 Selección final: {entraron} → {len(filtrados)} "
        f"(score_minimo={score_minimo:.1f}: -{desc_score}, tope={tope_eff}: -{desc_tope}{sufijo})"
    )
    return filtrados


def detectar_vods_listos_en_raiz(vods, segundos_estabilidad=10, estado_previo=None):
    if estado_previo is None:
        estado_previo = {}
    listos = []
    now = time.time()
    exts_video = {'.mp4', '.mkv', '.mov', '.ts', '.flv', '.avi'}
    try:
        exts_video |= {str(e).lower() for e in VIDEO_EXTS}
    except Exception:
        pass
    try:
        for p in Path(vods).iterdir():
            try:
                if not p.is_file():
                    continue
            except OSError:
                continue
            ext = p.suffix.lower()
            if ext not in exts_video:
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            st = estado_previo.get(str(p))
            if st is None or st[0] != size:
                estado_previo[str(p)] = (size, now)
            else:
                if now - st[1] >= segundos_estabilidad:
                    listos.append(str(p))
    except Exception:
        pass
    return listos


def nombre_carpeta_vod(video_path):
    p = Path(video_path)
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})[ _](\d{2})-(\d{2})-(\d{2})", p.stem)
    if m:
        _y, mo, d, h, _mi, _s = m.groups()
        return "VOD_%s-%s_%shs" % (d, mo, h)
    try:
        dt = datetime.fromtimestamp(p.stat().st_mtime)
        return "VOD_%02d-%02d_%02dhs" % (dt.day, dt.month, dt.hour)
    except Exception:
        dt = datetime.now()
        return "VOD_%02d-%02d_%02dhs" % (dt.day, dt.month, dt.hour)


def resolver_carpeta_vod(video_path, mover=True):
    video = Path(video_path)
    if video.parent.name.startswith("VOD_"):
        return video.parent
    nombre = nombre_carpeta_vod(video)
    carpeta = video.parent / nombre
    carpeta.mkdir(parents=True, exist_ok=True)
    if mover:
        dest = carpeta / video.name
        if video.exists() and not dest.exists():
            try:
                video.rename(dest)
            except Exception:
                pass
        try:
            for side in list(video.parent.glob(video.stem + ".*")):
                if side == video:
                    continue
                sdest = carpeta / side.name
                if side.exists() and not sdest.exists():
                    side.rename(sdest)
        except Exception:
            pass
    return carpeta


def resolver_carpeta_partida(campeon=None, fecha=None, game_id=None, clips_dir=None, crear=True,
                             campeon_fuente=None, fuente=None, **kw):
    if isinstance(campeon, dict):
        c = campeon
        campeon = c.get("campeon") or c.get("champion") or c.get("campeon")
        if campeon_fuente is None:
            campeon_fuente = c.get("campeon_fuente") or c.get("fuente") or c.get("fuente_campeon")
    if campeon_fuente is None:
        campeon_fuente = fuente if fuente is not None else kw.get("campeon_fuente", kw.get("fuente", kw.get("fuente_campeon")))
    if isinstance(kw.get("corte"), dict) and campeon_fuente is None:
        campeon_fuente = (kw.get("corte") or {}).get("campeon_fuente")

    campeon_txt = str(campeon or "").strip()
    fuente_txt = str(campeon_fuente or "").strip().lower()
    allowed = fuente_txt in ("riot", "logger", "manual") and campeon_txt.lower() not in ("", "unknown", "none", "desconocido")

    if allowed:
        prefijo = "%s Game" % campeon_txt
    else:
        prefijo = "Partida"

    base = Path(clips_dir) if clips_dir is not None else Path(CLIPS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    game_number = None
    if base.exists():
        for d in base.iterdir():
            if not d.is_dir():
                continue
            if not d.name.startswith(prefijo + " "):
                continue
            if not d.name.endswith(" %s" % fecha):
                continue
            meta_path = d / "metadata.json"
            if meta_path.exists():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if game_id is not None and meta.get("game_id") == game_id:
                        m = re.search(r"Game (\d+)", d.name)
                        if m:
                            game_number = int(m.group(1))
                            break
                        m2 = re.search(r"Partida (\d+)", d.name)
                        if m2:
                            game_number = int(m2.group(1))
                            break
                except Exception:
                    pass
    if game_number is None:
        existentes = 0
        if base.exists():
            for d in base.iterdir():
                if d.is_dir() and d.name.startswith(prefijo + " ") and d.name.endswith(" %s" % fecha):
                    existentes += 1
        game_number = existentes + 1
    if allowed:
        name = "%s Game %d %s" % (campeon_txt, game_number, fecha)
    else:
        name = "Partida %d %s" % (game_number, fecha)
    carpeta = base / name
    if crear:
        carpeta.mkdir(parents=True, exist_ok=True)
        meta = {
            "game_id": game_id,
            "campeon": (campeon_txt if allowed else None),
            "numero_partida": int(game_number),
            "fecha": fecha,
            "campeon_fuente": (fuente_txt or None),
        }
        try:
            (carpeta / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
        except Exception:
            pass
    return carpeta


def nombre_partida(video, corte):
    video = Path(video)
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", video.stem)
    if m:
        fecha = "%s-%s" % (m.group(3), m.group(2))
    else:
        try:
            dt = datetime.fromtimestamp(video.stat().st_mtime)
            fecha = "%02d-%02d" % (dt.day, dt.month)
        except Exception:
            dt = datetime.now()
            fecha = "%02d-%02d" % (dt.day, dt.month)
    corte = corte or {}
    campeon = corte.get("champion") or corte.get("campeon") or "Unknown"
    return "%s Game 1 %s" % (campeon, fecha)


def _fmt_tiempo_overlay(valor: float) -> str:
    v = round(max(0.0, float(valor)), 2)
    return f"{v:g}"


def inyectar_overlays_clip(video, gancho_texto=None, cta_texto=None, config=None, forzar=False, **kw):
    """Quema Gancho inicial (tarjeta superior redondeada) y/o CTA de cierre (píldora inferior) como PNG RGBA.

    - Si ``forzar=True``, ignora ``modo_margen_manual`` y los switches ``quemar_gancho_video`` /
      ``quemar_cta_cierre`` siempre que ``gancho_texto`` o ``cta_texto`` tengan contenido.
    - Si existe respaldo ``<clip>.orig.mp4``, restaura primero desde ese archivo limpio para no
      encimar textos previos; si no existe, crea ``<clip>.orig.mp4`` la primera vez.
    """
    import shutil as _shutil

    video = Path(video)
    if not video.exists():
        raise FileNotFoundError(f"No existe el video: {video}")

    try:
        cfg_base = config if isinstance(config, dict) else _cargar_config_seguro()
    except Exception:
        cfg_base = {}
    cfg = merge_config_defaults(cfg_base)

    gancho = sanitizar_texto_overlay(gancho_texto) if gancho_texto else ""
    cta = sanitizar_texto_overlay(cta_texto) if cta_texto else ""

    if forzar:
        quemar_gancho = bool(gancho)
        quemar_cta = bool(cta)
    else:
        quemar_gancho = bool(gancho) and bool(cfg.get("quemar_gancho_video", True))
        quemar_cta = bool(cta) and bool(cfg.get("quemar_cta_cierre", True))

    backup = video.with_name(video.stem + ".orig" + video.suffix)
    try:
        if backup.exists() and backup.stat().st_size > 0:
            _shutil.copy2(backup, video)
        elif not backup.exists() and video.stat().st_size > 0:
            _shutil.copy2(video, backup)
    except Exception as e_bak:
        print(f"[Overlay] Aviso gestionando respaldo .orig.mp4: {e_bak}")

    est_txt_ov = render_graficos.obtener_estilo_texto_activo(cfg)
    usar_barra_ov = bool(est_txt_ov.get("barra_progreso", False))
    usar_zoom_ov = bool(est_txt_ov.get("micro_zoom_auto", False))
    col_acento_ov = str(est_txt_ov.get("color_acento") or "#C8AA6E")
    momento_clave_s = kw.get("momento_clave_s")

    if not quemar_gancho and not quemar_cta and not usar_barra_ov and not usar_zoom_ov:
        return video

    ffprobe_bin = str(FFPROBE_PATH or "ffprobe")
    dur = 14.5
    try:
        r = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        dur_leida = float((r.stdout or "").strip())
        if dur_leida > 0:
            dur = dur_leida
    except Exception:
        pass

    try:
        lay = obtener_layout_activo(cfg)
        gameplay_y = int(lay.get("gameplay_y", 590) or 590)
    except Exception:
        gameplay_y = 590

    hook_png = video.parent / f"_overlay_hook_{video.stem}.png"
    cta_png = video.parent / f"_overlay_cta_{video.stem}.png"
    salida_tmp = video.with_name(video.stem + ".overlay_tmp" + video.suffix)

    try:
        if quemar_gancho:
            res_h = generar_overlay_png(
                gancho, hook_png, gameplay_y=min(gameplay_y, 620), estilo="gancho"
            )
            if not res_h or not hook_png.exists():
                quemar_gancho = False
        if quemar_cta:
            res_c = generar_overlay_png(
                cta, cta_png, gameplay_y=1540, font_size=40, estilo="cta"
            )
            if not res_c or not cta_png.exists():
                quemar_cta = False

        if not quemar_gancho and not quemar_cta and not usar_barra_ov and not usar_zoom_ov:
            return video

        hook_fin = min(dur, 3.2 if forzar else 2.5)
        cta_dur = 2.8 if forzar else 2.2
        cta_ini = max(0.0, round(dur - cta_dur, 2))
        filtro_zoom_ov = None
        if usar_zoom_ov:
            t_clave_z = float(momento_clave_s) if momento_clave_s is not None else round(dur * 0.55, 2)
            filtro_zoom_ov = render_graficos.construir_filtro_micro_zoom(t_clave_z, dur, factor=1.15)
        filtro_barra_ov = render_graficos.construir_filtro_barra_progreso(dur, col_acento_ov) if usar_barra_ov else None

        ffmpeg_bin = str(FFMPEG_PATH or "ffmpeg")
        try:
            enc = _detectar_encoder_video(ffmpeg_bin)
        except Exception:
            enc = "libx264"
        enc_map = getattr(render_graficos, "_ENCODER_ARGS_MAP", {})
        enc_args = list(enc_map.get(enc, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]))

        def _armar_cmd(argumentos_encoder: list[str]) -> list[str]:
            cmd = [ffmpeg_bin, "-y", "-i", str(video)]
            partes = []
            last = "0:v"
            idx = 1
            if filtro_zoom_ov:
                out_z = "vz" if (quemar_gancho or quemar_cta or filtro_barra_ov) else "vout"
                partes.append(f"[{last}]{filtro_zoom_ov}[{out_z}]")
                last = out_z
            if quemar_gancho:
                h_fade = min(0.15, max(0.05, hook_fin * 0.20))
                h_out_st = max(0.0, hook_fin - h_fade)
                cmd += ["-loop", "1", "-t", f"{hook_fin + 0.20:.2f}", "-i", str(hook_png)]
                out_lbl = "v1" if (quemar_cta or filtro_barra_ov) else "vout"
                partes.append(
                    f"[{idx}:v]format=rgba,fade=t=in:st=0:d={h_fade:.2f}:alpha=1,"
                    f"fade=t=out:st={h_out_st:.2f}:d={h_fade:.2f}:alpha=1[hf]"
                )
                partes.append(
                    f"[{last}][hf]overlay=0:0:eof_action=pass:enable='between(t,0,{_fmt_tiempo_overlay(hook_fin)})':format=auto[{out_lbl}]"
                )
                last = out_lbl
                idx += 1
            if quemar_cta:
                c_dur = max(0.4, dur - cta_ini)
                c_fade = min(0.15, max(0.05, c_dur * 0.20))
                c_out_st = max(cta_ini, dur - c_fade)
                cmd += ["-itsoffset", f"{cta_ini:.2f}", "-loop", "1", "-t", f"{c_dur + 0.20:.2f}", "-i", str(cta_png)]
                out_c = "v2" if filtro_barra_ov else "vout"
                partes.append(
                    f"[{idx}:v]format=rgba,fade=t=in:st={cta_ini:.2f}:d={c_fade:.2f}:alpha=1,"
                    f"fade=t=out:st={c_out_st:.2f}:d={c_fade:.2f}:alpha=1[cf]"
                )
                partes.append(
                    f"[{last}][cf]overlay=0:0:eof_action=pass:enable='between(t,{_fmt_tiempo_overlay(cta_ini)},{_fmt_tiempo_overlay(dur)})':format=auto[{out_c}]"
                )
                last = out_c
                idx += 1
            if filtro_barra_ov:
                partes.append(f"[{last}]{filtro_barra_ov}[vout]")
                last = "vout"
            fc = ";".join(partes)
            return cmd + [
                "-filter_complex", fc,
                "-map", "[vout]",
                "-map", "0:a?",
                *argumentos_encoder,
                "-pix_fmt", "yuv420p",
                "-c:a", "copy",
                "-movflags", "+faststart",
                str(salida_tmp),
            ]

        proc = subprocess.run(
            _armar_cmd(enc_args),
            capture_output=True,
            text=True,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        if proc.returncode != 0 and enc != "libx264":
            proc = subprocess.run(
                _armar_cmd(["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]),
                capture_output=True,
                text=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
        if proc.returncode != 0:
            detalle_err = (proc.stderr or proc.stdout or "Error desconocido en FFmpeg").strip()
            raise RuntimeError(f"FFmpeg no pudo quemar el overlay: {detalle_err[-300:]}")

        if salida_tmp.exists() and salida_tmp.stat().st_size > 0:
            ultimo_err = None
            import gc as _gc_rep
            for intento in range(10):
                try:
                    os.replace(salida_tmp, video)
                    ultimo_err = None
                    break
                except OSError as e_rep:
                    ultimo_err = e_rep
                    _gc_rep.collect()
                    time.sleep(0.3 if intento < 5 else 0.5)
            if ultimo_err is not None:
                raise ultimo_err
        return video
    finally:
        for tmp_f in (hook_png, cta_png, salida_tmp):
            try:
                if tmp_f.exists():
                    tmp_f.unlink()
            except OSError:
                pass


def recortar_duracion_maxima(corte, tope=DURACION_TOPE_AUTO, **kw):
    if not isinstance(corte, dict):
        return corte
    inicio = corte.get("t_start", corte.get("inicio", 0))
    fin = corte.get("t_end", corte.get("fin", inicio))
    try:
        inicio = float(inicio)
    except (TypeError, ValueError):
        inicio = 0.0
    try:
        fin = float(fin)
    except (TypeError, ValueError):
        fin = inicio
    tope = float(tope)
    ultimo_evento_clave = None
    for key in ("ultimo_evento_clave", "ultimo_evento", "ultimo_evento_ts",
                "ultimo_clave", "fin_evento", "evento_final", "last_key_event",
                "ultimo_evento_key"):
        if key in corte and corte.get(key) is not None:
            try:
                ultimo_evento_clave = float(corte.get(key))
                break
            except (TypeError, ValueError):
                continue
    if ultimo_evento_clave is None:
        for key in ("ultimo_evento_clave", "ultimo_evento", "ultimo_evento_ts"):
            if key in (kw or {}) and kw.get(key) is not None:
                try:
                    ultimo_evento_clave = float(kw.get(key))
                    break
                except (TypeError, ValueError):
                    continue
    if ultimo_evento_clave is not None:
        min_fin = ultimo_evento_clave + 3.0
        if fin < min_fin:
            fin = min_fin
    if fin - inicio > tope:
        inicio = max(0.0, fin - tope)
    if fin - inicio > tope:
        fin = inicio + tope
        if ultimo_evento_clave is not None:
            min_fin = ultimo_evento_clave + 3.0
            if fin < min_fin:
                fin = min_fin
                inicio = max(0.0, fin - tope)
    corte["inicio"] = inicio
    corte["fin"] = fin
    corte["t_start"] = inicio
    corte["t_end"] = fin
    return corte


def verificar_con_vision(video_path, cands, meta=None, duracion=0, tmp_dir=None, cache_path=None, **kw):
    res = {}
    if not globals().get("VISION_ACTIVADA", True):
        return res
    providers = globals().get("VISION_PROVIDERS", [])
    if not providers:
        return res
    for c in (cands or []):
        try:
            grilla = _extraer_grilla(video_path, c, duracion, tmp_dir)
        except Exception:
            grilla = None
        if grilla is None:
            grilla = video_path
        try:
            if _grilla_es_gris(grilla):
                continue
        except Exception:
            pass
        try:
            datos = _pedir_json_ia("vision", etiqueta="vision", vision=True)
        except TypeError:
            try:
                datos = _pedir_json_ia(["vision"], etiqueta="vision", vision=True)
            except Exception:
                datos = None
        if isinstance(datos, list):
            for d in datos:
                if isinstance(d, dict) and "id" in d:
                    res[d["id"]] = d
    return res


def asignar_game_ids_a_cortes(cortes: list | None = None, gap_nueva_partida_s: float = 300.0, *a, **k):
    """Asigna identificadores de partida cuando no provienen del logger (separación > 5 min o cambio de campeón)."""
    if not isinstance(cortes, list) or not cortes:
        return cortes
    ordenados = sorted(
        [c for c in cortes if isinstance(c, dict)],
        key=lambda c: float(c.get("inicio") or 0.0),
    )
    partida_idx = 1
    prev_fin = None
    prev_champ = None
    for c in ordenados:
        gid = str(c.get("game_id") or "").strip()
        champ = str(c.get("champion") or c.get("campeon") or "").strip()
        ini = float(c.get("inicio") or 0.0)
        fin = float(c.get("fin") or ini)
        if not gid:
            cambio_champ = bool(prev_champ and champ and champ.lower() != prev_champ.lower())
            gap_largo = prev_fin is not None and (ini - prev_fin) > float(gap_nueva_partida_s)
            if cambio_champ or gap_largo:
                partida_idx += 1
            c["game_id"] = f"partida_auto_{partida_idx:02d}"
            c["match_id"] = c["game_id"]
        prev_fin = max(prev_fin or 0.0, fin)
        if champ:
            prev_champ = champ
    return cortes


def _planificar_subcarpetas_partidas(cortes: list[dict]) -> list[tuple[dict, str | None, int]]:
    """Devuelve [(corte, subcarpeta_partida_o_None, indice_clip_en_partida), ...] respetando el orden cronológico.

    Si el VOD contiene más de una partida (distintos game_id/.jsonl o cambios de campeón como Jax, Aurora, Zaahen),
    asigna `Partida_01_<Campeon>`, `Partida_02_<Campeon>`, etc. y reinicia `Clip_01`, `Clip_02` en cada una."""
    if not cortes:
        return []
    asignar_game_ids_a_cortes(cortes)
    orden_cronologico = sorted(cortes, key=lambda c: float(c.get("inicio") or 0.0))

    secuencia_partidas: list[tuple[str, str]] = []
    clave_por_id_corte: dict[int, tuple[str, str]] = {}
    ultimo_par = None
    tramo = 0
    for c in orden_cronologico:
        gid = str(c.get("game_id") or "").strip()
        champ_raw = str(c.get("champion") or c.get("campeon") or "").strip()
        par_base = (gid, champ_raw.lower())
        if gid:
            clave = (gid, champ_raw or "Partida")
        else:
            if ultimo_par is None or par_base != ultimo_par:
                tramo += 1
            clave = (f"tramo_{tramo:02d}", champ_raw or "Partida")
        ultimo_par = par_base
        clave_por_id_corte[id(c)] = clave
        if not any(k[0] == clave[0] and k[1].lower() == clave[1].lower() for k in secuencia_partidas):
            secuencia_partidas.append(clave)

    multi_partida = len(secuencia_partidas) > 1
    subcarpeta_por_clave: dict[tuple[str, str], str | None] = {}
    numero_por_clave: dict[tuple[str, str], int] = {}
    for num, clave in enumerate(secuencia_partidas, start=1):
        numero_por_clave[clave] = num
        if not multi_partida:
            subcarpeta_por_clave[clave] = None
            continue
        champ_txt = clave[1]
        if champ_txt.lower() in ("", "campeón", "campeon", "unknown", "none", "partida"):
            nombre_sub = f"Partida_{num:02d}"
        else:
            champ_limpio = re.sub(r"[^\w\-]+", "_", champ_txt).strip("_") or "Campeon"
            nombre_sub = f"Partida_{num:02d}_{champ_limpio}"
        subcarpeta_por_clave[clave] = nombre_sub

    contadores: dict[str | None, int] = {}
    plan: list[tuple[dict, str | None, int]] = []
    for c in orden_cronologico:
        clave = clave_por_id_corte[id(c)]
        clave_match = next(
            (k for k in subcarpeta_por_clave if k[0] == clave[0] and k[1].lower() == clave[1].lower()),
            clave,
        )
        sub = subcarpeta_por_clave.get(clave_match)
        c["numero_partida"] = numero_por_clave.get(clave_match, 1)
        contadores[sub] = contadores.get(sub, 0) + 1
        plan.append((c, sub, contadores[sub]))
    return plan


# ------------------------------------------------------------------ Pipeline principal por VOD
def formatear_resumen_etapas_vod(tiempos: dict, total_s: float | None = None) -> str:
    """Formatea el resumen de tiempos por etapa al final de procesar_vod."""
    orden = ("Whisper", "Eventos", "Visión", "Cortes", "Render")
    vals = {k: max(0.0, float((tiempos or {}).get(k) or 0.0)) for k in orden}
    suma = sum(vals.values())
    tot = max(0.0, float(total_s)) if total_s is not None else suma
    base_pct = tot if tot > 0.0 else suma
    partes = []
    for k in orden:
        pct = (vals[k] / base_pct * 100.0) if base_pct > 0.0 else 0.0
        partes.append(f"{k} {_fmt_dur(vals[k])} ({pct:.1f}%)")
    return f"⏱️ Resumen por etapa (total {_fmt_dur(tot)}): " + " | ".join(partes)


def procesar_vod(entry: dict) -> list:
    video_path: Path = entry.get('video')
    srt_path = entry.get('srt')
    if not video_path.exists():
        video_path = descargar_vod(entry.get('url'), entry.get('video'))
    srt_path = buscar_srt(video_path, srt_path)
    print(f'\n🎬 Procesando VOD: {video_path.name}')
    t_vod_0 = time.perf_counter()
    tiempos_etapas = {"Whisper": 0.0, "Eventos": 0.0, "Visión": 0.0, "Cortes": 0.0, "Render": 0.0}
    try:
        detector_jugadas.ULTIMOS_TIEMPOS_CLIENTE.update(
            {"Whisper": 0.0, "Eventos": 0.0, "Visión": 0.0, "Cortes": 0.0}
        )
    except Exception:
        pass
    duracion_total = obtener_duracion_video(video_path)
    try:
        _cfg_tope = _cargar_config_seguro()
    except Exception:
        _cfg_tope = {}
    try:
        tope_duracion = float(duracion_tope_efectivo(_cfg_tope))
    except Exception:
        tope_duracion = 45.0
    usar_corte_completo = False
    if duracion_total < 45:
        cortes = [{'inicio': 0.0, 'fin': duracion_total, 'titulo': 'destacado_completo', 'score': 10.0, 'score_vision': 10.0}]
        usar_corte_completo = True
        print(f'⚡ Video corto ({duracion_total:.1f}s < 45s). Saltando análisis; clip = video completo.')
    else:
        cortes = cargar_cortes_cache(video_path)
        _recalculado_logger = False
        if cortes:
            _tiene_logger = any(
                str((c or {}).get("campeon_fuente", "")).lower() == "logger"
                for c in cortes if isinstance(c, dict)
            )
            _hay_eventos = False
            _usa_logger_cache = True
            try:
                import perfiles_juego as _pj_c
                _usa_logger_cache = bool(_pj_c.usa_logger_cliente(_cargar_config_seguro()))
            except Exception:
                pass
            if _usa_logger_cache and not _tiene_logger:
                try:
                    _hay_eventos = bool(
                        detector_jugadas.hay_partidas_eventos_lol_para_vod(video_path, duracion_total)
                    )
                except Exception:
                    _hay_eventos = False
            if _hay_eventos:
                print("🔁 Caché de cortes sin datos del logger, pero hay partidas en Eventos_LoL: recalculando.")
                cortes_logger, srt_logger = (None, srt_path)
                try:
                    cortes_logger, srt_logger = detector_jugadas.obtener_cortes_cliente(
                        video_path, duracion_total, srt_path=srt_path
                    )
                    for _k_t in ("Whisper", "Eventos", "Visión", "Cortes"):
                        tiempos_etapas[_k_t] += float(detector_jugadas.ULTIMOS_TIEMPOS_CLIENTE.get(_k_t, 0.0))
                except Exception as e:
                    print(f"⚠️ Error leyendo Eventos_LoL: {e}.")
                if srt_logger is not None:
                    srt_path = srt_logger
                cortes = cortes_logger or None
                if cortes:
                    guardar_cortes_cache(video_path, cortes)
                    _recalculado_logger = True
                    print(f"✅ Cortes recalculados desde Eventos_LoL ({len(cortes)}).")
        if cortes and not _recalculado_logger:
            print(f"⚡ Cortes cacheados ({len(cortes)}) en '{video_path.with_suffix('.cortes.json').name}'. Saltando detección (borrá ese archivo para recalcular).")
        elif not cortes:
            # Fuente principal (solo perfil LoL): Eventos_LoL (lol_logger). Respaldo / otros juegos: Whisper + IA.
            _usar_logger_perfil = True
            _nombre_perfil_activo = "League of Legends"
            try:
                import perfiles_juego as _pj_d
                _pj_info = _pj_d.obtener_perfil_juego(_cargar_config_seguro())
                _usar_logger_perfil = bool(_pj_info.get("usar_logger", True))
                _nombre_perfil_activo = str(_pj_info.get("nombre") or _nombre_perfil_activo)
            except Exception:
                pass
            cortes_logger, srt_logger = (None, srt_path)
            if _usar_logger_perfil:
                try:
                    cortes_logger, srt_logger = detector_jugadas.obtener_cortes_cliente(
                        video_path, duracion_total, srt_path=srt_path
                    )
                    for _k_t in ("Whisper", "Eventos", "Visión", "Cortes"):
                        tiempos_etapas[_k_t] += float(detector_jugadas.ULTIMOS_TIEMPOS_CLIENTE.get(_k_t, 0.0))
                except Exception as e:
                    print(f'⚠️ Error leyendo Eventos_LoL: {e}')
            else:
                print(f'🎮 Perfil activo "{_nombre_perfil_activo}": detectando jugadas con Whisper + IA (sin logger LoL, encuadre centrado).')
            if srt_logger is not None:
                srt_path = srt_logger
            if cortes_logger:
                cortes = cortes_logger
                guardar_cortes_cache(video_path, cortes)
                _recalculado_logger = True
                print(f'✅ Cortes desde Eventos_LoL ({len(cortes)}).')
            else:
                if srt_path is None and not _usar_logger_perfil:
                    # Perfil Valorant / Otro juego: escanear energía de audio primero (~segundos) y
                    # transcribir SOLO las ventanas candidatas en batch (1 sola carga de Whisper).
                    try:
                        import detector_fps_audio as _dfa
                        t_aud0 = time.perf_counter()
                        print("🔊 Escaneando picos de audio/energía para evitar transcribir todo el VOD...")
                        ventanas_aud = _dfa.detectar_ventanas_energia_audio(
                            video_path,
                            duracion_total,
                            ffmpeg_bin=str(FFMPEG_PATH or 'ffmpeg'),
                        )
                        tiempos_etapas["Eventos"] += time.perf_counter() - t_aud0
                        if ventanas_aud:
                            print(
                                f"🎯 Audio detectó {len(ventanas_aud)} ventana(s) candidata(s) "
                                f"({sum(f - i for i, f in ventanas_aud) / 60.0:.1f} min vs "
                                f"{duracion_total / 60.0:.1f} min del VOD)."
                            )
                            t_wh_fb = time.perf_counter()
                            srt_path = transcripcion.transcribir_ventanas(video_path, ventanas_aud)
                            tiempos_etapas["Whisper"] += time.perf_counter() - t_wh_fb
                    except Exception as e_aud:
                        print(f"⚠️ Escaneo rápido de audio no disponible ({e_aud}); usando transcripción completa.")
                if srt_path is None:
                    t_wh_fb = time.perf_counter()
                    srt_path = generar_srt_nativo(video_path)
                    tiempos_etapas["Whisper"] += time.perf_counter() - t_wh_fb
                if srt_path is None:
                    raise FileNotFoundError(f'No se encontró ni se pudo generar .srt para: {video_path}')
                t_cor_fb = time.perf_counter()
                print("@@PROGRESS etapa=cortes estado=inicio", flush=True)
                texto_transcripcion = leer_srt_texto(srt_path)
                cortes = obtener_cortes_cohere(texto_transcripcion)
                tiempos_etapas["Cortes"] += time.perf_counter() - t_cor_fb
                print("@@PROGRESS etapa=cortes estado=fin", flush=True)
            if cortes:
                guardar_cortes_cache(video_path, cortes)
    if not cortes:
        print('⚠️ No se generaron cortes para este VOD. Continuando con la siguiente.')
        print(formatear_resumen_etapas_vod(tiempos_etapas, total_s=time.perf_counter() - t_vod_0))
        return []
    t_cortes_sel0 = time.perf_counter()
    print("@@PROGRESS etapa=cortes estado=inicio", flush=True)
    try:
        _resolver_campeon_unico(cortes)
    except Exception:
        pass
    try:
        _aplicar_campeon_manual(cortes)
    except Exception:
        pass
    try:
        _top_n_cfg = limite_clips_efectivo(_cfg_tope)
        _score_min_cfg = float(config_get(_cfg_tope, 'score_minimo', 6.2) or 6.2)
        cortes = seleccionar_top_clips(cortes, top_n=_top_n_cfg, score_minimo=_score_min_cfg)
    except Exception:
        pass
    try:
        tope_teamfight = float((_cfg_tope or {}).get('duracion_max_teamfight') or DURACION_MAX_TEAMFIGHT)
    except Exception:
        tope_teamfight = 70.0
    plan_partidas = _planificar_subcarpetas_partidas(cortes)
    tiempos_etapas["Cortes"] += time.perf_counter() - t_cortes_sel0
    print("@@PROGRESS etapa=cortes estado=fin", flush=True)
    os.makedirs(CLIPS_DIR, exist_ok=True)
    generados = []
    _bloques_ritmo = None
    _bloques_ritmo_listos = False
    total = len(plan_partidas)
    print("@@PROGRESS etapa=render estado=inicio", flush=True)
    for paso_actual, (corte, subcarpeta_partida, idx_en_partida) in enumerate(plan_partidas, start=1):
        esperar_si_pausado(f"Render clip {paso_actual}/{total}")
        pct = int(paso_actual / max(total, 1) * 100)
        print(f"@@PROGRESS etapa=render clip={paso_actual}/{total} pct={pct}", flush=True)
        ancho = 20
        llenos = int(round(pct / 100 * ancho))
        barra = '█' * llenos + '░' * (ancho - llenos)
        etiqueta_partida = f"[{subcarpeta_partida}] " if subcarpeta_partida else ""
        print(f"🎞️  [{barra}] {pct}% - Clip {paso_actual}/{total}: {etiqueta_partida}'{corte.get('titulo')}'")
        es_tf_corte = bool(corte.get('es_teamfight'))
        tope_corte = float(corte.get('tope_duracion') or (tope_teamfight if es_tf_corte else tope_duracion))
        if es_tf_corte:
            tope_corte = max(tope_corte, tope_teamfight)
        if usar_corte_completo:
            inicio = 0.0
            fin = float(corte['fin'])
        elif corte.get('ya_tiene_margen'):
            inicio = max(0.0, float(corte['inicio']))
            fin = min(duracion_total, float(corte['fin']))
        else:
            inicio_original = float(corte['inicio'])
            fin_original = float(corte['fin'])
            pre_s = 20.0 if es_tf_corte else 15.0
            post_s = 10.0
            inicio = max(0.0, inicio_original - pre_s)
            fin = min(duracion_total, fin_original + post_s)
        corte_final = {
            **corte,
            'inicio': inicio,
            'fin': fin,
            'titulo': corte.get('titulo_corto') or corte.get('titulo'),
            'numero_partida': int(corte.get('numero_partida') or 1),
            'numero_clip': int(idx_en_partida),
            'fecha': str(corte.get('fecha') or _extraer_fecha_vod(video_path)),
        }
        for _clave in ('ultimo_evento_clave', 'ultimo_evento', 'ultimo_evento_ts',
                       'ultimo_clave', 'fin_evento', 'evento_final', 'last_key_event',
                       'ultimo_evento_key'):
            if _clave in corte and corte.get(_clave) is not None:
                corte_final[_clave] = corte.get(_clave)
        if VISION_ACTIVADA and not usar_corte_completo and not corte_final.get('refinado_vision'):
            t_vis_c0 = time.perf_counter()
            try:
                ia_clientes.analizar_jugada_vision_unificada(
                    video_path, corte_final, duracion_total, config=_cfg_tope
                )
            except Exception:
                pass
            tiempos_etapas["Visión"] += time.perf_counter() - t_vis_c0
        try:
            recortar_duracion_maxima(corte_final, tope=tope_corte)
        except Exception:
            pass
        try:
            corte_final['inicio'] = max(0.0, min(float(corte_final['inicio']), duracion_total))
            corte_final['fin'] = max(corte_final['inicio'], min(float(corte_final['fin']), duracion_total))
            if corte_final['fin'] - corte_final['inicio'] > tope_corte + 1e-6:
                corte_final['inicio'] = max(0.0, corte_final['fin'] - tope_corte)
        except (TypeError, ValueError):
            pass
        # Bloque 3: arranque muerto / cola muerta. En LoL con margen manual solo se guarda la sugerencia
        # en metadata.json (sin tocar bordes). En perfiles no-LoL (Valorant/Otro) se aplica siempre
        # para eliminar arranque estático y cola muerta de reacción post-ronda.
        _perfil_clip_id = "lol"
        try:
            import perfiles_juego as _pj_c
            _perfil_clip_id = str(_pj_c.obtener_perfil_juego(_cfg_tope).get("id") or "lol")
        except Exception:
            _perfil_clip_id = "lol"
        if detector_ritmo is not None and not usar_corte_completo:
            try:
                if not _bloques_ritmo_listos:
                    _bloques_ritmo_listos = True
                    if srt_path is not None and Path(srt_path).exists():
                        _bloques_ritmo = _parsear_srt(Path(srt_path).read_text(encoding='utf-8-sig'))
                _aplicar_ritmo = (not modo_margen_manual_activo(_cfg_tope)) or (_perfil_clip_id != "lol")
                detector_ritmo.aplicar_ritmo_a_corte(
                    corte_final,
                    bloques=_bloques_ritmo,
                    aplicar=_aplicar_ritmo,
                    duracion_vod=duracion_total,
                )
                _sug_r = corte_final.get('sugerencia_ritmo') or {}
                if _sug_r.get('aplicado'):
                    print(f"🎚️ Ritmo ajustado: {corte_final['inicio']:.1f}s - {corte_final['fin']:.1f}s "
                          f"({_sug_r.get('motivo_inicio') if _sug_r.get('ajustar_inicio') else ''}"
                          f"{' | ' if _sug_r.get('ajustar_inicio') and _sug_r.get('ajustar_fin') else ''}"
                          f"{_sug_r.get('motivo_fin') if _sug_r.get('ajustar_fin') else ''})")
            except Exception as e_rit:
                print(f"⚠️ Aviso evaluando ritmo del clip: {e_rit}")
        if _perfil_clip_id == "valorant" and detector_valorant is not None and not usar_corte_completo:
            try:
                _res_val = detector_valorant.refinar_corte_valorant(
                    video_path,
                    corte_final,
                    ffmpeg_bin=str(FFMPEG_PATH or "ffmpeg"),
                )
                if _res_val.get("aplicado"):
                    _mot_val = " | ".join(_res_val.get("motivos") or [])
                    print(
                        f"🎯 [Valorant] Corte refinado: {corte_final['inicio']:.1f}s - {corte_final['fin']:.1f}s"
                        + (f" ({_mot_val})" if _mot_val else "")
                    )
            except Exception as e_val:
                print(f"⚠️ Aviso refinando corte Valorant: {e_val}")
        t_ren0 = time.perf_counter()
        try:
            try:
                output_path = generar_clip_ffmpeg(
                    video_path, corte_final, idx_en_partida, video_path.stem,
                    subcarpeta_partida=subcarpeta_partida,
                )
            except TypeError:
                output_path = generar_clip_ffmpeg(video_path, corte_final, idx_en_partida, video_path.stem)
            generados.append(output_path)
            info_sub = 'sin .srt'
            if srt_path is not None and srt_path.exists():
                if not '_bloques_srt_cache' in locals():
                    _bloques_srt_cache = None
                if _bloques_srt_cache is None:
                    try:
                        with open(srt_path, 'r', encoding='utf-8-sig') as _f_srt:
                            _bloques_srt_cache = _parsear_srt(_f_srt.read())
                    except Exception:
                        _bloques_srt_cache = None
                ruta_subtitulos = crear_subtitulos_clip(
                    srt_path, corte_final['inicio'], corte_final['fin'], output_path.parent,
                    bloques_cache=_bloques_srt_cache,
                )
                info_sub = ruta_subtitulos.name
            titulo_clip = str(corte_final.get('titulo_corto') or corte_final.get('titulo') or f'momento_{idx_en_partida}')
            razon_clip = str(corte_final.get('descripcion') or corte_final.get('razon') or '').strip() or 'Momento destacado del VOD.'

            # Resolver Gancho y CTA automáticos y quemar las mismas tarjetas PNG redondeadas
            try:
                cfg_ov = merge_config_defaults(_cfg_tope if isinstance(_cfg_tope, dict) else {})
                gancho_auto = str(
                    corte_final.get('gancho_overlay')
                    or corte_final.get('texto_portada')
                    or ((corte_final.get('ganchos') or [''])[0] if isinstance(corte_final.get('ganchos'), list) else '')
                    or ''
                ).strip()
                _ti_mod = globals().get('titulos_ia')
                if not gancho_auto and _ti_mod is not None:
                    try:
                        gancho_auto = _ti_mod.generar_texto_portada(
                            titulo_clip,
                            campeon=str(corte_final.get('champion') or corte_final.get('campeon') or ''),
                            evento=str(corte_final.get('tipo_evento') or ''),
                            api_key='',
                        )
                    except Exception:
                        gancho_auto = ''
                cta_auto = str(corte_final.get('cta_overlay') or corte_final.get('cta') or '').strip()
                if not cta_auto and isinstance(cfg_ov, dict):
                    for _k_cta in ('cta_overlay', 'cta_cierre', 'cta_default'):
                        _v_cta = cfg_ov.get(_k_cta)
                        if isinstance(_v_cta, str) and _v_cta.strip():
                            cta_auto = _v_cta.strip()
                            break
                if not cta_auto and _ti_mod is not None:
                    try:
                        cta_auto = _ti_mod.cta_por_evento(
                            str(corte_final.get('tipo_evento') or titulo_clip),
                            rotar=True,
                        )
                    except Exception:
                        cta_auto = ''
                if gancho_auto:
                    corte_final['gancho_overlay'] = sanitizar_texto_overlay(gancho_auto)
                if cta_auto:
                    corte_final['cta_overlay'] = sanitizar_texto_overlay(cta_auto)
                _dur_clip_loop = max(0.0, float(corte_final.get('fin', 0.0)) - float(corte_final.get('inicio', 0.0)))
                _cta_para_video = corte_final.get('cta_overlay')
                if _cta_para_video and 0.0 < _dur_clip_loop < 14.0:
                    print(f"🔁 Clip corto ({_dur_clip_loop:.1f}s < 14s): omitiendo CTA para mantener loop limpio.")
                    _cta_para_video = None
                _est_ov_chk = render_graficos.obtener_estilo_texto_activo(cfg_ov)
                _tiene_efecto_ret = bool(_est_ov_chk.get('barra_progreso')) or bool(_est_ov_chk.get('micro_zoom_auto'))
                _mom_clave_rel = None
                try:
                    _moms = corte_final.get('momentos_rel') or []
                    if isinstance(_moms, list) and _moms:
                        _m0 = _moms[0]
                        _mom_clave_rel = float(_m0.get('t') if isinstance(_m0, dict) else _m0)
                except Exception:
                    _mom_clave_rel = None
                if (
                    output_path.exists()
                    and output_path.stat().st_size > 1024
                    and (
                        ((bool(cfg_ov.get('quemar_gancho_video', True)) or bool(cfg_ov.get('quemar_cta_cierre', True)))
                         and (corte_final.get('gancho_overlay') or _cta_para_video))
                        or _tiene_efecto_ret
                    )
                ):
                    inyectar_overlays_clip(
                        output_path,
                        gancho_texto=corte_final.get('gancho_overlay'),
                        cta_texto=_cta_para_video,
                        config=cfg_ov,
                        momento_clave_s=_mom_clave_rel,
                    )
            except Exception as e_ov:
                print(f"⚠️ Aviso aplicando overlay PNG en '{titulo_clip}': {e_ov}")

            try:
                import habilidades_hud as _hab_hud
                _cfg_hab = _cfg_tope if isinstance(_cfg_tope, dict) else {}
                _es_perfil_lol = True
                try:
                    import perfiles_juego as _pj_hab
                    _es_perfil_lol = _pj_hab.obtener_perfil_juego(_cfg_hab).get("id", "lol") == "lol"
                except Exception:
                    _es_perfil_lol = True
                if _es_perfil_lol and _hab_hud.activo(_cfg_hab) and output_path.exists() and output_path.stat().st_size > 1024:
                    _ffm_hab = str(FFMPEG_PATH or "ffmpeg")
                    try:
                        _enc_hab = _detectar_encoder_video(_ffm_hab)
                    except Exception:
                        _enc_hab = "libx264"
                    _args_hab = list(getattr(render_graficos, "_ENCODER_ARGS_MAP", {}).get(_enc_hab, []))
                    _res_hab = _hab_hud.aplicar_overlay_habilidades(
                        output_path, video_path, float(corte_final['inicio']), float(corte_final['fin']),
                        ffmpeg_bin=_ffm_hab, enc_args=_args_hab or None, config=_cfg_hab,
                    )
                    if int(_res_hab.get("casts", 0) or 0) > 0:
                        corte_final["habilidades_casts"] = int(_res_hab["casts"])
                    if _res_hab.get("aplicado"):
                        corte_final["habilidades_aplicadas"] = True
                    print(f"🎮 Overlay de habilidades: {_res_hab.get('casts', 0)} casts detectados"
                          f"{' (aplicado)' if _res_hab.get('aplicado') else ''}"
                          f"{' | ' + str(_res_hab['error']) if _res_hab.get('error') else ''}")
            except Exception as e_hab:
                print(f"⚠️ Aviso en overlay de habilidades de '{titulo_clip}': {e_hab}")

            corte_final["vod_origen"] = str(video_path)
            ruta_metadata = guardar_metadatos(output_path.parent, titulo_clip, razon_clip, corte=corte_final)
            try:
                _ev_obj_m = corte_final.get('evento') if isinstance(corte_final.get('evento'), dict) else {}
                _evento_texto_m = str(
                    corte_final.get('tipo_evento')
                    or _ev_obj_m.get('resumen')
                    or _ev_obj_m.get('etiqueta')
                    or titulo_clip
                    or ''
                ).strip()
                _campeon_m = str(corte_final.get('champion') or corte_final.get('campeon') or '').strip()
                _cat_ev_m = str(corte_final.get('categoria_evento') or '').strip()
                _ti_mod_m = globals().get('titulos_ia')
                if not _cat_ev_m and _ti_mod_m is not None and hasattr(_ti_mod_m, 'categoria_evento'):
                    try:
                        _cat_ev_m = str(_ti_mod_m.categoria_evento(_evento_texto_m or titulo_clip) or '').strip()
                    except Exception:
                        _cat_ev_m = ''
                _dur_s_m = round(max(0.0, float(corte_final.get('fin', 0.0)) - float(corte_final.get('inicio', 0.0))), 2)
                _pre_roll_m = float(
                    corte_final.get('pre_roll')
                    if corte_final.get('pre_roll') is not None
                    else (_cfg_tope.get('pre_roll', 1.5) if isinstance(_cfg_tope, dict) else 1.5)
                )
                _post_roll_m = float(
                    corte_final.get('post_roll')
                    if corte_final.get('post_roll') is not None
                    else (_cfg_tope.get('post_roll', 1.0) if isinstance(_cfg_tope, dict) else 1.0)
                )
                _score_vis_raw = corte_final.get('score_vision')
                _score_vis_m = float(_score_vis_raw) if _score_vis_raw is not None else None
                _titulo_yt_m = str(corte_final.get('titulo_yt') or titulo_clip or '').strip()
                _meta_json_m = output_path.parent / 'metadata.json'
                if _meta_json_m.exists():
                    try:
                        _mj_d = json.loads(_meta_json_m.read_text(encoding='utf-8'))
                        if isinstance(_mj_d, dict) and _mj_d.get('titulo_yt'):
                            _titulo_yt_m = str(_mj_d['titulo_yt']).strip()
                    except Exception:
                        pass
                registrar_metricas_generado(
                    metricas_path=METRICAS_CLIPS_PATH,
                    clip_archivo=str(output_path),
                    campeon=_campeon_m,
                    categoria_evento=_cat_ev_m,
                    evento_texto=_evento_texto_m,
                    duracion_s=_dur_s_m,
                    pre_roll=_pre_roll_m,
                    post_roll=_post_roll_m,
                    score_vision=_score_vis_m,
                    gancho_overlay=str(corte_final.get('gancho_overlay') or '').strip(),
                    cta_overlay=str(corte_final.get('cta_overlay') or '').strip(),
                    titulo_yt=_titulo_yt_m,
                )
            except Exception:
                pass
            print(f"✅ Clip generado: {output_path.name} ({formato_tiempo(corte_final['inicio'])} - {formato_tiempo(corte_final['fin'])}) | Subtítulos: {info_sub} | {ruta_metadata.name}")
        except Exception as e:
            print(f"❌ Falló el clip #{paso_actual} ('{corte.get('titulo')}'): {e}")
            continue
        finally:
            tiempos_etapas["Render"] += time.perf_counter() - t_ren0
    print("@@PROGRESS etapa=render estado=fin", flush=True)
    print(formatear_resumen_etapas_vod(tiempos_etapas, total_s=time.perf_counter() - t_vod_0))
    return generados


# ------------------------------------------------------------------ Logging y punto de entrada CLI
class _Tee:
    """Duplica stdout a log.txt (omite las líneas de progreso con '\\r' para no ensuciar el log)."""

    def __init__(self, consola, archivo):
        self.consola = _stream_seguro(consola) if callable(globals().get("_stream_seguro")) else consola
        if self.consola is None or not callable(getattr(self.consola, "write", None)):
            self.consola = _EscritorSeguro()
        self.archivo = archivo
        self._buf_archivo = ""
        self._tras_cr = False

    def write(self, datos):
        try:
            self.consola.write(datos)
            self.consola.flush()
        except Exception:
            pass
        try:
            texto = str(datos or "").replace("\r\n", "\n")
            for ch in texto:
                if ch == "\r":
                    self._buf_archivo = ""
                    self._tras_cr = True
                elif ch == "\n":
                    if self._buf_archivo or not self._tras_cr:
                        self.archivo.write(self._buf_archivo + "\n")
                        self.archivo.flush()
                    self._buf_archivo = ""
                    self._tras_cr = False
                else:
                    self._buf_archivo += ch
        except Exception:
            pass

    def flush(self):
        for stream in (self.consola, self.archivo):
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self):
        try:
            return bool(self.consola.isatty())
        except Exception:
            return False

    def __getattr__(self, nombre):
        return getattr(self.consola, nombre)


def activar_log_archivo() -> None:
    try:
        _asegurar_streams_estandar()
    except Exception:
        pass
    try:
        archivo = open(BASE_DIR / 'log.txt', 'a', encoding='utf-8')
    except OSError:
        return
    try:
        archivo.write(f'\n===== Ejecución {datetime.now():%Y-%m-%d %H:%M:%S} =====\n')
    except Exception:
        pass
    consola = sys.stdout or getattr(sys, '__stdout__', None)
    sys.stdout = _Tee(consola, archivo)


# ------------------------------------------------------------------ Propagación de constantes de rutas en runtime
_PROPAGATE_PATH_CONSTS = {
    "BASE_DIR", "VOD_DIR", "VODS_DIR", "CLIPS_DIR", "LOGS_DIR", "CACHE_DIR",
    "ASSETS_DIR", "PROCESADOS_DIR", "EVENTOS_DIR", "EVENTOS_LOL_DIR", "METRICAS_CLIPS_PATH",
}

_ALIASES_RUTA = {"EVENTOS_DIR": "EVENTOS_LOL_DIR", "EVENTOS_LOL_DIR": "EVENTOS_DIR"}


class _MainModule(_types.ModuleType):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        alias = _ALIASES_RUTA.get(name)
        if alias is not None:
            super().__setattr__(alias, value)
        nombres = [name]
        if alias is not None:
            nombres.append(alias)
        for _nombre in nombres:
            if _nombre not in _PROPAGATE_PATH_CONSTS:
                continue
            for _target in ("config_utils", "ia_clientes", "transcripcion",
                            "detector_jugadas", "render_graficos", "publicador",
                            "gui", "lol_logger", "radar_camara"):
                try:
                    _m = sys.modules.get(_target)
                    if _m is not None:
                        setattr(_m, _nombre, value)
                except Exception:
                    pass


try:
    sys.modules[__name__].__class__ = _MainModule
except Exception:
    pass


def main(argv=None) -> int:
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    try:
        _asegurar_streams_estandar()
    except Exception:
        pass
    # Forzar salida línea por línea (pipes/subprocesos) para la Consola en vivo.
    for _flujo in (sys.stdout, sys.stderr):
        try:
            _flujo.reconfigure(line_buffering=True, write_through=True)
        except Exception:
            pass
    if argv and "--logger" in argv:
        try:
            while "--logger" in sys.argv:
                sys.argv.remove("--logger")
            import lol_logger as _ll
            _ll.main()
        except Exception as e:
            print(f"❌ Error en logger: {e}")
        return 0
    if argv and argv[0] == "--login-tiktok":
        try:
            import publicador as _pub
            return _pub.main(["--login-tiktok", *argv[1:]])
        except Exception as e:
            print(f"❌ Error en login de TikTok: {e}")
            return 1
    if argv and argv[0] == "--publicar":
        try:
            import publicador as _pub
            return _pub.main(argv[1:])
        except Exception as e:
            print(f"❌ Error en publicador: {e}")
            return 1
    activar_log_archivo()
    if argv and argv[0] in ('--probar-ia', '--test-ia'):
        return probar_proveedores_ia()
    if argv and argv[0] in ('--probar-vision', '--test-vision'):
        return probar_proveedores_ia(vision=True)
    fuente = argv[0] if argv else input('Pega el link del VOD de Twitch o la carpeta con los VODs: ')
    cola = construir_cola(fuente)
    if not cola:
        print('❌ No se encontraron VODs válidos en la ruta proporcionada.')
        return 1
    os.makedirs(CLIPS_DIR, exist_ok=True)
    print(f'📋 Cola secuencial detectada con {len(cola)} VOD(s). Procesando de uno en uno.')
    for _indice, entrada in enumerate(cola, start=1):
        try:
            procesar_vod(entrada)
        except Exception as e:
            nombre = entrada.get('video') if isinstance(entrada, dict) else None
            print(f"❌ Error crítico procesando '{nombre}' ({e}). Continuando con la cola.")
            continue
    print("\n🎉 ¡Proceso terminado! Revisa la carpeta 'Clips_Listos'.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as _e:
        print("main failed:", _e)
        raise SystemExit(1)
