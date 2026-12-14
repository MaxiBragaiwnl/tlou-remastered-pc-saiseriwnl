<div align="center">

🌐 **Idioma / Language:** [**🇬🇧 English (`README.md`)**](README.md) · **🇪🇸 Español**

# The Last of Us Remastered — PC Port *(Fork by SaiSeriwnl)*

<img src="launcher/banner.png" width="760" alt="The Last of Us Remastered PC — Fork by SaiSeriwnl" />

<br><br>

**Edición nativa para Windows y Linux de *The Last of Us Remastered* (PS4), centrada en la fluidez de Frame Generation, nitidez nativa del HUD, autodetección de hardware y paquetes portables para ambos sistemas.**  
*Fork basado en el proyecto original [**ravencaio/tlou-remastered-pc**](https://github.com/ravencaio/tlou-remastered-pc).*

[![Release](https://img.shields.io/github/v/release/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl?style=for-the-badge&color=2e7d32&label=Release)](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/total?style=for-the-badge&color=1565c0&label=Descargas)](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases)
[![English README](https://img.shields.io/badge/Docs-English-1565c0?style=for-the-badge)](README.md)
[![License](https://img.shields.io/badge/Licencia-GPLv2%2B-455a64?style=for-the-badge)](LICENSE)

</div>

> [!IMPORTANT]
> **Aviso Legal — No incluye archivos del juego:**  
> Este repositorio y sus lanzamientos compilados contienen **únicamente** el launcher, el runtime de compatibilidad de PS4, el renderizador Vulkan y los scripts de compilación/empaquetado. **No se distribuye ningún archivo con derechos de autor del juego.** Debes aportar tu propia copia volcada legalmente de *The Last of Us Remastered* (`CUSA00552` y actualización `1.11` opcional). Este proyecto no está afiliado con Sony Interactive Entertainment ni Naughty Dog.

---

## ⚡ Hardware de Pruebas y Rendimiento Obtenido

Todas las mejoras de rendimiento, latencia y estabilidad de este fork fueron probadas y ajustadas en una computadora portátil de uso cotidiano:

| Componente de Prueba | Especificación |
|---|---|
| **Equipo** | Laptop |
| **Procesador** | Intel Core **i3-1215U** |
| **Memoria RAM** | **16 GB RAM Dual-Channel a 3200 MHz** |
| **Framerate general** | **+45 FPS** constantes en juego general con **Frame Generation** activado |

- **Enfoque de optimización:** Ritmo de fotogramas estable (`frames_queued=1`), mínima latencia de entrada, miras y HUD nítidos a resolución nativa, y ajuste automático según el hardware real de cada PC desde el launcher.
- **Filosofía del launcher:** Interfaz neutra sin perfiles rígidos: detecta automáticamente CPU, memoria RAM y GPU/VRAM tanto en Windows como en Linux para aplicar la configuración óptima de entrada.

---

## 🚀 Inicio Rápido (Versiones Compiladas)

Descarga el paquete ya compilado para tu sistema desde la [**Última Release (`v0.7.0`)**](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/latest) — **no requiere instalar Python, compiladores ni MSYS2**:

| Sistema Operativo | Paquete ZIP | Ejecutables incluidos |
|---|---|---|
| **Windows 10 / 11 (x64)** | [`TLOU-Remastered-windows.zip`](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/download/v0.7.0/TLOU-Remastered-windows.zip) | `TLOU Launcher.exe` (interfaz y autoconfiguración) · `TLOU Game.exe` (inicio directo) |
| **Linux (x64, glibc 2.39+)** | [`TLOU-Remastered-linux.zip`](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/download/v0.7.0/TLOU-Remastered-linux.zip) | `./TLOU-Launcher` (interfaz y autoconfiguración) · `./TLOU-Game` (inicio directo) |

### Configuración en 3 pasos

1. **Prepara tu copia del juego:** Coloca tu carpeta volcada `CUSA00552` (y opcionalmente `CUSA00552-patch` con la actualización `1.11`) junto a la carpeta extraída o en cualquier unidad SSD accesible.
   - Si solo tienes la actualización `1.11` en archivo `.pkg`, puedes descomprimirla junto al juego con `python tools/install_update.py <update.pkg> <carpeta_del_juego>`.
2. **Descomprime y abre el launcher:**
   - **Windows:** Extrae el `.zip` y ejecuta `TLOU Launcher.exe`.
   - **Linux:** Extrae el `.zip`, otorga permisos de ejecución (`chmod +x TLOU-Launcher TLOU-Game`) y ejecuta `./TLOU-Launcher`.
3. **Autoconfiguración y juego:** Al iniciar por primera vez, el launcher analiza tu hardware y aplica la mejor configuración recomendada. Verifica la ruta en **Carpetas** (*Folders*) y pulsa **Jugar** (*Play*).

---

## ✨ Novedades respecto al Port Original

| Área | Base Original (`ravencaio`) | Fork by SaiSeriwnl |
|---|---|---|
| **Reescalado y Frame Gen** | AMD FSR 3.1 / FSR 4 / Intel XeSS | Añade paridad completa para **NVIDIA DLSS Super Resolution + DLSS-G Frame Generation** (`gow3_dlss.dll` / `libgow3_dlss.so`, SDK `310.9.16`) junto con FSR 3.1 *(compilado y empaquetado para GPUs RTX; ejecución GPU no probada al no disponer de hardware NVIDIA)* |
| **HUD, Miras e Intros** | Composición estándar sobre swapchain | **Aislamiento de composición pre-UI** y nitidez RCAS solo en la escena 3D: la mira al apuntar, el HUD y las pantallas iniciales de Sony / Naughty Dog / título conservan resolución nativa sin distorsión ni parpadeos de FrameGen |
| **Movimiento y Ritmo** | Presentador base de FrameGen | Cálculo de proyección de cámara (`dlssg_camera_math.h`), vectores de movimiento por profundidad, guardas contra *hitches* y cortes de cámara, y cola de baja latencia (`frames_queued=1`) |
| **Nuevo Launcher** | Interfaz Tkinter clásica con perfiles manuales | **Launcher oscuro rediseñado con Pillow**, portada temática propia (`launcher/banner.png`), 6 pestañas organizadas, visualización en vivo del mando, firma `Fork by SaiSeriwnl` solo en el título de la ventana y autodetección de hardware |
| **Precompilador Offline** | Compilación de shaders en tiempo de juego | Incluye **`gow3-shader-precompile`** y [`tools/precompile_shaders.py`](tools/precompile_shaders.py) para precalentar caché y empaquetar `shaders.pack` / `binaries.pack` |
| **Compilación Dual** | Publicación Windows manual + CI Linux | Workflows unificados en GitHub Actions para **Windows** (`TLOU-Remastered-windows.zip`) y **Linux** (`TLOU-Remastered-linux.zip`), auditados automáticamente con [`tools/package_check.py`](tools/package_check.py) |

---

## 💻 Requisitos y Controles

### Requisitos del Sistema

- **Sistema Operativo:** Windows 10 / 11 (64 bits) o distribución Linux de 64 bits (Ubuntu 24.04+, Fedora, Arch, SteamOS; los paquetes compilados requieren `glibc 2.39+`).
- **Procesador:** x86-64 con AVX, SSE4.2 y POPCNT (Intel Core de 2.ª generación Sandy Bridge o superior, o AMD Ryzen). En CPUs sin F16C/BMI1/MOVBE/LZCNT, `gow3_pc/scripts/isa_emulation.py` (`TLOU_ISA_REWRITE=auto`) reescribe automáticamente las instrucciones al iniciar.
- **Tarjeta Gráfica:** GPU dedicada o integrada compatible con **Vulkan 1.3** y drivers actualizados (en gráficas integradas Intel a partir de 6.ª gen Skylake se recomienda el driver oficial de Intel en lugar de versiones antiguas del fabricante del portátil).
- **RAM y VRAM:** Alrededor de 6 GB libres de RAM (`16 GB` en Dual-Channel recomendados, configuración empleada en las pruebas); las GPUs de 2–3 GB activan automáticamente el modo de ahorro de VRAM (`GOW3_LOW_VRAM`).
- **Almacenamiento:** Se recomienda tener `analysis/tlou-user/cache` (~250 MB en ~12,000 archivos) en un **SSD** para evitar pausas al cargar cachés de shaders al entrar en nuevas zonas.

### Referencia Rápida de Controles y Pantalla

- **Teclado y Ratón:** `WASD` / Flechas mover · Ratón girar cámara · `Clic Der / Izq` apuntar y disparar · `Espacio`/`Enter` (Cruz) · `C` (Círculo) · `F` (Cuadrado) · `E` (Triángulo) · `Shift`/`Tab` (L1/R1) · `V`/`T` (L3/R3) · `Ctrl` (Caminar) · `1-4` / Rueda del ratón (Cruceta) · `Bloq Mayús` (Panel táctil) · `G` (Agitar linterna) · `Esc`/`Retroceso` (Opciones) · `Insert` (Menú superpuesto dentro del juego).
- **Mandos Genéricos / DirectInput:** Soporte integrado y reasignable desde la pestaña **Controles** (`GOW3_DINPUT_AXES`, `GOW3_DINPUT_BUTTONS`).
- **Resolución y Ultrawide:** Soporta resoluciones personalizadas desde `1280x720` hasta `3840x2160` o `5120x1440` (ancho múltiplo de 16) con cámara adaptada a pantallas ultrapanorámicas y menús 16:9 centrados (`TLOU_ASPECT=0` restaura estirado).
- **Idiomas:** Desbloquea los 21 idiomas de menús y subtítulos de serie; las voces adicionales (`<idioma>-sp.psarc`) se detectan automáticamente en `build/ps4/main/sound1/streams/speech`.

---

## 🛠️ Notas Técnicas y Solución de Problemas

<details>
<summary><b>Desplegar detalles técnicos sobre drivers, shaders y parches internos</b></summary>

| Tema | Comportamiento y Variables |
|---|---|
| **Compilación de Shaders** | La primera visita a un área compila sus pipelines una vez; el watchdog del juego está ampliado de `2s` a `20s` (`TLOU_FIXES=none` lo desactiva). Puedes adelantar compilación usando [`tools/precompile_shaders.py`](tools/precompile_shaders.py). |
| **Gráficas Intel (Arc / UHD)** | Desactiva redondeo RTZ estricto en menús (`GOW3_RTZ`), uniforma barreras de cómputo (`GOW3_UNIFORM_BARRIERS`), divide copias de texturas grandes y ajusta subgrupos/estado de vértices en el driver de Windows. |
| **GTX serie 900/10 (Ropa en Pittsburgh)** | `Cs_ClothSimulate512` podía provocar `Device lost` en GPUs anteriores a Turing; se mitiga automáticamente reduciendo carriles a 256 hilos (`GOW3_PASCAL_CLOTH512=1` restaura original, `skip` lo omite). |
| **Luz Volumétrica y Sombras de Contacto** | Barreras uniformes y reserva completa de registros corrigen los rayos solares (`#55`), mientras el mezclado alineado a profundidad mitiga bordes alrededor de pies y ruedas (`TLOU_AMBIENT_SHADOWS`, `GOW3_QUARTER_DEPTH`). |
| **Saltos de NPCs y Disparos** | Activa lectura síncrona de `Cs_MemCpy` (`GOW3_TLOU_MEMCPY_READBACK=0` desactiva) y consultas Vulkan reales de oclusión (`GOW3_OCCLUSION_QUERIES=0` desactiva) para detectar colisiones y disparos correctamente. |
| **Registros de Sesión** | Partidas y configuración se guardan en `analysis/tlou-user/`; los logs en `analysis/tlou/boot.log` junto con grabaciones rotativas de mando `pad-record-*.txt` (`TLOU_RECORD_PAD=0` desactiva). |

</details>

---

## 🧑‍💻 Compilar desde el Código Fuente

Clona el repositorio con submódulos **conservando saltos de línea LF** (`core.autocrlf=false`) para aplicar correctamente los parches de FSR-Vulkan en Windows:

```bash
git clone --recursive -c core.autocrlf=false -c core.longpaths=true https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl.git
cd tlou-remastered-pc-saiseriwnl
```

### Windows (Consola MSYS2 CLANG64)

```bash
pacman -S --needed git patch \
  mingw-w64-clang-x86_64-{toolchain,cmake,ninja,pkgconf,python} \
  mingw-w64-clang-x86_64-{vulkan-headers,vulkan-loader,vulkan-memory-allocator,glslang} \
  mingw-w64-clang-x86_64-{sdl3,fmt,boost,robin-map,xxhash,ffmpeg,zydis} \
  mingw-w64-clang-x86_64-{spirv-tools,spirv-headers,spirv-cross}

bash gow3_pc/build.sh
# Empaquetado portable opcional (requiere VS 2022/Build Tools + Python de Windows con Pillow e iced-x86):
bash tools/package_windows.sh --no-build
```

### Linux (Arch / Base Devel)

```bash
sudo pacman -S --needed git base-devel cmake ninja pkgconf \
  vulkan-headers vulkan-icd-loader vulkan-memory-allocator \
  sdl3 ffmpeg fmt boost robin-map xxhash libx11 zydis glslang

bash gow3_pc/build.sh
# Instalar iced-x86 una vez por copia si usas CPU Sandy/Ivy Bridge:
python3 -m pip install --no-cache-dir --target gow3_pc/out/pydeps iced-x86
# Abrir launcher desde el código fuente:
python3 launcher/tlou_launcher.pyw
```

### Estructura del Repositorio

| Ruta | Contenido |
|---|---|
| [`launcher/`](launcher/) | Launcher Tkinter/Pillow (`tlou_launcher.pyw`), portada (`banner.png`), actualizador (`updater.py`) y lanzadores nativos Windows |
| [`gow3_pc/`](gow3_pc/) | Runtime PS4 en C (`src/`), núcleo gráfico shadPS4 + shims de FrameGen/DLSS/FSR (`gpu/`), precompilador (`gpu/tools/shader_precompile.cpp`), scripts ISA (`scripts/`) y pruebas (`tests/`) |
| [`tools/`](tools/) | Arranque del juego (`probe_tlou.py`, `run_game.py`), utilidades de shaders (`precompile_shaders.py`, `audit_shaders.py`), descarga de DLSS/XeSS/FSR4 (`fetch_aa_files.sh`) y empaquetadores (`package_windows.sh`, `package_linux.sh`, `package_check.py`) |
| [`.github/workflows/`](.github/workflows/) | Pipelines automáticos de compilación, verificación y publicación para Windows (`windows-package.yml`) y Linux (`linux-package.yml`) |

---

## 🙏 Créditos y Licencia

Este proyecto es un fork comunitario (*Fork by SaiSeriwnl*) construido sobre el extraordinario trabajo del port original y sus colaboradores:

- **Creador del Port Original:** **[ravencaio/tlou-remastered-pc](https://github.com/ravencaio/tlou-remastered-pc)** — toda la base del runtime de PS4, correcciones en Vulkan, parches de compatibilidad y arquitectura general pertenecen al trabajo original de Caio Magalhães (`ravencaio`). Si disfrutas el port, apoya al autor original:
  - [Patreon (`ravencaio`)](https://patreon.com/ravencaio) · [Ko-fi (`ravencaio`)](https://ko-fi.com/ravencaio)
- **Colaboradores Upstream de Runtime, GPU y Parches:**
  - **[BilalReloaded](https://github.com/bc160201983):** Runtime de PS4, temporizador de 1 ms y mejoras de planificación/hilos (`Uncharted: The Nathan Drake Collection PC port`)
  - **[FelipePrado0/SpartanPort](https://github.com/FelipePrado0/SpartanPort)** y **[shadPS4](https://github.com/shadps4-emu/shadPS4):** Base gráfica Vulkan (`Video Core`, manteniendo los prefijos internos `gow3_pc`/`GOW3_*`)
  - **[IFreemz/shadPS4-Bloodborne-DLSS-FSR](https://github.com/IFreemz/shadPS4-Bloodborne-DLSS-FSR):** Arquitectura base del puente DLSS (MIT)
  - **[SuperMedo](https://github.com/Supermedo):** Estimación de movimiento de cámara para TAA (`GPL v2`)
  - **[HayatoG/tlou_pc](https://github.com/HayatoG/tlou_pc):** Protección red-zone en Windows y bloqueos de lectura en memoria (`GPL-2.0-or-later`)
  - **[SanyaGames227/tlou_r_shadps4_ultrawide](https://github.com/SanyaGames227/tlou_r_shadps4_ultrawide)**, **[vitolasanha](https://github.com/vitolasanha/tlou-remastered-pc-sandy-bridge-fix)**, **[VHXXIII](https://github.com/FelipePrado0/SpartanPort/pull/1276)**, **[Q2RTX](https://github.com/FireBurn/Q2RTX)**, **Celogamez** y **KyrieFrost**.
- **Librerías y SDKs de Terceros:** AMD FidelityFX FSR, NVIDIA DLSS SDK v310.9.16 *(redistribuido bajo licencia de NVIDIA en `licenses/nvidia-dlss`; `NVIDIA`, `RTX` y `DLSS` son marcas de NVIDIA Corporation)*, Intel XeSS *(Intel Simplified Software License en `licenses/xess`)*, Dear ImGui, magic_enum, miniz, xbyak, LibAtrac9, FFmpeg, SDL3, PkgTool (LibOrbisPkg, LGPL-3.0).
- **Licencia:** Distribuido bajo **GNU GPL v2.0 o posterior** — consulta [`LICENSE`](LICENSE).
