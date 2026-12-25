# Kira Clips

Automatizá la detección, recorte vertical (9:16), edición de subtítulos y publicación de clips para **TikTok / YouTube Shorts** y **Videos Largos de YouTube** a partir de VODs de Twitch, YouTube o grabaciones locales de OBS.

*(Anteriormente conocido como ClipsLoL — el paquete y el actualizador siguen siendo 100% compatibles).*

Compatible con **League of Legends**, **Valorant**, **Teamfight Tactics (TFT)** y **cualquier otro juego** — 100% local, seguro y sin inyección ni conflictos con anti-cheats (Vanguard, VAC, etc.).

---

## Descarga rápida (Windows)

**[Descargar última versión para Windows (`ClipsLoL_Tester.zip`)](https://github.com/dylangig/kira-clips/releases/latest/download/ClipsLoL_Tester.zip)**

También podés ver el historial completo de versiones en [Releases](https://github.com/dylangig/kira-clips/releases).

> La app incluye un actualizador integrado que avisa y descarga automáticamente cuando sale una nueva versión.

---

## Qué hace Kira Clips

- **Trilogía Riot + Multi-juego:** Selector rápido en la barra superior para cambiar entre **League of Legends**, **Valorant**, **TFT** y **Otro juego**, recordando automáticamente tu encuadre (cámara / HUD / Killfeed) por cada juego.
- **Detección inteligente sin API de Riot:**
  - **LoL:** Logger local de partidas + respaldo con Whisper + IA + seguimiento de cámara por radar.
  - **Valorant / TFT / Otro:** Detección rápida por picos de audio (RMS) + transcripción Whisper en idioma automático (`es`/`en`), recorte de arranques estáticos y eliminación del scoreboard (`Tab`) al final del clip en Valorant.
- **Edición vertical 9:16 lista para redes:**
  - Normalización automática de VODs (720p, 1080p, 1440p) con FFmpeg.
  - **5 fuentes incluidas** (*Montserrat*, *Poppins*, *Anton*, *Bebas Neue*, *Bangers*) + carga de fuentes propias (`.ttf`/`.otf`) con **vista previa en vivo**.
  - **Estilos con y sin fondo:** clásico oscuro, blanco limpio, oscuro neón, **sin fondo (PNG transparente sobre el mapa)** y estilo Shooter Impacto.
  - **Subtítulos burbuja con avatar:** íconos oficiales de **Campeones** (LoL/TFT) y **Agentes** (Valorant), resaltado automático de palabras clave de hype, ritmo normal (4–6 palabras) o rápido estilo shooter (2–3 palabras), barra de progreso opcional (0%→100%), micro-zoom 1.15x en el momento clave y loop limpio en clips cortos (`< 14 s`).
  - **Marca de agua personalizable:** 6 variaciones de logo y color (original, sin fondo, blanco minimalista, dorado, color acento o solo texto).
- **Galería, Publicador y Videos Largos:**
  - Vista previa y edición no destructiva de clips (recortes, audio `-14 LUFS`, subtítulos, ganchos editables).
  - Generador de miniaturas para YouTube (respetando tu fuente global) y capítulos automáticos para videos largos.
  - Publicación y programación directa a **YouTube Shorts** y **TikTok**.

---

## Cómo empezar

1. Descargá y descomprimí el paquete desde [Releases](https://github.com/dylangig/kira-clips/releases/latest).
2. Ejecutá `ClipsLoL\ClipsLoL.exe`.
3. Entrá a **Configuración** para cargar tu clave gratuita de IA (Gemini / Groq / OpenAI — modelo *Bring Your Own Key*) y ajustar tu encuadre y estilo de texto con la vista previa en vivo.
4. En **Procesar**, elegí tu juego arriba a la derecha, pegá el link de Twitch/YouTube o elegí tu grabación de OBS y dale a **Recortar clips**.

### Ejecutar desde código fuente (desarrollo)

Requisitos: Python 3.11+ en Windows y FFmpeg disponible.

```powershell
python fuente/gui.py
```

---

## Seguridad y Anti-Cheats

Kira Clips **nunca** inyecta DLLs, no lee memoria de ningún juego ni modifica archivos del cliente. Todo el procesamiento trabaja sobre grabaciones/VODs, audio local y datos locales permitidos, por lo que es completamente seguro junto a Vanguard u otros sistemas anti-cheat.

---

## Licencia

Este proyecto se distribuye bajo la licencia **PolyForm Noncommercial 1.0.0** con un permiso adicional expreso para creadores de contenido. Consultá el archivo [LICENSE](LICENSE) para ver el texto completo.

### ¿Puedo usar ClipsLoL si monetizo mi canal?

**Sí.** Tenés permiso expreso para usar ClipsLoL en la creación, edición y publicación de clips, miniaturas y videos largos en canales monetizados (YouTube, Twitch, TikTok, etc.), incluyendo ingresos por anuncios, suscripciones, sponsors o donaciones.

Lo único que **no está permitido** sin autorización expresa del autor es vender el programa, redistribuir versiones modificadas de forma comercial, integrarlo en un producto pago ni ofrecerlo como servicio pago (SaaS).
