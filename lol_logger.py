#!/usr/bin/env python3
"""
lol_logger.py — Registra los eventos de tus partidas de League of Legends MIENTRAS JUGÁS.

No usa ninguna API key de Riot ni internet: el propio cliente del juego abre un servidor local
(https://127.0.0.1:2999) que informa kills, multikills, aces, dragones, barones, etc. Este script lo
consulta cada ~1,5 s y guarda cada evento con la HORA REAL de tu PC en la carpeta "Eventos_LoL".
Después, main.py cruza esas horas con tu VOD para saber exactamente qué segundo recortar.

Uso (dejalo abierto en una terminal aparte durante todo el torneo):
    python lol_logger.py

Detalles:
  - Solo existe información mientras la partida está en curso; si el logger está cerrado, esa partida no queda registrada.
  - Si lo cerrás o se corta a mitad de una partida, al volver a abrirlo recupera los eventos anteriores.
  - Es la API oficial "Game Client API" de Riot (solo lectura local). El certificado es autofirmado,
    por eso se omite su verificación: solo se habla con 127.0.0.1.
"""
import argparse
import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from config_utils import BASE_DIR, EVENTOS_LOL_DIR

URL_BASE = os.environ.get("LOL_LIVE_URL", "https://127.0.0.1:2999/liveclientdata")
EVENTOS_DIR = Path(os.environ.get("EVENTOS_DIR") or EVENTOS_LOL_DIR)
INTERVALO_S = float(os.environ.get("LOL_LOGGER_INTERVALO", "1.5"))
CORTE_SIN_RESPUESTA_S = 25.0      # sin respuesta por tanto tiempo = la partida terminó o se cerró el juego

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def _get(ruta: str, url_base: str = URL_BASE, timeout: float = 2.5):
    req = urllib.request.Request(f"{url_base.rstrip('/')}/{ruta}", headers={"User-Agent": "lol-logger/1.0"})
    contexto = _CTX if url_base.lower().startswith("https") else None
    with urllib.request.urlopen(req, timeout=timeout, context=contexto) as resp:
        return json.loads(resp.read().decode("utf-8"))


def nombre_base(nombre) -> str:
    """'Nombre#TAG' -> 'nombre' (el cliente a veces devuelve el Riot ID completo y a veces solo el nombre)."""
    return str(nombre or "").split("#")[0].strip().lower()


def _mmss(segundos: float) -> str:
    s = int(max(0, segundos))
    return f"{s // 60:02d}:{s % 60:02d}"


def _datos_jugadores(url_base: str) -> tuple[str, list[dict]]:
    """Nombre del jugador activo (vos) y la lista de jugadores con su campeón y equipo."""
    yo = ""
    jugadores: list[dict] = []
    try:
        valor = _get("activeplayername", url_base)
        yo = str(valor) if not isinstance(valor, dict) else str(valor.get("name", ""))
        yo = yo.strip()
    except (OSError, ValueError):
        pass
    if not yo:
        try:
            ap = _get("activeplayer", url_base)
            if isinstance(ap, dict):
                yo = str(ap.get("riotId") or ap.get("riotIdGameName") or ap.get("summonerName") or "").strip()
        except (OSError, ValueError):
            pass
    try:
        lista = _get("playerlist", url_base)
        for j in lista if isinstance(lista, list) else []:
            nombres = {nombre_base(j.get(k)) for k in ("riotId", "riotIdGameName", "summonerName")}
            nombres.discard("")
            jugadores.append({
                "nombres": sorted(nombres),
                "campeon": j.get("championName") or j.get("rawChampionName") or "",
                "equipo": j.get("team") or "",
            })
    except (OSError, ValueError):
        pass
    return yo, jugadores


def _buscar_registro_existente(carpeta: Path, inicio_epoch: float) -> Path | None:
    """Si esta misma partida ya tiene archivo (por ejemplo, reabriste el registrador a mitad de partida), lo reutiliza."""
    for cand in sorted(carpeta.glob("partida_*.jsonl"), reverse=True)[:40]:
        try:
            with open(cand, encoding="utf-8") as f:
                meta = json.loads(f.readline())
        except (OSError, ValueError):
            continue
        if meta.get("tipo") == "meta" and abs(float(meta.get("inicio_epoch", 0)) - inicio_epoch) <= 4.0:
            return cand
    return None


