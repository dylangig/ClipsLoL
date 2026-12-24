"""perfiles_juego.py — Perfiles de juego (LoL, Valorant, Otro juego) para adaptar detección, cámara, Whisper y prompts."""

from __future__ import annotations

from typing import Any

PERFIL_DEFAULT = "lol"

PERFILES_JUEGO: dict[str, dict[str, Any]] = {
    "lol": {
        "id": "lol",
        "nombre": "League of Legends",
        "usar_logger": True,
        "usar_radar_camara": True,
        "whisper_language": "es",
        "whisper_prompt": (
            "League of Legends, LoL, top, toplane, jungla, mid, bot, ulti, flash, ignite, teleport, TP, "
            "gank, dive, minion, torre, Baron, Dragón, Heraldo, solokill, double kill, triple kill, quadra, "
            "pentakill, outplay, farmeo, wave, cooldown, boludo, dale, vamos, mirá."
        ),
        "whisper_initial_prompt": (
            "Partida de League of Legends en español: ulti, flash, ignite, teleport, smite, gank, gankeo, "
            "dive, diveo, Baron, Nashor, dragón, heraldo, inhibidor, nexo, teamfight, pentakill, cuadrakill, "
            "triple, doble, one shot, baiteo, Zaahen, Rumble, Aatrox, Yasuo."
        ),
        "rol_editor": "TikTok/Reels de League of Legends",
        "contexto_jugador": "GAMEPLAY REAL del jugador (Toplane, rango alto/competitivo)",
        "checklist": (
            "- Teamfights y peleas de equipo\n"
            "    - Pentakill, Quadra kill, Triple kill\n"
            "    - Solokills / 1v1 ganados en la línea superior\n"
            "    - Dives bajo torre y sobrevivir a ganks (2v1)\n"
            "    - Tradeos con ventaja y chunks fuertes que obligan al rival a recall\n"
            "    - Robos de objetivo (barón, dragón, heraldo)\n"
            "    - Outplays mecánicos, escapes apretados y rotaciones clave"
        ),
        "regla_lobby": (
            "PROHIBIDO CHAMP SELECT/MENÚS: Ignora selecciones de campeones, baneos, pantallas de carga y "
            "charlas en el lobby. Solo acción en la Grieta del Invocador."
        ),
        "ejemplo_razon": "Solokill limpia en la línea superior con reacción de hype.",
        "ejemplo_titulo": "Solokill 1v1 Toplane",
        "hashtags_base": ["#LeagueOfLegends", "#LoL", "#LoLLATAM", "#Gaming", "#Shorts"],
    },
    "valorant": {
        "id": "valorant",
        "nombre": "Valorant",
        "usar_logger": False,
        "usar_radar_camara": False,
        "whisper_language": "auto",
        "whisper_prompt": (
            "Valorant, clutch, ace, eco, spike, plantada, defuse, headshot, one tap, flick, vandal, phantom, "
            "operator, sheriff, smoke, flash, ulti, retake, entry, lurk, 1v2, 1v3, 1v4, 1v5, jett, reyna, "
            "omen, sova, cypher, killjoy, sage, raze, neon, clove, iso, chamber, dale, vamos, mirá."
        ),
        "whisper_initial_prompt": (
            "Partida de Valorant en español: clutch, ace, eco, round, spike, defuse, headshot, one tap, "
            "flick, vandal, phantom, operator, sheriff, spectre, smoke, flash, ulti, retake, entry, "
            "1v3, 1v4, 1v5, Jett, Reyna, Omen, Sova, Cypher, Sage, Raze, Clove."
        ),
        "rol_editor": "TikTok/Reels de Valorant",
        "contexto_jugador": "GAMEPLAY REAL del jugador (rondas competitivas de Valorant)",
        "checklist": (
            "- Ace, 4K, 3K y rondas ganadas con multikill\n"
            "    - Clutches (1v2, 1v3, 1v4, 1v5) y defuses al límite\n"
            "    - Headshots, one taps, flicks rápidos y bajas con Operator/Sheriff\n"
            "    - Retakes y entradas limpias al site\n"
            "    - Outplays con habilidades (smokes, flashes, ultis) o escapes apretados\n"
            "    - Reacciones graciosas, fails épicos y picos de emoción"
        ),
        "regla_lobby": (
            "PROHIBIDO MENÚS/AGENTE SELECT: Ignora pantallas de selección de agente, fase de compra larga "
            "y charlas en cola o lobby. Solo acción en rondas reales."
        ),
        "ejemplo_razon": "Clutch 1v3 con one tap de Vandal y defuse al límite.",
        "ejemplo_titulo": "Clutch 1v3 en site",
        "hashtags_base": ["#Valorant", "#ValorantClips", "#VAL", "#Gaming", "#Shorts"],
        "tipo_entidad_avatar": "agente",
        "layout_default": "Valorant (Killfeed + Cámara)",
    },
    "tft": {
        "id": "tft",
        "nombre": "Teamfight Tactics (TFT)",
        "usar_logger": False,
        "usar_radar_camara": False,
        "whisper_language": "auto",
        "whisper_prompt": (
            "TFT, Teamfight Tactics, compo, sinergia, augment, aumento, rolleo, rolldown, fast 8, fast 9, "
            "nivel 9, 3 estrellas, tres estrellas, carrusel, espátula, emblema, carry, tanque, top 1, top 4, "
            "tablero, posicionamiento, win streak, econ, tienda, dale, vamos, mirá."
        ),
        "whisper_initial_prompt": (
            "Partida de Teamfight Tactics (TFT): compo, sinergia, augment, rolldown, fast 8, fast 9, "
            "3 estrellas, carrusel, espátula, emblema, carry, top 1, top 4, posicionamiento, remontada."
        ),
        "rol_editor": "TikTok/Reels de Teamfight Tactics (TFT)",
        "contexto_jugador": "GAMEPLAY REAL del jugador en partidas competitivas de TFT",
        "checklist": (
            "- Subir una unidad clave de coste 4 o 5 a 3 estrellas\n"
            "    - Rolldown épico al límite encontrando las copias decisivas\n"
            "    - Remontadas a 1 de vida y victorias Top 1 al límite\n"
            "    - Combos rotos de augments, espátulas o emblemas\n"
            "    - Cambios de posicionamiento decisivos en la última ronda\n"
            "    - Reacciones fuertes, highrolls increíbles o fails graciosos"
        ),
        "regla_lobby": (
            "PROHIBIDO MENÚS/COLAS: Ignora pantallas de carga, cola de matchmaking y fases largas sin acción "
            "ni reacción. Solo combates clave, rolldowns intensos o cierres de partida."
        ),
        "ejemplo_razon": "Rolldown al límite para sacar coste 5 a 3 estrellas y ganar el Top 1.",
        "ejemplo_titulo": "Coste 5 a 3 estrellas en 1 HP",
        "hashtags_base": ["#TFT", "#TeamfightTactics", "#TFTLATAM", "#Gaming", "#Shorts"],
        "tipo_entidad_avatar": "campeon",
        "layout_default": "TFT (Tablero + Cámara)",
    },
    "generico": {
        "id": "generico",
        "nombre": "Otro juego (genérico)",
        "usar_logger": False,
        "usar_radar_camara": False,
        "whisper_language": "auto",
        "whisper_prompt": (
            "Gameplay, clip, highlight, clutch, ace, win, fail, combo, boss, headshot, kill, double, triple, "
            "squad, team, GG, no puede ser, increíble, dale, vamos, mirá, qué bueno."
        ),
        "whisper_initial_prompt": (
            "Stream de videojuegos en español: jugada, kill, multikill, clutch, victoria, fail gracioso, "
            "reacción, jefe, combo, escape, sniper, headshot, GG, no lo puedo creer."
        ),
        "rol_editor": "TikTok/Reels de videojuegos y highlights de Twitch",
        "contexto_jugador": "GAMEPLAY REAL del jugador durante una partida en vivo",
        "checklist": (
            "- Jugadas intensas, multikills, victorias o eliminaciones clave\n"
            "    - Clutches, remontadas o escapes al límite\n"
            "    - Fails graciosos, sustos, bugs cómicos y reacciones fuertes\n"
            "    - Picos de emoción (gritos, risas, 'vamos', 'nooo', exclamaciones)"
        ),
        "regla_lobby": (
            "PROHIBIDO MENÚS/CHARLA EN ESPERA: Ignora pantallas de carga, menús principales, ajustes "
            "y charlas largas sin acción. Solo gameplay o reacciones memorables."
        ),
        "ejemplo_razon": "Jugada decisiva al límite con gran reacción del streamer.",
        "ejemplo_titulo": "Jugada clave al límite",
        "hashtags_base": ["#Gaming", "#Clips", "#Highlights", "#GamingLATAM", "#Shorts"],
    },
}


