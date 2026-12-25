"""Tests unitarios para el Bloque 1 de mejoras: anti-repetición, tope diario TikTok y filtro de hashtags."""

import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import banco_estilo
import generador_copy
import publicador
import titulos_ia


def test_historial_copy_reciente_tolera_archivos_faltantes_y_corruptos(tmp_path):
    # Carpeta vacía: no lanza excepción y devuelve estructura limpia
    vacio = titulos_ia.obtener_historial_copy_reciente(base_dir=tmp_path, limite=10)
    assert vacio == {
        "titulos": [],
        "ganchos": [],
        "ctas": [],
        "campeones": [],
        "patrones": [],
        "angulos": [],
    }

    # publicaciones.json corrupto + metricas_clips.jsonl con líneas corruptas intercaladas
    (tmp_path / "publicaciones.json").write_text("{corrupto...", encoding="utf-8")
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(exist_ok=True)
    metricas = logs_dir / "metricas_clips.jsonl"
    metricas.write_text(
        "\n"
        "no es json\n"
        + json.dumps(
            {
                "tipo": "generado",
                "campeon": "Sylas",
                "gancho_overlay": "SYLAS BROKEN CHAMP",
                "cta_overlay": "¿Para cuándo el nerf a esto?",
                "titulo_yt": "Sylas: SYLAS BROKEN CHAMP | LoL",
            },
            ensure_ascii=False,
        )
        + "\n{linea_rota\n"
        + json.dumps(
            {
                "tipo": "publicado",
                "campeon": "Lux",
                "gancho_overlay": "¿En qué pensaba esa Lux?",
                "titulo_yt": "¿En qué pensaba esa Lux? | LoL",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    hist = banco_estilo.obtener_historial_copy_reciente(base_dir=tmp_path, limite=10)
    assert "SYLAS BROKEN CHAMP" in hist["ganchos"]
    assert "¿En qué pensaba esa Lux?" in hist["ganchos"]
    assert "Sylas" in hist["campeones"]
    assert "Lux" in hist["campeones"]
    assert "¿Para cuándo el nerf a esto?" in hist["ctas"]


def test_deteccion_plantillas_calcadas_y_rotacion_angulos(tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(exist_ok=True)
    (tmp_path / "publicaciones.json").write_text(
        json.dumps(
            {
                "clips": {
                    "Clip_01": {
                        "campeon": "Sylas",
                        "titulo_yt": "SYLAS BROKEN CHAMP",
                        "gancho": "SYLAS BROKEN CHAMP",
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (logs_dir / "metricas_clips.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "campeon": "Lux",
                        "gancho_overlay": "¿En qué pensaba esa Lux?",
                        "titulo_yt": "¿En qué pensaba esa Lux? | LoL",
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "campeon": "Caitlyn",
                        "gancho_overlay": "¿Qué quiso hacer esa Caitlyn?",
                        "titulo_yt": "¿Qué quiso hacer esa Caitlyn? | LoL",
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    hist = titulos_ia.obtener_historial_copy_reciente(base_dir=tmp_path, limite=30)

    # Misma familia estructural de pregunta sobre error del rival
    p1 = titulos_ia.detectar_patron_plantilla("¿En qué pensaba esa Lux?")
    p2 = titulos_ia.detectar_patron_plantilla("¿Qué quiso hacer esa Ahri?")
    assert p1 == p2 == "plantilla_pregunta_error_rival"
    assert titulos_ia.es_copy_repetido_o_similar("¿Qué quiso hacer esa Ahri?", hist) is True
    assert titulos_ia.es_copy_repetido_o_similar("SYLAS BROKEN CHAMP", hist) is True

    # seleccionar_gancho descarta tanto repetición literal como plantilla calcada y rota el ángulo
    elegido = titulos_ia.seleccionar_gancho(
        candidatos=[
            "SYLAS BROKEN CHAMP",
            "¿Qué quiso hacer esa Ahri?",
            "1v2 a 1 de vida y lo doy vuelta.",
        ],
        historial=hist,
        base_dir=tmp_path,
        campeon="Sylas",
    )
    assert elegido == "1v2 a 1 de vida y lo doy vuelta."
    assert titulos_ia.clasificar_angulo_copy(elegido) == "desventaja"

    # construir_titulo_youtube y construir_caption_tiktok reemplazan candidatos repetidos
    tit_yt = titulos_ia.construir_titulo_youtube(
        campeon="Sylas",
        jugada="Solo Kill",
        gancho="SYLAS BROKEN CHAMP",
        base_dir=tmp_path,
    )
    assert "SYLAS BROKEN CHAMP" not in tit_yt.upper()

    cap_tt = titulos_ia.construir_caption_tiktok(
        gancho_o_titulo="¿Qué quiso hacer esa Ahri?",
        campeon="Sylas",
        base_dir=tmp_path,
    )
    assert "¿Qué quiso hacer esa Ahri?" not in cap_tt

    # Rotación continua de ángulos (desventaja, apuesta, error_polemica, reaccion) en 4 clips seguidos
    angulos_vistos = []
    hist_sim = {"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []}
    for _ in range(4):
        copy_res = generador_copy.generar_copy_clip(
            {"campeon": "Aatrox", "jugada": "Outplay 1v2", "frases": []},
            config={"hashtags_base": ["#LoL"]},
            historial=hist_sim,
        )
        g = copy_res["gancho_overlay"]
        ang = titulos_ia.clasificar_angulo_copy(g)
        angulos_vistos.append(ang)
        hist_sim["ganchos"].append(g)
        hist_sim["titulos"].append(copy_res["titulo_yt"])
        hist_sim["patrones"].append(titulos_ia.detectar_patron_plantilla(g))
        hist_sim["angulos"].append(ang)

    assert len(set(angulos_vistos)) >= 3
    for i in range(1, len(angulos_vistos)):
        assert angulos_vistos[i] != angulos_vistos[i - 1]


def test_generar_opciones_copy_descarta_candidatos_ia_repetidos(monkeypatch, tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "metricas_clips.jsonl").write_text(
        json.dumps(
            {
                "campeon": "Sylas",
                "titulo_yt": "SYLAS BROKEN CHAMP",
                "gancho_overlay": "¿En qué pensaba esa Lux?",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    ia_repetida = [
        {
            "enfoque": "Curiosidad / Pregunta",
            "titulo_yt": "¿Qué quiso hacer esa Ahri?",
            "gancho_tiktok": "¿En qué pensaba esa Ahri?",
            "descripcion_corta": "",
            "cta_debate": "¿La peleabas o te ibas?",
        },
        {
            "enfoque": "Tryhard / Jugada",
            "titulo_yt": "SYLAS BROKEN CHAMP",
            "gancho_tiktok": "SYLAS BROKEN CHAMP",
            "descripcion_corta": "",
            "cta_debate": "¿Skill issue o champ roto?",
        },
        {
            "enfoque": "Humor / Reacción",
            "titulo_yt": "1v2 a 1 de vida con Sylas y lo doy vuelta",
            "gancho_tiktok": "1v2 a 1 de vida y no me bajan",
            "descripcion_corta": "",
            "cta_debate": "¿Te tilteabas si te pasaba?",
        },
    ]
    monkeypatch.setattr(generador_copy, "_intentar_ia", lambda *a, **kw: (ia_repetida, "Gemini"))

    opciones = generador_copy.generar_opciones_copy(
        {"campeon": "Sylas", "jugada": "Outplay 1v2", "frases": []},
        config={"hashtags_base": ["#LoL"]},
        base_dir=tmp_path,
    )
    assert len(opciones) == 3
    for op in opciones:
        assert "SYLAS BROKEN CHAMP" not in op["titulo_yt"].upper()
        assert "SYLAS BROKEN CHAMP" not in op["caption_tiktok"].upper()
        assert "¿Qué quiso hacer esa Ahri?" not in op["titulo_yt"]
        assert "¿En qué pensaba esa Ahri?" not in op["caption_tiktok"]


def test_tope_diario_tiktok_deja_pendientes_sin_error_ni_quemar_slots(monkeypatch, tmp_path, capsys):
    cola = tmp_path / "Clips_Para_Publicar"
    cola.mkdir()
    for idx, score in ((1, 9.5), (2, 9.0), (3, 8.5), (4, 8.0)):
        cdir = cola / f"Clip_0{idx}"
        cdir.mkdir()
        (cdir / "video.mp4").write_bytes(b"mp4")
        (cdir / "metadata.json").write_text(
            json.dumps({"titulo": f"Jugada {idx}", "score": score}, ensure_ascii=False),
            encoding="utf-8",
        )

    reg_path = tmp_path / "publicaciones.json"
    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", reg_path)
    monkeypatch.setattr(publicador, "LOCK_PATH", tmp_path / "publicador.lock")
    monkeypatch.setattr(publicador, "reconciliar_y_guardar", lambda: 0)
    monkeypatch.setattr(
        publicador,
        "_config_publicador",
        lambda: {
            "max_publicaciones_tiktok_dia": 2,
            "intervalo_horas": 4,
            "mover_al_publicar": False,
        },
    )

    class _FakePW:
        def start(self):
            return self

        def stop(self):
            pass

    fake_ctx = MagicMock()
    fake_ctx.new_page.return_value = MagicMock()
    monkeypatch.setattr(publicador, "_abrir_contexto_tiktok", lambda pw: fake_ctx)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", types.SimpleNamespace(sync_playwright=lambda: _FakePW()))

    subidos = []

    def _fake_subir_tt(clip, metadata=None, page=None, fecha_programada=None, programar=None, cada_horas=0, indice=0, **kw):
        subidos.append((Path(clip).name, programar, fecha_programada, indice))
        if programar and fecha_programada is not None:
            return {
                "estado": "programado",
                "programado_para": fecha_programada.isoformat(),
                "plataforma": "tiktok",
                "fecha": publicador._ahora_iso(),
            }
        return {
            "estado": "publicado",
            "url": "https://tiktok.com/@test/video/1",
            "plataforma": "tiktok",
            "fecha": publicador._ahora_iso(),
        }

    monkeypatch.setattr(publicador, "subir_tiktok", _fake_subir_tt)

    publicador.publicar_clips(ruta=cola, cada_horas=4, solo_tiktok=True, dry_run=False)
    salida = capsys.readouterr().out

    # Solo suben 2 clips (índices de slot 0 y 1); los otros 2 quedan pendientes sin error
    assert len(subidos) == 2
    assert [s[0] for s in subidos] == ["Clip_01", "Clip_02"]
    assert [s[3] for s in subidos] == [0, 1]
    assert "TikTok: cuota diaria alcanzada (2). Queda pendiente para mañana." in salida

    reg_guardado = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg_guardado["tiktok_hoy"]["cantidad"] == 2
    assert reg_guardado["clips"]["Clip_01"]["tiktok"]["estado"] == "publicado"
    assert reg_guardado["clips"]["Clip_02"]["tiktok"]["estado"] == "programado"
    for pendiente_id in ("Clip_03", "Clip_04"):
        est_tt = (reg_guardado["clips"].get(pendiente_id) or {}).get("tiktok")
        assert est_tt is None

    slot_clip_2 = datetime.fromisoformat(reg_guardado["ultimo_slot_tiktok"].replace("Z", "+00:00"))

    # Al día siguiente, Clip_03 retoma con tt_slot_idx == 0 encadenado exactamente a +4h del Clip_02 (sin slots quemados)
    manana = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    monkeypatch.setattr(publicador, "_fecha_hoy", lambda: manana)
    subidos.clear()

    publicador.publicar_clips(ruta=cola, cada_horas=4, solo_tiktok=True, dry_run=False)
    assert len(subidos) == 2
    assert [s[0] for s in subidos] == ["Clip_03", "Clip_04"]
    assert [s[3] for s in subidos] == [0, 1]
    diff_horas_clip3 = (subidos[0][2] - slot_clip_2).total_seconds() / 3600.0
    assert abs(diff_horas_clip3 - 4.0) < 0.05


def test_tope_diario_tiktok_env_fallback_y_forzar(monkeypatch, tmp_path):
    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    monkeypatch.delenv("TT_MAX_DIARIO", raising=False)

    # Fallback a max_publicaciones_dia cuando se configura explícitamente
    monkeypatch.setattr(publicador, "_config_publicador", lambda: {"max_publicaciones_dia": 3})
    assert publicador._max_publicaciones_tiktok_dia() == 3

    # Variable de entorno TT_MAX_DIARIO
    monkeypatch.setenv("TT_MAX_DIARIO", "1")
    monkeypatch.setattr(publicador, "_config_publicador", lambda: {})
    assert publicador._max_publicaciones_tiktok_dia() == 1

    reg = {"tiktok_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 1}}
    assert publicador.tiktok_disponible(reg) is False

    # Sin tope activo (0) -> siempre disponible
    monkeypatch.setattr(publicador, "_config_publicador", lambda: {"max_publicaciones_tiktok_dia": 0})
    assert publicador.tiktok_disponible(reg) is True


def test_filtro_estricto_hashtags_basura_y_deduplicacion(monkeypatch, tmp_path):
    # 1) titulos_ia: filtra #67, #2026, #x, #1, #a y deduplica case-insensitive
    filtrados = titulos_ia.filtrar_hashtags(
        "#LoL #67 #lol #a #1 #2026 #LeagueOfLegends #LOL #toplane #1v2 #bengaming",
        incluir_shorts=False,
    )
    assert filtrados == ["#LoL", "#LeagueOfLegends", "#toplane", "#1v2"]

    cap = titulos_ia.construir_caption_tiktok(
        gancho_o_titulo="Jugada al límite en top.",
        cta="¿La peleabas o te ibas?",
        campeon="Sylas",
        hashtags="#67 #LoL #lol #x #toplane #999 #parati #Shorts",
        historial={"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []},
    )
    low_cap = cap.lower()
    assert "#67" not in low_cap
    assert "#999" not in low_cap
    assert "#x" not in low_cap.split()
    assert "#shorts" not in low_cap
    assert "#parati" not in low_cap
    assert low_cap.split().count("#lol") == 1
    assert "#sylas" in low_cap
    assert "#toplane" in low_cap

    desc_yt = titulos_ia.construir_descripcion_youtube(
        descripcion="Pelea en río",
        cta="¿Skill issue o champ roto?",
        campeon="Aatrox",
        hashtags=["#67", "#LoL", "#lol", "#7", "#LeagueOfLegends"],
    )
    tokens_yt = desc_yt.split()
    low_tokens_yt = [t.lower() for t in tokens_yt]
    assert "#67" not in low_tokens_yt
    assert "#7" not in low_tokens_yt
    assert low_tokens_yt.count("#lol") == 1
    assert "#shorts" in low_tokens_yt
    assert "#aatrox" in low_tokens_yt

    # 2) generador_copy._armar_hashtags y generar_caption_tiktok_unificado
    tags_gc = generador_copy._armar_hashtags(
        {"hashtags_base": ["#67", "#LoL", "#lol", "#x", "#LoLLATAM", "#00"]},
        campeon="Yasuo",
        jugada="Outplay",
    )
    assert "#67" not in tags_gc
    assert "#00" not in tags_gc
    assert "#x" not in tags_gc
    assert [t.lower() for t in tags_gc].count("#lol") == 1
    assert "#Yasuo" in tags_gc

    # 3) publicador.leer_metadata limpia hashtags basura incluso si venían guardados en metadata.json
    clip_dir = tmp_path / "Clip_Hashtags"
    clip_dir.mkdir()
    (clip_dir / "video.mp4").write_bytes(b"mp4")
    (clip_dir / "metadata.json").write_text(
        json.dumps(
            {
                "titulo": "Sylas 1v2",
                "campeon": "Sylas",
                "hashtags": "#Sylas #67 #LoL #lol #z #99",
                "descripcion_yt": "Duelo en top\n\n#Sylas #67 #LoL #lol #Shorts #1",
                "caption_tiktok": "Duelo en top\n#sylas #67 #LoL #LOL #k #Shorts",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    meta = publicador.leer_metadata(clip_dir)

    for campo_meta in ("hashtags", "youtube_descripcion", "tiktok_texto"):
        partes = [p.lower() for p in meta[campo_meta].split()]
        assert "#67" not in partes
        assert "#99" not in partes
        assert "#1" not in partes
        assert "#z" not in partes
        assert "#k" not in partes
        assert partes.count("#lol") == 1
        assert partes.count("#sylas") == 1