def _abrir_partida(carpeta: Path, t_poll: float, game_time: float, stats: dict, url_base: str) -> dict:
    inicio_epoch = t_poll - game_time
    yo, jugadores = _datos_jugadores(url_base)
    carpeta.mkdir(parents=True, exist_ok=True)

    vistos: set = set()
    terminada = False
    ruta = _buscar_registro_existente(carpeta, inicio_epoch)
    if ruta is not None:
        meta_previa = {}
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(linea)
            except ValueError:
                continue
            if d.get("tipo") == "meta":
                meta_previa = d
            elif d.get("tipo") == "evento" and isinstance(d.get("ev"), dict):
                vistos.add(d["ev"].get("EventID"))
            elif d.get("tipo") == "fin":
                terminada = True
        yo = yo or meta_previa.get("jugador", "")
        if not jugadores:
            jugadores = meta_previa.get("jugadores") or []
        inicio_epoch = float(meta_previa.get("inicio_epoch") or inicio_epoch)
        print(f"\n🔁 Retomando el registro de la partida en curso → {ruta.name} ({len(vistos)} eventos ya guardados)")
        archivo = open(ruta, "a", encoding="utf-8")
    else:
        ruta = carpeta / f"partida_{datetime.fromtimestamp(inicio_epoch):%Y-%m-%d_%H-%M-%S}.jsonl"
        archivo = open(ruta, "a", encoding="utf-8")
        meta = {"tipo": "meta", "version": 1, "inicio_epoch": inicio_epoch, "jugador": yo,
                "modo": stats.get("gameMode", ""), "jugadores": jugadores}
        archivo.write(json.dumps(meta, ensure_ascii=False) + "\n")
        archivo.flush()
        yo_base = nombre_base(yo)
        campeon_yo = next(
            (j.get("campeon") for j in jugadores if yo_base and yo_base in j.get("nombres", [])),
            "",
        )
        print(
            f"[logger] Partida detectada ({stats.get('gameMode', '?')}): "
            f"{yo or '(sin identificar)'} ({campeon_yo or '?'})",
            flush=True,
        )
    return {
        "archivo": archivo,
        "ruta": ruta,
        "vistos": vistos,
        "yo": nombre_base(yo),
        "jugador": yo,
        "jugadores": jugadores,
        "inicio_epoch": inicio_epoch,
        "modo": stats.get("gameMode", ""),
        "meta_completa": bool(yo and jugadores),
        "terminada": terminada,
        "ultimo_game_time": game_time,
    }


def _registrar(partida: dict, ev: dict, epoch: float) -> None:
    linea = {"tipo": "evento", "epoch": round(epoch, 2), "game_time": ev.get("EventTime"), "ev": ev}
    partida["archivo"].write(json.dumps(linea, ensure_ascii=False) + "\n")
    partida["archivo"].flush()

    yo = partida["yo"]
    nombre = ev.get("EventName")
    minuto = _mmss(float(ev.get("EventTime") or 0))
    if nombre == "ChampionKill":
        killer = ev.get("KillerName") or "?"
        victim = ev.get("VictimName") or "?"
        assisters = [nombre_base(a) for a in (ev.get("Assisters") or [])]
        if yo and (nombre_base(killer) == yo or nombre_base(victim) == yo):
            print(f"[logger] [{minuto}] Kill: {killer} -> {victim}", flush=True)
        elif yo and yo in assisters:
            print(f"[logger] [{minuto}] Asistencia: {killer} -> {victim}", flush=True)
    elif nombre in ("Multikill", "Ace", "DragonKill", "BaronKill", "HeraldKill"):
        actor = ev.get("Acer") if nombre == "Ace" else ev.get("KillerName")
        print(f"[logger] [{minuto}] {nombre}: {actor or '?'}", flush=True)
    elif nombre == "GameEnd":
        partida["terminada"] = True
        archivo = partida["archivo"]
        archivo.write(json.dumps({"tipo": "fin", "resultado": ev.get("Result", "")}, ensure_ascii=False) + "\n")
        archivo.flush()
        print(f"   🏁 [{minuto}] Fin de la partida ({ev.get('Result', '?')}) — registro guardado.", flush=True)


def _cerrar(partida: dict | None) -> None:
    if partida and not partida["archivo"].closed:
        partida["archivo"].close()