def normalizar_perfil_juego(valor: Any) -> str:
    """Normaliza un valor de configuración a 'lol', 'valorant', 'tft' o 'generico'."""
    s = str(valor or "").strip().lower()
    if s in ("valorant", "val"):
        return "valorant"
    if s in ("tft", "teamfight", "teamfight tactics", "teamfight_tactics"):
        return "tft"
    if s in ("generico", "genérico", "otro", "other", "general", "fps", "cualquiera"):
        return "generico"
    return PERFIL_DEFAULT


def obtener_perfil_juego(config: dict | None = None) -> dict[str, Any]:
    """Devuelve el diccionario completo del perfil de juego activo."""
    raw = None
    if isinstance(config, dict):
        raw = config.get("perfil_juego")
    if raw is None:
        try:
            from config_utils import _cargar_config_seguro
            cfg_file = _cargar_config_seguro()
            if isinstance(cfg_file, dict):
                raw = cfg_file.get("perfil_juego")
        except Exception:
            raw = None
    pid = normalizar_perfil_juego(raw)
    return dict(PERFILES_JUEGO[pid])


def obtener_whisper_prompts(config: dict | None = None) -> tuple[str, str]:
    """Devuelve ``(prompt_whispercpp, prompt_fasterwhisper)`` para el perfil de juego activo."""
    perfil = obtener_perfil_juego(config)
    return str(perfil["whisper_prompt"]), str(perfil["whisper_initial_prompt"])


