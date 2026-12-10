"""Subtítulos virales (.ass) quemados automáticamente.

Funciones chicas y constantes con nombre. Diseñado para el layout de main.py:
bloque superior 1080x640 (cámara/stats) y bloque inferior 1080x1280 (juego).
"""

import json
import re
from pathlib import Path

# --- Estilo ASS (configurable por constante) ---
ASS_PLAYRES_X = 1080
ASS_PLAYRES_Y = 1920
ASS_FONTNAME = "Arial Black"
ASS_FONTNAME_ALT = "Impact"
ASS_FONTSIZE = 58
ASS_PRIMARY = "&H00FFFFFF"
ASS_SECONDARY = "&H0000FFFF"
ASS_OUTLINE_COLOR = "&H00000000"
ASS_BACK_COLOR = "&H00000000"
ASS_OUTLINE = 4.5
ASS_SHADOW = 2
ASS_ALIGNMENT = 2
ASS_MARGIN_V = 1220

# Segmentación
MAX_PALABRAS_BLOQUE = 4
MAX_CHARS_BLOQUE = 22

_PUNTUACION_SUELTA = re.compile(r"^[.,!?;:…\-–—]+$")


def _es_basura(texto: str) -> bool:
    t = _limpiar_texto(texto)
    if not t:
        return True
    if _PUNTUACION_SUELTA.match(t):
        return True
    if re.fullmatch(r"[\*\[\]\(\)♪\s]+", str(texto or "").strip()):
        return True
    # alucinaciones residuales típicas
    low = t.lower().strip("[](){}")
    if low in {"música", "musica", "aplausos", "risas", "[música]", "(música)"}:
        return True
    return False


def _limpiar_texto(texto: str) -> str:
    t = str(texto or "")
    t = re.sub(r"\*[^*]*\*", " ", t)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\([^)]*\)", " ", t)
    t = t.replace("♪", " ")
    return re.sub(r"\s+", " ", t).strip()


def corregir_srt_con_ia(bloques, champion, pedir_json_ia):
    """Corrige fonética con IA; fallback seguro a los bloques originales."""
    originales = [dict(b) for b in (bloques or [])]
    items = []
    for idx, b in enumerate(originales):
        txt = _limpiar_texto(b.get("texto", ""))
        if txt:
            items.append({"i": idx, "texto": txt})
    if not items:
        return originales
    contenido = (
        "Sos corrector de transcripciones de League of Legends en español rioplatense. "
        "Corregí ÚNICAMENTE errores fonéticos de nombres de campeones, habilidades, términos de LoL "
        "y español rioplatense. Campeón principal: " + str(champion or "") + ". "
        "No cambies el sentido, no agregues ni inventes frases, mantené exactamente los mismos índices. "
        "Devolvé SOLO JSON: lista de objetos {\"i\": <índice>, \"texto\": \"<texto corregido>\"}.\n"
        + json.dumps(items, ensure_ascii=False)
    )
    datos = None
    try:
        datos = pedir_json_ia(contenido)
    except Exception:
        datos = None
    if not isinstance(datos, list):
        return originales
    correcciones = {}
    for d in datos:
        if isinstance(d, dict) and "i" in d and "texto" in d:
            try:
                correcciones[int(d["i"])] = _limpiar_texto(str(d["texto"]))
            except (ValueError, TypeError):
                continue
    resultado = []
    for idx, b in enumerate(originales):
        nb = dict(b)
        if idx in correcciones and _limpiar_texto(nb.get("texto", "")):
            nb["texto"] = correcciones[idx]
        resultado.append(nb)
    return resultado


def _agrupar_palabras(palabras):
    """Agrupa palabras en chunks de <= MAX_PALABRAS_BLOQUE o <= MAX_CHARS_BLOQUE."""
    chunks = []
    actual = []
    chars_actual = 0
    for w in palabras:
        w = w.strip()
        if not w:
            continue
        if _es_basura(w):
            continue
        nuevo_chars = chars_actual + (1 if actual else 0) + len(w)
        if actual and (len(actual) >= MAX_PALABRAS_BLOQUE or nuevo_chars > MAX_CHARS_BLOQUE):
            chunks.append(actual)
            actual = [w]
            chars_actual = len(w)
        else:
            actual.append(w)
            chars_actual = nuevo_chars
    if actual:
        chunks.append(actual)
    # filtrar chunks basura
    out = []
    for c in chunks:
        txt = " ".join(c).strip()
        if _es_basura(txt):
            continue
        out.append(c)
    return out