def ejecutar(detener: threading.Event | None = None, carpeta: Path = EVENTOS_DIR,
             intervalo: float = INTERVALO_S, url_base: str = URL_BASE) -> None:
    """Bucle principal. `detener` (opcional) permite cortarlo desde otro hilo (para pruebas)."""
    carpeta.mkdir(parents=True, exist_ok=True)
    print(f"📡 Registrador de LoL activo. Los eventos se guardan en: {carpeta}")
    print("   Dejá esta ventana abierta durante todo el torneo. Ctrl+C para salir.\n")

    partida: dict | None = None
    ultimo_ok = 0.0
    esperando_avisado = False
    try:
        while not (detener is not None and detener.is_set()):
            try:
                stats = _get("gamestats", url_base)
                t_poll = time.time()
                game_time = float(stats.get("gameTime", 0.0))
                eventos = (_get("eventdata", url_base) or {}).get("Events", [])
            except (OSError, ValueError, KeyError):
                # Sin partida en curso (el servidor local solo existe mientras se juega) o el juego aún carga.
                if partida is not None and time.time() - ultimo_ok > CORTE_SIN_RESPUESTA_S:
                    print("   ⏹️  La partida terminó o se cerró el juego.")
                    _cerrar(partida)
                    partida = None
                if partida is None and not esperando_avisado:
                    print("⏳ Esperando una partida...")
                    esperando_avisado = True
                time.sleep(3.0 if partida is None else intervalo)
                continue

            ultimo_ok = t_poll
            esperando_avisado = False
            if partida is None or game_time < partida["ultimo_game_time"] - 5:
                _cerrar(partida)
                partida = _abrir_partida(carpeta, t_poll, game_time, stats, url_base)
            elif not partida.get("meta_completa") and not partida["archivo"].closed:
                # Si la partida arrancó en pantalla de carga, activeplayername/playerlist
                # pueden haber llegado vacíos al inicio: reintentar hasta completarlos.
                yo_n, jugs_n = _datos_jugadores(url_base)
                yo_final = yo_n or partida.get("jugador", "")
                jugs_final = jugs_n or partida.get("jugadores", [])
                cambio = (yo_final != partida.get("jugador", "")) or (bool(jugs_final) and not partida.get("jugadores"))
                if cambio:
                    partida["jugador"] = yo_final
                    partida["yo"] = nombre_base(yo_final)
                    partida["jugadores"] = jugs_final
                    partida["meta_completa"] = bool(yo_final and jugs_final)
                    meta_upd = {
                        "tipo": "meta",
                        "version": 1,
                        "inicio_epoch": partida["inicio_epoch"],
                        "jugador": yo_final,
                        "modo": partida.get("modo", ""),
                        "jugadores": jugs_final,
                    }
                    partida["archivo"].write(json.dumps(meta_upd, ensure_ascii=False) + "\n")
                    partida["archivo"].flush()
                    yb = nombre_base(yo_final)
                    champ_y = next(
                        (j.get("campeon") for j in jugs_final if yb and yb in j.get("nombres", [])),
                        "",
                    )
                    print(f"[logger] Datos de partida completados: {yo_final or '?'} ({champ_y or '?'})", flush=True)
            partida["ultimo_game_time"] = game_time

            for ev in eventos:
                eid = ev.get("EventID")
                if eid in partida["vistos"] or partida["archivo"].closed:
                    continue
                partida["vistos"].add(eid)
                # Hora real del evento = ahora - (tiempo de partida actual - tiempo del evento)
                epoch = t_poll - (game_time - float(ev.get("EventTime", game_time)))
                _registrar(partida, ev, epoch)
            time.sleep(intervalo)
    except KeyboardInterrupt:
        print("\n👋 Registrador detenido.")
    finally:
        _cerrar(partida)


def main() -> None:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    print("[logger] Escuchando cliente de LoL en 127.0.0.1:2999...", flush=True)
    ap = argparse.ArgumentParser(description="Registra los eventos de tus partidas de LoL desde el cliente local.")
    ap.add_argument("--carpeta", default=str(EVENTOS_DIR), help="Carpeta donde guardar los registros.")
    ap.add_argument("--intervalo", type=float, default=INTERVALO_S, help="Segundos entre consultas (por defecto 1.5).")
    ap.add_argument("--logger", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    ejecutar(carpeta=Path(args.carpeta), intervalo=args.intervalo)


if __name__ == "__main__":
    main()