def obtener_idioma_whisper(config: dict | None = None) -> str:
    """Devuelve el idioma de Whisper para el perfil activo ('es' en LoL, 'auto' en Valorant/Otro)."""
    perfil = obtener_perfil_juego(config)
    return str(perfil.get("whisper_language") or "es").strip().lower() or "es"


def usa_logger_cliente(config: dict | None = None) -> bool:
    """True solo cuando el perfil activo soporta logs locales del cliente (actualmente LoL)."""
    return bool(obtener_perfil_juego(config).get("usar_logger", True))


def usa_radar_camara(config: dict | None = None) -> bool:
    """True solo cuando el perfil activo usa seguimiento de barras de vida (LoL)."""
    return bool(obtener_perfil_juego(config).get("usar_radar_camara", True))


def listar_opciones_perfil_juego() -> list[tuple[str, str]]:
    """Lista ``[(id, nombre_legible), ...]`` para selectores de UI."""
    return [(pid, str(data["nombre"])) for pid, data in PERFILES_JUEGO.items()]


def obtener_hooks_perfil(config: dict | None = None) -> dict[str, Any]:
    """Devuelve el contrato de capacidades/hooks del perfil activo para desacoplar el motor por juego."""
    perfil = obtener_perfil_juego(config)
    pid = str(perfil.get("id") or PERFIL_DEFAULT)
    return {
        "id": pid,
        "nombre": str(perfil.get("nombre") or pid),
        "usa_logger": bool(perfil.get("usar_logger", pid == "lol")),
        "usa_radar_camara": bool(perfil.get("usar_radar_camara", pid == "lol")),
        "usa_picos_audio": pid != "lol",
        "usa_refinador_valorant": pid == "valorant",
        "whisper_language": str(perfil.get("whisper_language") or "es"),
        "tipo_entidad_avatar": str(
            perfil.get("tipo_entidad_avatar")
            or ("campeon" if pid in ("lol", "tft") else ("agente" if pid == "valorant" else "ninguno"))
        ),
        "layout_default": str(perfil.get("layout_default") or ""),
    }


_CLAVES_LAYOUT_PERFIL = (
    "layout_preset",
    "preset_encuadre",
    "mostrar_camara",
    "mostrar_kda",
    "camara",
    "kda",
)


def guardar_layout_perfil(config: dict[str, Any], perfil_id: str | None = None) -> dict[str, Any]:
    """Guarda el encuadre actual de `config` dentro de `config['layouts_por_perfil'][pid]`."""
    pid = normalizar_perfil_juego(perfil_id if perfil_id is not None else config.get("perfil_juego"))
    snap: dict[str, Any] = {}
    for k in _CLAVES_LAYOUT_PERFIL:
        if k in config:
            val = config[k]
            snap[k] = dict(val) if isinstance(val, dict) else val
    layouts = config.setdefault("layouts_por_perfil", {})
    if not isinstance(layouts, dict):
        layouts = {}
        config["layouts_por_perfil"] = layouts
    layouts[pid] = snap
    return snap


def cambiar_perfil_con_layout(config: dict[str, Any], nuevo_perfil: str) -> bool:
    """Guarda el layout del perfil actual, cambia a `nuevo_perfil` y restaura su layout si existía."""
    prev_pid = normalizar_perfil_juego(config.get("perfil_juego"))
    new_pid = normalizar_perfil_juego(nuevo_perfil)
    if prev_pid != new_pid:
        guardar_layout_perfil(config, prev_pid)
    config["perfil_juego"] = new_pid
    layouts = config.get("layouts_por_perfil")
    guardado = layouts.get(new_pid) if isinstance(layouts, dict) else None
    if isinstance(guardado, dict) and guardado:
        for k in _CLAVES_LAYOUT_PERFIL:
            if k in guardado:
                val = guardado[k]
                config[k] = dict(val) if isinstance(val, dict) else val
        return True
    return False


__all__ = [
    "PERFIL_DEFAULT",
    "PERFILES_JUEGO",
    "cambiar_perfil_con_layout",
    "guardar_layout_perfil",
    "listar_opciones_perfil_juego",
    "normalizar_perfil_juego",
    "obtener_hooks_perfil",
    "obtener_idioma_whisper",
    "obtener_perfil_juego",
    "obtener_whisper_prompts",
    "usa_logger_cliente",
    "usa_radar_camara",
]
