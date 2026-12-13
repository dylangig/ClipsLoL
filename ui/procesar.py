"""ui/procesar.py — Vista Procesar y Consola en vivo."""

import asyncio
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import flet as ft

from ui.tema import (
    AMBER,
    BORDER,
    CONSOLA_BG,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    boton,
    campo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)


def construir_vista_procesar(ctx: dict) -> dict:
    """Construye la vista Procesar junto con la Consola en vivo y devuelve controles/callbacks."""
    page = ctx["page"]
    config = ctx["config"]
    estado = ctx["estado"]
    cola_logs = ctx["cola_logs"]
    log_fn = ctx["log_fn"]
    dispatch_ui_fn = ctx["dispatch_ui_fn"]
    main_mod = ctx.get("main_mod")
    titulos_ia = ctx.get("titulos_ia")
    BASE_DIR = ctx["BASE_DIR"]
    SIN_VENTANA = ctx["SIN_VENTANA"]
    COOLDOWN_VOD_FALLIDO_S = ctx["COOLDOWN_VOD_FALLIDO_S"]
    comando_logger = ctx["comando_logger"]
    comando_motor = ctx["comando_motor"]
    entorno_desde_config = ctx["entorno_desde_config"]
    escanear_vods = ctx["escanear_vods"]
    guardar_config = ctx["guardar_config"]
    abrir_en_explorador = ctx["abrir_en_explorador"]
    eventos_dir_fn = ctx["eventos_dir_fn"]
    seleccionar_archivo_nativo_windows = ctx["seleccionar_archivo_nativo_windows"]
    notificar_escritorio = ctx["notificar_escritorio"]
    clasificar_log = ctx["clasificar_log"]
    capturar_salida_fn = ctx["capturar_salida_fn"]
    refrescar_chip_fn = ctx["refrescar_chip_fn"]
    chip_procesando = ctx["chip_procesando"]
    actualizar_barra_estado_fn = ctx["actualizar_barra_estado_fn"]
    ir_a_fn = ctx["ir_a_fn"]
    idx_galeria = ctx["idx_galeria"]
    cargar_galeria_fn = ctx["cargar_galeria_fn"]

    # ---------------------------------------------------------- Consola
    placeholder = ft.Container(
        padding=ft.Padding.symmetric(vertical=48, horizontal=16),
        alignment=ft.Alignment.CENTER,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.TERMINAL, size=28, color=MUTED),
                ft.Text(
                    "Pegá un link de Twitch o elegí un VOD detectado para empezar",
                    size=12.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "La salida del proceso y los logs en vivo van a aparecer acá.",
                    size=11,
                    color=ft.Colors.with_opacity(0.7, MUTED),
                    italic=True,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    log_view = ft.ListView(expand=True, spacing=3, auto_scroll=True, padding=12)
    log_view.controls.append(placeholder)

    consola = ft.Container(
        content=log_view,
        bgcolor=CONSOLA_BG,
        border_radius=12,
        border=ft.Border.all(1, BORDER),
        expand=True,
    )

    filtro_consola = {"modo": "todo"}
    historial_consola: list[dict] = []

    def _renderizar_consola() -> None:
        try:
            log_view.controls.clear()
        except Exception:
            pass
        modo = filtro_consola.get("modo", "todo")
        for entrada in historial_consola:
            if modo == "aviso" and (entrada or {}).get("nivel") != "aviso":
                continue
            if modo == "error" and (entrada or {}).get("nivel") != "error":
                continue
            texto = str((entrada or {}).get("texto", ""))
            try:
                rep = int((entrada or {}).get("repeticiones", 1) or 1)
            except Exception:
                rep = 1
            if rep > 1:
                texto = f"{texto} (×{rep})"
            nivel_ln = (entrada or {}).get("nivel", "info")
            if nivel_ln == "error":
                color_ln = RED
            elif nivel_ln == "aviso":
                color_ln = AMBER
            elif "[OK]" in texto or "✅" in texto:
                color_ln = GREEN
            else:
                color_ln = "#C3D0E0"
            try:
                log_view.controls.append(
                    ft.Text(texto, size=12, font_family="Consolas", color=color_ln)
                )
            except Exception:
                pass
        if not log_view.controls:
            try:
                log_view.controls.append(placeholder)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    async def bombear_logs() -> None:
        while True:
            hubo = False
            while not cola_logs.empty():
                mensaje = cola_logs.get_nowait()
                nivel = clasificar_log(mensaje)
                if historial_consola and historial_consola[-1].get("texto") == mensaje:
                    historial_consola[-1]["repeticiones"] = int(historial_consola[-1].get("repeticiones", 1) or 1) + 1
                    # actualizar nivel por si cambió la clasificación
                    historial_consola[-1]["nivel"] = nivel
                else:
                    historial_consola.append({"nivel": nivel, "texto": mensaje, "repeticiones": 1})
                hubo = True
            if len(historial_consola) > 3000:
                del historial_consola[:1000]
            if hubo:
                _renderizar_consola()
            await asyncio.sleep(0.05)

    def limpiar_consola(e=None) -> None:
        historial_consola.clear()
        try:
            log_view.controls.clear()
            log_view.controls.append(placeholder)
        except Exception:
            pass
        mostrar_toast("Consola limpiada", page=page)
        try:
            page.update()
        except Exception:
            pass

    def _copiar_consola(e=None) -> None:
        try:
            texto = "\n".join(
                (getattr(c, "value", "") or "") for c in log_view.controls
                if hasattr(c, "value")
            )
            page.set_clipboard(texto)
        except Exception:
            pass
        mostrar_toast("Consola copiada al portapapeles", page=page)

    btn_filtro_todo = ft.TextButton(content="Todo", on_click=lambda e: _set_filtro_consola("todo"))
    btn_filtro_avisos = ft.TextButton(content="Avisos", on_click=lambda e: _set_filtro_consola("aviso"))
    btn_filtro_errores = ft.TextButton(content="Errores", on_click=lambda e: _set_filtro_consola("error"))

    def _set_filtro_consola(modo: str) -> None:
        filtro_consola["modo"] = modo
        try:
            btn_filtro_todo.bgcolor = GOLD if modo == "todo" else None
            btn_filtro_todo.color = "#0A1018" if modo == "todo" else MUTED
            btn_filtro_avisos.bgcolor = GOLD if modo == "aviso" else None
            btn_filtro_avisos.color = "#0A1018" if modo == "aviso" else MUTED
            btn_filtro_errores.bgcolor = GOLD if modo == "error" else None
            btn_filtro_errores.color = "#0A1018" if modo == "error" else MUTED
        except Exception:
            pass
        _renderizar_consola()

    try:
        estado["consola"] = {
            "historial": historial_consola,
            "filtro": filtro_consola,
            "log_view": log_view,
            "renderizar": _renderizar_consola,
            "limpiar": limpiar_consola,
            "copiar": _copiar_consola,
            "set_filtro": _set_filtro_consola,
        }
    except Exception:
        pass

    try:
        _set_filtro_consola("todo")
    except Exception:
        pass

    cabecera_consola = ft.Row(
        [
            titulo_seccion("Consola en vivo", ft.Icons.TERMINAL),
            ft.Row(
                [btn_filtro_todo, btn_filtro_avisos, btn_filtro_errores],
                spacing=4,
                tight=True,
            ),
            ft.Row(
                [
                    ft.IconButton(
                        icon=ft.Icons.CLEAR_ALL,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Limpiar",
                        on_click=limpiar_consola,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CONTENT_COPY,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Copiar",
                        on_click=_copiar_consola,
                    ),
                ],
                spacing=4,
                tight=True,
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        height=28,
    )

    # ---------------------------------------------------------- Logger
    btn_logger = boton(
        "Iniciar logger",
        icono=ft.Icons.PLAY_ARROW,
        primario=True,
        on_click=lambda e: alternar_logger(),
    )

    def alternar_logger() -> None:
        proceso = estado["logger"]
        if proceso is None:
            cmd = comando_logger()
            if not cmd:
                log_fn("[ERROR] No se pudo iniciar el logger: motor.exe no encontrado.")
                return
            try:
                env_logger = os.environ.copy()
                env_logger["PYTHONUNBUFFERED"] = "1"
                env_logger["PYTHONIOENCODING"] = "utf-8"
                proceso = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env_logger,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
            except Exception as ex:
                log_fn(f"[ERROR] No se pudo iniciar el logger: {ex}")
                return

            estado["logger"] = proceso
            btn_logger.content = "Detener logger"
            btn_logger.icon = ft.Icons.STOP
            btn_logger.icon_color = TEXT
            btn_logger.bgcolor = "#8E2338"
            btn_logger.color = TEXT
            refrescar_chip_fn(True)
            log_fn("[LOGGER] Iniciado. Los eventos se guardan en Eventos_LoL/")

            def leer():
                try:
                    for linea in proceso.stdout:
                        log_fn(f"[logger] {linea.rstrip()}")
                except Exception:
                    pass
                # Si el proceso terminó inesperadamente, volver el botón a "Iniciar logger".
                if estado.get("logger") is proceso:
                    estado["logger"] = None
                    try:
                        btn_logger.content = "Iniciar logger"
                        btn_logger.icon = ft.Icons.PLAY_ARROW
                        btn_logger.icon_color = "#0A1018"
                        btn_logger.bgcolor = GOLD
                        btn_logger.color = "#0A1018"
                        refrescar_chip_fn(False)
                    except Exception:
                        pass
                log_fn("[LOGGER] El proceso terminó.")
                try:
                    page.update()
                except Exception:
                    pass

            threading.Thread(target=leer, daemon=True).start()
        else:
            try:
                proceso.terminate()
            except Exception:
                pass
            estado["logger"] = None
            btn_logger.content = "Iniciar logger"
            btn_logger.icon = ft.Icons.PLAY_ARROW
            btn_logger.icon_color = "#0A1018"
            btn_logger.bgcolor = GOLD
            btn_logger.color = "#0A1018"
            refrescar_chip_fn(False)
            log_fn("[LOGGER] Detenido por el usuario.")
        page.update()

    tarjeta_logger = tarjeta(
        titulo_seccion("Logger de partidas", ft.Icons.SPORTS_ESPORTS),
        subtitulo(
            "Dejalo prendido mientras jugás: registra en vivo los eventos de cada partida "
            "para recortar los clips usando los eventos del cliente de LoL."
        ),
        ft.Row(
            [
                btn_logger,
                ft.TextButton(
                    content="Abrir carpeta de eventos",
                    icon=ft.Icons.FOLDER,
                    on_click=lambda e: (abrir_en_explorador(eventos_dir_fn()), page.update()),
                ),
            ],
            spacing=10,
        ),
    )

    # ---------------------------------------------------------- Vigilancia automática
    vigilar_switch = ft.Switch(
        label="Vigilar carpeta VODs (Auto-iniciar al terminar OBS)",
        value=bool(config.get("vigilar_vods", False)),
        active_color=GOLD,
    )

    estado_vigilancia = {"estado_previo": {}, "activo": False, "fallidos": {}}

    def _procesar_vod_detectado(vod_path: Path, clave_vod=None) -> bool:
        clave = str(clave_vod if clave_vod is not None else vod_path)
        exitoso = False
        try:
            estado["procesando"] = True
            if main_mod is not None:
                try:
                    main_mod.BASE_DIR = BASE_DIR
                    main_mod.VOD_DIR = BASE_DIR / "VODs"
                except Exception:
                    pass
                carpeta = vod_path
                try:
                    carpeta = main_mod.resolver_carpeta_vod(vod_path, mover=True)
                except Exception:
                    carpeta = vod_path.parent if vod_path.is_file() else vod_path
                log_fn(f"[VOD] VOD estabilizado detectado: {Path(carpeta).name}")
                page.update()
                try:
                    main_mod.imprimir_config_efectiva(config)
                except Exception:
                    pass
                try:
                    with capturar_salida_fn(log_fn):
                        resultado = main_mod.main([str(carpeta)])
                    # main() devuelve 0 si terminó bien; 1/otro indica fallo.
                    exitoso = resultado in (None, 0)
                    if not exitoso:
                        log_fn(f"[AVISO] El VOD '{Path(carpeta).name}' no se pudo procesar (código {resultado}). Queda en cuarentena.")
                except SystemExit as ex:
                    exitoso = ex.code in (None, 0)
                    if not exitoso:
                        log_fn(f"[AVISO] El VOD '{Path(carpeta).name}' terminó con código {ex.code}. Queda en cuarentena.")
                except Exception as ex:
                    log_fn(f"[ERROR] Error procesando VOD automático: {ex}")
            else:
                log_fn("[AVISO] Módulo main no disponible para procesar VOD automático.")
        except Exception as ex:
            try:
                log_fn(f"[ERROR] Error procesando VOD automático: {ex}")
            except Exception:
                pass
        finally:
            estado["procesando"] = False
            try:
                fallidos = estado_vigilancia.setdefault("fallidos", {})
                if exitoso:
                    fallidos.pop(clave, None)
                else:
                    fallidos[clave] = time.time()
            except Exception:
                pass
            try:
                chip_procesando.visible = False
            except Exception:
                pass
            try:
                page.update()
            except Exception:
                pass
        return exitoso

    def _vigilar_vods_loop() -> None:
        estado_vigilancia["activo"] = True
        while vigilar_switch.value:
            if not estado.get("procesando", False):
                try:
                    vods_dir = BASE_DIR / "VODs"
                    listos = []
                    if main_mod is not None:
                        listos = main_mod.detectar_vods_listos_en_raiz(
                            vods_dir, segundos_estabilidad=10,
                            estado_previo=estado_vigilancia["estado_previo"],
                        )
                    fallidos = estado_vigilancia.setdefault("fallidos", {})
                    ahora = time.time()
                    # Purgar cuarentenas vencidas.
                    for _clave, _ts in list(fallidos.items()):
                        try:
                            if ahora - float(_ts) >= COOLDOWN_VOD_FALLIDO_S:
                                fallidos.pop(_clave, None)
                        except (TypeError, ValueError):
                            fallidos.pop(_clave, None)
                    for vod in listos:
                        clave = str(vod)
                        ts = fallidos.get(clave)
                        if ts is not None:
                            try:
                                if ahora - float(ts) < COOLDOWN_VOD_FALLIDO_S:
                                    continue  # ya falló: no reintentar en bucle
                            except (TypeError, ValueError):
                                pass
                        threading.Thread(
                            target=_procesar_vod_detectado, args=(Path(vod), clave), daemon=True
                        ).start()
                except Exception as ex:
                    try:
                        log_fn(f"[AVISO] Vigilancia VODs: {ex}")
                    except Exception:
                        pass
            try:
                time.sleep(5)
            except Exception:
                break
        estado_vigilancia["activo"] = False

    def _on_vigilar_change(e=None) -> None:
        try:
            config["vigilar_vods"] = bool(vigilar_switch.value)
            guardar_config(config)
        except Exception:
            pass
        if vigilar_switch.value and not estado_vigilancia.get("activo", False):
            threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    vigilar_switch.on_change = _on_vigilar_change

    tarjeta_vigilancia = tarjeta(
        titulo_seccion("Vigilancia automática", ft.Icons.VISIBILITY),
        subtitulo("Detecta grabaciones nuevas de OBS y las procesa al terminar de escribirse."),
        vigilar_switch,
    )

    if bool(config.get("vigilar_vods", False)):
        threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    # ---------------------------------------------------------- Recortar VOD + Stepper
    vod_input = campo(
        "Link del VOD de Twitch o ruta de un archivo / carpeta",
        hint_text="https://www.twitch.tv/videos/...   ·   VODs\\video.mp4",
        expand=True,
    )

    vod_dropdown = ft.Dropdown(
        label="VODs detectados",
        hint_text="Sueltos o en sesiones VOD_*",
        options=[
            ft.DropdownOption(key=str(p), text=etiqueta)
            for p, etiqueta in escanear_vods()
        ],
        on_select=lambda e: (setattr(vod_input, "value", (getattr(e.control, "value", None) or getattr(e, "value", None) or "")), page.update()),
        expand=True,
        dense=True,
        height=40,
    )

    def refrescar_vod_dropdown() -> None:
        try:
            vod_dropdown.options = [
                ft.DropdownOption(key=str(p), text=etiqueta)
                for p, etiqueta in escanear_vods()
            ]
            page.update()
        except Exception:
            pass

    btn_procesar = boton(
        "Recortar clips",
        icono=ft.Icons.MOVIE_CREATION,
        primario=True,
        on_click=lambda e: lanzar_proceso(),
        height=44,
        expand=True,
    )

    def _elegir_vod_nativo(e=None) -> None:
        def _worker():
            path = seleccionar_archivo_nativo_windows(
                "Videos (*.mp4;*.mkv;*.flv;*.ts;*.mov)\0*.mp4;*.mkv;*.flv;*.ts;*.mov\0"
            )
            if path:
                def _upd():
                    vod_input.value = path
                    page.update()
                dispatch_ui_fn(_upd)
        threading.Thread(target=_worker, daemon=True).start()

    btn_elegir = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_size=18,
        icon_color=TEXT,
        tooltip="Elegir archivo",
        width=40,
        height=40,
        on_click=_elegir_vod_nativo,
    )

    def lanzar_proceso() -> None:
        if estado["procesando"]:
            log_fn("[AVISO] Ya hay un proceso en curso.")
            return
        fuente = (vod_input.value or "").strip()
        if not fuente:
            log_fn("[AVISO] Pegá un link de Twitch o elegí un archivo primero.")
            return

        estado["procesando"] = True
        try:
            chip_procesando.visible = True
        except Exception:
            pass
        btn_procesar.disabled = True
        clip_count = {"n": 0}
        log_fn("─" * 72)
        log_fn(f"[PROCESO] Procesando: {fuente}")

        # Reset progreso
        proc_progress_bar.value = 0
        proc_status_text.value = "Iniciando..."
        proc_timer_text.value = "00:00"
        proc_success_row.controls.clear()
        proc_success_row.visible = False
        proc_progress_ring.visible = True
        set_paso(0, "activo", "Iniciando VOD...")

        inicio_proc = time.time()

        def cronometro():
            while estado["procesando"]:
                transcurrido = int(time.time() - inicio_proc)
                mm, ss = divmod(transcurrido, 60)

                def _upd(t=f"{mm:02d}:{ss:02d}"):
                    proc_timer_text.value = t
                    page.update()

                dispatch_ui_fn(_upd)
                time.sleep(1)

        threading.Thread(target=cronometro, daemon=True).start()

        def actualizar_progreso(linea: str) -> None:
            low = linea.lower()
            if "procesando vod" in low or "\U0001f680" in linea:
                set_paso(0, "activo", "Iniciando VOD...")
            if "transcripci" in low or "whisper" in low or "generar_srt" in low:
                set_paso(0, "activo", "Audio / Whisper...")
            if "eventos" in low or "obtener_cortes_cliente" in low:
                set_paso(1, "activo", "Eventos LoL...")
            if "zoom por visi" in low or "corte por visi" in low or "decidir_zoom" in low or "decidir_cortes" in low or "visi" in low:
                set_paso(2, "activo", "Visión IA...")
            if "analizar_por_candidatos" in low or "obtener_cortes_ia" in low or "candidatos" in low:
                set_paso(3, "activo", "Cortes IA...")
            m = re.search(r"clip\s+(\d+)\s*/\s*(\d+)", low)
            if "\U0001f39e" in linea or "renderizando" in low or m:
                if m:
                    i = int(m.group(1))
                    total = int(m.group(2))
                    set_paso(4, "activo", f"Renderizando clip {i}/{total}...")
                    proc_progress_bar.value = i / max(total, 1)
                    proc_status_text.value = f"Renderizando clip {i}/{total}..."
                else:
                    set_paso(4, "activo", "Render FFmpeg...")
                    proc_status_text.value = "Render FFmpeg..."
            if "clip generado" in low or "\u2705" in linea:
                clip_count["n"] += 1
            if "vod completo" in low or "proceso de vod finalizado" in low or "\U0001f389" in linea:
                set_paso(5, "completado", "Completado")
                proc_progress_bar.value = 1.0
                proc_status_text.value = f"VOD procesado: {clip_count['n']} clips listos"
            try:
                page.update()
            except Exception:
                pass

        env = entorno_desde_config(config)

        def trabajador():
            returncode = None
            try:
                proceso = subprocess.Popen(
                    comando_motor(fuente),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
                for linea in proceso.stdout:
                    log_fn(linea.rstrip())
                    dispatch_ui_fn(lambda l=linea.rstrip(): actualizar_progreso(l))
                proceso.wait()
                returncode = proceso.returncode
                log_fn(f"[OK] Proceso finalizado (código {proceso.returncode}).")
            except Exception as ex:
                log_fn(f"[ERROR] Error al ejecutar main.py: {ex}")
                returncode = -1
            finally:
                def _fin_proceso(rc=returncode, clips=clip_count["n"]):
                    estado["procesando"] = False
                    try:
                        chip_procesando.visible = False
                        actualizar_barra_estado_fn(False, "")
                    except Exception:
                        pass
                    btn_procesar.disabled = False
                    proc_progress_ring.visible = False
                    if rc == 0:
                        set_paso(5, "completado", f"VOD procesado: {clips} clips listos")
                        proc_progress_bar.value = 1.0
                        proc_status_text.value = f"VOD procesado: {clips} clips listos"
                        btn_ir_galeria = boton(
                            "Ir a Galería",
                            icono=ft.Icons.VIDEO_LIBRARY,
                            primario=True,
                            on_click=lambda e: (ir_a_fn(idx_galeria), cargar_galeria_fn()),
                        )
                        proc_success_row.controls = [btn_ir_galeria]
                        proc_success_row.visible = True
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONASTERISK)
                        except Exception:
                            pass
                        try:
                            mostrar_toast(f"VOD procesado: {clips} clips listos", page=page)
                        except Exception:
                            pass
                        try:
                            notificar_escritorio("VOD procesado", f"{clips} clips listos")
                        except Exception:
                            pass
                    else:
                        motivo = "Proceso detenido" if (rc is not None and rc < 0) else f"Error (código {rc})"
                        set_paso(4, "error", motivo)
                        proc_status_text.value = motivo
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONHAND)
                        except Exception:
                            pass
                        try:
                            mostrar_toast(motivo, tipo="error", page=page)
                        except Exception:
                            pass
                    try:
                        cargar_galeria_fn()
                    except Exception:
                        pass
                    page.update()

                dispatch_ui_fn(_fin_proceso)

        threading.Thread(target=trabajador, daemon=True).start()
        page.update()

    PASOS_PROCESO = [
        ("Audio / Whisper", ft.Icons.GRAPHIC_EQ),
        ("Eventos LoL", ft.Icons.SPORTS_ESPORTS),
        ("Visión IA", ft.Icons.VISIBILITY),
        ("Cortes IA", ft.Icons.CONTENT_CUT),
        ("Render FFmpeg", ft.Icons.MOVIE_CREATION),
        ("Completado", ft.Icons.TASK_ALT),
    ]
    step_icons: list[ft.Container] = []
    step_labels: list[ft.Text] = []
    step_lines: list[ft.Container] = []
    for nombre_paso, icono_paso in PASOS_PROCESO:
        step_icons.append(
            ft.Container(
                width=30,
                height=30,
                border_radius=15,
                bgcolor=SURFACE_ALT,
                border=ft.Border.all(1, BORDER),
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(icono_paso, size=16, color=MUTED),
            )
        )
        step_labels.append(
            ft.Text(nombre_paso, size=10.5, color=MUTED, text_align=ft.TextAlign.CENTER)
        )
    stepper_controls: list[ft.Control] = []
    for idx_paso in range(len(PASOS_PROCESO)):
        stepper_controls.append(
            ft.Column(
                [step_icons[idx_paso], step_labels[idx_paso]],
                spacing=5,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            )
        )
        if idx_paso < len(PASOS_PROCESO) - 1:
            linea_seg = ft.Container(height=2, bgcolor=BORDER, border_radius=1, expand=True)
            step_lines.append(linea_seg)
            stepper_controls.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.only(bottom=18),
                    content=ft.Row([linea_seg], spacing=0),
                )
            )

    proc_progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, color=GOLD, visible=False)
    proc_status_text = ft.Text("En espera...", size=12, color=MUTED)
    proc_progress_bar = ft.ProgressBar(value=0, color=GOLD, bgcolor=SURFACE_ALT, visible=True)
    proc_timer_text = ft.Text("00:00", size=12, color=MUTED)
    proc_success_row = ft.Row([], spacing=10, visible=False)

    tarjeta_progreso = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=14,
        content=ft.Column(
            [
                ft.Row(
                    [titulo_seccion("Progreso del procesamiento", ft.Icons.TIMELINE), proc_timer_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Row(
                    stepper_controls,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row([proc_progress_ring, proc_status_text], spacing=8),
                proc_progress_bar,
                proc_success_row,
            ],
            spacing=10,
            tight=True,
        ),
    )

    def set_paso(i: int, estado_paso: str, motivo: str = "") -> None:
        for idx, (_, icono_base) in enumerate(PASOS_PROCESO):
            if idx < i:
                step_icons[idx].bgcolor = ft.Colors.with_opacity(0.16, GREEN)
                step_icons[idx].border = ft.Border.all(1, GREEN)
                step_icons[idx].content = ft.Icon(ft.Icons.CHECK, size=16, color=GREEN)
                step_labels[idx].color = GREEN
            elif idx == i:
                if estado_paso == "activo":
                    step_icons[idx].bgcolor = GOLD
                    step_icons[idx].border = ft.Border.all(1, GOLD)
                    step_icons[idx].content = ft.Icon(icono_base, size=16, color="#0A1018")
                    step_labels[idx].color = GOLD
                elif estado_paso == "error":
                    step_icons[idx].bgcolor = RED
                    step_icons[idx].border = ft.Border.all(1, RED)
                    step_icons[idx].content = ft.Icon(ft.Icons.CLOSE, size=16, color="#FFFFFF")
                    step_labels[idx].color = RED
                elif estado_paso == "completado":
                    step_icons[idx].bgcolor = ft.Colors.with_opacity(0.16, GREEN)
                    step_icons[idx].border = ft.Border.all(1, GREEN)
                    step_icons[idx].content = ft.Icon(ft.Icons.CHECK, size=16, color=GREEN)
                    step_labels[idx].color = GREEN
            else:
                step_icons[idx].bgcolor = SURFACE_ALT
                step_icons[idx].border = ft.Border.all(1, BORDER)
                step_icons[idx].content = ft.Icon(icono_base, size=16, color=MUTED)
                step_labels[idx].color = MUTED
        for l_idx, linea_ctrl in enumerate(step_lines):
            if l_idx < i or (i >= len(PASOS_PROCESO) - 1 and estado_paso == "completado"):
                linea_ctrl.bgcolor = GREEN
            elif l_idx == i and estado_paso == "activo":
                linea_ctrl.bgcolor = ft.Colors.with_opacity(0.45, GOLD)
            else:
                linea_ctrl.bgcolor = BORDER
        if motivo:
            proc_status_text.value = motivo
            try:
                actualizar_barra_estado_fn(estado.get("procesando", False), motivo)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    tarjeta_vod = tarjeta(
        titulo_seccion("Recortar VOD", ft.Icons.MOVIE_CREATION),
        ft.Row([vod_input, btn_elegir], spacing=8),
        vod_dropdown,
        btn_procesar,
    )

    gancho_input = campo(
        "Gancho inicial (vacío = automático variado)",
        hint_text="Dejalo vacío para gancho automático variado",
        expand=True,
    )

    def _generar_ideas_async(btn, campo_txt, asignar_primera: bool = False) -> None:
        base = (campo_txt.value or "").strip()
        try:
            btn.disabled = True
            page.update()
        except Exception:
            pass

        def _worker() -> None:
            try:
                ideas = []
                if titulos_ia is not None:
                    try:
                        ideas = titulos_ia.generar_ideas_gancho(base or "clip de LoL", campeon="", cantidad=4)
                    except Exception:
                        ideas = []
                if asignar_primera and ideas:
                    campo_txt.value = ideas[0]
                log_fn("Ideas de gancho: " + " | ".join(ideas))
            except Exception:
                pass
            finally:
                try:
                    btn.disabled = False
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _generar_ideas_gancho_ui(e=None) -> None:
        _generar_ideas_async(btn_generar_ideas, gancho_input, asignar_primera=False)

    btn_generar_ideas = boton(
        "Generar ideas",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_generar_ideas_gancho_ui,
    )

    tarjeta_gancho = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.ExpansionTile(
            title=titulo_seccion("Gancho para este lote (opcional)", ft.Icons.AUTO_AWESOME),
            subtitle=ft.Text("Vacío = automático variado por clip", size=11, color=MUTED),
            expanded=False,
            dense=True,
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls_padding=ft.Padding.only(left=8, right=8, bottom=12, top=4),
            controls=[
                ft.Column([gancho_input, btn_generar_ideas], spacing=10, tight=True),
            ],
        ),
    )

    vista_procesar = ft.Row(
        [
            ft.Column(
                [
                    tarjeta_vod,
                    tarjeta_gancho,
                    tarjeta_logger,
                    tarjeta_vigilancia,
                ],
                expand=7,
                spacing=12,
                scroll=ft.ScrollMode.AUTO,
            ),
            ft.Column(
                [
                    tarjeta_progreso,
                    ft.Column(
                        [cabecera_consola, consola],
                        expand=True,
                        spacing=8,
                    ),
                ],
                expand=13,
                spacing=12,
            ),
        ],
        spacing=14,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    return {
        "vista": vista_procesar,
        "alternar_logger": alternar_logger,
        "bombear_logs": bombear_logs,
        "refrescar_vod_dropdown": refrescar_vod_dropdown,
    }


__all__ = ["construir_vista_procesar"]