def segmentar_en_bloques(bloques, max_palabras=MAX_PALABRAS_BLOQUE, max_chars=MAX_CHARS_BLOQUE):
    """Divide bloques largos en sub-bloques cortos, repartiendo el tiempo proporcionalmente."""
    # permitir override por parámetro sin romper constantes
    global MAX_PALABRAS_BLOQUE, MAX_CHARS_BLOQUE
    # no mutar globales: usar locales
    mp = max_palabras
    mc = max_chars

    def _agrupar_local(palabras):
        chunks = []
        actual = []
        chars_actual = 0
        for w in palabras:
            w = w.strip()
            if not w or _es_basura(w):
                continue
            nuevo_chars = chars_actual + (1 if actual else 0) + len(w)
            if actual and (len(actual) >= mp or nuevo_chars > mc):
                chunks.append(actual)
                actual = [w]
                chars_actual = len(w)
            else:
                actual.append(w)
                chars_actual = nuevo_chars
        if actual:
            chunks.append(actual)
        out = []
        for c in chunks:
            txt = " ".join(c).strip()
            if _es_basura(txt):
                continue
            out.append(c)
        return out

    resultado = []
    for b in (bloques or []):
        inicio = float(b.get("inicio", 0.0))
        fin = float(b.get("fin", inicio))
        if fin < inicio:
            fin = inicio
        texto = _limpiar_texto(b.get("texto", ""))
        if not texto or _es_basura(texto):
            continue
        palabras = texto.split()
        chunks = _agrupar_local(palabras)
        if not chunks:
            continue
        # tiempo proporcional por cantidad de caracteres de cada palabra
        total_chars = sum(len(w) for w in palabras) or 1
        # asignar a cada chunk su peso por chars
        pesos = []
        for c in chunks:
            pesos.append(sum(len(w) for w in c) or 1)
        peso_total = sum(pesos) or 1
        t = inicio
        for c, peso in zip(chunks, pesos):
            dur = (fin - inicio) * (peso / peso_total)
            sub_inicio = t
            sub_fin = min(fin, t + dur)
            if sub_fin <= sub_inicio:
                sub_fin = min(fin, sub_inicio + 0.05)
            resultado.append({"inicio": sub_inicio, "fin": sub_fin, "texto": " ".join(c)})
            t = sub_fin
        # asegurar último llega a fin
        if resultado and abs(resultado[-1]["fin"] - fin) > 1e-9:
            resultado[-1]["fin"] = fin
    return resultado


def _fmt_ass_time(seg: float) -> str:
    if seg < 0:
        seg = 0.0
    h = int(seg // 3600)
    m = int((seg % 3600) // 60)
    s = int(seg % 60)
    cs = int(round((seg - int(seg)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(texto: str) -> str:
    t = texto.replace("\\", "\\\\")
    t = t.replace("{", "\\{").replace("}", "\\}")
    t = t.replace("\n", "\\N")
    return t


def generar_ass(bloques, ruta_salida, champion=None):
    """Genera un archivo .ass con karaoke palabra por palabra."""
    ruta = Path(ruta_salida)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    lineas = []
    lineas.append("[Script Info]")
    lineas.append("Title: Subtitulos virales")
    lineas.append("ScriptType: v4.00+")
    lineas.append(f"PlayResX: {ASS_PLAYRES_X}")
    lineas.append(f"PlayResY: {ASS_PLAYRES_Y}")
    lineas.append("WrapStyle: 0")
    lineas.append("ScaledBorderAndShadow: yes")
    lineas.append("")
    lineas.append("[V4+ Styles]")
    lineas.append("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding")
    lineas.append(
        f"Style: Default,{ASS_FONTNAME},{ASS_FONTSIZE},{ASS_PRIMARY},{ASS_SECONDARY},"
        f"{ASS_OUTLINE_COLOR},{ASS_BACK_COLOR},-1,0,0,0,100,100,0,0,1,{ASS_OUTLINE},{ASS_SHADOW},"
        f"{ASS_ALIGNMENT},40,40,{ASS_MARGIN_V},1"
    )
    lineas.append("")
    lineas.append("[Events]")
    lineas.append("Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")
    for b in (bloques or []):
        inicio = float(b.get("inicio", 0.0))
        fin = float(b.get("fin", inicio))
        if fin <= inicio:
            continue
        texto = _limpiar_texto(b.get("texto", ""))
        if not texto or _es_basura(texto):
            continue
        palabras = texto.split()
        # distribuir duración por caracteres
        total = sum(len(w) for w in palabras) or 1
        # construir karaoke
        partes = []
        for w in palabras:
            dur_cs = max(1, int(round((fin - inicio) * (len(w) / total) * 100)))
            partes.append(f"{{\\k{dur_cs}}}{_escape_ass(w.upper())}")
        texto_ass = " ".join(partes)
        # asegurar mayúsculas (las palabras ya se convierten arriba)
        lineas.append(
            f"Dialogue: 0,{_fmt_ass_time(inicio)},{_fmt_ass_time(fin)},Default,,0,0,0,,{texto_ass}"
        )
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return ruta


# Alias para compatibilidad de nombres
segmentar_viral = segmentar_en_bloques
generar_archivo_ass = generar_ass
segmentar_bloques = segmentar_en_bloques
generar_subtitulos_ass = generar_ass
