"""The Last of Us Remastered: game launcher (Tkinter, nothing to install).

Reads and writes the settings the game reads (tlou.ini in the player data's tlou-user folder,
analysis/tlou-user in a checkout, GOW3_DATA_DIR or ~/.local/share/tlou-remastered in the AppImage;
other keys stay as they are), keeps its own switches in launcher.json beside it and starts
tools/probe_tlou.py.
Usage: tlou_launcher.pyw [--seconds N] [--close-after S]   (for tests: a time limit for the game, and
for the launcher's window; default none)
"""
import ctypes
import importlib
import json
import math
import os
from pathlib import Path
import platform
import queue
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import updater  # noqa: E402  (launcher/updater.py: updates from the GitHub releases)
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tools"))
try:
    import gow3_data  # noqa: E402  (tools/gow3_data.py: the player data's root folder, GOW3_DATA_DIR)
    DATA = gow3_data.data_root(ROOT)
except ImportError:
    gow3_data = None
    DATA = Path(os.environ["GOW3_DATA_DIR"]).expanduser() if os.environ.get("GOW3_DATA_DIR") else ROOT / "analysis"
FORK_NAME = "SaiSeriwnl"
FORK_SIGNATURE = f"Fork by {FORK_NAME}"
UPSTREAM_REPO = "ravencaio/tlou-remastered-pc"
ICON = HERE / "assets/icon.ico"   # made from the player's own picture, not in the repository
LAUNCHER_BANNER = HERE / "banner.png"   # original thematic artwork shipped with the launcher
GAME_ICON = "sce_sys/icon0.png"   # without it, the icon of the player's own dump, read at run time
USER = DATA / "tlou-user"
INI = USER / "tlou.ini"
SWITCHES = USER / "launcher.json"
LOG = DATA / "tlou" / "boot.log"
RUN_LOG = DATA / "tlou" / "launcher-run.log"
GAME_RUN_LOG = DATA / "tlou" / "game-run.log"
GAME = ROOT.parent / "CUSA00552"

FPS = ["30", "40", "45", "50", "55", "60", "75", "90", "100", "120"]
DISPLAY = {"borderless": "borderless", "fullscreen": "fullscreen", "windowed": "windowed"}   # text key: value
UPSCALERS = {"off": "off", "FSR 3": "fsr3", "TAA": "taa", "DLSS": "dlss", "XeSS": "xess"}
FRAME_GEN_MODES = {"fg_auto": "auto", "fg_fsr3": "fsr3", "fg_dlss": "dlss"}
EXTRA_UPSCALERS = {"FSR 4": "fsr4", "FSR 4.1.1": "fsr411"}
PRESETS = {"q_native": "0", "q_quality": "1", "q_balanced": "2", "q_performance": "3", "q_ultra": "4"}
FRAMES_QUEUED_CHOICES = ("1", "2", "0")
LIVE_RES_CHOICES = ("0", "-1", "1")
OVERLAY_KEYS = ("overlay_fps", "overlay_frametime", "overlay_upscaler",
                "overlay_gpu", "overlay_cpu", "overlay_ram", "overlay_vram")
OVERLAY_CORNERS = ("0", "1", "2", "3")
OVERLAY_LAYOUTS = ("0", "1")
MENU_SHORTCUTS = ("0", "1", "2")
# The size the game draws at (output_res in tlou.ini; tools/probe_tlou.py patches the game's
# render size to it at start). The ultrawide sizes (21:9, 32:9) also get the aspect ratio patches.
# Sizes above 4K's pixel count (5120x2160) do not fit the game's GPU memory (render_extra_mib).
RESOLUTIONS = ["640x360", "854x480", "960x540", "1024x576", "1152x648", "1280x720", "1366x768", "1600x900",
               "1920x1080", "2560x1440", "2880x1620", "3200x1800", "3840x2160",
               "1024x640", "1152x720", "1280x800", "1440x900", "1680x1050", "1920x1200", "2560x1600",
               "2560x1080", "3440x1440", "3840x1600",
               "3840x1080", "5120x1440"]
ASPECT_NAMES = [("16:9", 16 / 9, 0.01), ("16:10", 1.6, 0.01), ("21:9", 2.37, 0.035), ("32:9", 32 / 9, 0.01),
                ("4:3", 4 / 3, 0.01), ("5:4", 1.25, 0.01)]


def resolution_label(size):
    """"1920x1080 (16:9)": the name monitors are sold with (2560x1080, 3440x1440, 3840x1600: 21:9)."""
    try:
        width, height = (int(part) for part in size.lower().split("x"))
    except ValueError:
        return size
    for name, ratio, tolerance in ASPECT_NAMES:
        if abs(width / height / ratio - 1) < tolerance:
            return f"{width}x{height} ({name})"
    gcd = math.gcd(width, height)
    return f"{width}x{height} ({width // gcd}:{height // gcd})"
DEFAULT_SWITCHES = {"motion_blur": False, "job_sleep": True, "profile": False, "background_shaders": True,
                    "pro_shadows": False, "ambient_half": True, "quarter_depth": True, "low_vram": "auto",
                    "volumetric_rays": False}
# Video memory (GOW3_LOW_VRAM, gpu/shadps4/video_core/renderer_vulkan/vk_low_vram.h): auto turns the
# low video memory mode on for cards of 3 GB or less; 2-3 GB forces it, 4 GB or more turns it off.
LOW_VRAM = {"vram_auto": "auto", "vram_low": "on", "vram_normal": "off"}
DEFAULT_LANGUAGE = "en"
# What Start-TLOU-Profile.cmd sets, for the "profiler" switch.
PROFILE_ENV = {"GOW3_PROFILE": "10", "GOW3_THREAD_IDS": "1", "GOW3_COMPUTE_WAIT_STATS": "1",
               "GOW3_FAULT_STATS": "1", "GOW3_FAULT_TIMES": "1",
               "GOW3_PROFILE_GUEST": "main,NdJobWorkerThread",
               "GOW3_SHARE_CHECK": "1", "GOW3_PROFILE_STALLS": "1",
               # Checkpoints only: the device fault report itself caused device loss at the TLOU menu.
               "GOW3_GPU_CHECKPOINTS": "4",
               # Keep buffer ranges for the dispatches immediately around the water/pallet loss.
               "GOW3_TRACE_DISPATCH": "82c46b8b,e44070db,106beafd,15d34dcb,951b339e",
               "GOW3_DUMP_DIR": str(DATA / "tlou" / "profile-user")}

# Debug menu. Live: optimizations the game re-reads every 250 ms (gow3_toggles.h, a bit set in the
# file switches one off). The file lasts one run: probe_tlou.py deletes it at the start.
TOGGLE_FILE = USER / "disabled-optimizations.txt"
TOGGLES = [
    ("Memória", [
        ("Cache de regiões de memória", 1), ("Saída rápida do rastreio de páginas", 4),
        ("Limite de consulta de operações pendentes", 8), ("Leitura rastreada por página", 2048),
        ("Páginas quentes", 32768), ("Janela em torno da falha de escrita", 65536),
        ("Escritas de memória na gravação de draws", 1 << 42), ("Escritas do jogo em ordem", 1 << 49),
    ]),
    ("Threads e gravação", [
        ("Pipeline de draws em dois estágios", 1 << 37), ("Dispatches na thread de draws", 1 << 40),
        ("Draws indiretos na thread de draws", 1 << 46), ("Tarefas na thread de draws", 1 << 38),
        ("Gravação Vulkan em thread própria", 16), ("Preparação de draws em workers", 8192),
        ("Recursos preparados nos workers", 4096), ("Entradas de draw adiantadas", 1 << 35),
        ("Ajudante de texturas (causou bugs gráficos)", 1 << 34), ("Prefetch de gravação", 1 << 32),
    ]),
    ("Cópias e sincronização", [
        ("Uploads na thread de gravação", 256), ("Cópias curtas na thread de gravação", 16384),
        ("Cópias grandes em threads paralelas", 131072), ("Cópias curtas em lote", 524288),
        ("Fences assíncronas", 262144), ("Esperas de fence adiadas", 1 << 39), ("Fences na thread Vulkan", 1 << 41),
        ("Upload sem trava", 64), ("Anel de constantes", 1 << 36), ("Shader de cópia múltipla", 1 << 43),
    ]),
    ("Texturas e estado", [
        ("Cache de fetch shaders", 2), ("Cache de descritores de textura", 32), ("Cache de busca de imagens", 128),
        ("Memo de barreiras", 512), ("Memo de bind de texturas", 1024), ("Memo de views de textura", 1 << 33),
        ("Memo de estado de render", 1 << 44), ("Memo de conjuntos de textura", 1 << 45),
        ("Caminho rápido de UpdateImage", 1 << 30),
    ]),
]

# Startup: environment of the next run; only what differs from probe_tlou.py's defaults is passed.
# (label, variable, value on, value off, on by default)
STARTUP = [
    ("Threads", [
        ("Pipeline de draws", "GOW3_DRAW_PIPE", "1", "0", True),
        ("Gravação Vulkan em thread própria", "GOW3_VK_RECORD_THREAD", "1", "0", True),
        ("Prioridade alta nas threads da GPU", "GOW3_GPU_THREAD_PRIORITY", "above", "normal", True),
        ("Prioridades das threads do jogo", "GOW3_GUEST_PRIORITY", "1", "0", True),
        ("Quadros em andamento", "GOW3_FRAMES_IN_FLIGHT", "1", "0", True),
        ("Menos esperas entre estágios", "GOW3_FEWER_DRAINS", "1", "0", True),
        ("Busca de dados sem bloquear", "GOW3_FETCH_NO_BLOCK", "1", "0", True),
        ("Timer de 1 ms", "GOW3_TIMER_RES", "1", "0", True),
        ("Sem limitação de energia", "GOW3_POWER_THROTTLE", "0", "1", True),
        ("Condition variables rápidas", "GOW3_FUTEX_COND", "1", "0", True),
        ("Reaproveitar buffers de draws", "GOW3_PREP_POOL", "1", "0", True),
        ("Economias por draw", "GOW3_CPU_TRIMS", "1", "0", True),
        ("Ajudante de texturas (causou bugs gráficos)", "GOW3_TEXTURE_HELPER", "1", "0", False),
    ]),
    ("Memória e leitura da GPU", [
        ("Escritas ao lado de dados da GPU sem espera", "GOW3_SHARE_UNFINISHED_WRITES", "1", "0", True),
        ("Resultados de DMA no fim do pipe", "GOW3_DMA_EOP_READBACK", "1", "0", True),
        ("Cópia de imagens minúsculas (foco da mira)", "GOW3_TINY_IMAGE_READBACK", "1", "0", True),
        # GitHub #57/#63: NPCs jumping or bobbing (vk_rasterizer.cpp TlouMemCpyEopReadback), and
        # the cloth joint results of every cloth size (TlouClothResults).
        ("Leitura das cópias da GPU (NPCs pulando)", "GOW3_TLOU_MEMCPY_READBACK", "1", "0", True),
        ("Juntas do tecido em todos os tamanhos", "GOW3_CLOTH_ALL_SIZES", "1", "0", True),
        ("Acesso direto à memória", "GOW3_DIRECT_MEMORY_ACCESS", "1", "0", True),
        ("TSC nativo", "GOW3_NATIVE_TSC", "1", "0", True),
        ("Buffer grande de staging reservado", "GOW3_STAGING_LARGE_MB", "128", "0", True),
    ]),
    ("Shaders e proteção", [
        ("Cache de pipelines", "GOW3_PIPELINE_CACHE", "1", "0", True),
        ("Binários de pipeline", "GOW3_PIPELINE_BINARIES", "1", "0", True),
        ("Prefetch de pipelines", "GOW3_PREFETCH_PIPELINES", "1", "0", True),
        ("Proteção da red zone", "GOW3_RED_ZONE_REWRITE", "1", "0", True),
        ("Correção da chuva branca", "GOW3_RAIN_SCALE", "0.12", "1", True),
        # On (auto): on NVIDIA cards before Turing the largest cloth solver runs as 256 threads
        # with 2 vertices each (lane_coarsening.cpp); off: as it is, which loses the device there.
        ("Contorno do tecido na GTX 900/10 (evita crash)", "GOW3_PASCAL_CLOTH512", "auto", "1", True),
    ]),
    ("Tela", [
        # GitHub #139: on a Resolution wider than 16:9, the interface's full-screen layers (menus'
        # dimming, fades, damage vignette, the rifle scope's black frame) reach the screen's edges
        # (gow3_pc/src/runtime_hud.c); off: they stop at the 16:9 edges as before.
        ("Camadas do HUD até as bordas (ultrawide)", "GOW3_HUD_BARS", "1", "0", True),
    ]),
    # The hooks on the game's own menu (gow3_pc/src/menu_exit_hook.h, menu_pc_hook.h): off, the
    # menus are the game's as they were. The first takes the other two along.
    ("Menu do jogo", [
        ("Hooks do menu do jogo (botão Sair, Configurações de PC, lista de saves)", "GOW3_MENU_EXIT", "1", "0", True),
        ("Página Configurações de PC", "GOW3_PC_MENU", "1", "0", True),
        ("Lista de saves no menu do jogo", "GOW3_NATIVE_SAVE_LIST", "1", "0", True),
    ]),
    # 15-19 Nov 2026 optimizations, each switchable for A/B tests (off: the code as before).
    ("Otimizações recentes", [
        ("Page watchers sob demanda (512 MiB a menos de RAM)", "GOW3_LAZY_PAGE_WATCHERS", "1", "0", True),
        ("Lock rápido da tabela de memória", "GOW3_FAST_REGION_LOCK", "1", "0", True),
        ("Busca rápida de locks, semáforos e threads", "GOW3_REGISTRY_FRONT", "1", "0", True),
        ("Busca direta de fences adiados", "GOW3_FENCE_LOOKUP", "1", "0", True),
        ("Busca de imagens só na primeira página", "GOW3_IMAGE_FIRST_PAGE", "1", "0", True),
        ("Staging das cópias do tamanho da cópia", "GOW3_COPY_STAGING_SIZED", "1", "0", True),
        ("Ritmo de quadros estável após engasgos", "GOW3_FLIP_REBASE", "1", "0", True),
        ("Aquecer só os 1.000 shaders mais recentes (menos RAM)", "GOW3_WARMUP_LIMIT", "1000", "0", True),
        ("Duas threads no aquecimento de shaders (NVIDIA)", "GOW3_WARMUP_THREADS", "2", "0", True),
        ("Workers de jobs ociosos esperam 1 ms (não 10)", "TLOU_JOB_SLEEP_MS", "1", "10", True),
        # 26 Nov 2026: the game's loads go forward per loading-screen frame (gpu/shim/gow3_loading.h);
        # off: the loading screen keeps the frame limit (60 FPS: a load of 91 s instead of ~27).
        ("Telas de loading sem limite de FPS (carrega mais rápido)", "GOW3_LOADING_UNCAP", "1", "0", True),
        # PR #242: during a loading screen the game's package login runs all its pending
        # callbacks per call, not one per frame (tools/probe_tlou.py package_login_batch_patch).
        ("Login de pacotes em lote no loading (carrega mais rápido)", "TLOU_FAST_LOADING", "1", "0", True),
        ("Enviar o quadro à GPU em partes (mais lento na GTX 1050 Ti)", "GOW3_EARLY_SUBMIT", "1", "0", False),
        ("Vetores de movimento de personagens (Object Motion G-buffer)", "GOW3_CHARACTER_MOTION", "1", "0", True),
        ("Efeitos leves de renderização (mais FPS em iGPUs)", "TLOU_LIGHT_EFFECTS", "1", "0", False),
    ]),
]
# Tri-state hardware/driver overrides (Auto leaves env unset so gow3_data/GPU defaults decide).
HARDWARE_OVERRIDES = (
    ("GOW3_SUBGROUP_PIN", "1", "0"),
    ("GOW3_ON_DEMAND_PIPELINES", "1", "0"),
    ("GOW3_PRESENT_SKIP_CLEAR", "1", "0"),
    ("GOW3_READBACK_WAKE", "1", "0"),
)

# The debug menu in the launcher's languages: {Portuguese text: the other languages, in this order}.
DEBUG_LANGUAGES = ("en", "es", "fr", "de", "it", "pl", "ru", "ja")
DEBUG_TEXT = {
    'Memória': (
        'Memory',
        'Memoria',
        'Mémoire',
        'Speicher',
        'Memoria',
        'Pamięć',
        'Память',
        'メモリ'),
    'Threads e gravação': (
        'Threads and recording',
        'Hilos y grabación',
        'Threads et enregistrement',
        'Threads und Aufzeichnung',
        'Thread e registrazione',
        'Wątki i nagrywanie',
        'Потоки и запись',
        'スレッドと記録'),
    'Cópias e sincronização': (
        'Copies and synchronization',
        'Copias y sincronización',
        'Copies et synchronisation',
        'Kopien und Synchronisierung',
        'Copie e sincronizzazione',
        'Kopie i synchronizacja',
        'Копирование и синхронизация',
        'コピーと同期'),
    'Texturas e estado': (
        'Textures and state',
        'Texturas y estado',
        'Textures et état',
        'Texturen und Zustand',
        'Texture e stato',
        'Tekstury i stan',
        'Текстуры и состояние',
        'テクスチャと状態'),
    'Threads': (
        'Threads',
        'Hilos',
        'Threads',
        'Threads',
        'Thread',
        'Wątki',
        'Потоки',
        'スレッド'),
    'Memória e leitura da GPU': (
        'Memory and GPU readback',
        'Memoria y lectura de la GPU',
        'Mémoire et relecture GPU',
        'Speicher und GPU-Rücklesen',
        'Memoria e lettura dalla GPU',
        'Pamięć i odczyt z GPU',
        'Память и чтение из GPU',
        'メモリと GPU リードバック'),
    'Shaders e proteção': (
        'Shaders and protection',
        'Shaders y protección',
        'Shaders et protection',
        'Shader und Schutz',
        'Shader e protezione',
        'Shadery i ochrona',
        'Шейдеры и защита',
        'シェーダーと保護'),
    'Cache de regiões de memória': (
        'Memory region cache',
        'Caché de regiones de memoria',
        'Cache des régions mémoire',
        'Speicherregionen-Cache',
        'Cache delle regioni di memoria',
        'Pamięć podręczna regionów pamięci',
        'Кэш областей памяти',
        'メモリ領域キャッシュ'),
    'Saída rápida do rastreio de páginas': (
        'Fast exit from page tracking',
        'Salida rápida del rastreo de páginas',
        'Sortie rapide du suivi des pages',
        'Schneller Ausstieg aus der Seitenverfolgung',
        'Uscita rapida dal tracciamento pagine',
        'Szybkie wyjście ze śledzenia stron',
        'Быстрый выход из отслеживания страниц',
        'ページ追跡の高速終了'),
    'Limite de consulta de operações pendentes': (
        'Pending operations query limit',
        'Límite de consulta de operaciones pendientes',
        'Limite de requêtes des opérations en attente',
        'Abfragelimit für ausstehende Operationen',
        'Limite di interrogazione delle operazioni in sospeso',
        'Limit zapytań o oczekujące operacje',
        'Лимит запросов ожидающих операций',
        '保留中の操作の照会制限'),
    'Leitura rastreada por página': (
        'Tracked read per page',
        'Lectura rastreada por página',
        'Lecture suivie par page',
        'Verfolgtes Lesen pro Seite',
        'Lettura tracciata per pagina',
        'Śledzony odczyt na stronę',
        'Отслеживаемое чтение по страницам',
        'ページ単位の追跡読み取り'),
    'Páginas quentes': (
        'Hot pages',
        'Páginas calientes',
        'Pages chaudes',
        'Heiße Seiten',
        'Pagine calde',
        'Gorące strony',
        'Горячие страницы',
        'ホットページ'),
    'Janela em torno da falha de escrita': (
        'Window around the write fault',
        'Ventana alrededor del fallo de escritura',
        "Fenêtre autour de la faute d'écriture",
        'Fenster um den Schreibfehler',
        "Finestra attorno all'errore di scrittura",
        'Okno wokół błędu zapisu',
        'Окно вокруг ошибки записи',
        '書き込みフォールト周辺のウィンドウ'),
    'Escritas de memória na gravação de draws': (
        'Memory writes while recording draws',
        'Escrituras de memoria al grabar draws',
        "Écritures mémoire pendant l'enregistrement des draws",
        'Speicherschreibvorgänge bei der Draw-Aufzeichnung',
        'Scritture di memoria durante la registrazione dei draw',
        'Zapisy pamięci podczas nagrywania draws',
        'Запись в память при записи draw',
        'ドロー記録中のメモリ書き込み'),
    'Escritas do jogo em ordem': (
        'Game writes in order',
        'Escrituras del juego en orden',
        "Écritures du jeu dans l'ordre",
        'Spiel-Schreibvorgänge in Reihenfolge',
        'Scritture del gioco in ordine',
        'Zapisy gry po kolei',
        'Запись игры по порядку',
        'ゲームの書き込みを順序どおりに'),
    'Pipeline de draws em dois estágios': (
        'Two-stage draw pipeline',
        'Pipeline de draws en dos etapas',
        'Pipeline de draws à deux étages',
        'Zweistufige Draw-Pipeline',
        'Pipeline dei draw a due stadi',
        'Dwuetapowy potok draws',
        'Двухэтапный конвейер draw',
        '2 段階のドローパイプライン'),
    'Dispatches na thread de draws': (
        'Dispatches on the draw thread',
        'Dispatches en el hilo de draws',
        'Dispatches sur le thread de draws',
        'Dispatches im Draw-Thread',
        'Dispatch sul thread dei draw',
        'Dispatche w wątku draws',
        'Dispatch в потоке draw',
        'ドロースレッドでのディスパッチ'),
    'Draws indiretos na thread de draws': (
        'Indirect draws on the draw thread',
        'Draws indirectos en el hilo de draws',
        'Draws indirects sur le thread de draws',
        'Indirekte Draws im Draw-Thread',
        'Draw indiretti sul thread dei draw',
        'Pośrednie draws w wątku draws',
        'Косвенные draw в потоке draw',
        'ドロースレッドでの間接ドロー'),
    'Tarefas na thread de draws': (
        'Tasks on the draw thread',
        'Tareas en el hilo de draws',
        'Tâches sur le thread de draws',
        'Aufgaben im Draw-Thread',
        'Attività sul thread dei draw',
        'Zadania w wątku draws',
        'Задачи в потоке draw',
        'ドロースレッドでのタスク'),
    'Gravação Vulkan em thread própria': (
        'Vulkan recording on its own thread',
        'Grabación Vulkan en su propio hilo',
        'Enregistrement Vulkan sur son propre thread',
        'Vulkan-Aufzeichnung in eigenem Thread',
        'Registrazione Vulkan su thread dedicato',
        'Nagrywanie Vulkan we własnym wątku',
        'Запись Vulkan в отдельном потоке',
        '専用スレッドでの Vulkan 記録'),
    'Preparação de draws em workers': (
        'Draw preparation on workers',
        'Preparación de draws en workers',
        'Préparation des draws sur les workers',
        'Draw-Vorbereitung auf Workern',
        'Preparazione dei draw sui worker',
        'Przygotowanie draws w workerach',
        'Подготовка draw в рабочих потоках',
        'ワーカーでのドロー準備'),
    'Recursos preparados nos workers': (
        'Resources prepared on workers',
        'Recursos preparados en los workers',
        'Ressources préparées sur les workers',
        'Auf Workern vorbereitete Ressourcen',
        'Risorse preparate sui worker',
        'Zasoby przygotowane w workerach',
        'Ресурсы, подготовленные в рабочих потоках',
        'ワーカーで準備されたリソース'),
    'Entradas de draw adiantadas': (
        'Draw inputs ahead of time',
        'Entradas de draw adelantadas',
        'Entrées de draw anticipées',
        'Vorgezogene Draw-Eingaben',
        'Input dei draw anticipati',
        'Wcześniejsze dane wejściowe draws',
        'Опережающие входные данные draw',
        'ドロー入力の先行処理'),
    'Ajudante de texturas (causou bugs gráficos)': (
        'Texture helper (caused graphics bugs)',
        'Ayudante de texturas (causó errores gráficos)',
        'Assistant de textures (a causé des bugs graphiques)',
        'Textur-Helfer (verursachte Grafikfehler)',
        'Assistente texture (ha causato bug grafici)',
        'Pomocnik tekstur (powodował błędy grafiki)',
        'Помощник текстур (вызывал графические ошибки)',
        'テクスチャヘルパー(グラフィックバグの原因)'),
    'Prefetch de gravação': (
        'Recording prefetch',
        'Prefetch de grabación',
        "Prefetch d'enregistrement",
        'Aufzeichnungs-Prefetch',
        'Prefetch di registrazione',
        'Prefetch nagrywania',
        'Предвыборка записи',
        '記録のプリフェッチ'),
    'Uploads na thread de gravação': (
        'Uploads on the recording thread',
        'Subidas en el hilo de grabación',
        "Envois sur le thread d'enregistrement",
        'Uploads im Aufzeichnungs-Thread',
        'Upload sul thread di registrazione',
        'Przesyłanie w wątku nagrywania',
        'Загрузки в потоке записи',
        '記録スレッドでのアップロード'),
    'Cópias curtas na thread de gravação': (
        'Short copies on the recording thread',
        'Copias cortas en el hilo de grabación',
        "Copies courtes sur le thread d'enregistrement",
        'Kurze Kopien im Aufzeichnungs-Thread',
        'Copie brevi sul thread di registrazione',
        'Krótkie kopie w wątku nagrywania',
        'Короткие копии в потоке записи',
        '記録スレッドでの短いコピー'),
    'Cópias grandes em threads paralelas': (
        'Large copies on parallel threads',
        'Copias grandes en hilos paralelos',
        'Grandes copies sur des threads parallèles',
        'Große Kopien in parallelen Threads',
        'Copie grandi su thread paralleli',
        'Duże kopie w równoległych wątkach',
        'Большие копии в параллельных потоках',
        '並列スレッドでの大きなコピー'),
    'Cópias curtas em lote': (
        'Short copies in batches',
        'Copias cortas por lotes',
        'Copies courtes par lots',
        'Kurze Kopien im Stapel',
        'Copie brevi in batch',
        'Krótkie kopie w partiach',
        'Короткие копии пакетами',
        '短いコピーのバッチ処理'),
    'Fences assíncronas': (
        'Asynchronous fences',
        'Fences asíncronas',
        'Fences asynchrones',
        'Asynchrone Fences',
        'Fence asincrone',
        'Asynchroniczne fence',
        'Асинхронные fence',
        '非同期フェンス'),
    'Esperas de fence adiadas': (
        'Deferred fence waits',
        'Esperas de fence aplazadas',
        'Attentes de fence différées',
        'Verzögertes Warten auf Fences',
        'Attese di fence differite',
        'Odroczone oczekiwanie na fence',
        'Отложенное ожидание fence',
        'フェンス待機の遅延'),
    'Fences na thread Vulkan': (
        'Fences on the Vulkan thread',
        'Fences en el hilo Vulkan',
        'Fences sur le thread Vulkan',
        'Fences im Vulkan-Thread',
        'Fence sul thread Vulkan',
        'Fence w wątku Vulkan',
        'Fence в потоке Vulkan',
        'Vulkan スレッドでのフェンス'),
    'Upload sem trava': (
        'Lock-free upload',
        'Subida sin bloqueo',
        'Envoi sans verrou',
        'Upload ohne Sperre',
        'Upload senza blocco',
        'Przesyłanie bez blokady',
        'Загрузка без блокировки',
        'ロックなしアップロード'),
    'Anel de constantes': (
        'Constant ring',
        'Anillo de constantes',
        'Anneau de constantes',
        'Konstanten-Ring',
        'Anello di costanti',
        'Pierścień stałych',
        'Кольцо констант',
        '定数リング'),
    'Shader de cópia múltipla': (
        'Multi-copy shader',
        'Shader de copia múltiple',
        'Shader de copie multiple',
        'Mehrfachkopie-Shader',
        'Shader di copia multipla',
        'Shader wielokrotnego kopiowania',
        'Шейдер множественного копирования',
        'マルチコピーシェーダー'),
    'Cache de fetch shaders': (
        'Fetch shader cache',
        'Caché de fetch shaders',
        'Cache des fetch shaders',
        'Fetch-Shader-Cache',
        'Cache dei fetch shader',
        'Pamięć podręczna fetch shaderów',
        'Кэш fetch-шейдеров',
        'フェッチシェーダーキャッシュ'),
    'Cache de descritores de textura': (
        'Texture descriptor cache',
        'Caché de descriptores de textura',
        'Cache des descripteurs de texture',
        'Texturdeskriptor-Cache',
        'Cache dei descrittori di texture',
        'Pamięć podręczna deskryptorów tekstur',
        'Кэш дескрипторов текстур',
        'テクスチャ記述子キャッシュ'),
    'Cache de busca de imagens': (
        'Image lookup cache',
        'Caché de búsqueda de imágenes',
        "Cache de recherche d'images",
        'Bildsuch-Cache',
        'Cache di ricerca delle immagini',
        'Pamięć podręczna wyszukiwania obrazów',
        'Кэш поиска изображений',
        '画像検索キャッシュ'),
    'Memo de barreiras': (
        'Barrier memo',
        'Memo de barreras',
        'Mémo des barrières',
        'Barrieren-Memo',
        'Memo delle barriere',
        'Memo barier',
        'Мемо барьеров',
        'バリアのメモ'),
    'Memo de bind de texturas': (
        'Texture bind memo',
        'Memo de bind de texturas',
        'Mémo des binds de textures',
        'Textur-Bind-Memo',
        'Memo dei bind delle texture',
        'Memo wiązania tekstur',
        'Мемо привязки текстур',
        'テクスチャバインドのメモ'),
    'Memo de views de textura': (
        'Texture view memo',
        'Memo de vistas de textura',
        'Mémo des vues de texture',
        'Texturansicht-Memo',
        'Memo delle view delle texture',
        'Memo widoków tekstur',
        'Мемо представлений текстур',
        'テクスチャビューのメモ'),
    'Memo de estado de render': (
        'Render state memo',
        'Memo de estado de render',
        "Mémo de l'état de rendu",
        'Renderzustand-Memo',
        'Memo dello stato di rendering',
        'Memo stanu renderowania',
        'Мемо состояния рендера',
        'レンダー状態のメモ'),
    'Memo de conjuntos de textura': (
        'Texture set memo',
        'Memo de conjuntos de textura',
        'Mémo des ensembles de textures',
        'Textursatz-Memo',
        'Memo dei set di texture',
        'Memo zestawów tekstur',
        'Мемо наборов текстур',
        'テクスチャセットのメモ'),
    'Caminho rápido de UpdateImage': (
        'UpdateImage fast path',
        'Ruta rápida de UpdateImage',
        "Chemin rapide d'UpdateImage",
        'Schneller UpdateImage-Pfad',
        'Percorso rapido di UpdateImage',
        'Szybka ścieżka UpdateImage',
        'Быстрый путь UpdateImage',
        'UpdateImage の高速パス'),
    'Pipeline de draws': (
        'Draw pipeline',
        'Pipeline de draws',
        'Pipeline de draws',
        'Draw-Pipeline',
        'Pipeline dei draw',
        'Potok draws',
        'Конвейер draw',
        'ドローパイプライン'),
    'Prioridade alta nas threads da GPU': (
        'High priority on GPU threads',
        'Prioridad alta en los hilos de la GPU',
        'Priorité élevée pour les threads GPU',
        'Hohe Priorität für GPU-Threads',
        'Priorità alta sui thread GPU',
        'Wysoki priorytet wątków GPU',
        'Высокий приоритет потоков GPU',
        'GPU スレッドの高優先度'),
    'Prioridades das threads do jogo': (
        "Game thread priorities",
        'Prioridades de los hilos del juego',
        'Priorités des threads du jeu',
        'Prioritäten der Spiel-Threads',
        'Priorità dei thread del gioco',
        'Priorytety wątków gry',
        'Приоритеты потоков игры',
        'ゲームスレッドの優先度'),
    'Quadros em andamento': (
        'Frames in flight',
        'Fotogramas en curso',
        'Images en cours',
        'Frames in Bearbeitung',
        'Fotogrammi in corso',
        'Klatki w toku',
        'Кадры в обработке',
        '処理中のフレーム'),
    'Menos esperas entre estágios': (
        'Fewer waits between stages',
        'Menos esperas entre etapas',
        "Moins d'attentes entre étages",
        'Weniger Wartezeiten zwischen Stufen',
        'Meno attese tra gli stadi',
        'Mniej oczekiwania między etapami',
        'Меньше ожиданий между этапами',
        'ステージ間の待機を削減'),
    'Busca de dados sem bloquear': (
        'Non-blocking data fetch',
        'Búsqueda de datos sin bloqueo',
        'Lecture de données non bloquante',
        'Datenabruf ohne Blockieren',
        'Lettura dei dati non bloccante',
        'Pobieranie danych bez blokowania',
        'Получение данных без блокировки',
        'ブロックしないデータ取得'),
    'Timer de 1 ms': (
        '1 ms timer',
        'Temporizador de 1 ms',
        'Minuteur de 1 ms',
        '1-ms-Timer',
        'Timer da 1 ms',
        'Zegar 1 ms',
        'Таймер 1 мс',
        '1 ms タイマー'),
    'Sem limitação de energia': (
        'No power throttling',
        'Sin limitación de energía',
        "Sans limitation d'énergie",
        'Keine Energiedrosselung',
        'Nessuna limitazione energetica',
        'Bez ograniczania energii',
        'Без ограничения питания',
        '電力制限なし'),
    'Condition variables rápidas': (
        'Fast condition variables',
        'Condition variables rápidas',
        'Condition variables rapides',
        'Schnelle Condition Variables',
        'Condition variable veloci',
        'Szybkie zmienne warunkowe',
        'Быстрые условные переменные',
        '高速条件変数'),
    'Reaproveitar buffers de draws': (
        'Reuse draw buffers',
        'Reutilizar buffers de draws',
        'Réutiliser les tampons de draws',
        'Draw-Puffer wiederverwenden',
        'Riutilizza i buffer dei draw',
        'Ponowne użycie buforów draws',
        'Повторное использование буферов draw',
        'ドローバッファの再利用'),
    'Economias por draw': (
        'Per-draw savings',
        'Ahorros por draw',
        'Économies par draw',
        'Einsparungen pro Draw',
        'Risparmi per draw',
        'Oszczędności na draw',
        'Экономия на draw',
        'ドローごとの節約'),
    'Escritas ao lado de dados da GPU sem espera': (
        'Writes beside GPU data without waiting',
        'Escrituras junto a datos de la GPU sin espera',
        'Écritures à côté des données GPU sans attente',
        'Schreiben neben GPU-Daten ohne Warten',
        'Scritture accanto ai dati GPU senza attesa',
        'Zapisy obok danych GPU bez czekania',
        'Запись рядом с данными GPU без ожидания',
        'GPU データ隣接の書き込みを待機なしで'),
    'Resultados de DMA no fim do pipe': (
        'DMA results at end of pipe',
        'Resultados de DMA al final del pipe',
        'Résultats DMA en fin de pipe',
        'DMA-Ergebnisse am Pipe-Ende',
        'Risultati DMA a fine pipe',
        'Wyniki DMA na końcu potoku',
        'Результаты DMA в конце конвейера',
        'パイプ終端での DMA 結果'),
    'Cópia de imagens minúsculas (foco da mira)': (
        'Tiny image copy (aim focus)',
        'Copia de imágenes diminutas (enfoque de la mira)',
        'Copie des toutes petites images (mise au point de la visée)',
        'Kopie winziger Bilder (Zielfokus)',
        'Copia di immagini minuscole (messa a fuoco della mira)',
        'Kopia maleńkich obrazów (ostrość celownika)',
        'Копия крошечных изображений (фокус прицела)',
        '極小画像のコピー(照準フォーカス)'),
    'Leitura das cópias da GPU (NPCs pulando)': (
        'GPU copy readback (NPCs jumping)',
        'Lectura de las copias de la GPU (NPC saltando)',
        'Relecture des copies GPU (PNJ qui sautent)',
        'Rücklesen der GPU-Kopien (springende NPCs)',
        'Rilettura delle copie GPU (NPC che saltano)',
        'Odczyt kopii z GPU (skaczący NPC)',
        'Обратное чтение копий GPU (прыгающие NPC)',
        'GPU コピーの読み戻し (NPC が跳ねる)'),
    'Juntas do tecido em todos os tamanhos': (
        'Cloth joints for every cloth size',
        'Articulaciones de la tela en todos los tamaños',
        'Articulations du tissu pour toutes les tailles',
        'Stoffgelenke für alle Stoffgrößen',
        'Giunti del tessuto per tutte le dimensioni',
        'Stawy tkaniny we wszystkich rozmiarach',
        'Суставы ткани для всех размеров',
        'すべてのサイズの布のジョイント'),
    'Acesso direto à memória': (
        'Direct memory access',
        'Acceso directo a la memoria',
        'Accès direct à la mémoire',
        'Direkter Speicherzugriff',
        'Accesso diretto alla memoria',
        'Bezpośredni dostęp do pamięci',
        'Прямой доступ к памяти',
        'ダイレクトメモリアクセス'),
    'TSC nativo': (
        'Native TSC',
        'TSC nativo',
        'TSC natif',
        'Natives TSC',
        'TSC nativo',
        'Natywny TSC',
        'Нативный TSC',
        'ネイティブ TSC'),
    'Buffer grande de staging reservado': (
        'Large reserved staging buffer',
        'Búfer grande de staging reservado',
        'Grand tampon de staging réservé',
        'Großer reservierter Staging-Puffer',
        'Buffer di staging grande riservato',
        'Duży zarezerwowany bufor staging',
        'Большой зарезервированный staging-буфер',
        '予約済みの大きなステージングバッファ'),
    'Cache de pipelines': (
        'Pipeline cache',
        'Caché de pipelines',
        'Cache des pipelines',
        'Pipeline-Cache',
        'Cache delle pipeline',
        'Pamięć podręczna potoków',
        'Кэш конвейеров',
        'パイプラインキャッシュ'),
    'Binários de pipeline': (
        'Pipeline binaries',
        'Binarios de pipeline',
        'Binaires de pipeline',
        'Pipeline-Binärdateien',
        'Binari delle pipeline',
        'Pliki binarne potoków',
        'Двоичные файлы конвейеров',
        'パイプラインバイナリ'),
    'Prefetch de pipelines': (
        'Pipeline prefetch',
        'Prefetch de pipelines',
        'Prefetch des pipelines',
        'Pipeline-Prefetch',
        'Prefetch delle pipeline',
        'Prefetch potoków',
        'Предвыборка конвейеров',
        'パイプラインのプリフェッチ'),
    'Proteção da red zone': (
        'Red zone protection',
        'Protección de la red zone',
        'Protection de la red zone',
        'Red-Zone-Schutz',
        'Protezione della red zone',
        'Ochrona red zone',
        'Защита red zone',
        'レッドゾーン保護'),
    'Correção da chuva branca': (
        'White rain fix',
        'Corrección de la lluvia blanca',
        'Correction de la pluie blanche',
        'Korrektur des weißen Regens',
        'Correzione della pioggia bianca',
        'Poprawka białego deszczu',
        'Исправление белого дождя',
        '白い雨の修正'),
    'Contorno do tecido na GTX 900/10 (evita crash)': (
        'Cloth workaround on GTX 900/10 (avoids a crash)',
        'Solución de la tela en GTX 900/10 (evita un cierre)',
        'Contournement du tissu sur GTX 900/10 (évite un plantage)',
        'Stoff-Umgehung auf GTX 900/10 (verhindert Absturz)',
        'Aggiramento del tessuto su GTX 900/10 (evita un crash)',
        'Obejście tkanin na GTX 900/10 (zapobiega awarii)',
        'Обход ткани на GTX 900/10 (предотвращает вылет)',
        'GTX 900/10 の布の回避策 (クラッシュ防止)'),
    'Tela': (
        'Screen',
        'Pantalla',
        'Écran',
        'Bildschirm',
        'Schermo',
        'Ekran',
        'Экран',
        '画面'),
    'Camadas do HUD até as bordas (ultrawide)': (
        'HUD layers reach the screen edges (ultrawide)',
        'Capas del HUD hasta los bordes (ultrawide)',
        "Calques de l'interface jusqu'aux bords (ultrawide)",
        'HUD-Ebenen bis zum Bildrand (Ultrawide)',
        "Livelli dell'HUD fino ai bordi (ultrawide)",
        'Warstwy HUD do krawędzi ekranu (ultrawide)',
        'Слои HUD до краёв экрана (ultrawide)',
        'HUDのレイヤーを画面端まで表示 (ウルトラワイド)'),
    'Menu do jogo': (
        "Game menu",
        "Menú del juego",
        "Menu du jeu",
        "Spielmenü",
        "Menu del gioco",
        "Menu gry",
        "Меню игры",
        "ゲームのメニュー"),
    'Hooks do menu do jogo (botão Sair, Configurações de PC, lista de saves)': (
        "Game menu hooks (Quit button, PC Settings, save list)",
        "Hooks del menú del juego (botón Salir, Configuración de PC, lista de partidas)",
        "Hooks du menu du jeu (bouton Quitter, Paramètres PC, liste des sauvegardes)",
        "Hooks im Spielmenü (Beenden-Taste, PC-Einstellungen, Spielstandliste)",
        "Hook del menu del gioco (pulsante Esci, Impostazioni PC, elenco salvataggi)",
        "Hooki menu gry (przycisk Wyjdź, Ustawienia PC, lista zapisów)",
        "Хуки меню игры (кнопка выхода, настройки ПК, список сохранений)",
        "ゲームメニューのフック (終了ボタン、PC設定、セーブ一覧)"),
    'Página Configurações de PC': (
        "PC Settings page",
        "Página Configuración de PC",
        "Page Paramètres PC",
        "Seite PC-Einstellungen",
        "Pagina Impostazioni PC",
        "Strona Ustawienia PC",
        "Страница настроек ПК",
        "PC設定のページ"),
    'Lista de saves no menu do jogo': (
        "Save list in the game's menu",
        "Lista de partidas en el menú del juego",
        "Liste des sauvegardes dans le menu du jeu",
        "Spielstandliste im Spielmenü",
        "Elenco dei salvataggi nel menu del gioco",
        "Lista zapisów w menu gry",
        "Список сохранений в меню игры",
        "ゲームのメニューでのセーブ一覧"),
    'Otimizações recentes': (
        'Recent optimizations',
        'Optimizaciones recientes',
        'Optimisations récentes',
        'Neue Optimierungen',
        'Ottimizzazioni recenti',
        'Najnowsze optymalizacje',
        'Новые оптимизации',
        '最近の最適化'),
    'Page watchers sob demanda (512 MiB a menos de RAM)': (
        'Page watchers on demand (512 MiB less RAM)',
        'Vigilantes de páginas bajo demanda (512 MiB menos de RAM)',
        'Surveillance des pages à la demande (512 Mio de RAM en moins)',
        'Seitenwächter bei Bedarf (512 MiB weniger RAM)',
        'Controllo pagine su richiesta (512 MiB di RAM in meno)',
        'Nadzór stron na żądanie (512 MiB mniej RAM)',
        'Отслеживание страниц по запросу (на 512 МиБ меньше ОЗУ)',
        'ページ監視をオンデマンドで確保 (RAMを512 MiB削減)'),
    'Lock rápido da tabela de memória': (
        'Fast memory table lock',
        'Bloqueo rápido de la tabla de memoria',
        'Verrou rapide de la table mémoire',
        'Schnelle Sperre der Speichertabelle',
        'Blocco rapido della tabella di memoria',
        'Szybka blokada tabeli pamięci',
        'Быстрая блокировка таблицы памяти',
        'メモリテーブルの高速ロック'),
    'Busca rápida de locks, semáforos e threads': (
        'Fast lookup of locks, semaphores and threads',
        'Búsqueda rápida de bloqueos, semáforos e hilos',
        'Recherche rapide des verrous, sémaphores et threads',
        'Schnelle Suche nach Sperren, Semaphoren und Threads',
        'Ricerca rapida di lock, semafori e thread',
        'Szybkie wyszukiwanie blokad, semaforów i wątków',
        'Быстрый поиск блокировок, семафоров и потоков',
        'ロック・セマフォ・スレッドの高速検索'),
    'Busca direta de fences adiados': (
        'Direct lookup of deferred fences',
        'Búsqueda directa de fences diferidos',
        'Recherche directe des fences différés',
        'Direkte Suche verzögerter Fences',
        'Ricerca diretta dei fence differiti',
        'Bezpośrednie wyszukiwanie odroczonych fence',
        'Прямой поиск отложенных fence',
        '遅延フェンスの直接検索'),
    'Busca de imagens só na primeira página': (
        'Image lookup in the first page only',
        'Búsqueda de imágenes solo en la primera página',
        'Recherche d’images dans la première page seulement',
        'Bildsuche nur auf der ersten Seite',
        'Ricerca immagini solo nella prima pagina',
        'Wyszukiwanie obrazów tylko na pierwszej stronie',
        'Поиск изображений только на первой странице',
        '最初のページのみで画像を検索'),
    'Staging das cópias do tamanho da cópia': (
        'Copy staging sized to the copy',
        'Staging de copias del tamaño de la copia',
        'Tampon des copies à la taille de la copie',
        'Kopierpuffer in Kopiergröße',
        'Staging delle copie della dimensione della copia',
        'Bufor kopii o rozmiarze kopii',
        'Буфер копирования по размеру копии',
        'コピーサイズに合わせたステージング'),
    'Ritmo de quadros estável após engasgos': (
        'Even frame pacing after hitches',
        'Ritmo de fotogramas estable tras tirones',
        'Rythme d’images régulier après les saccades',
        'Gleichmäßiges Frame-Pacing nach Rucklern',
        'Ritmo dei fotogrammi stabile dopo gli scatti',
        'Równe tempo klatek po przycięciach',
        'Ровный темп кадров после подтормаживаний',
        'カクつき後のフレーム間隔を安定化'),
    'Aquecer só os 1.000 shaders mais recentes (menos RAM)': (
        'Warm up only the 1,000 most recent shaders (less RAM)',
        'Precargar solo los 1.000 shaders más recientes (menos RAM)',
        'Préchauffer seulement les 1 000 shaders les plus récents (moins de RAM)',
        'Nur die 1.000 neuesten Shader vorladen (weniger RAM)',
        'Precaricare solo i 1.000 shader più recenti (meno RAM)',
        'Wstępnie ładuj tylko 1000 najnowszych shaderów (mniej RAM)',
        'Прогревать только 1000 последних шейдеров (меньше ОЗУ)',
        '最近の1,000個のシェーダーのみ事前読み込み (RAM削減)'),
    'Duas threads no aquecimento de shaders (NVIDIA)': (
        'Two threads for the shader warm-up (NVIDIA)',
        'Dos hilos para la precarga de shaders (NVIDIA)',
        'Deux threads pour le préchauffage des shaders (NVIDIA)',
        'Zwei Threads für das Shader-Vorladen (NVIDIA)',
        'Due thread per il precaricamento degli shader (NVIDIA)',
        'Dwa wątki do wstępnego ładowania shaderów (NVIDIA)',
        'Два потока для прогрева шейдеров (NVIDIA)',
        'シェーダー事前読み込みに2スレッド (NVIDIA)'),
    'Workers de jobs ociosos esperam 1 ms (não 10)': (
        'Idle job workers wait 1 ms (not 10)',
        'Los workers de trabajos inactivos esperan 1 ms (no 10)',
        'Les workers de tâches inactifs attendent 1 ms (pas 10)',
        'Untätige Job-Worker warten 1 ms (nicht 10)',
        'I worker dei job inattivi attendono 1 ms (non 10)',
        'Bezczynne wątki zadań czekają 1 ms (nie 10)',
        'Простаивающие обработчики задач ждут 1 мс (не 10)',
        '待機中のジョブワーカーは1 ms待機 (10 msではなく)'),
    'Telas de loading sem limite de FPS (carrega mais rápido)': (
        'Loading screens without the FPS limit (faster loads)',
        'Pantallas de carga sin límite de FPS (carga más rápida)',
        'Écrans de chargement sans limite de FPS (chargement plus rapide)',
        'Ladebildschirme ohne FPS-Limit (schnelleres Laden)',
        'Schermate di caricamento senza limite di FPS (caricamento più rapido)',
        'Ekrany ładowania bez limitu FPS (szybsze wczytywanie)',
        'Экраны загрузки без ограничения FPS (быстрее загрузка)',
        'ロード画面で FPS 制限を解除 (ロードが速くなる)'),
    'Login de pacotes em lote no loading (carrega mais rápido)': (
        'Batched package login on loading screens (faster loads)',
        'Login de paquetes por lotes en la carga (carga más rápida)',
        'Connexion des paquets par lots au chargement (chargement plus rapide)',
        'Paket-Login gebündelt beim Laden (schnelleres Laden)',
        'Login dei pacchetti in blocco durante il caricamento (caricamento più rapido)',
        'Logowanie pakietów zbiorczo podczas wczytywania (szybsze wczytywanie)',
        'Пакетный вход пакетов при загрузке (быстрее загрузка)',
        'ロード中にパッケージのログインを一括処理 (ロードが速くなる)'),
    'Enviar o quadro à GPU em partes (mais lento na GTX 1050 Ti)': (
        'Send the frame to the GPU in parts (slower on a GTX 1050 Ti)',
        'Enviar el fotograma a la GPU por partes (más lento en una GTX 1050 Ti)',
        'Envoyer l’image au GPU par morceaux (plus lent sur une GTX 1050 Ti)',
        'Frame in Teilen an die GPU senden (langsamer auf einer GTX 1050 Ti)',
        'Inviare il fotogramma alla GPU a pezzi (più lento su una GTX 1050 Ti)',
        'Wysyłaj klatkę do GPU w częściach (wolniej na GTX 1050 Ti)',
        'Отправлять кадр на GPU частями (медленнее на GTX 1050 Ti)',
        'フレームを分割してGPUに送信 (GTX 1050 Tiでは低速)'),
    'Vetores de movimento de personagens (Object Motion G-buffer)': (
        'Character motion vectors (Object Motion G-buffer)',
        'Vectores de movimiento de personajes (Object Motion G-buffer)',
        'Vecteurs de mouvement des personnages (Object Motion G-buffer)',
        'Charakter-Bewegungsvektoren (Object Motion G-buffer)',
        'Vettori di movimento dei personaggi (Object Motion G-buffer)',
        'Wektory ruchu postaci (Object Motion G-buffer)',
        'Векторы движения персонажей (Object Motion G-buffer)',
        'キャラクターのモーションベクター (Object Motion G-buffer)'),
    'Efeitos leves de renderização (mais FPS em iGPUs)': (
        'Lighter rendering effects (higher FPS on iGPUs)',
        'Efectos de renderizado ligeros (más FPS en iGPUs)',
        'Effets de rendu allégés (plus d’IPS sur iGPU)',
        'Leichtere Render-Effekte (mehr FPS auf iGPUs)',
        'Effetti di rendering leggeri (più FPS su iGPU)',
        'Lżejsze efekty renderowania (więcej FPS na iGPU)',
        'Облегчённые эффекты рендера (больше FPS на iGPU)',
        '軽量レンダリング効果 (iGPUで高FPS)'),
}

# Controls window: the keyboard and mouse maps the game reads from tlou.ini (key_map, mouse_map:
# "<action>=<SDL key or mouse name>,...", gow3_pc/src/runtime_pad.c apply_button_map), written
# complete like the in-game menu's Controls tab. (group, [(action, label, keys only)]).
CONTROLS = [
    ("Movimento", [("ls_up", "Andar para frente", True), ("ls_down", "Andar para trás", True),
                   ("ls_left", "Andar para a esquerda", True), ("ls_right", "Andar para a direita", True),
                   ("walk", "Andar devagar", True)]),
    ("Câmera", [("rs_up", "Olhar para cima", True), ("rs_down", "Olhar para baixo", True),
                ("rs_left", "Olhar para a esquerda", True), ("rs_right", "Olhar para a direita", True)]),
    ("Botões", [("cross", "Xis (×)", False), ("circle", "Círculo (○)", False), ("square", "Quadrado (□)", False),
                ("triangle", "Triângulo (△)", False), ("l1", "L1", False), ("r1", "R1", False),
                ("l2", "L2 (mirar)", False), ("r2", "R2 (atirar)", False), ("l3", "L3", False), ("r3", "R3", False),
                ("options", "Options (pausa)", False), ("touchpad_left", "Touchpad, lado esquerdo", False),
                ("touchpad_right", "Touchpad, lado direito", False), ("shake", "Agitar o controle (lanterna)", False)]),
    ("Direcional", [("up", "Cima", False), ("down", "Baixo", False), ("left", "Esquerda", False),
                    ("right", "Direita", False)]),
]
# runtime_pad.c's defaults: [(kind, name)], kind "key" (SDL scancode name) or "mouse".
DEFAULT_CONTROLS = {
    "ls_up": [("key", "W"), ("key", "Up")], "ls_down": [("key", "S"), ("key", "Down")],
    "ls_left": [("key", "A"), ("key", "Left")], "ls_right": [("key", "D"), ("key", "Right")],
    "walk": [("key", "Left Ctrl")],
    "rs_up": [], "rs_down": [], "rs_left": [], "rs_right": [],
    "cross": [("key", "Space"), ("key", "Return")], "circle": [("key", "C")], "square": [("key", "F")],
    "triangle": [("key", "E")], "l1": [("key", "Left Shift")], "r1": [("key", "Tab")], "l2": [("mouse", "right")],
    "r2": [("mouse", "left")], "l3": [("key", "V")], "r3": [("key", "T")],
    "options": [("key", "Escape"), ("key", "Backspace")], "touchpad_left": [("key", "CapsLock")],
    "touchpad_right": [], "shake": [("key", "G")],
    "up": [("key", "3")], "down": [("key", "4")], "left": [("key", "1"), ("mouse", "wheel_down")],
    "right": [("key", "2"), ("mouse", "wheel_up")],
}
CONTROL_SLOTS = 2   # sources per action, as in the in-game menu
MOUSE_NAMES = {"left": "Botão esquerdo do mouse", "right": "Botão direito do mouse", "middle": "Botão do meio do mouse",
               "x1": "Botão lateral 1 do mouse", "x2": "Botão lateral 2 do mouse",
               "wheel_up": "Roda do mouse para cima", "wheel_down": "Roda do mouse para baixo"}
MOUSE_BUTTONS = {1: "left", 2: "middle", 3: "right", 4: "x1", 5: "x2", 8: "x1", 9: "x2"}   # Tk's numbers
# Keys by Windows scan code (set 1), as SDL names them; "," cannot be bound (it separates the entries).
SCAN_NAMES = {0x01: "Escape", 0x0C: "-", 0x0D: "=", 0x0E: "Backspace", 0x0F: "Tab", 0x1A: "[", 0x1B: "]",
              0x1C: "Return", 0x1D: "Left Ctrl", 0x27: ";", 0x28: "'", 0x29: "`", 0x2A: "Left Shift", 0x2B: "\\",
              0x34: ".", 0x35: "/", 0x36: "Right Shift", 0x37: "Keypad *", 0x38: "Left Alt", 0x39: "Space",
              0x3A: "CapsLock", 0x45: "Numlock", 0x46: "ScrollLock", 0x4A: "Keypad -", 0x4E: "Keypad +",
              0x53: "Keypad .", 0x57: "F11", 0x58: "F12"}
SCAN_NAMES.update({0x02 + i: str((i + 1) % 10) for i in range(10)})
SCAN_NAMES.update({0x10 + i: c for i, c in enumerate("QWERTYUIOP")})
SCAN_NAMES.update({0x1E + i: c for i, c in enumerate("ASDFGHJKL")})
SCAN_NAMES.update({0x2C + i: c for i, c in enumerate("ZXCVBNM")})
SCAN_NAMES.update({0x3B + i: f"F{i + 1}" for i in range(10)})
SCAN_NAMES.update({scan: f"Keypad {n}" for scan, n in zip((0x47, 0x48, 0x49, 0x4B, 0x4C, 0x4D, 0x4F, 0x50, 0x51, 0x52),
                                                          "7894561230")})
# Keys Tk tells apart by name (sides, the extended keys); the rest go by scan code.
KEYSYM_NAMES = {"Control_L": "Left Ctrl", "Control_R": "Right Ctrl", "Shift_L": "Left Shift", "Shift_R": "Right Shift",
                "Alt_L": "Left Alt", "Alt_R": "Right Alt", "Win_L": "Left GUI", "Win_R": "Right GUI", "App": "Application",
                "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right", "Insert": "Insert", "Home": "Home",
                "End": "End", "Prior": "PageUp", "Next": "PageDown", "KP_Enter": "Keypad Enter", "KP_Divide": "Keypad /",
                "Pause": "Pause", "Print": "PrintScreen"}
KEY_LABELS = {"Space": "Espaço", "Left Ctrl": "Ctrl esquerdo", "Right Ctrl": "Ctrl direito", "Left Shift": "Shift esquerdo",
              "Right Shift": "Shift direito", "Left Alt": "Alt esquerdo", "Right Alt": "Alt direito",
              "Up": "↑", "Down": "↓", "Left": "←", "Right": "→", "Return": "Enter", "Escape": "Esc"}
# Linux key mapping for the Linux port. The game resolves key_map entries with
# SDL_GetScancodeFromName, so everything below is the SDL scancode name of the key. The tables are
# produced from SDL3's own mapping code: the position table is SDL3's
# xfree86_scancode_table2, the one its X11 and Wayland drivers use, and the keysym/character tables
# follow SDL3's SDL_GetScancodeFromKeySym path. Binds are therefore layout-independent: a Spanish,
# AZERTY or US board all write the same key_map for the same physical key.
LINUX_XFREE86_2 = {
    # index = X11 key code - 8 (Tk's event.keycode on the X11 backend) = Linux input key code.
    1: "Escape", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7", 9: "8", 10: "9", 11: "0", 12: "-",
    13: "=", 14: "Backspace", 15: "Tab", 16: "Q", 17: "W", 18: "E", 19: "R", 20: "T", 21: "Y", 22: "U", 23: "I", 24: "O",
    25: "P", 26: "[", 27: "]", 28: "Return", 29: "Left Ctrl", 30: "A", 31: "S", 32: "D", 33: "F", 34: "G", 35: "H", 36: "J",
    37: "K", 38: "L", 39: ";", 40: "'", 41: "`", 42: "Left Shift", 43: "\\", 44: "Z", 45: "X", 46: "C", 47: "V", 48: "B",
    49: "N", 50: "M", 51: ",", 52: ".", 53: "/", 54: "Right Shift", 55: "Keypad *", 56: "Left Alt", 57: "Space", 58: "CapsLock", 59: "F1", 60: "F2",
    61: "F3", 62: "F4", 63: "F5", 64: "F6", 65: "F7", 66: "F8", 67: "F9", 68: "F10", 69: "Numlock", 70: "ScrollLock", 71: "Keypad 7", 72: "Keypad 8",
    73: "Keypad 9", 74: "Keypad -", 75: "Keypad 4", 76: "Keypad 5", 77: "Keypad 6", 78: "Keypad +", 79: "Keypad 1", 80: "Keypad 2", 81: "Keypad 3", 82: "Keypad 0", 83: "Keypad .", 84: "Right Alt",
    85: "ModeSwitch", 86: "NonUSBackslash", 87: "F11", 88: "F12", 89: "International 1", 90: "Language 3", 91: "Language 4", 92: "International 4", 93: "International 2", 94: "International 5", 96: "Keypad Enter", 97: "Right Ctrl",
    98: "Keypad /", 99: "PrintScreen", 100: "Right Alt", 102: "Home", 103: "Up", 104: "PageUp", 105: "Left", 106: "Right", 107: "End", 108: "Down", 109: "PageDown", 110: "Insert",
    111: "Delete", 113: "Mute", 114: "VolumeDown", 115: "VolumeUp", 116: "Power", 117: "Keypad =", 118: "Keypad +/-", 119: "Pause", 121: "Keypad .", 122: "Language 1", 123: "Language 2", 124: "International 3",
    125: "Left GUI", 126: "Right GUI", 127: "Menu", 128: "Cancel", 129: "Again", 131: "Undo", 132: "Front", 133: "Copy", 135: "Paste", 136: "Find", 137: "Cut", 138: "Help",
    139: "Menu", 142: "Sleep", 156: "AC Bookmarks", 158: "AC Back", 159: "AC Forward", 161: "Eject", 162: "Eject", 163: "MediaTrackNext", 164: "MediaPlayPause", 165: "MediaTrackPrevious", 166: "MediaStop", 167: "MediaRecord",
    168: "MediaRewind", 171: "F13", 172: "AC Home", 173: "AC Refresh", 179: "Keypad (", 180: "Keypad )", 181: "AC New", 182: "Again", 183: "F13", 184: "F14", 185: "F15", 186: "F16",
    187: "F17", 188: "F18", 189: "F19", 190: "F20", 191: "F21", 192: "F22", 193: "F23", 194: "F24", 195: "ModeSwitch", 200: "MediaPlay", 201: "MediaPause", 206: "AC Close",
    207: "MediaPlay", 208: "MediaFastForward", 210: "PrintScreen", 217: "AC Search", 223: "Cancel", 226: "MediaSelect", 234: "AC Save",
}

# Named keys: the X keysym name Tk reports (group 0, level 0 - the same level SDL reads) -> SDL
# name. Covers the keys with no character of their own (arrows, F keys, keypad, modifiers, media).
LINUX_KEYSYM_NAMES = {

    "0": "0", "1": "1", "2": "2", "3": "3", "4": "4", "5": "5",
    "6": "6", "7": "7", "8": "8", "9": "9", "A": "A", "Alt_L": "Left Alt",
    "Alt_R": "Right Alt", "B": "B", "BackSpace": "Backspace", "C": "C", "Cancel": "Cancel", "Caps_Lock": "CapsLock",
    "Control_L": "Left Ctrl", "Control_R": "Right Ctrl", "D": "D", "Delete": "Delete", "Down": "Down", "E": "E",
    "End": "End", "Escape": "Escape", "Execute": "Execute", "F": "F", "F1": "F1", "F10": "F10",
    "F11": "F11", "F12": "F12", "F13": "F13", "F14": "F14", "F15": "F15", "F16": "F16",
    "F17": "F17", "F18": "F18", "F19": "F19", "F2": "F2", "F20": "F20", "F21": "F21",
    "F22": "F22", "F23": "F23", "F24": "F24", "F3": "F3", "F4": "F4", "F5": "F5",
    "F6": "F6", "F7": "F7", "F8": "F8", "F9": "F9", "Find": "Find", "G": "G",
    "H": "H", "Hangul": "Language 1", "Hangul_Hanja": "Language 2", "Help": "Help", "Henkan_Mode": "International 4", "Hiragana": "Language 4",
    "Hiragana_Katakana": "International 2", "Home": "Home", "Hyper_R": "Menu", "I": "I", "ISO_Group_Shift": "ModeSwitch", "ISO_Left_Tab": "Tab",
    "ISO_Level3_Shift": "Right Alt", "Insert": "Insert", "J": "J", "K": "K", "KP_0": "Keypad 0", "KP_1": "Keypad 1",
    "KP_2": "Keypad 2", "KP_3": "Keypad 3", "KP_4": "Keypad 4", "KP_5": "Keypad 5", "KP_6": "Keypad 6", "KP_7": "Keypad 7",
    "KP_8": "Keypad 8", "KP_9": "Keypad 9", "KP_Add": "Keypad +", "KP_Begin": "Keypad 5", "KP_Decimal": "Keypad .", "KP_Delete": "Keypad .",
    "KP_Divide": "Keypad /", "KP_Down": "Keypad 2", "KP_End": "Keypad 1", "KP_Enter": "Keypad Enter", "KP_Equal": "Keypad =", "KP_Home": "Keypad 7",
    "KP_Insert": "Keypad 0", "KP_Left": "Keypad 4", "KP_Multiply": "Keypad *", "KP_Next": "Keypad 3", "KP_Prior": "Keypad 9", "KP_Right": "Keypad 6",
    "KP_Separator": "Keypad ,", "KP_Subtract": "Keypad -", "KP_Up": "Keypad 8", "Katakana": "Language 3", "L": "L", "Left": "Left",
    "M": "M", "Menu": "Menu", "Meta_L": "Left GUI", "Meta_R": "Right GUI", "Muhenkan": "International 5", "N": "N",
    "Next": "PageDown", "Num_Lock": "Numlock", "O": "O", "P": "P", "Pause": "Pause", "Print": "PrintScreen",
    "Prior": "PageUp", "Q": "Q", "R": "R", "Redo": "Again", "Return": "Return", "Right": "Right",
    "S": "S", "Scroll_Lock": "ScrollLock", "Shift_L": "Left Shift", "Shift_R": "Right Shift", "SunFront": "Front", "SunProps": "AC Properties",
    "Super_L": "Left GUI", "Super_R": "Right GUI", "Sys_Req": "SysReq", "T": "T", "Tab": "Tab", "U": "U",
    "Undo": "Undo", "Up": "Up", "V": "V", "W": "W", "X": "X", "XF86AudioChannelMode": "ModeSwitch",
    "XF86AudioForward": "MediaFastForward", "XF86AudioLowerVolume": "VolumeDown", "XF86AudioMedia": "MediaSelect", "XF86AudioMute": "Mute", "XF86AudioNext": "MediaTrackNext", "XF86AudioPause": "MediaPause",
    "XF86AudioPlay": "MediaPlayPause", "XF86AudioPrev": "MediaTrackPrevious", "XF86AudioRaiseVolume": "VolumeUp", "XF86AudioRecord": "MediaRecord", "XF86AudioRewind": "MediaRewind", "XF86AudioStop": "MediaStop",
    "XF86Back": "AC Back", "XF86ChannelDown": "ChannelDown", "XF86ChannelUp": "ChannelUp", "XF86Close": "AC Exit", "XF86Copy": "Copy", "XF86Cut": "Cut",
    "XF86Eject": "Eject", "XF86Exit": "AC Exit", "XF86Favorites": "AC Bookmarks", "XF86Forward": "AC Forward", "XF86HomePage": "AC Home", "XF86Launch5": "F14",
    "XF86Launch6": "F15", "XF86Launch7": "F16", "XF86Launch8": "F17", "XF86Launch9": "F18", "XF86MediaPlayPause": "MediaPlayPause", "XF86MenuKB": "Menu",
    "XF86New": "AC New", "XF86Open": "AC Open", "XF86Paste": "Paste", "XF86PowerOff": "Power", "XF86Reload": "AC Refresh", "XF86Save": "AC Save",
    "XF86Search": "AC Search", "XF86Sleep": "Sleep", "XF86Tools": "F13", "XF86WakeUp": "Wake", "Y": "Y", "Z": "Z",
    "a": "A", "apostrophe": "'", "b": "B", "backslash": "\\", "bracketleft": "[", "bracketright": "]",
    "c": "C", "comma": ",", "d": "D", "e": "E", "equal": "=", "f": "F",
    "g": "G", "grave": "`", "h": "H", "i": "I", "j": "J", "k": "K",
    "l": "L", "less": "NonUSBackslash", "m": "M", "minus": "-", "n": "N", "o": "O",
    "p": "P", "period": ".", "plusminus": "Keypad +/-", "q": "Q", "r": "R", "s": "S",
    "semicolon": ";", "slash": "/", "space": "Space", "t": "T", "u": "U", "v": "V",
    "w": "W", "x": "X", "y": "Y", "z": "Z",
}

# Single characters Tk reports -> SDL name; fallback for when event.keycode is not usable.
# (Accented characters are not listed: SDL has no keysym for them, the physical key covers them.)
LINUX_CHAR_NAMES = {

    "\t": "Tab", "\n": "Return", " ": "Space", "'": "'", ",": ",", "-": "-", ".": ".", "/": "/", "0": "0", "1": "1", "2": "2", "3": "3", "4": "4", "5": "5",
    "6": "6", "7": "7", "8": "8", "9": "9", ";": ";", "<": "NonUSBackslash", "=": "=", "A": "A", "B": "B", "C": "C", "D": "D", "E": "E", "F": "F", "G": "G",
    "H": "H", "I": "I", "J": "J", "K": "K", "L": "L", "M": "M", "N": "N", "O": "O", "P": "P", "Q": "Q", "R": "R", "S": "S", "T": "T", "U": "U",
    "V": "V", "W": "W", "X": "X", "Y": "Y", "Z": "Z", "[": "[", "\\": "\\", "]": "]", "`": "`", "a": "A", "b": "B", "c": "C", "d": "D", "e": "E",
    "f": "F", "g": "G", "h": "H", "i": "I", "j": "J", "k": "K", "l": "L", "m": "M", "n": "N", "o": "O", "p": "P", "q": "Q", "r": "R", "s": "S",
    "t": "T", "u": "U", "v": "V", "w": "W", "x": "X", "y": "Y", "z": "Z",
}

# Scancode names that type a character: when position and keysym disagree, SDL keeps the physical
# position for these and follows the keysym for the rest (SDL3 X11_InitKeyboard).
LINUX_CHAR_SC = frozenset({

    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J",
    "K", "L", "M", "N", "O", "P", "Q", "R", "S", "T",
    "U", "V", "W", "X", "Y", "Z", "1", "2", "3", "4",
    "5", "6", "7", "8", "9", "0", "Return", "Escape", "Backspace", "Tab",
    "Space", "-", "=", "[", "]", "\\", "#", ";", "'", "`",
    ",", ".", "/",
})
CONTROL_TEXT = {
    'Teclado e mouse': ('Keyboard and mouse', 'Teclado y ratón', 'Clavier et souris', 'Tastatur und Maus',
                        'Tastiera e mouse', 'Klawiatura i mysz', 'Клавиатура и мышь', 'キーボードとマウス'),
    'Mouse': ('Mouse', 'Ratón', 'Souris', 'Maus', 'Mouse', 'Mysz', 'Мышь', 'マウス'),
    'Clique numa caixa e pressione a tecla ou o botão do mouse. Esc cancela, Delete limpa.\n'
    'Movimento e câmera aceitam só teclas. Vale na próxima vez que o jogo abrir.': (
        'Click a box and press the key or mouse button. Esc cancels, Delete clears.\n'
        'Movement and camera take keys only. Takes effect the next time the game starts.',
        'Haz clic en una casilla y pulsa la tecla o el botón del ratón. Esc cancela, Supr borra.\n'
        'Movimiento y cámara solo aceptan teclas. Se aplica la próxima vez que se abra el juego.',
        'Cliquez sur une case puis appuyez sur la touche ou le bouton de la souris. Échap annule, Suppr efface.\n'
        'Déplacement et caméra : touches uniquement. S\'applique au prochain lancement du jeu.',
        'Feld anklicken, dann Taste oder Maustaste drücken. Esc bricht ab, Entf löscht.\n'
        'Bewegung und Kamera nur mit Tasten. Gilt beim nächsten Spielstart.',
        'Fai clic su una casella e premi il tasto o il pulsante del mouse. Esc annulla, Canc cancella.\n'
        'Movimento e telecamera accettano solo tasti. Vale al prossimo avvio del gioco.',
        'Kliknij pole i naciśnij klawisz lub przycisk myszy. Esc anuluje, Delete czyści.\n'
        'Ruch i kamera tylko z klawiatury. Działa od następnego uruchomienia gry.',
        'Щёлкните поле и нажмите клавишу или кнопку мыши. Esc — отмена, Delete — очистить.\n'
        'Движение и камера — только клавиши. Действует при следующем запуске игры.',
        '枠をクリックしてキーかマウスボタンを押してください。Esc で取り消し、Delete で解除。\n'
        '移動とカメラはキーのみ。次回ゲーム起動時に反映されます。'),
    'Vale na próxima vez que o jogo abrir.': (
        'Takes effect the next time the game starts.', 'Se aplica la próxima vez que se abra el juego.',
        'S\'applique au prochain lancement du jeu.', 'Gilt beim nächsten Spielstart.',
        'Vale al prossimo avvio del gioco.', 'Działa od następnego uruchomienia gry.',
        'Действует при следующем запуске игры.', '次回ゲーム起動時に反映されます。'),
    'Pressione...': ('Press...', 'Pulsa...', 'Appuyez...', 'Taste drücken...', 'Premi...', 'Naciśnij...',
                     'Нажмите...', '入力待ち...'),
    'Movimento': ('Movement', 'Movimiento', 'Déplacement', 'Bewegung', 'Movimento', 'Ruch', 'Движение', '移動'),
    'Câmera': ('Camera', 'Cámara', 'Caméra', 'Kamera', 'Telecamera', 'Kamera', 'Камера', 'カメラ'),
    'Botões': ('Buttons', 'Botones', 'Boutons', 'Tasten', 'Pulsanti', 'Przyciski', 'Кнопки', 'ボタン'),
    'Direcional': ('D-pad', 'Cruceta', 'Croix directionnelle', 'Steuerkreuz', 'Croce direzionale', 'Krzyżak',
                   'Крестовина', '方向キー'),
    'Andar para frente': ('Move forward', 'Avanzar', 'Avancer', 'Vorwärts', 'Avanti', 'Do przodu', 'Вперёд', '前進'),
    'Andar para trás': ('Move back', 'Retroceder', 'Reculer', 'Rückwärts', 'Indietro', 'Do tyłu', 'Назад', '後退'),
    'Andar para a esquerda': ('Move left', 'Moverse a la izquierda', 'Aller à gauche', 'Nach links', 'Sinistra',
                              'W lewo', 'Влево', '左へ移動'),
    'Andar para a direita': ('Move right', 'Moverse a la derecha', 'Aller à droite', 'Nach rechts', 'Destra',
                             'W prawo', 'Вправо', '右へ移動'),
    'Andar devagar': ('Walk', 'Caminar', 'Marcher', 'Gehen', 'Camminare', 'Chód', 'Шагом', '歩く'),
    'Tecla de andar': ('Walk key', 'Tecla de caminar', 'Touche de marche', 'Geh-Taste', 'Tasto per camminare',
                       'Klawisz chodu', 'Клавиша ходьбы', '歩きキー'),
    'Segurar a tecla': ('Hold the key', 'Mantener la tecla', 'Maintenir la touche', 'Taste halten',
                        'Tieni premuto il tasto', 'Przytrzymaj klawisz', 'Удерживать клавишу', 'キーを押し続ける'),
    'Alternar ao apertar': ('Toggle on press', 'Alternar al pulsar', 'Basculer à chaque appui', 'Bei Druck umschalten',
                            'Alterna alla pressione', 'Przełącz naciśnięciem', 'Переключать нажатием',
                            '押すたびに切り替え'),
    'Velocidade ao andar (quanto o analógico esquerdo vai)': (
        'Walk speed (how far the left stick goes)', 'Velocidad al caminar (cuánto se mueve el stick izquierdo)',
        'Vitesse de marche (course du stick gauche)', 'Gehtempo (wie weit der linke Stick geht)',
        'Velocità camminando (quanto va lo stick sinistro)', 'Prędkość chodu (wychylenie lewej gałki)',
        'Скорость шага (отклонение левого стика)', '歩く速さ (左スティックの倒し具合)'),
    'Olhar para cima': ('Look up', 'Mirar arriba', 'Regarder en haut', 'Nach oben schauen', 'Guarda su',
                        'Patrz w górę', 'Смотреть вверх', '上を見る'),
    'Olhar para baixo': ('Look down', 'Mirar abajo', 'Regarder en bas', 'Nach unten schauen', 'Guarda giù',
                         'Patrz w dół', 'Смотреть вниз', '下を見る'),
    'Olhar para a esquerda': ('Look left', 'Mirar a la izquierda', 'Regarder à gauche', 'Nach links schauen',
                              'Guarda a sinistra', 'Patrz w lewo', 'Смотреть влево', '左を見る'),
    'Olhar para a direita': ('Look right', 'Mirar a la derecha', 'Regarder à droite', 'Nach rechts schauen',
                             'Guarda a destra', 'Patrz w prawo', 'Смотреть вправо', '右を見る'),
    'Xis (×)': ('Cross (×)', 'Equis (×)', 'Croix (×)', 'Kreuz (×)', 'Croce (×)', 'Krzyżyk (×)', 'Крест (×)', 'バツ (×)'),
    'Círculo (○)': ('Circle (○)', 'Círculo (○)', 'Rond (○)', 'Kreis (○)', 'Cerchio (○)', 'Kółko (○)', 'Круг (○)',
                    'マル (○)'),
    'Quadrado (□)': ('Square (□)', 'Cuadrado (□)', 'Carré (□)', 'Quadrat (□)', 'Quadrato (□)', 'Kwadrat (□)',
                     'Квадрат (□)', 'シカク (□)'),
    'Triângulo (△)': ('Triangle (△)', 'Triángulo (△)', 'Triangle (△)', 'Dreieck (△)', 'Triangolo (△)',
                      'Trójkąt (△)', 'Треугольник (△)', 'サンカク (△)'),
    'L2 (mirar)': ('L2 (aim)', 'L2 (apuntar)', 'L2 (viser)', 'L2 (zielen)', 'L2 (mirare)', 'L2 (celowanie)',
                   'L2 (прицел)', 'L2 (構える)'),
    'R2 (atirar)': ('R2 (fire)', 'R2 (disparar)', 'R2 (tirer)', 'R2 (schießen)', 'R2 (sparare)', 'R2 (strzał)',
                    'R2 (выстрел)', 'R2 (撃つ)'),
    'Options (pausa)': ('Options (pause)', 'Options (pausa)', 'Options (pause)', 'Options (Pause)', 'Options (pausa)',
                        'Options (pauza)', 'Options (пауза)', 'OPTIONS (ポーズ)'),
    'Touchpad, lado esquerdo': ('Touchpad, left side', 'Panel táctil, lado izquierdo', 'Pavé tactile, côté gauche',
                                'Touchpad, linke Seite', 'Touchpad, lato sinistro', 'Touchpad, lewa strona',
                                'Сенсорная панель, слева', 'タッチパッド左'),
    'Touchpad, lado direito': ('Touchpad, right side', 'Panel táctil, lado derecho', 'Pavé tactile, côté droit',
                               'Touchpad, rechte Seite', 'Touchpad, lato destro', 'Touchpad, prawa strona',
                               'Сенсорная панель, справа', 'タッチパッド右'),
    'Agitar o controle (lanterna)': ('Shake the controller (flashlight)', 'Agitar el mando (linterna)',
                                     'Secouer la manette (lampe)', 'Controller schütteln (Taschenlampe)',
                                     'Scuoti il controller (torcia)', 'Potrząśnij padem (latarka)',
                                     'Встряхнуть геймпад (фонарик)', 'コントローラーを振る (ライト)'),
    'Cima': ('Up', 'Arriba', 'Haut', 'Oben', 'Su', 'Góra', 'Вверх', '上'),
    'Baixo': ('Down', 'Abajo', 'Bas', 'Unten', 'Giù', 'Dół', 'Вниз', '下'),
    'Esquerda': ('Left', 'Izquierda', 'Gauche', 'Links', 'Sinistra', 'Lewo', 'Влево', '左'),
    'Direita': ('Right', 'Derecha', 'Droite', 'Rechts', 'Destra', 'Prawo', 'Вправо', '右'),
    'Usar o mouse': ('Use the mouse', 'Usar el ratón', 'Utiliser la souris', 'Maus verwenden', 'Usa il mouse',
                     'Używaj myszy', 'Использовать мышь', 'マウスを使う'),
    'Sensibilidade do mouse': ('Mouse sensitivity', 'Sensibilidad del ratón', 'Sensibilité de la souris',
                               'Mausempfindlichkeit', 'Sensibilità del mouse', 'Czułość myszy',
                               'Чувствительность мыши', 'マウス感度'),
    'Sensibilidade ao mirar': ('Aim sensitivity', 'Sensibilidad al apuntar', 'Sensibilité en visée',
                               'Empfindlichkeit beim Zielen', 'Sensibilità in mira', 'Czułość podczas celowania',
                               'Чувствительность при прицеливании', 'エイム時の感度'),
    'Sensibilidade própria com luneta': ('Separate scope sensitivity', 'Sensibilidad propia con mira telescópica',
                                         'Sensibilité de lunette séparée', 'Eigene Zielfernrohr-Empfindlichkeit',
                                         'Sensibilità mirino separata', 'Osobna czułość z lunetą',
                                         'Отдельная чувствительность с прицелом', 'スコープ専用の感度'),
    'Desligada: a luneta usa a mesma sensibilidade de quando se mira.': (
        'Off: scopes use the same sensitivity as aiming.', 'Desactivada: la mira telescópica usa la misma sensibilidad que al apuntar.',
        'Désactivée : la lunette utilise la même sensibilité que la visée.',
        'Aus: Zielfernrohre nutzen dieselbe Empfindlichkeit wie beim Zielen.',
        'Disattivata: il mirino usa la stessa sensibilità della mira.',
        'Wyłączona: luneta używa tej samej czułości co celowanie.',
        'Выключено: прицел использует ту же чувствительность, что и прицеливание.',
        'オフ：スコープはエイム時と同じ感度を使います。'),
    'Sensibilidade com luneta': ('Scope sensitivity', 'Sensibilidad con mira telescópica', 'Sensibilité avec lunette',
                                 'Empfindlichkeit mit Zielfernrohr', 'Sensibilità con mirino', 'Czułość z lunetą',
                                 'Чувствительность с прицелом', 'スコープ時の感度'),
    'Inverter eixo vertical': ('Invert vertical axis', 'Invertir eje vertical', "Inverser l'axe vertical",
                               'Vertikale Achse umkehren', 'Inverti asse verticale', 'Odwróć oś pionową',
                               'Инвертировать вертикальную ось', '上下を反転'),
    'Inverter eixo horizontal': ('Invert horizontal axis', 'Invertir eje horizontal', "Inverser l'axe horizontal",
                                 'Horizontale Achse umkehren', 'Inverti asse orizzontale', 'Odwróć oś poziomą',
                                 'Инвертировать горизонтальную ось', '左右を反転'),
    'Direção antiga de pallets e lixeiras': (
        'Old pallet and dumpster steering', 'Dirección antigua de palés y contenedores',
        'Ancienne direction des palettes et bennes', 'Alte Steuerung für Paletten und Container',
        'Vecchio controllo di pallet e cassonetti', 'Stare sterowanie paletami i kontenerami',
        'Старое управление поддонами и мусорными баками', '旧式のパレット・ゴミ箱操作'),
    'Ligada: ao empurrar, o mouse vira o objeto e a câmera o segue (como antes). Desligada: a câmera fica livre e o objeto vira para onde ela olha, como no Part I.': (
        'On: while pushing, the mouse turns the object and the camera follows it (as before). Off: the camera '
        'stays free and the object turns where it looks, as in Part I.',
        'Activada: al empujar, el ratón gira el objeto y la cámara lo sigue (como antes). Desactivada: la cámara '
        'queda libre y el objeto gira hacia donde mira, como en Part I.',
        "Activée : en poussant, la souris tourne l'objet et la caméra le suit (comme avant). Désactivée : la "
        "caméra reste libre et l'objet tourne vers où elle regarde, comme dans Part I.",
        'An: Beim Schieben dreht die Maus das Objekt und die Kamera folgt ihm (wie bisher). Aus: Die Kamera '
        'bleibt frei und das Objekt dreht sich dorthin, wohin sie schaut, wie in Part I.',
        "Attivo: spingendo, il mouse gira l'oggetto e la telecamera lo segue (come prima). Disattivo: la "
        "telecamera resta libera e l'oggetto gira dove guarda, come in Part I.",
        'Włączone: podczas pchania mysz obraca obiekt, a kamera za nim podąża (jak dawniej). Wyłączone: kamera '
        'pozostaje swobodna, a obiekt obraca się tam, gdzie patrzy, jak w Part I.',
        'Вкл.: при толкании мышь поворачивает объект, а камера следует за ним (как раньше). Выкл.: камера '
        'свободна, а объект поворачивается туда, куда она смотрит, как в Part I.',
        'オン: 押している間、マウスで物を回し、カメラが追従します(従来どおり)。オフ: カメラは自由に動き、'
        'Part I のように物がカメラの向きへ回ります。'),
    'Espaço': ('Space', 'Espacio', 'Espace', 'Leertaste', 'Spazio', 'Spacja', 'Пробел', 'スペース'),
    'Ctrl esquerdo': ('Left Ctrl', 'Ctrl izquierdo', 'Ctrl gauche', 'Strg links', 'Ctrl sinistro', 'Lewy Ctrl',
                      'Левый Ctrl', '左Ctrl'),
    'Ctrl direito': ('Right Ctrl', 'Ctrl derecho', 'Ctrl droit', 'Strg rechts', 'Ctrl destro', 'Prawy Ctrl',
                     'Правый Ctrl', '右Ctrl'),
    'Shift esquerdo': ('Left Shift', 'Mayús izquierda', 'Maj gauche', 'Umschalt links', 'Maiusc sinistro',
                       'Lewy Shift', 'Левый Shift', '左Shift'),
    'Shift direito': ('Right Shift', 'Mayús derecha', 'Maj droite', 'Umschalt rechts', 'Maiusc destro', 'Prawy Shift',
                      'Правый Shift', '右Shift'),
    'Alt esquerdo': ('Left Alt', 'Alt izquierdo', 'Alt gauche', 'Alt links', 'Alt sinistro', 'Lewy Alt', 'Левый Alt',
                     '左Alt'),
    'Alt direito': ('Right Alt', 'Alt derecho', 'Alt droit', 'Alt rechts', 'Alt destro', 'Prawy Alt', 'Правый Alt',
                    '右Alt'),
    'Botão esquerdo do mouse': ('Left mouse button', 'Botón izquierdo del ratón', 'Bouton gauche de la souris',
                                'Linke Maustaste', 'Tasto sinistro del mouse', 'Lewy przycisk myszy',
                                'Левая кнопка мыши', 'マウス左ボタン'),
    'Botão direito do mouse': ('Right mouse button', 'Botón derecho del ratón', 'Bouton droit de la souris',
                               'Rechte Maustaste', 'Tasto destro del mouse', 'Prawy przycisk myszy',
                               'Правая кнопка мыши', 'マウス右ボタン'),
    'Botão do meio do mouse': ('Middle mouse button', 'Botón central del ratón', 'Bouton du milieu de la souris',
                               'Mittlere Maustaste', 'Tasto centrale del mouse', 'Środkowy przycisk myszy',
                               'Средняя кнопка мыши', 'マウス中ボタン'),
    'Botão lateral 1 do mouse': ('Mouse side button 1', 'Botón lateral 1 del ratón', 'Bouton latéral 1 de la souris',
                                 'Maus-Seitentaste 1', 'Tasto laterale 1 del mouse', 'Boczny przycisk myszy 1',
                                 'Боковая кнопка мыши 1', 'マウスサイドボタン1'),
    'Botão lateral 2 do mouse': ('Mouse side button 2', 'Botón lateral 2 del ratón', 'Bouton latéral 2 de la souris',
                                 'Maus-Seitentaste 2', 'Tasto laterale 2 del mouse', 'Boczny przycisk myszy 2',
                                 'Боковая кнопка мыши 2', 'マウスサイドボタン2'),
    'Roda do mouse para cima': ('Mouse wheel up', 'Rueda del ratón arriba', 'Molette vers le haut', 'Mausrad hoch',
                                'Rotella su', 'Kółko myszy w górę', 'Колесо мыши вверх', 'ホイール上'),
    'Roda do mouse para baixo': ('Mouse wheel down', 'Rueda del ratón abajo', 'Molette vers le bas', 'Mausrad runter',
                                 'Rotella giù', 'Kółko myszy w dół', 'Колесо мыши вниз', 'ホイール下'),
    'Controle': ('Controller', 'Mando', 'Manette', 'Controller', 'Controller', 'Pad', 'Геймпад', 'コントローラー'),
    'Mexa no controle ou aperte as teclas e os botões do mouse configurados: o desenho mostra cada comando.': (
        'Move the controller or press the bound keys and mouse buttons: the drawing shows each input.',
        'Mueve el mando o pulsa las teclas y botones del ratón asignados: el dibujo muestra cada entrada.',
        'Bougez la manette ou appuyez sur les touches et boutons de souris assignés : le dessin montre chaque commande.',
        'Bewege den Controller oder drücke die belegten Tasten und Maustasten: die Zeichnung zeigt jede Eingabe.',
        'Muovi il controller o premi i tasti e i pulsanti del mouse assegnati: il disegno mostra ogni comando.',
        'Porusz padem lub naciśnij przypisane klawisze i przyciski myszy: rysunek pokazuje każde wejście.',
        'Подвигайте геймпад или нажмите назначенные клавиши и кнопки мыши: рисунок показывает каждое нажатие.',
        'コントローラーを動かすか、割り当てたキーやマウスボタンを押すと、図に入力が表示されます。'),
    'Controle conectado: {}': ('Controller connected: {}', 'Mando conectado: {}', 'Manette connectée : {}',
                               'Controller verbunden: {}', 'Controller collegato: {}', 'Pad podłączony: {}',
                               'Геймпад подключён: {}', 'コントローラー接続中: {}'),
    'Nenhum controle conectado.': ('No controller connected.', 'Ningún mando conectado.', 'Aucune manette connectée.',
                                   'Kein Controller verbunden.', 'Nessun controller collegato.',
                                   'Brak podłączonego pada.', 'Геймпад не подключён.',
                                   'コントローラーが接続されていません。'),
    'Leitura do controle indisponível (SDL3.dll não encontrado).': (
        'Controller reading unavailable (SDL3.dll not found).',
        'Lectura del mando no disponible (no se encontró SDL3.dll).',
        'Lecture de la manette indisponible (SDL3.dll introuvable).',
        'Controller kann nicht gelesen werden (SDL3.dll nicht gefunden).',
        'Lettura del controller non disponibile (SDL3.dll non trovato).',
        'Odczyt pada niedostępny (nie znaleziono SDL3.dll).',
        'Чтение геймпада недоступно (SDL3.dll не найден).',
        'コントローラーを読み取れません (SDL3.dll が見つかりません)。'),
    'Leitura do controle indisponível (biblioteca SDL3 não encontrada).': (
        'Controller reading unavailable (the SDL3 library was not found).',
        'Lectura del mando no disponible (no se encontró la biblioteca SDL3).',
        'Lecture de la manette indisponible (bibliothèque SDL3 introuvable).',
        'Controller kann nicht gelesen werden (SDL3-Bibliothek nicht gefunden).',
        'Lettura del controller non disponibile (libreria SDL3 non trovata).',
        'Odczyt pada niedostępny (nie znaleziono biblioteki SDL3).',
        'Чтение геймпада недоступно (библиотека SDL3 не найдена).',
        'コントローラーを読み取れません (SDL3 ライブラリが見つかりません)。'),
    'Vibração do controle': ('Controller vibration', 'Vibración del mando', 'Vibration de la manette',
                             'Controller-Vibration', 'Vibrazione del controller', 'Wibracje pada',
                             'Вибрация геймпада', 'コントローラーの振動'),
    'Vibração': ('Vibration', 'Vibración', 'Vibration', 'Vibration', 'Vibrazione', 'Wibracje', 'Вибрация', '振動'),
    'Testar vibração': ('Test vibration', 'Probar vibración', 'Tester la vibration', 'Vibration testen',
                        'Prova vibrazione', 'Testuj wibracje', 'Проверить вибрацию', '振動をテスト'),
    'Mira': ('Aiming', 'Puntería', 'Visée', 'Zielen', 'Mira', 'Celowanie', 'Прицеливание', '照準'),
    'Assistência de mira': ('Aim assist', 'Asistencia de apuntado', 'Aide à la visée', 'Zielhilfe',
                            'Assistenza alla mira', 'Wspomaganie celowania', 'Помощь в прицеливании',
                            'エイムアシスト'),
    'Desligada: o jogo não ajuda a mira a seguir os inimigos. Vale na próxima vez que o jogo abrir.': (
        'Off: the game does not help the crosshair follow enemies. Applies the next time the game starts.',
        'Desactivada: el juego no ayuda a la mira a seguir a los enemigos. Se aplica la próxima vez que se abra '
        'el juego.',
        "Désactivée : le jeu n'aide pas le réticule à suivre les ennemis. S'applique au prochain lancement du jeu.",
        'Aus: Das Spiel hilft dem Fadenkreuz nicht, Gegnern zu folgen. Gilt ab dem nächsten Spielstart.',
        'Disattivata: il gioco non aiuta il mirino a seguire i nemici. Vale dal prossimo avvio del gioco.',
        'Wyłączone: gra nie pomaga celownikowi podążać za wrogami. Działa od następnego uruchomienia gry.',
        'Выкл.: игра не помогает прицелу следовать за врагами. Действует со следующего запуска игры.',
        'オフ: 照準が敵を追うのをゲームが補助しません。次回のゲーム起動時から有効です。'),
    'Lanterna': ('Flashlight', 'Linterna', 'Lampe torche', 'Taschenlampe', 'Torcia', 'Latarka', 'Фонарик',
                 '懐中電灯'),
    'Lanterna nunca falha': ('Flashlight never flickers', 'La linterna nunca falla', 'La lampe ne faiblit jamais',
                             'Taschenlampe flackert nie', 'La torcia non si guasta mai', 'Latarka nigdy nie migocze',
                             'Фонарик никогда не мигает', '懐中電灯がちらつかない'),
    'Ligada: a lanterna não pisca nem apaga, sem precisar agitar o controle. Vale na próxima vez que o jogo abrir.': (
        'On: the flashlight does not flicker or go out, with no need to shake the controller. Applies the next time '
        'the game starts.',
        'Activada: la linterna no parpadea ni se apaga, sin necesidad de agitar el mando. Se aplica la próxima vez '
        'que se abra el juego.',
        "Activée : la lampe ne clignote pas et ne s'éteint pas, sans secouer la manette. S'applique au prochain "
        "lancement du jeu.",
        'An: Die Taschenlampe flackert nicht und geht nicht aus, ohne den Controller zu schütteln. Gilt ab dem '
        'nächsten Spielstart.',
        'Attiva: la torcia non sfarfalla né si spegne, senza dover scuotere il controller. Vale dal prossimo avvio '
        'del gioco.',
        'Włączone: latarka nie migocze ani nie gaśnie, bez potrząsania padem. Działa od następnego uruchomienia gry.',
        'Вкл.: фонарик не мигает и не гаснет, трясти геймпад не нужно. Действует со следующего запуска игры.',
        'オン: コントローラーを振らなくても懐中電灯がちらついたり消えたりしません。次回のゲーム起動時から有効です。'),
    'Controle DirectInput': ('DirectInput controller', 'Mando DirectInput', 'Manette DirectInput',
                             'DirectInput-Controller', 'Controller DirectInput', 'Pad DirectInput',
                             'Геймпад DirectInput', 'DirectInput コントローラー'),
    'Só controles não reconhecidos': ('Unrecognized controllers only', 'Solo mandos no reconocidos',
                                      'Manettes non reconnues seulement', 'Nur nicht erkannte Controller',
                                      'Solo controller non riconosciuti', 'Tylko nierozpoznane pady',
                                      'Только нераспознанные', '認識されないコントローラーのみ'),
    'Todos os controles': ('All controllers', 'Todos los mandos', 'Toutes les manettes', 'Alle Controller',
                           'Tutti i controller', 'Wszystkie pady', 'Все геймпады', 'すべてのコントローラー'),
    'Desligado': ('Off', 'Desactivado', 'Désactivé', 'Aus', 'Disattivato', 'Wyłączone', 'Выкл.', 'オフ'),
    'Remapear…': ('Remap…', 'Reasignar…', 'Réassigner…', 'Neu belegen…', 'Rimappa…', 'Zmień przypisanie…',
                  'Переназначить…', '割り当て…'),
    'Para controles que o jogo não reconhece. "Todos os controles" usa este mapeamento também nos reconhecidos '
    '(sem vibração). Vale na próxima vez que o jogo abrir.': (
        'For controllers the game does not recognize. "All controllers" uses this mapping for recognized ones too '
        '(without vibration). Applies the next time the game starts.',
        'Para mandos que el juego no reconoce. "Todos los mandos" usa esta asignación también en los reconocidos '
        '(sin vibración). Se aplica la próxima vez que se abra el juego.',
        'Pour les manettes que le jeu ne reconnaît pas. « Toutes les manettes » utilise cette assignation aussi '
        "pour les autres (sans vibration). S'applique au prochain lancement du jeu.",
        'Für Controller, die das Spiel nicht erkennt. „Alle Controller“ nutzt diese Belegung auch für erkannte '
        '(ohne Vibration). Gilt ab dem nächsten Spielstart.',
        'Per i controller che il gioco non riconosce. "Tutti i controller" usa questa mappatura anche per quelli '
        'riconosciuti (senza vibrazione). Vale dal prossimo avvio del gioco.',
        'Dla padów, których gra nie rozpoznaje. „Wszystkie pady” używa tego przypisania także dla rozpoznanych '
        '(bez wibracji). Działa od następnego uruchomienia gry.',
        'Для геймпадов, которые игра не распознаёт. «Все геймпады» применяет эту раскладку и к распознанным '
        '(без вибрации). Действует со следующего запуска игры.',
        'ゲームが認識しないコントローラー用です。「すべてのコントローラー」は認識されるものにもこの割り当てを使います '
        '(振動なし)。次回のゲーム起動時から有効です。'),
    'Remapear controle DirectInput': ('Remap DirectInput controller', 'Reasignar mando DirectInput',
                                      'Réassigner la manette DirectInput', 'DirectInput-Controller neu belegen',
                                      'Rimappa controller DirectInput', 'Przypisz pad DirectInput',
                                      'Переназначить геймпад DirectInput', 'DirectInput コントローラーの割り当て'),
    'Clique numa caixa e aperte o botão do controle, ou mova o stick. Esc cancela, Delete limpa. O direcional do '
    'controle é sempre o direcional.': (
        "Click a box and press the controller's button, or move the stick. Esc cancels, Delete clears. The "
        "controller's d-pad is always the d-pad.",
        'Haz clic en una casilla y pulsa el botón del mando, o mueve el stick. Esc cancela, Supr borra. La cruceta '
        'del mando es siempre la cruceta.',
        'Cliquez sur une case et appuyez sur le bouton de la manette, ou bougez le stick. Échap annule, Suppr '
        'efface. La croix de la manette reste la croix.',
        'Klicke auf ein Feld und drücke die Taste am Controller oder bewege den Stick. Esc bricht ab, Entf löscht. '
        'Das Steuerkreuz bleibt das Steuerkreuz.',
        'Fai clic su una casella e premi il pulsante del controller, o muovi lo stick. Esc annulla, Canc cancella. '
        'La croce direzionale resta la croce.',
        'Kliknij pole i naciśnij przycisk pada albo porusz gałką. Esc anuluje, Delete czyści. Krzyżak pada zawsze '
        'jest krzyżakiem.',
        'Нажмите на поле и нажмите кнопку геймпада или сдвиньте стик. Esc — отмена, Delete — очистить. '
        'Крестовина геймпада всегда остаётся крестовиной.',
        '枠をクリックしてコントローラーのボタンを押すか、スティックを動かします。Escで取り消し、Deleteで消去。'
        '方向パッドは常に方向パッドです。'),
    'Aperte um botão…': ('Press a button…', 'Pulsa un botón…', 'Appuyez sur un bouton…', 'Taste drücken…',
                         'Premi un pulsante…', 'Naciśnij przycisk…', 'Нажмите кнопку…', 'ボタンを押して…'),
    'Mova o stick…': ('Move the stick…', 'Mueve el stick…', 'Bougez le stick…', 'Stick bewegen…',
                      'Muovi lo stick…', 'Porusz gałką…', 'Сдвиньте стик…', 'スティックを動かして…'),
    'Botão {}': ('Button {}', 'Botón {}', 'Bouton {}', 'Taste {}', 'Pulsante {}', 'Przycisk {}', 'Кнопка {}',
                 'ボタン {}'),
    'Eixo {}': ('Axis {}', 'Eje {}', 'Axe {}', 'Achse {}', 'Asse {}', 'Oś {}', 'Ось {}', '軸 {}'),
    'Sticks': ('Sticks', 'Sticks', 'Sticks', 'Sticks', 'Stick', 'Gałki', 'Стики', 'スティック'),
    'Direcional (hat)': ('D-pad (hat)', 'Cruceta (hat)', 'Croix (hat)', 'Steuerkreuz (Hat)', 'Croce (hat)',
                         'Krzyżak (hat)', 'Крестовина (hat)', '方向パッド (ハット)'),
    'Sensor de movimento funcionando: agitar o controle já conserta a lanterna no jogo, sem mapear nada (menos '
    'com "Todos os controles").': (
        'Motion sensor working: shaking the controller already fixes the flashlight in the game, with nothing to '
        'map (except with "All controllers").',
        'Sensor de movimiento funcionando: agitar el mando ya arregla la linterna en el juego, sin asignar nada '
        '(salvo con "Todos los mandos").',
        "Capteur de mouvement actif : secouer la manette répare déjà la lampe dans le jeu, sans rien assigner "
        "(sauf avec « Toutes les manettes »).",
        'Bewegungssensor aktiv: Schütteln repariert die Taschenlampe im Spiel schon, ohne Belegung (außer mit '
        '„Alle Controller“).',
        'Sensore di movimento attivo: scuotere il controller ripara già la torcia nel gioco, senza mappare nulla '
        '(tranne con "Tutti i controller").',
        'Czujnik ruchu działa: potrząśnięcie padem już naprawia latarkę w grze, bez przypisywania (poza '
        '„Wszystkie pady”).',
        'Датчик движения работает: встряхивание геймпада уже чинит фонарик в игре, ничего назначать не нужно '
        '(кроме режима «Все геймпады»).',
        'モーションセンサー動作中: コントローラーを振るだけでゲーム内の懐中電灯が直ります。割り当ては不要です '
        '(「すべてのコントローラー」以外)。'),
    'Aperte um botão ou mexa o eixo…': ('Press a button or move the axis…', 'Pulsa un botón o mueve el eje…',
                                        "Appuyez sur un bouton ou bougez l'axe…", 'Taste drücken oder Achse bewegen…',
                                        "Premi un pulsante o muovi l'asse…", 'Naciśnij przycisk lub porusz oś…',
                                        'Нажмите кнопку или сдвиньте ось…', 'ボタンを押すか軸を動かして…'),
    'Aperte um botão ou gatilho…': ('Press a button or trigger…', 'Pulsa un botón o gatillo…',
                                    'Appuyez sur un bouton ou une gâchette…', 'Taste oder Trigger drücken…',
                                    'Premi un pulsante o grilletto…', 'Naciśnij przycisk lub spust…',
                                    'Нажмите кнопку или курок…', 'ボタンかトリガーを押して…'),
    'Stick esquerdo, horizontal': ('Left stick, horizontal', 'Stick izquierdo, horizontal',
                                   'Stick gauche, horizontal', 'Linker Stick, horizontal',
                                   'Stick sinistro, orizzontale', 'Lewa gałka, poziomo', 'Левый стик, по горизонтали',
                                   '左スティック、横'),
    'Stick esquerdo, vertical': ('Left stick, vertical', 'Stick izquierdo, vertical', 'Stick gauche, vertical',
                                 'Linker Stick, vertikal', 'Stick sinistro, verticale', 'Lewa gałka, pionowo',
                                 'Левый стик, по вертикали', '左スティック、縦'),
    'Stick direito, horizontal': ('Right stick, horizontal', 'Stick derecho, horizontal', 'Stick droit, horizontal',
                                  'Rechter Stick, horizontal', 'Stick destro, orizzontale', 'Prawa gałka, poziomo',
                                  'Правый стик, по горизонтали', '右スティック、横'),
    'Stick direito, vertical': ('Right stick, vertical', 'Stick derecho, vertical', 'Stick droit, vertical',
                                'Rechter Stick, vertikal', 'Stick destro, verticale', 'Prawa gałka, pionowo',
                                'Правый стик, по вертикали', '右スティック、縦'),
    'Nenhum controle conectado.': ('No controller connected.', 'Ningún mando conectado.', 'Aucune manette connectée.',
                                   'Kein Controller verbunden.', 'Nessun controller collegato.',
                                   'Brak podłączonego pada.', 'Геймпад не подключён.',
                                   'コントローラーが接続されていません。'),
    'O jogo reconhece este controle: o mapeamento só vale para ele com "Todos os controles".': (
        'The game recognizes this controller: the mapping applies to it only with "All controllers".',
        'El juego reconoce este mando: la asignación solo se aplica con "Todos los mandos".',
        'Le jeu reconnaît cette manette : l\'assignation ne s\'applique qu\'avec « Toutes les manettes ».',
        'Das Spiel erkennt diesen Controller: Die Belegung gilt nur mit „Alle Controller“.',
        'Il gioco riconosce questo controller: la mappatura vale solo con "Tutti i controller".',
        'Gra rozpoznaje ten pad: przypisanie działa tylko z „Wszystkie pady”.',
        'Игра распознаёт этот геймпад: раскладка действует только с «Все геймпады».',
        'このコントローラーはゲームが認識します: 割り当ては「すべてのコントローラー」の時のみ有効です。'),
    'eixos': ('axes', 'ejes', 'axes', 'Achsen', 'assi', 'osie', 'осей', '軸'),
    'botões': ('buttons', 'botones', 'boutons', 'Tasten', 'pulsanti', 'przyciski', 'кнопок', 'ボタン'),
    'Apertados agora: {}': ('Pressed now: {}', 'Pulsados ahora: {}', 'Appuyés : {}', 'Gerade gedrückt: {}',
                            'Premuti ora: {}', 'Wciśnięte teraz: {}', 'Нажаты сейчас: {}', '押されているボタン: {}'),
    'Ícones dos botões': ('Button icons', 'Iconos de los botones', 'Icônes des boutons', 'Tastensymbole',
                          'Icone dei pulsanti', 'Ikony przycisków', 'Значки кнопок', 'ボタンアイコン'),
    'Automático': ('Automatic', 'Automático', 'Automatique', 'Automatisch', 'Automatico', 'Automatycznie',
                   'Автоматически', '自動'),
    'Do controle conectado': ('Connected controller', 'Del mando conectado', 'De la manette connectée',
                              'Vom verbundenen Controller', 'Del controller collegato', 'Podłączonego pada',
                              'Подключённого геймпада', '接続中のコントローラー'),
    'Automático troca entre teclado e controle conforme o que você usa. "Do controle conectado" segue o tipo '
    'do controle (letras da Nintendo, por exemplo). Vale na próxima vez que o jogo abrir.': (
        'Automatic switches between keyboard and controller as you play. "Connected controller" follows the '
        "controller's type (Nintendo letters, for example). Applies the next time the game starts.",
        'Automático cambia entre teclado y mando según lo que uses. "Del mando conectado" sigue el tipo de mando '
        '(letras de Nintendo, por ejemplo). Se aplica la próxima vez que se abra el juego.',
        'Automatique passe du clavier à la manette selon ce que vous utilisez. « De la manette connectée » suit '
        'le type de manette (lettres Nintendo, par exemple). S’applique au prochain lancement du jeu.',
        'Automatisch wechselt je nach Eingabe zwischen Tastatur und Controller. „Vom verbundenen Controller“ '
        'folgt dessen Typ (z. B. Nintendo-Buchstaben). Gilt ab dem nächsten Spielstart.',
        'Automatico passa da tastiera a controller in base a ciò che usi. "Del controller collegato" segue il '
        'tipo di controller (lettere Nintendo, per esempio). Vale dal prossimo avvio del gioco.',
        'Automatycznie przełącza między klawiaturą a padem zależnie od tego, czego używasz. „Podłączonego pada” '
        'zależy od typu pada (np. litery Nintendo). Działa od następnego uruchomienia gry.',
        'Автоматически переключается между клавиатурой и геймпадом по тому, что вы используете. «Подключённого '
        'геймпада» следует его типу (например, буквы Nintendo). Применяется при следующем запуске игры.',
        '自動は使っている入力に合わせてキーボードとコントローラーを切り替えます。「接続中のコントローラー」は'
        'コントローラーの種類に従います (例: Nintendo の文字)。次回のゲーム起動時から有効です。'),
}

# The art is the player's own dump's (sce_sys), read at run time: no game file in the repository.
ART = ["sce_sys/pic1.png", "sce_sys/pic0.png"]
# Folders the player can change; empty is the default. {key: (text key, default)}.
FOLDERS = {
    "game": ("game_folder", GAME),
    "update": ("update_folder", GAME.with_name(GAME.name + "-patch")),
    "saves": ("saves_folder", USER),
    "cache": ("cache_folder", USER / "cache"),
}
# The update is the one next to the game folder (tools/probe_tlou.py find_update).
UI_LANGUAGES = {"pt": "Português", "en": "English", "es": "Español", "fr": "Français", "de": "Deutsch",
                "it": "Italiano", "pl": "Polski", "ru": "Русский", "ja": "日本語"}
KEYS = ("subtitle video game language ui_language display resolution fps upscaler quality vsync show_fps "
        "motion_blur job_sleep profile play running starting ready debug log no_game no_exe borderless fullscreen "
        "windowed off q_native q_quality q_balanced q_performance q_ultra warn tab_live tab_startup note_live "
        "note_startup reset folders game_folder saves_folder cache_folder browse default_folder folders_note "
        "no_eboot background_shaders controls pro_shadows").split()
TEXT_TABLE = {
    "pt": ["Port para PC", "Vídeo", "Jogo", "Idioma", "Idioma do launcher", "Modo de tela", "Resolução",
           "Limite de FPS", "Upscaler", "Qualidade do upscaler", "VSync", "Mostrar FPS no jogo", "Motion blur",
           "Reduzir uso de CPU ocioso", "Gravar perfil de desempenho (cerca de 10% menos FPS)", "JOGAR", "EM EXECUÇÃO",
           "INICIANDO...", "Pronto", "Debug", "Abrir log", "Jogo não encontrado em {}",
           "Executável não encontrado: rode gow3_pc/build.sh", "Sem borda", "Tela cheia", "Janela", "Desligado", "Nativo",
           "Qualidade", "Equilibrado", "Desempenho", "Ultra desempenho",
           "Para diagnóstico. Algumas opções podem travar o jogo ou causar bugs gráficos.", "Ao vivo", "Ao iniciar",
           "Valem na hora, com o jogo aberto, e duram só esta execução.", "Valem a partir da próxima vez que o jogo abrir.",
           "Restaurar padrão",
           "Pastas",
           "Arquivos do jogo",
           "Saves",
           "Cache de shaders",
           "Procurar",
           "Padrão",
           "A atualização é procurada ao lado da pasta do jogo, com '-patch' no nome. Mudar a pasta de saves ou de cache não move os arquivos: o jogo começa sem saves, ou recompila os shaders.",
           "Esta pasta não tem eboot.bin",
           "Compilar shaders em segundo plano", "Controles", "Sombras do PS4 Pro (maior resolução)"],
    "en": ["PC port", "Video", "Game", "Language", "Launcher language", "Display mode", "Resolution",
           "FPS limit", "Upscaler", "Upscaler quality", "VSync", "Show FPS in game", "Motion blur",
           "Reduce idle CPU use", "Record a performance profile (about 10% fewer FPS)", "PLAY", "RUNNING", "STARTING...",
           "Ready", "Debug", "Open log", "Game not found in {}", "Executable not found: run gow3_pc/build.sh", "Borderless",
           "Fullscreen", "Windowed", "Off", "Native", "Quality", "Balanced", "Performance", "Ultra performance",
           "For diagnostics. Some options may hang the game or cause graphics bugs.", "Live", "At start",
           "Apply at once, with the game open, for this run only.", "Apply the next time the game opens.",
           "Restore defaults",
           "Folders",
           "Game files",
           "Saves",
           "Shader cache",
           "Browse",
           "Default",
           "The update is looked for beside the game folder, with '-patch' in its name. Changing the saves or cache folder does not move the files: the game starts with no saves, or compiles its shaders again.",
           "This folder has no eboot.bin",
           "Compile shaders in the background", "Controls", "PS4 Pro shadows (higher resolution)"],
    "es": ["Port para PC", "Vídeo", "Juego", "Idioma", "Idioma del launcher", "Modo de pantalla",
           "Resolución", "Límite de FPS", "Upscaler", "Calidad del upscaler", "VSync", "Mostrar FPS en el juego",
           "Desenfoque de movimiento", "Reducir el uso de CPU inactiva",
           "Grabar perfil de rendimiento (cerca de 10% menos FPS)", "JUGAR", "EN EJECUCIÓN", "INICIANDO...", "Listo", "Debug",
           "Abrir registro", "Juego no encontrado en {}", "Ejecutable no encontrado: ejecuta gow3_pc/build.sh", "Sin bordes",
           "Pantalla completa", "Ventana", "Desactivado", "Nativo", "Calidad", "Equilibrado", "Rendimiento",
           "Ultra rendimiento", "Para diagnóstico. Algunas opciones pueden bloquear el juego o causar errores gráficos.",
           "En vivo", "Al iniciar", "Se aplican al momento, con el juego abierto, solo en esta ejecución.",
           "Se aplican la próxima vez que se abra el juego.", "Restaurar valores",
           "Carpetas",
           "Archivos del juego",
           "Partidas guardadas",
           "Caché de shaders",
           "Examinar",
           "Predeterminada",
           "La actualización se busca junto a la carpeta del juego, con '-patch' en el nombre. Cambiar la carpeta de partidas o de caché no mueve los archivos: el juego empieza sin partidas o vuelve a compilar los shaders.",
           "Esta carpeta no tiene eboot.bin",
           "Compilar shaders en segundo plano", "Controles", "Sombras de PS4 Pro (mayor resolución)"],
    "fr": ["Portage PC", "Vidéo", "Jeu", "Langue", "Langue du launcher", "Mode d'affichage", "Résolution",
           "Limite d'IPS", "Upscaler", "Qualité de l'upscaler", "VSync", "Afficher les IPS en jeu", "Flou de mouvement",
           "Réduire l'usage du CPU au repos", "Enregistrer un profil de performance (environ 10 % d'IPS en moins)", "JOUER",
           "EN COURS", "DÉMARRAGE...", "Prêt", "Debug", "Ouvrir le journal", "Jeu introuvable dans {}",
           "Exécutable introuvable : lancez gow3_pc/build.sh", "Sans bordure", "Plein écran", "Fenêtré", "Désactivé", "Natif",
           "Qualité", "Équilibré", "Performance", "Ultra performance",
           "Pour le diagnostic. Certaines options peuvent bloquer le jeu ou causer des bugs graphiques.", "En direct",
           "Au démarrage", "S'appliquent tout de suite, jeu ouvert, pour cette session seulement.",
           "S'appliquent à la prochaine ouverture du jeu.", "Rétablir les valeurs",
           "Dossiers",
           "Fichiers du jeu",
           "Sauvegardes",
           "Cache des shaders",
           "Parcourir",
           "Par défaut",
           "La mise à jour est cherchée à côté du dossier du jeu, avec '-patch' dans son nom. Changer le dossier des sauvegardes ou du cache ne déplace pas les fichiers : le jeu démarre sans sauvegardes ou recompile ses shaders.",
           "Ce dossier ne contient pas eboot.bin",
           "Compiler les shaders en arrière-plan", "Commandes", "Ombres de la PS4 Pro (meilleure résolution)"],
    "de": ["PC-Port", "Video", "Spiel", "Sprache", "Launcher-Sprache", "Anzeigemodus", "Auflösung", "FPS-Limit",
           "Upscaler", "Upscaler-Qualität", "VSync", "FPS im Spiel anzeigen", "Bewegungsunschärfe",
           "CPU-Last im Leerlauf senken", "Leistungsprofil aufzeichnen (etwa 10 % weniger FPS)", "SPIELEN", "LÄUFT",
           "STARTET...", "Bereit", "Debug", "Log öffnen", "Spiel nicht gefunden in {}",
           "Programmdatei nicht gefunden: gow3_pc/build.sh ausführen", "Randlos", "Vollbild", "Fenster", "Aus", "Nativ",
           "Qualität", "Ausgewogen", "Leistung", "Ultra-Leistung",
           "Zur Diagnose. Manche Optionen können das Spiel einfrieren oder Grafikfehler verursachen.", "Live", "Beim Start",
           "Gelten sofort bei laufendem Spiel, nur für diesen Start.", "Gelten beim nächsten Spielstart.",
           "Standard wiederherstellen",
           "Ordner",
           "Spieldateien",
           "Spielstände",
           "Shader-Cache",
           "Durchsuchen",
           "Standard",
           "Das Update wird neben dem Spielordner gesucht, mit '-patch' im Namen. Ein anderer Ordner für Spielstände oder Cache verschiebt die Dateien nicht: Das Spiel startet ohne Spielstände oder kompiliert die Shader neu.",
           "Dieser Ordner enthält keine eboot.bin",
           "Shader im Hintergrund kompilieren", "Steuerung", "PS4-Pro-Schatten (höhere Auflösung)"],
    "it": ["Port per PC", "Video", "Gioco", "Lingua", "Lingua del launcher", "Modalità schermo",
           "Risoluzione", "Limite FPS", "Upscaler", "Qualità dell'upscaler", "VSync", "Mostra FPS in gioco",
           "Sfocatura di movimento", "Riduci l'uso della CPU inattiva",
           "Registra profilo prestazioni (circa 10% di FPS in meno)", "GIOCA", "IN ESECUZIONE", "AVVIO...", "Pronto", "Debug",
           "Apri log", "Gioco non trovato in {}", "Eseguibile non trovato: esegui gow3_pc/build.sh", "Senza bordi",
           "Schermo intero", "Finestra", "Disattivato", "Nativo", "Qualità", "Bilanciato", "Prestazioni", "Ultra prestazioni",
           "Per la diagnostica. Alcune opzioni possono bloccare il gioco o causare errori grafici.", "Dal vivo", "All'avvio",
           "Valgono subito, a gioco aperto, solo per questa esecuzione.", "Valgono al prossimo avvio del gioco.",
           "Ripristina predefiniti",
           "Cartelle",
           "File del gioco",
           "Salvataggi",
           "Cache degli shader",
           "Sfoglia",
           "Predefinita",
           "L'aggiornamento viene cercato accanto alla cartella del gioco, con '-patch' nel nome. Cambiare la cartella dei salvataggi o della cache non sposta i file: il gioco parte senza salvataggi o ricompila gli shader.",
           "Questa cartella non contiene eboot.bin",
           "Compila gli shader in background", "Comandi", "Ombre di PS4 Pro (risoluzione più alta)"],
    "pl": ["Port na PC", "Obraz", "Gra", "Język", "Język launchera", "Tryb ekranu", "Rozdzielczość", "Limit FPS",
           "Upscaler", "Jakość upscalera", "VSync", "Pokazuj FPS w grze", "Rozmycie ruchu", "Mniejsze użycie CPU w bezczynności",
           "Nagrywaj profil wydajności (około 10% mniej FPS)", "GRAJ", "URUCHOMIONO", "URUCHAMIANIE...", "Gotowe", "Debug",
           "Otwórz log", "Nie znaleziono gry w {}", "Nie znaleziono pliku wykonywalnego: uruchom gow3_pc/build.sh",
           "Bez ramek", "Pełny ekran", "Okno", "Wyłączone", "Natywna", "Jakość", "Zrównoważona", "Wydajność", "Ultra wydajność",
           "Do diagnostyki. Niektóre opcje mogą zawiesić grę lub powodować błędy grafiki.", "Na żywo", "Przy starcie",
           "Działają od razu, przy otwartej grze, tylko w tym uruchomieniu.", "Działają od następnego uruchomienia gry.",
           "Przywróć domyślne",
           "Foldery",
           "Pliki gry",
           "Zapisy",
           "Pamięć podręczna shaderów",
           "Przeglądaj",
           "Domyślny",
           "Aktualizacja jest szukana obok folderu gry, z '-patch' w nazwie. Zmiana folderu zapisów lub pamięci podręcznej nie przenosi plików: gra zacznie bez zapisów albo ponownie skompiluje shadery.",
           "Ten folder nie zawiera eboot.bin",
           "Kompiluj shadery w tle", "Sterowanie", "Cienie z PS4 Pro (wyższa rozdzielczość)"],
    "ru": ["Порт для ПК", "Видео", "Игра", "Язык", "Язык лаунчера", "Режим экрана", "Разрешение", "Лимит FPS",
           "Апскейлер", "Качество апскейлера", "VSync", "Показывать FPS в игре", "Размытие в движении",
           "Снизить нагрузку на ЦП в простое", "Записывать профиль производительности (примерно на 10% меньше FPS)", "ИГРАТЬ",
           "ЗАПУЩЕНО", "ЗАПУСК...", "Готово", "Отладка", "Открыть журнал", "Игра не найдена в {}",
           "Исполняемый файл не найден: запустите gow3_pc/build.sh", "Без рамки", "Полный экран", "В окне", "Выключено",
           "Родное", "Качество", "Баланс", "Производительность", "Ультрапроизводительность",
           "Для диагностики. Некоторые параметры могут привести к зависанию или графическим ошибкам.", "На лету", "При запуске",
           "Применяются сразу, при открытой игре, только на этот запуск.", "Применяются при следующем запуске игры.",
           "Восстановить значения",
           "Папки",
           "Файлы игры",
           "Сохранения",
           "Кэш шейдеров",
           "Обзор",
           "По умолчанию",
           "Обновление ищется рядом с папкой игры, с '-patch' в имени. Смена папки сохранений или кэша не переносит файлы: игра начнётся без сохранений или заново скомпилирует шейдеры.",
           "В этой папке нет eboot.bin",
           "Компилировать шейдеры в фоне", "Управление", "Тени PS4 Pro (более высокое разрешение)"],
    "ja": ["PC移植版", "映像", "ゲーム", "言語", "ランチャーの言語", "表示モード", "解像度", "FPS上限", "アップスケーラー",
           "アップスケーラーの品質", "VSync", "ゲーム内にFPSを表示", "モーションブラー", "待機時のCPU使用を減らす",
           "パフォーマンスプロファイルを記録(FPSが約10%低下)", "プレイ", "実行中", "起動中...", "準備完了", "デバッグ", "ログを開く",
           "ゲームが見つかりません: {}", "実行ファイルが見つかりません: gow3_pc/build.sh を実行してください", "ボーダーレス", "フルスクリーン",
           "ウィンドウ", "オフ", "ネイティブ", "品質", "バランス", "パフォーマンス", "ウルトラパフォーマンス",
           "診断用です。一部のオプションはゲームの停止や表示の不具合を起こす場合があります。", "ライブ", "起動時",
           "ゲーム実行中にすぐ反映され、今回の実行のみ有効です。", "次回ゲームを開いたときに反映されます。", "初期設定に戻す",
           "フォルダー",
           "ゲームファイル",
           "セーブデータ",
           "シェーダーキャッシュ",
           "参照",
           "既定",
           "アップデートはゲームフォルダーの隣にある名前に「-patch」が付いたフォルダーから探します。セーブやキャッシュのフォルダーを変更してもファイルは移動しません。セーブなしで始まるか、シェーダーが再コンパイルされます。",
           "このフォルダーには eboot.bin がありません",
           "シェーダーをバックグラウンドでコンパイル", "操作設定", "PS4 Proの影(高解像度)"],
}
TEXTS = {code: dict(zip(KEYS, values)) for code, values in TEXT_TABLE.items()}
# The shader cache's "Clear" button (Folders window).
CLEAR_KEYS = "clear_cache clear_confirm clear_done clear_empty clear_running clear_failed".split()
CLEAR_TABLE = {
    "pt": ["Limpar", "Mover o cache de shaders para a Lixeira? O jogo compila os shaders de novo e terá pausas curtas até terminar.",
           "Cache movido para a Lixeira.", "O cache já está vazio.", "Feche o jogo antes de limpar o cache.",
           "Não foi possível mover o cache para a Lixeira."],
    "en": ["Clear", "Move the shader cache to the Recycle Bin? The game compiles its shaders again, with short pauses until it is done.",
           "Cache moved to the Recycle Bin.", "The cache is already empty.", "Close the game before clearing the cache.",
           "The cache could not be moved to the Recycle Bin."],
    "es": ["Borrar", "¿Mover la caché de shaders a la Papelera? El juego vuelve a compilar los shaders, con pausas cortas hasta terminar.",
           "Caché movida a la Papelera.", "La caché ya está vacía.", "Cierra el juego antes de borrar la caché.",
           "No se pudo mover la caché a la Papelera."],
    "fr": ["Vider", "Mettre le cache des shaders à la Corbeille ? Le jeu recompile ses shaders, avec de courtes pauses jusqu'à la fin.",
           "Cache mis à la Corbeille.", "Le cache est déjà vide.", "Fermez le jeu avant de vider le cache.",
           "Le cache n'a pas pu être mis à la Corbeille."],
    "de": ["Leeren", "Den Shader-Cache in den Papierkorb verschieben? Das Spiel kompiliert die Shader neu, mit kurzen Pausen bis es fertig ist.",
           "Cache in den Papierkorb verschoben.", "Der Cache ist bereits leer.", "Schließe das Spiel, bevor du den Cache leerst.",
           "Der Cache konnte nicht in den Papierkorb verschoben werden."],
    "it": ["Svuota", "Spostare la cache degli shader nel Cestino? Il gioco ricompila gli shader, con brevi pause finché non ha finito.",
           "Cache spostata nel Cestino.", "La cache è già vuota.", "Chiudi il gioco prima di svuotare la cache.",
           "Impossibile spostare la cache nel Cestino."],
    "pl": ["Wyczyść", "Przenieść pamięć podręczną shaderów do Kosza? Gra skompiluje shadery od nowa, z krótkimi przerwami do końca.",
           "Pamięć podręczna przeniesiona do Kosza.", "Pamięć podręczna jest już pusta.", "Zamknij grę przed czyszczeniem pamięci podręcznej.",
           "Nie udało się przenieść pamięci podręcznej do Kosza."],
    "ru": ["Очистить", "Переместить кэш шейдеров в Корзину? Игра заново скомпилирует шейдеры, с короткими паузами, пока не закончит.",
           "Кэш перемещён в Корзину.", "Кэш уже пуст.", "Закройте игру перед очисткой кэша.",
           "Не удалось переместить кэш в Корзину."],
    "ja": ["消去", "シェーダーキャッシュをごみ箱に移動しますか?ゲームはシェーダーを再コンパイルし、終わるまで短い停止が起きます。",
           "キャッシュをごみ箱に移動しました。", "キャッシュはすでに空です。", "キャッシュを消去する前にゲームを閉じてください。",
           "キャッシュをごみ箱に移動できませんでした。"],
}
for _code, _values in CLEAR_TABLE.items():
    TEXTS[_code].update(zip(CLEAR_KEYS, _values))
PRECOMPILE_KEYS = "precompile_cache precompile_working precompile_done precompile_running precompile_failed".split()
PRECOMPILE_TABLE = {
    "pt": ["Pré-compilar", "Pré-compilando shaders e pipelines...",
           "Pronto: {pipelines} pipelines, {packed} em pacote ({secs:.1f}s).",
           "Feche o jogo antes de pré-compilar o cache.",
           "Falha ao pré-compilar o cache de shaders."],
    "en": ["Precompile", "Precompiling shaders and pipelines...",
           "Ready: {pipelines} pipelines, {packed} packed ({secs:.1f}s).",
           "Close the game before precompiling the cache.",
           "Could not precompile the shader cache."],
    "es": ["Precompilar", "Precompilando shaders y pipelines...",
           "Listo: {pipelines} pipelines, {packed} en paquete ({secs:.1f}s).",
           "Cierra el juego antes de precompilar la caché.",
           "No se pudo precompilar la caché de shaders."],
    "fr": ["Précompiler", "Précompilation des shaders et pipelines...",
           "Prêt : {pipelines} pipelines, {packed} empaquetés ({secs:.1f}s).",
           "Fermez le jeu avant de précompiler le cache.",
           "Impossible de précompiler le cache de shaders."],
    "de": ["Vorkompilieren", "Shader und Pipelines werden vorkompiliert...",
           "Fertig: {pipelines} Pipelines, {packed} gepackt ({secs:.1f}s).",
           "Schließe das Spiel vor dem Vorkompilieren des Caches.",
           "Shader-Cache konnte nicht vorkompiliert werden."],
    "it": ["Precompila", "Precompilazione di shader e pipeline...",
           "Pronto: {pipelines} pipeline, {packed} impacchettati ({secs:.1f}s).",
           "Chiudi il gioco prima di precompilare la cache.",
           "Impossibile precompilare la cache degli shader."],
    "pl": ["Prekompiluj", "Prekompilacja shaderów i potoków...",
           "Gotowe: {pipelines} potoków, {packed} spakowanych ({secs:.1f}s).",
           "Zamknij grę przed prekompilacją pamięci podręcznej.",
           "Nie udało się prekompilować pamięci podręcznej shaderów."],
    "ru": ["Скомпилировать", "Предкомпиляция шейдеров и конвейеров...",
           "Готово: {pipelines} конвейеров, {packed} в пакете ({secs:.1f}с).",
           "Закройте игру перед предкомпиляцией кэша.",
           "Не удалось предкомпилировать кэш шейдеров."],
    "ja": ["事前コンパイル", "シェーダーとパイプラインを事前コンパイル中...",
           "完了: {pipelines} パイプライン, {packed} パック済み ({secs:.1f}秒)。",
           "事前コンパイルの前にゲームを終了してください。",
           "シェーダーキャッシュの事前コンパイルに失敗しました。"],
}
for _code, _values in PRECOMPILE_TABLE.items():
    TEXTS[_code].update(zip(PRECOMPILE_KEYS, _values))
# The ambient shadows' size (Video section; tools/probe_tlou.py AMBIENT_SHADOWS_HALF, #66).
AMBIENT_TEXT = {
    "pt": "Sombras de contato em meia resolução (menos contorno)",
    "en": "Contact shadows at half resolution (less outline)",
    "es": "Sombras de contacto a media resolución (menos contorno)",
    "fr": "Ombres de contact en demi-résolution (moins de contour)",
    "de": "Kontaktschatten in halber Auflösung (weniger Umriss)",
    "it": "Ombre di contatto a metà risoluzione (meno contorno)",
    "pl": "Cienie kontaktowe w połowie rozdzielczości (mniej obwódek)",
    "ru": "Контактные тени в половинном разрешении (меньше ореола)",
    "ja": "接地影を半分の解像度で描画（輪郭を軽減）",
}
for _code, _value in AMBIENT_TEXT.items():
    TEXTS[_code]["ambient_half"] = _value
# The quarter-size depth those shadows are blended with: the pixel they were computed at instead of
# the farthest of each 4x4 block (GOW3_QUARTER_DEPTH, quarter_depth_pass.cpp, #5/#66).
DEPTH_TEXT = {
    "pt": "Alinhar sombras de contato com a borda dos objetos",
    "en": "Align contact shadows with object edges",
    "es": "Alinear sombras de contacto con el borde de los objetos",
    "fr": "Aligner les ombres de contact sur le bord des objets",
    "de": "Kontaktschatten an Objektkanten ausrichten",
    "it": "Allinea le ombre di contatto ai bordi degli oggetti",
    "pl": "Wyrównaj cienie kontaktowe z krawędziami obiektów",
    "ru": "Выравнивать контактные тени по краям объектов",
    "ja": "接地影を物体の輪郭に合わせる",
}
for _code, _value in DEPTH_TEXT.items():
    TEXTS[_code]["quarter_depth"] = _value
# The sun's, moon's and spotlights' volumetric light from camera rays (GOW3_VOLUMETRIC_RAYS,
# renderer_vulkan/vk_volumetric_light.h, #55).
VOLUMETRIC_TEXT = {
    "pt": "Feixes de luz sem degraus (luz volumétrica por raios)",
    "en": "Light beams without steps (ray-traced volumetric light)",
    "es": "Haces de luz sin escalones (luz volumétrica por rayos)",
    "fr": "Rayons de lumière sans paliers (lumière volumétrique par rayons)",
    "de": "Lichtstrahlen ohne Stufen (volumetrisches Licht per Strahlen)",
    "it": "Fasci di luce senza gradini (luce volumetrica a raggi)",
    "pl": "Snopy światła bez schodków (światło wolumetryczne z promieni)",
    "ru": "Лучи света без ступенек (объёмный свет по лучам)",
    "ja": "段差のない光の筋（レイによるボリュームライト）",
}
for _code, _value in VOLUMETRIC_TEXT.items():
    TEXTS[_code]["volumetric_rays"] = _value
# PR #245: shadows from fire, lanterns and workbench lamps (gow3.ini fire_shadows, also in the
# game's PC SETTINGS; src/probe.c submit_fire_point_light).
EXTRA_SHADOWS_TEXT = {
    "pt": "Sombras extras do fogo e dos lampiões",
    "en": "Extra shadows from fire and lanterns",
    "es": "Sombras extra del fuego y los faroles",
    "fr": "Ombres supplémentaires du feu et des lanternes",
    "de": "Zusätzliche Schatten von Feuer und Laternen",
    "it": "Ombre extra da fuoco e lanterne",
    "pl": "Dodatkowe cienie od ognia i lampionów",
    "ru": "Доп. тени от огня и фонарей",
    "ja": "火とランタンによる追加の影",
}
for _code, _value in EXTRA_SHADOWS_TEXT.items():
    TEXTS[_code]["extra_shadows"] = _value
# Video memory (LOW_VRAM): the label and its three choices.
VRAM_TEXT = {
    "pt": ("Memória de vídeo", "Automático", "2-3 GB (modo econômico)", "4 GB ou mais"),
    "en": ("Video memory", "Automatic", "2-3 GB (saving mode)", "4 GB or more"),
    "es": ("Memoria de vídeo", "Automático", "2-3 GB (modo de ahorro)", "4 GB o más"),
    "fr": ("Mémoire vidéo", "Automatique", "2-3 Go (mode économe)", "4 Go ou plus"),
    "de": ("Videospeicher", "Automatisch", "2-3 GB (Sparmodus)", "4 GB oder mehr"),
    "it": ("Memoria video", "Automatico", "2-3 GB (modalità risparmio)", "4 GB o più"),
    "pl": ("Pamięć wideo", "Automatycznie", "2-3 GB (tryb oszczędny)", "4 GB lub więcej"),
    "ru": ("Видеопамять", "Автоматически", "2-3 ГБ (экономный режим)", "4 ГБ или больше"),
    "ja": ("ビデオメモリ", "自動", "2〜3 GB（節約モード）", "4 GB以上"),
}
for _code, (_label, _auto, _low, _normal) in VRAM_TEXT.items():
    TEXTS[_code].update({"vram": _label, "vram_auto": _auto, "vram_low": _low, "vram_normal": _normal})
# Anisotropic filtering (gow3.ini anisotropic_filter, also in the game's PC SETTINGS): the label and
# its Off choice (the game's own filtering); the levels are 2x-16x in every language.
ANISO_TEXT = {
    "pt": ("Filtragem anisotrópica", "Padrão do jogo"),
    "en": ("Anisotropic filtering", "Off (the game's own)"),
    "es": ("Filtrado anisotrópico", "Desactivado (del juego)"),
    "fr": ("Filtrage anisotrope", "Désactivé (celui du jeu)"),
    "de": ("Anisotrope Filterung", "Aus (Spielstandard)"),
    "it": ("Filtraggio anisotropico", "Disattivato (del gioco)"),
    "pl": ("Filtrowanie anizotropowe", "Wyłączone (gry)"),
    "ru": ("Анизотропная фильтрация", "Выкл. (как в игре)"),
    "ja": ("異方性フィルタリング", "オフ（ゲーム標準）"),
}
for _code, (_label, _off) in ANISO_TEXT.items():
    TEXTS[_code].update({"aniso": _label, "aniso_off": _off})
ANISO_LEVELS = ("2", "4", "8", "16")
# VSync (28 Nov 2026): the Vulkan present mode, one list entry each (gow3_graphics.h VsyncOnMode,
# VsyncOffMode; vk_swapchain.cpp FindPresentMode). {entry: (vsync, ini key of that state's mode,
# mode)}; a mode the GPU lacks falls back to Mailbox (off) or FIFO (on).
VSYNC_MODES = {
    "vs_immediate": (0, "vsync_off_mode", "immediate"),
    "vs_mailbox": (0, "vsync_off_mode", "mailbox"),
    "vs_fifo": (1, "vsync_on_mode", "fifo"),
    "vs_relaxed": (1, "vsync_on_mode", "relaxed"),
    "vs_latest": (1, "vsync_on_mode", "latest_ready"),
}
# The entries' names and the (i) text, in VSYNC_MODES order.
VSYNC_TEXT = {
    "pt": (("Desligado (Immediate)", "Sem cortes (Mailbox)", "Ligado (FIFO)", "Adaptativo (FIFO Relaxed)",
            "Mais recente (FIFO Latest Ready)"),
           "Como cada quadro vai para a tela. Desligado (Immediate): na hora, com cortes na imagem (tearing), o menor atraso. "
           "Sem cortes (Mailbox): o quadro mais novo em cada atualização do monitor, sem tearing e sem esperar o monitor. "
           "Ligado (FIFO): uma fila, sem tearing; abaixo da taxa do monitor os quadros alternam entre 1 e 2 atualizações (engasgos). "
           "Adaptativo (FIFO Relaxed): como Ligado, mas um quadro atrasado aparece na hora com um corte em vez de esperar mais uma atualização. "
           "Mais recente (FIFO Latest Ready): como Ligado, mostrando sempre o quadro pronto mais novo."),
    "en": (("Off (Immediate)", "No tearing (Mailbox)", "On (FIFO)", "Adaptive (FIFO Relaxed)",
            "Newest (FIFO Latest Ready)"),
           "How each frame reaches the screen. Off (Immediate): at once, with tearing, the least delay. "
           "No tearing (Mailbox): the newest frame at each monitor refresh, no tearing and no waiting for the monitor. "
           "On (FIFO): a queue, no tearing; below the monitor's rate frames alternate between 1 and 2 refreshes (stutter). "
           "Adaptive (FIFO Relaxed): like On, but a late frame is shown at once with a tear instead of waiting one more refresh. "
           "Newest (FIFO Latest Ready): like On, always showing the newest finished frame."),
    "es": (("Desactivado (Immediate)", "Sin cortes (Mailbox)", "Activado (FIFO)", "Adaptativo (FIFO Relaxed)",
            "Más reciente (FIFO Latest Ready)"),
           "Cómo llega cada fotograma a la pantalla. Desactivado (Immediate): al instante, con cortes en la imagen (tearing), el menor retraso. "
           "Sin cortes (Mailbox): el fotograma más nuevo en cada refresco del monitor, sin tearing y sin esperar al monitor. "
           "Activado (FIFO): una cola, sin tearing; por debajo de la frecuencia del monitor los fotogramas alternan entre 1 y 2 refrescos (tirones). "
           "Adaptativo (FIFO Relaxed): como Activado, pero un fotograma tardío se muestra al instante con un corte en lugar de esperar otro refresco. "
           "Más reciente (FIFO Latest Ready): como Activado, mostrando siempre el fotograma listo más nuevo."),
    "fr": (("Désactivée (Immediate)", "Sans déchirure (Mailbox)", "Activée (FIFO)", "Adaptative (FIFO Relaxed)",
            "La plus récente (FIFO Latest Ready)"),
           "Comment chaque image arrive à l'écran. Désactivée (Immediate) : tout de suite, avec déchirure (tearing), le moins de latence. "
           "Sans déchirure (Mailbox) : l'image la plus récente à chaque rafraîchissement, sans déchirure ni attente de l'écran. "
           "Activée (FIFO) : une file, sans déchirure ; sous la fréquence de l'écran les images alternent entre 1 et 2 rafraîchissements (saccades). "
           "Adaptative (FIFO Relaxed) : comme Activée, mais une image en retard s'affiche tout de suite avec une déchirure au lieu d'attendre un rafraîchissement de plus. "
           "La plus récente (FIFO Latest Ready) : comme Activée, en montrant toujours l'image prête la plus récente."),
    "de": (("Aus (Immediate)", "Ohne Tearing (Mailbox)", "An (FIFO)", "Adaptiv (FIFO Relaxed)",
            "Neuestes (FIFO Latest Ready)"),
           "Wie jedes Bild auf den Bildschirm kommt. Aus (Immediate): sofort, mit Tearing, die geringste Verzögerung. "
           "Ohne Tearing (Mailbox): das neueste Bild bei jeder Bildwiederholung, ohne Tearing und ohne auf den Monitor zu warten. "
           "An (FIFO): eine Warteschlange, ohne Tearing; unter der Bildrate des Monitors wechseln Bilder zwischen 1 und 2 Bildwiederholungen (Ruckler). "
           "Adaptiv (FIFO Relaxed): wie An, aber ein verspätetes Bild erscheint sofort mit Tearing, statt eine weitere Bildwiederholung zu warten. "
           "Neuestes (FIFO Latest Ready): wie An, zeigt immer das neueste fertige Bild."),
    "it": (("Disattivato (Immediate)", "Senza tearing (Mailbox)", "Attivato (FIFO)", "Adattivo (FIFO Relaxed)",
            "Più recente (FIFO Latest Ready)"),
           "Come ogni fotogramma arriva sullo schermo. Disattivato (Immediate): subito, con tearing, il minor ritardo. "
           "Senza tearing (Mailbox): il fotogramma più nuovo a ogni aggiornamento del monitor, senza tearing e senza attendere il monitor. "
           "Attivato (FIFO): una coda, senza tearing; sotto la frequenza del monitor i fotogrammi alternano 1 e 2 aggiornamenti (scatti). "
           "Adattivo (FIFO Relaxed): come Attivato, ma un fotogramma in ritardo appare subito con tearing invece di attendere un altro aggiornamento. "
           "Più recente (FIFO Latest Ready): come Attivato, mostrando sempre il fotogramma pronto più nuovo."),
    "pl": (("Wyłączona (Immediate)", "Bez rozrywania (Mailbox)", "Włączona (FIFO)", "Adaptacyjna (FIFO Relaxed)",
            "Najnowsza (FIFO Latest Ready)"),
           "Jak każda klatka trafia na ekran. Wyłączona (Immediate): od razu, z rozrywaniem obrazu (tearing), najmniejsze opóźnienie. "
           "Bez rozrywania (Mailbox): najnowsza klatka przy każdym odświeżeniu monitora, bez rozrywania i bez czekania na monitor. "
           "Włączona (FIFO): kolejka, bez rozrywania; poniżej częstotliwości monitora klatki trwają 1 lub 2 odświeżenia (przycinanie). "
           "Adaptacyjna (FIFO Relaxed): jak Włączona, ale spóźniona klatka pojawia się od razu z rozrywaniem zamiast czekać na kolejne odświeżenie. "
           "Najnowsza (FIFO Latest Ready): jak Włączona, zawsze pokazuje najnowszą gotową klatkę."),
    "ru": (("Выкл. (Immediate)", "Без разрывов (Mailbox)", "Вкл. (FIFO)", "Адаптивная (FIFO Relaxed)",
            "Новейший кадр (FIFO Latest Ready)"),
           "Как каждый кадр попадает на экран. Выкл. (Immediate): сразу, с разрывами изображения, минимальная задержка. "
           "Без разрывов (Mailbox): самый новый кадр при каждом обновлении монитора, без разрывов и без ожидания монитора. "
           "Вкл. (FIFO): очередь, без разрывов; ниже частоты монитора кадры чередуются между 1 и 2 обновлениями (подтормаживания). "
           "Адаптивная (FIFO Relaxed): как Вкл., но запоздавший кадр показывается сразу с разрывом, а не ждёт ещё одно обновление. "
           "Новейший кадр (FIFO Latest Ready): как Вкл., всегда показывает самый новый готовый кадр."),
    "ja": (("オフ（Immediate）", "ティアリングなし（Mailbox）", "オン（FIFO）", "アダプティブ（FIFO Relaxed）",
            "最新フレーム（FIFO Latest Ready）"),
           "各フレームの表示方法です。オフ（Immediate）：すぐに表示、ティアリングあり、遅延が最小。"
           "ティアリングなし（Mailbox）：モニターの更新ごとに最新のフレームを表示、ティアリングなし、モニターを待ちません。"
           "オン（FIFO）：キュー方式でティアリングなし。モニターのレートを下回ると1回と2回の更新が交互になります（カクつき）。"
           "アダプティブ（FIFO Relaxed）：オンと同じですが、遅れたフレームはもう1回の更新を待たずにティアリング付きですぐ表示します。"
           "最新フレーム（FIFO Latest Ready）：オンと同じで、常に完成した最新のフレームを表示します。"),
}
for _code, (_names, _info) in VSYNC_TEXT.items():
    TEXTS[_code].update(dict(zip(VSYNC_MODES, _names)))
# The game's post-processing effects (gow3.ini post_effects_off, a list of these names; also in the
# game's Options > PC SETTINGS, live): the button that opens their window, its note, and the
# effects' names in POST_EFFECTS order (src/runtime_post_effects.h).
POST_EFFECTS = ("motion_blur", "depth_of_field", "bloom", "lens_flare", "light_shafts", "vignette",
                "film_grain", "color_grading")
POST_TEXT = {
    "pt": ("Efeitos de pós-processamento...", "Marque os efeitos que o jogo deve desenhar. Também dá para mudar durante o jogo em Opções > CONFIGURAÇÕES DE PC, sem reiniciar.",
           ("Desfoque de movimento", "Profundidade de campo", "Bloom (brilho em volta das luzes)", "Reflexo de lente do sol",
            "Feixes de luz (raios de sol na tela)", "Vinheta (bordas escuras)", "Granulação de filme", "Correção de cor (LUT)")),
    "en": ("Post-processing effects...", "Tick the effects the game should draw. They can also be changed in game in Options > PC SETTINGS, without restarting.",
           ("Motion blur", "Depth of field", "Bloom (glow around lights)", "Sun lens flare",
            "Light shafts (screen-space sun rays)", "Vignette (dark edges)", "Film grain", "Color grading (LUT)")),
    "es": ("Efectos de posprocesado...", "Marca los efectos que el juego debe dibujar. También se pueden cambiar durante el juego en Opciones > AJUSTES DE PC, sin reiniciar.",
           ("Desenfoque de movimiento", "Profundidad de campo", "Bloom (resplandor de las luces)", "Destello de lente del sol",
            "Rayos de luz (rayos de sol en pantalla)", "Viñeta (bordes oscuros)", "Grano de película", "Corrección de color (LUT)")),
    "fr": ("Effets de post-traitement...", "Cochez les effets que le jeu doit dessiner. Ils se changent aussi en jeu dans Options > PARAMÈTRES PC, sans redémarrer.",
           ("Flou de mouvement", "Profondeur de champ", "Bloom (halo des lumières)", "Reflets d'objectif du soleil",
            "Rayons de lumière (rayons du soleil à l'écran)", "Vignettage (bords sombres)", "Grain de pellicule", "Étalonnage des couleurs (LUT)")),
    "de": ("Nachbearbeitungseffekte...", "Die Effekte ankreuzen, die das Spiel zeichnen soll. Sie lassen sich auch im Spiel unter Optionen > PC-EINSTELLUNGEN ändern, ohne Neustart.",
           ("Bewegungsunschärfe", "Tiefenschärfe", "Bloom (Leuchten um Lichter)", "Linsenreflexe der Sonne",
            "Lichtstrahlen (Sonnenstrahlen im Bild)", "Vignettierung (dunkle Ränder)", "Filmkorn", "Farbkorrektur (LUT)")),
    "it": ("Effetti di post-elaborazione...", "Seleziona gli effetti che il gioco deve disegnare. Si possono cambiare anche in gioco in Opzioni > IMPOSTAZIONI PC, senza riavviare.",
           ("Sfocatura di movimento", "Profondità di campo", "Bloom (alone delle luci)", "Riflessi dell'obiettivo del sole",
            "Raggi di luce (raggi del sole sullo schermo)", "Vignettatura (bordi scuri)", "Grana della pellicola", "Correzione colore (LUT)")),
    "pl": ("Efekty postprocessingu...", "Zaznacz efekty, które gra ma rysować. Można je też zmienić w grze w Opcje > USTAWIENIA PC, bez restartu.",
           ("Rozmycie ruchu", "Głębia ostrości", "Bloom (poświata świateł)", "Odblaski obiektywu od słońca",
            "Snopy światła (promienie słońca na ekranie)", "Winieta (ciemne brzegi)", "Ziarno filmowe", "Korekcja kolorów (LUT)")),
    "ru": ("Эффекты постобработки...", "Отметьте эффекты, которые игра должна рисовать. Их можно менять и в игре: Параметры > НАСТРОЙКИ ПК, без перезапуска.",
           ("Размытие в движении", "Глубина резкости", "Bloom (свечение вокруг источников)", "Блики объектива от солнца",
            "Световые лучи (солнечные лучи на экране)", "Виньетка (тёмные края)", "Зернистость плёнки", "Цветокоррекция (LUT)")),
    "ja": ("ポストプロセス効果...", "ゲームで描画する効果にチェックを入れます。ゲーム中も オプション > PC設定 で再起動なしに変更できます。",
           ("モーションブラー", "被写界深度", "ブルーム（光のにじみ）", "太陽のレンズフレア",
            "光の筋（画面上の太陽光線）", "ビネット（周辺減光）", "フィルムグレイン", "カラーグレーディング（LUT）")),
}
for _code, (_button, _note, _names) in POST_TEXT.items():
    TEXTS[_code].update({"post_effects": _button, "post_note": _note})
    TEXTS[_code].update({"post_" + _name: _text for _name, _text in zip(POST_EFFECTS, _names)})


# The shadow and light options that are not the PS4's look or cost GPU time (29 Nov 2026): the PS4
# Pro's shadows, the camera-ray volumetric light and the extra fire/lamp shadows, in a window of their
# own like the post-processing effects; all off by default.
LIGHT_OPTIONS = ("pro_shadows", "volumetric_rays", "extra_shadows")
LIGHT_TEXT = {
    "pt": ("Melhorias gráficas...", "Opções de sombras e iluminação além do visual do PS4. Todas pesam um pouco mais na GPU."),
    "en": ("Graphics enhancements...", "Shadow and lighting options beyond the PS4's look. Each costs some GPU time."),
    "es": ("Mejoras gráficas...", "Opciones de sombras e iluminación además del aspecto de PS4. Cada una cuesta algo de GPU."),
    "fr": ("Améliorations graphiques...", "Options d'ombres et d'éclairage au-delà du rendu PS4. Chacune coûte un peu de GPU."),
    "de": ("Grafikverbesserungen...", "Schatten- und Beleuchtungsoptionen über den PS4-Look hinaus. Jede kostet etwas GPU-Leistung."),
    "it": ("Miglioramenti grafici...", "Opzioni di ombre e illuminazione oltre l'aspetto PS4. Ognuna costa un po' di GPU."),
    "pl": ("Ulepszenia grafiki...", "Opcje cieni i oświetlenia poza wyglądem z PS4. Każda zużywa trochę GPU."),
    "ru": ("Улучшения графики...", "Параметры теней и освещения сверх вида PS4. Каждый стоит немного нагрузки на GPU."),
    "ja": ("グラフィック強化...", "PS4の見た目を超える影と照明のオプション。どれもGPU負荷が少し増えます。"),
}
for _code in TEXTS:
    _button, _note = LIGHT_TEXT.get(_code, LIGHT_TEXT["en"])
    TEXTS[_code].update({"light_options": _button, "light_note": _note})


def post_effects_off(ini, switches):
    """The effects switched off: gow3.ini's list, else (a file from before 26 Nov 2026) the motion
    blur as the launcher's old switch had it (off by default)."""
    if "post_effects_off" in ini:
        return {name for name in ini["post_effects_off"].split(",") if name.strip() in POST_EFFECTS}
    return set() if switches.get("motion_blur") else {"motion_blur"}
# What each option of the main screen does, shown by its (i) icon (English for a missing text).
INFO_TEXT = {
    "pt": {
        "upscaler": "Desenha a cena menor e amplia para a tela (FSR 3, DLSS em placas NVIDIA RTX, XeSS ou TAA). Desligado: tamanho nativo.",
        "quality": "Quanto o upscaler reduz a cena antes de ampliar: Qualidade reduz pouco, Ultra desempenho reduz mais (mais FPS, menos nitidez).",
        "vsync": "Sincroniza com a taxa do monitor: sem cortes na imagem, mas com um pouco mais de atraso nos comandos.",
        "ambient_half": "Desenha as sombras suaves de contato (personagens, veículos, objetos) em meia resolução em vez de um quarto: o contorno claro onde pés e rodas tocam o chão fica com metade da largura. Custa um pouco de desempenho.",
        "quarter_depth": "Mistura essas sombras usando a profundidade do mesmo pixel em que foram calculadas, em vez da do pixel mais distante: menos contorno claro ou escuro na borda dos personagens. Sem custo perceptível.",
        "motion_blur": "Desfoque de movimento do jogo ao girar a câmera e em objetos rápidos.",
        "post_effects": "Liga ou desliga cada efeito de pós-processamento do jogo: desfoque de movimento, profundidade de campo, bloom, reflexo de lente, feixes de luz, vinheta, granulação e correção de cor.",
        "light_options": "Sombras do PS4 Pro, luz volumétrica por raios e sombras extras de fogo e lampiões. Todas desligadas por padrão.",
        "job_sleep": "As threads de trabalho do jogo dormem quando não há tarefa, em vez de ficarem girando: menos uso de CPU e calor, mesmo desempenho.",
        "profile": "Grava um perfil de desempenho para diagnóstico de problemas (cerca de 10% menos FPS). Deixe desligado para jogar.",
        "background_shaders": "Compila shaders novos em segundo plano: menos travadas, mas algum objeto pode aparecer um instante depois. Desligado: o jogo espera cada shader.",
        "pro_shadows": "Sombras do sol e das luzes em resolução maior, como no PS4 Pro: mais nítidas e um pouco mais pesadas.",
        "volumetric_rays": "Calcula a luz volumétrica do sol, da lua, dos holofotes e das lanternas por raios da câmera, em vez das linhas do jogo: sem degraus nos feixes, sem halo em volta dos personagens e sem retângulos nas aberturas. Não é o visual do PS4 e custa um pouco mais de GPU.",
        "extra_shadows": "Molotovs, barris em chamas, lampiões de querosene e as luzes das bancadas de armas projetam sombras nos personagens e no cenário. Não é o visual do PS4 e pode pesar na GPU em cenas com várias dessas luzes. Também em Opções > PC SETTINGS no jogo.",
        "vram": "Para placas de vídeo de 2 ou 3 GB. Usa menos memória de vídeo: reservas menores, texturas antigas descartadas mais cedo e, quando a placa enche, dados vão para a memória do sistema em vez de fechar o jogo. Automático liga sozinho em placas de até 3 GB. Escolher 2-3 GB também desmarca as sombras do PS4 Pro. Combine com 1280x720 ou 1600x900 (ou um upscaler). Também carrega os shaders salvos só quando o jogo precisa deles, em vez de todos ao abrir: usa muito menos RAM.",
        "aniso": "Mantém as texturas nítidas em superfícies vistas de lado, como chão, estradas e paredes. Padrão do jogo: a filtragem do próprio jogo. 16x é a mais nítida e custa pouco de GPU na maioria das placas. Também dá para mudar durante o jogo em Opções > CONFIGURAÇÕES DE PC.",
    },
    "en": {
        "upscaler": "Draws the scene smaller and scales it to the screen (FSR 3, DLSS on NVIDIA RTX cards, XeSS, or TAA). Off: native size.",
        "quality": "How much the upscaler shrinks the scene first: Quality a little, Ultra performance the most (more FPS, less sharpness).",
        "vsync": "Syncs to the monitor's refresh rate: no tearing, slightly more input delay.",
        "ambient_half": "Draws the soft contact shadows (characters, vehicles, props) at half resolution instead of a quarter: the light outline where feet and wheels touch the ground is half as wide. Costs some performance.",
        "quarter_depth": "Blends those shadows with the depth of the pixel they were computed at instead of the farthest one: less light or dark outline along characters' edges. No noticeable cost.",
        "motion_blur": "The game's motion blur when turning the camera and on fast objects.",
        "post_effects": "Turns each of the game's post-processing effects on or off: motion blur, depth of field, bloom, lens flare, light shafts, vignette, film grain and color grading.",
        "light_options": "The PS4 Pro's shadows, ray-traced volumetric light and extra shadows from fire and lamps. All off by default.",
        "job_sleep": "The game's worker threads sleep when they have nothing to do instead of spinning: less CPU use and heat, same performance.",
        "profile": "Records a performance profile to diagnose problems (about 10% fewer FPS). Keep it off to play.",
        "background_shaders": "Compiles new shaders in the background: fewer stutters, but an object may appear a moment late. Off: the game waits for each shader.",
        "pro_shadows": "Sun and light shadows at a higher resolution, as on a PS4 Pro: sharper and a little heavier.",
        "volumetric_rays": "Computes the sun's, moon's, spotlights' and flashlights' volumetric light from camera rays instead of the game's lines: no steps in the beams, no halo around characters and no boxes at openings. Not the PS4's look, and it costs a little more GPU time.",
        "extra_shadows": "Molotovs, burning barrels, kerosene lanterns and workbench lamps cast shadows on characters and the scene. Not the PS4's look, and it can cost GPU time in scenes with several of these lights. Also in Options > PC SETTINGS in the game.",
        "vram": "For 2 or 3 GB graphics cards. Uses less video memory: smaller reserves, old textures dropped sooner and, when the card is full, data goes to system memory instead of closing the game. Automatic turns it on by itself on cards of up to 3 GB. Choosing 2-3 GB also unticks PS4 Pro shadows. Pair it with 1280x720 or 1600x900 (or an upscaler). It also loads saved shaders only when the game needs them instead of all of them at start: much less RAM.",
        "aniso": "Keeps textures sharp on surfaces seen at an angle, such as floors, roads and walls. Off: the game's own filtering. 16x is the sharpest and costs little GPU time on most cards. It can also be changed during play in Options > PC SETTINGS.",
    },
    "es": {
        "upscaler": "Dibuja la escena más pequeña y la amplía a la pantalla (FSR 3, DLSS en tarjetas NVIDIA RTX, XeSS o TAA). Desactivado: tamaño nativo.",
        "quality": "Cuánto reduce el escalador la escena antes de ampliarla: Calidad un poco, Ultra rendimiento lo máximo (más FPS, menos nitidez).",
        "vsync": "Se sincroniza con la frecuencia del monitor: sin cortes en la imagen, con algo más de retraso en los controles.",
        "ambient_half": "Dibuja las sombras suaves de contacto (personajes, vehículos, objetos) a media resolución en lugar de un cuarto: el contorno claro donde los pies y las ruedas tocan el suelo es la mitad de ancho. Cuesta algo de rendimiento.",
        "quarter_depth": "Mezcla esas sombras con la profundidad del píxel en que se calcularon en lugar de la del más lejano: menos contorno claro u oscuro en el borde de los personajes. Sin coste apreciable.",
        "motion_blur": "El desenfoque de movimiento del juego al girar la cámara y en objetos rápidos.",
        "light_options": "Sombras del PS4 Pro, luz volumétrica por rayos de cámara y sombras extra de fuego y lámparas. Todas desactivadas por defecto.",
        "job_sleep": "Los hilos de trabajo del juego duermen cuando no tienen tareas en lugar de girar en vacío: menos uso de CPU y calor, mismo rendimiento.",
        "profile": "Graba un perfil de rendimiento para diagnosticar problemas (alrededor de un 10% menos de FPS). Déjalo desactivado para jugar.",
        "background_shaders": "Compila los shaders nuevos en segundo plano: menos tirones, pero un objeto puede aparecer un instante después. Desactivado: el juego espera cada shader.",
        "pro_shadows": "Sombras del sol y de las luces a mayor resolución, como en PS4 Pro: más nítidas y algo más exigentes.",
        "volumetric_rays": "Calcula la luz volumétrica del sol, la luna, los focos y las linternas con rayos de cámara en lugar de las líneas del juego: sin escalones en los haces, sin halo alrededor de los personajes ni rectángulos en las aberturas. No es el aspecto de PS4 y cuesta algo más de GPU.",
        "extra_shadows": "Los cócteles molotov, barriles en llamas, lámparas de queroseno y las luces de las mesas de trabajo proyectan sombras sobre los personajes y el escenario. No es el aspecto de PS4 y puede costar GPU en escenas con varias de estas luces. También en Opciones > PC SETTINGS en el juego.",
        "vram": "Para tarjetas gráficas de 2 o 3 GB. Usa menos memoria de vídeo: reservas más pequeñas, texturas viejas descartadas antes y, cuando la tarjeta se llena, los datos van a la memoria del sistema en lugar de cerrar el juego. Automático lo activa solo en tarjetas de hasta 3 GB. Elegir 2-3 GB también desmarca las sombras de PS4 Pro. Combínalo con 1280x720 o 1600x900 (o un upscaler). También carga los shaders guardados solo cuando el juego los necesita, en lugar de todos al iniciar: mucha menos RAM.",
        "aniso": "Mantiene nítidas las texturas en superficies vistas en ángulo, como suelos, carreteras y paredes. Desactivado: el filtrado propio del juego. 16x es la más nítida y consume poca GPU en la mayoría de las tarjetas. También se puede cambiar durante la partida en Opciones > AJUSTES DE PC.",
    },
    "fr": {
        "upscaler": "Dessine la scène plus petite puis l'agrandit à l'écran (FSR 3, DLSS sur les cartes NVIDIA RTX, XeSS ou TAA). Désactivé : taille native.",
        "quality": "À quel point l'upscaler réduit la scène avant de l'agrandir : Qualité un peu, Ultra performance le plus (plus de FPS, moins de netteté).",
        "vsync": "Se synchronise sur la fréquence de l'écran : pas de déchirure de l'image, un peu plus de latence des commandes.",
        "ambient_half": "Dessine les ombres de contact douces (personnages, véhicules, objets) en demi-résolution au lieu d'un quart : le contour clair là où les pieds et les roues touchent le sol est deux fois moins large. Coûte un peu de performances.",
        "quarter_depth": "Mélange ces ombres avec la profondeur du pixel où elles ont été calculées au lieu du plus éloigné : moins de contour clair ou sombre au bord des personnages. Sans coût notable.",
        "motion_blur": "Le flou de mouvement du jeu en tournant la caméra et sur les objets rapides.",
        "light_options": "Ombres de la PS4 Pro, lumière volumétrique par rayons de caméra et ombres supplémentaires du feu et des lampes. Toutes désactivées par défaut.",
        "job_sleep": "Les threads de travail du jeu dorment quand ils n'ont rien à faire au lieu de tourner à vide : moins de CPU et de chaleur, mêmes performances.",
        "profile": "Enregistre un profil de performances pour diagnostiquer un problème (environ 10 % de FPS en moins). Laissez-le désactivé pour jouer.",
        "background_shaders": "Compile les nouveaux shaders en arrière-plan : moins de saccades, mais un objet peut apparaître un instant plus tard. Désactivé : le jeu attend chaque shader.",
        "pro_shadows": "Ombres du soleil et des lumières en plus haute résolution, comme sur PS4 Pro : plus nettes et un peu plus gourmandes.",
        "volumetric_rays": "Calcule la lumière volumétrique du soleil, de la lune, des projecteurs et des lampes torches par des rayons de caméra au lieu des lignes du jeu : sans paliers dans les rayons, sans halo autour des personnages ni rectangles aux ouvertures. Ce n'est pas le rendu PS4 et cela coûte un peu plus de GPU.",
        "extra_shadows": "Les cocktails Molotov, les barils en feu, les lanternes à kérosène et les lampes d'établi projettent des ombres sur les personnages et le décor. Ce n'est pas le rendu PS4 et cela peut coûter du temps GPU dans les scènes avec plusieurs de ces lumières. Aussi dans Options > PC SETTINGS dans le jeu.",
        "vram": "Pour les cartes graphiques de 2 ou 3 Go. Utilise moins de mémoire vidéo : réserves plus petites, anciennes textures libérées plus tôt et, quand la carte est pleine, les données vont en mémoire système au lieu de fermer le jeu. Automatique l'active tout seul sur les cartes jusqu'à 3 Go. Choisir 2-3 Go décoche aussi les ombres PS4 Pro. À combiner avec 1280x720 ou 1600x900 (ou un upscaler). Il charge aussi les shaders enregistrés seulement quand le jeu en a besoin, au lieu de tous au démarrage : beaucoup moins de RAM.",
        "aniso": "Garde les textures nettes sur les surfaces vues en biais, comme les sols, les routes et les murs. Désactivé : le filtrage du jeu. 16x est la plus nette et coûte peu de GPU sur la plupart des cartes. Modifiable aussi en jeu dans Options > PARAMÈTRES PC.",
    },
    "de": {
        "upscaler": "Zeichnet die Szene kleiner und skaliert sie auf den Bildschirm (FSR 3, DLSS auf NVIDIA-RTX-Karten, XeSS oder TAA). Aus: native Größe.",
        "quality": "Wie stark der Upscaler die Szene vorher verkleinert: Qualität wenig, Ultra-Leistung am meisten (mehr FPS, weniger Schärfe).",
        "vsync": "Synchronisiert mit der Bildwiederholrate des Monitors: kein Tearing, etwas mehr Eingabeverzögerung.",
        "ambient_half": "Zeichnet die weichen Kontaktschatten (Figuren, Fahrzeuge, Objekte) in halber statt viertel Auflösung: Der helle Rand, wo Füße und Räder den Boden berühren, ist halb so breit. Kostet etwas Leistung.",
        "quarter_depth": "Mischt diese Schatten mit der Tiefe des Pixels, an dem sie berechnet wurden, statt mit der des entferntesten: weniger heller oder dunkler Rand an den Kanten der Figuren. Ohne spürbare Kosten.",
        "motion_blur": "Die Bewegungsunschärfe des Spiels beim Drehen der Kamera und bei schnellen Objekten.",
        "light_options": "Schatten der PS4 Pro, volumetrisches Licht per Kamerastrahlen und zusätzliche Schatten von Feuer und Lampen. Alle standardmäßig aus.",
        "job_sleep": "Die Arbeits-Threads des Spiels schlafen, wenn sie nichts zu tun haben, statt zu kreisen: weniger CPU-Last und Wärme, gleiche Leistung.",
        "profile": "Zeichnet ein Leistungsprofil zur Fehlersuche auf (etwa 10 % weniger FPS). Zum Spielen ausgeschaltet lassen.",
        "background_shaders": "Kompiliert neue Shader im Hintergrund: weniger Ruckler, aber ein Objekt kann einen Moment später erscheinen. Aus: Das Spiel wartet auf jeden Shader.",
        "pro_shadows": "Sonnen- und Lichtschatten in höherer Auflösung wie auf der PS4 Pro: schärfer und etwas anspruchsvoller.",
        "volumetric_rays": "Berechnet das volumetrische Licht von Sonne, Mond, Scheinwerfern und Taschenlampen mit Kamerastrahlen statt mit den Linien des Spiels: keine Stufen in den Strahlen, kein Halo um Figuren, keine Rechtecke an Öffnungen. Nicht der PS4-Look und etwas mehr GPU-Last.",
        "extra_shadows": "Molotow-Cocktails, brennende Fässer, Kerosinlaternen und Werkbankleuchten werfen Schatten auf Figuren und Szenerie. Nicht der PS4-Look, und in Szenen mit mehreren dieser Lichter kann es etwas mehr GPU-Last kosten. Auch in Optionen > PC SETTINGS im Spiel.",
        "vram": "Für Grafikkarten mit 2 oder 3 GB. Verbraucht weniger Videospeicher: kleinere Reserven, alte Texturen werden früher verworfen, und wenn die Karte voll ist, landen Daten im Systemspeicher, statt das Spiel zu beenden. Automatisch schaltet ihn bei Karten bis 3 GB selbst ein. 2-3 GB entfernt auch das Häkchen bei den PS4-Pro-Schatten. Am besten mit 1280x720 oder 1600x900 (oder einem Upscaler). Gespeicherte Shader werden außerdem erst geladen, wenn das Spiel sie braucht, statt alle beim Start: viel weniger RAM.",
        "aniso": "Hält Texturen auf schräg gesehenen Flächen scharf, etwa auf Böden, Straßen und Wänden. Aus: die eigene Filterung des Spiels. 16x ist am schärfsten und kostet auf den meisten Karten wenig GPU-Leistung. Auch während des Spiels änderbar unter Optionen > PC-EINSTELLUNGEN.",
    },
    "it": {
        "upscaler": "Disegna la scena più piccola e la ingrandisce sullo schermo (FSR 3, DLSS sulle schede NVIDIA RTX, XeSS o TAA). Disattivato: dimensione nativa.",
        "quality": "Quanto l'upscaler riduce la scena prima di ingrandirla: Qualità poco, Prestazioni ultra al massimo (più FPS, meno nitidezza).",
        "vsync": "Si sincronizza con la frequenza del monitor: niente tearing, un po' più di ritardo nei comandi.",
        "ambient_half": "Disegna le ombre di contatto morbide (personaggi, veicoli, oggetti) a metà risoluzione invece che a un quarto: il contorno chiaro dove piedi e ruote toccano il suolo è largo la metà. Costa un po' di prestazioni.",
        "quarter_depth": "Fonde queste ombre con la profondità del pixel in cui sono state calcolate invece che con quella del più lontano: meno contorno chiaro o scuro ai bordi dei personaggi. Nessun costo percepibile.",
        "motion_blur": "Il motion blur del gioco quando si ruota la telecamera e sugli oggetti veloci.",
        "light_options": "Ombre della PS4 Pro, luce volumetrica a raggi dalla telecamera e ombre extra da fuoco e lampade. Tutte disattivate di default.",
        "job_sleep": "I thread di lavoro del gioco dormono quando non hanno nulla da fare invece di girare a vuoto: meno uso della CPU e calore, stesse prestazioni.",
        "profile": "Registra un profilo delle prestazioni per diagnosticare problemi (circa il 10% di FPS in meno). Lascialo disattivato per giocare.",
        "background_shaders": "Compila i nuovi shader in background: meno scatti, ma un oggetto può comparire un istante dopo. Disattivato: il gioco attende ogni shader.",
        "pro_shadows": "Ombre del sole e delle luci a risoluzione più alta, come su PS4 Pro: più nitide e un po' più pesanti.",
        "volumetric_rays": "Calcola la luce volumetrica di sole, luna, fari e torce con raggi dalla telecamera invece che con le linee del gioco: niente gradini nei fasci, niente alone attorno ai personaggi né rettangoli nelle aperture. Non è l'aspetto PS4 e costa un po' più di GPU.",
        "extra_shadows": "Molotov, barili in fiamme, lanterne a cherosene e lampade da banco proiettano ombre su personaggi e scenario. Non è l'aspetto PS4 e in scene con più di queste luci può costare più GPU. Anche in Opzioni > PC SETTINGS nel gioco.",
        "vram": "Per schede video da 2 o 3 GB. Usa meno memoria video: riserve più piccole, texture vecchie scartate prima e, quando la scheda è piena, i dati vanno nella memoria di sistema invece di chiudere il gioco. Automatico la attiva da solo sulle schede fino a 3 GB. Scegliere 2-3 GB toglie anche la spunta alle ombre PS4 Pro. Abbinala a 1280x720 o 1600x900 (o a un upscaler). Carica inoltre gli shader salvati solo quando servono al gioco, invece di tutti all'avvio: molta meno RAM.",
        "aniso": "Mantiene nitide le texture su superfici viste di sbieco, come pavimenti, strade e muri. Disattivato: il filtraggio del gioco. 16x è la più nitida e costa poca GPU sulla maggior parte delle schede. Si può cambiare anche durante il gioco in Opzioni > IMPOSTAZIONI PC.",
    },
    "pl": {
        "upscaler": "Rysuje scenę w mniejszym rozmiarze i skaluje ją do ekranu (FSR 3, DLSS na kartach NVIDIA RTX, XeSS lub TAA). Wyłączone: rozmiar natywny.",
        "quality": "Jak bardzo upscaler najpierw zmniejsza scenę: Jakość trochę, Ultra wydajność najbardziej (więcej FPS, mniej ostrości).",
        "vsync": "Synchronizuje z odświeżaniem monitora: bez rozrywania obrazu, nieco większe opóźnienie sterowania.",
        "ambient_half": "Rysuje miękkie cienie kontaktowe (postacie, pojazdy, obiekty) w połowie rozdzielczości zamiast w ćwierci: jasna obwódka tam, gdzie stopy i koła dotykają podłoża, jest o połowę węższa. Kosztuje trochę wydajności.",
        "quarter_depth": "Miesza te cienie z głębią piksela, w którym zostały obliczone, zamiast najdalszego: mniej jasnych lub ciemnych obwódek na krawędziach postaci. Bez zauważalnego kosztu.",
        "motion_blur": "Rozmycie ruchu w grze przy obracaniu kamery i przy szybkich obiektach.",
        "light_options": "Cienie z PS4 Pro, wolumetryczne światło promieniami z kamery i dodatkowe cienie od ognia i lamp. Wszystko wyłączone domyślnie.",
        "job_sleep": "Wątki robocze gry usypiają, gdy nie mają zadań, zamiast kręcić się w pętli: mniejsze użycie CPU i mniej ciepła, ta sama wydajność.",
        "profile": "Zapisuje profil wydajności do diagnozowania problemów (około 10% mniej FPS). Do gry zostaw wyłączone.",
        "background_shaders": "Kompiluje nowe shadery w tle: mniej przycięć, ale obiekt może pojawić się chwilę później. Wyłączone: gra czeka na każdy shader.",
        "pro_shadows": "Cienie od słońca i świateł w wyższej rozdzielczości, jak na PS4 Pro: ostrzejsze i nieco bardziej wymagające.",
        "volumetric_rays": "Liczy światło wolumetryczne słońca, księżyca, reflektorów i latarek promieniami z kamery zamiast liniami gry: bez schodków w snopach, bez poświaty wokół postaci i prostokątów w otworach. To nie wygląd z PS4 i kosztuje trochę więcej GPU.",
        "extra_shadows": "Koktajle Mołotowa, płonące beczki, lampy naftowe i lampy warsztatowe rzucają cienie na postacie i scenerię. To nie wygląd z PS4, a w scenach z kilkoma takimi światłami może kosztować więcej GPU. Także w Opcje > PC SETTINGS w grze.",
        "vram": "Dla kart graficznych z 2 lub 3 GB. Zużywa mniej pamięci wideo: mniejsze rezerwy, stare tekstury zwalniane wcześniej, a gdy karta jest pełna, dane trafiają do pamięci systemowej zamiast zamykać grę. Automatycznie włącza się sam na kartach do 3 GB. Wybór 2-3 GB odznacza też cienie z PS4 Pro. Łącz z 1280x720 lub 1600x900 (albo upscalerem). Wczytuje też zapisane shadery dopiero, gdy gra ich potrzebuje, zamiast wszystkich przy starcie: dużo mniej RAM.",
        "aniso": "Utrzymuje ostre tekstury na powierzchniach widzianych pod kątem, np. podłogach, drogach i ścianach. Wyłączone: własne filtrowanie gry. 16x jest najostrzejsze i zużywa mało GPU na większości kart. Można to zmienić także w trakcie gry w Opcje > USTAWIENIA PC.",
    },
    "ru": {
        "upscaler": "Рисует сцену в меньшем размере и масштабирует её до экрана (FSR 3, DLSS на картах NVIDIA RTX, XeSS или TAA). Выкл.: родной размер.",
        "quality": "Насколько апскейлер сначала уменьшает сцену: Качество — немного, Ультра производительность — сильнее всего (больше FPS, меньше чёткости).",
        "vsync": "Синхронизация с частотой монитора: без разрывов изображения, но с чуть большей задержкой управления.",
        "ambient_half": "Рисует мягкие контактные тени (персонажи, транспорт, предметы) в половинном разрешении вместо четвертного: светлый ореол там, где ноги и колёса касаются земли, становится вдвое уже. Немного снижает производительность.",
        "quarter_depth": "Смешивает эти тени по глубине того пикселя, в котором они вычислены, а не самого дальнего: меньше светлых и тёмных ореолов по краям персонажей. Без заметной нагрузки.",
        "motion_blur": "Размытие движения в игре при повороте камеры и на быстрых объектах.",
        "light_options": "Тени PS4 Pro, объёмный свет лучами из камеры и дополнительные тени от огня и ламп. Все выключены по умолчанию.",
        "job_sleep": "Рабочие потоки игры засыпают, когда им нечего делать, вместо холостого вращения: меньше нагрузка на CPU и нагрев, та же производительность.",
        "profile": "Записывает профиль производительности для поиска проблем (примерно на 10% меньше FPS). Для игры оставьте выключенным.",
        "background_shaders": "Компилирует новые шейдеры в фоне: меньше подтормаживаний, но объект может появиться с небольшой задержкой. Выкл.: игра ждёт каждый шейдер.",
        "pro_shadows": "Тени от солнца и источников света в более высоком разрешении, как на PS4 Pro: чётче и немного тяжелее.",
        "volumetric_rays": "Считает объёмный свет солнца, луны, прожекторов и фонарей лучами из камеры вместо линий игры: без ступенек в лучах, без ореола вокруг персонажей и прямоугольников в проёмах. Это не вид PS4, и нагрузка на GPU немного выше.",
        "extra_shadows": "Коктейли Молотова, горящие бочки, керосиновые фонари и лампы на верстаках отбрасывают тени на персонажей и окружение. Это не вид PS4, и в сценах с несколькими такими источниками нагрузка на GPU может быть выше. Также в Настройки > PC SETTINGS в игре.",
        "vram": "Для видеокарт с 2 или 3 ГБ. Расходует меньше видеопамяти: меньшие резервы, старые текстуры выгружаются раньше, а когда память карты заполнена, данные уходят в системную память вместо закрытия игры. «Автоматически» включает режим сам на картах до 3 ГБ. Выбор 2-3 ГБ также снимает флажок теней PS4 Pro. Сочетайте с 1280x720 или 1600x900 (или с апскейлером). Также загружает сохранённые шейдеры только когда они нужны игре, а не все при запуске: намного меньше ОЗУ.",
        "aniso": "Делает текстуры четкими на поверхностях, которые видны под углом, например на полу, дорогах и стенах. Выкл.: фильтрация самой игры. 16x — самая четкая, и на большинстве видеокарт почти не нагружает GPU. Можно изменить и во время игры: Настройки > НАСТРОЙКИ ПК.",
    },
    "ja": {
        "upscaler": "シーンを小さく描画して画面サイズに拡大します（FSR 3、NVIDIA RTXカードのDLSS、XeSS、またはTAA）。オフ：ネイティブサイズ。",
        "quality": "アップスケーラーが拡大前にシーンをどれだけ縮小するか：クオリティは少し、ウルトラパフォーマンスは最大（FPSは上がり、鮮明さは下がります）。",
        "vsync": "モニターのリフレッシュレートに同期します：ティアリングはなくなりますが、操作の遅延が少し増えます。",
        "ambient_half": "やわらかい接地影（キャラクター、車両、オブジェクト）を4分の1ではなく半分の解像度で描画します：足や車輪が地面に触れる部分の明るい輪郭の幅が半分になります。少し負荷が増えます。",
        "quarter_depth": "これらの影を、最も遠いピクセルではなく計算に使ったピクセルの深度で合成します：キャラクターの縁の明るい・暗い輪郭が減ります。負荷はほとんどありません。",
        "motion_blur": "カメラを回したときや速い物体に付くゲームのモーションブラー。",
        "light_options": "PS4 Proの影、カメラレイによるボリュームライト、火や照明による追加の影。すべてデフォルトでオフです。",
        "job_sleep": "ゲームのワーカースレッドが仕事のないときに空回りせず休止します：CPU使用率と発熱が減り、性能は変わりません。",
        "profile": "問題の診断用にパフォーマンスプロファイルを記録します（FPSが約10%低下）。プレイするときはオフにしてください。",
        "background_shaders": "新しいシェーダーをバックグラウンドでコンパイルします：カクつきは減りますが、オブジェクトの表示が少し遅れることがあります。オフ：ゲームが各シェーダーを待ちます。",
        "pro_shadows": "太陽や照明の影をPS4 Proと同じく高い解像度で描画します：よりシャープになり、少し重くなります。",
        "volumetric_rays": "太陽・月・投光器・懐中電灯のボリュームライトを、ゲームのラインではなくカメラからのレイで計算します：光の筋の段差、キャラクターの周りのハロー、開口部の四角形がなくなります。PS4の見た目とは異なり、GPU負荷が少し増えます。",
        "extra_shadows": "火炎瓶、燃えるドラム缶、灯油ランプ、作業台のライトがキャラクターと背景に影を落とします。PS4の見た目とは異なり、これらの光が複数ある場面ではGPU負荷が増えることがあります。ゲーム内のオプション > PC SETTINGSにもあります。",
        "vram": "2〜3 GBのグラフィックカード向けです。ビデオメモリの使用量を減らします：予約領域を小さくし、古いテクスチャを早めに解放し、カードがいっぱいになったらゲームを終了せずにデータをシステムメモリに置きます。「自動」は3 GB以下のカードで自動的にオンになります。2〜3 GBを選ぶとPS4 Proの影のチェックも外れます。1280x720か1600x900（またはアップスケーラー）と組み合わせてください。また、保存済みのシェーダーを起動時にすべてではなく、ゲームが必要としたときに読み込みます：RAMの使用量が大きく減ります。",
        "aniso": "床や道路、壁など斜めから見える面のテクスチャを鮮明に保ちます。オフ：ゲーム自身のフィルタリング。16xが最も鮮明で、多くのグラフィックカードでGPUへの負荷はわずかです。プレイ中も「オプション > PC設定」から変更できます。",
    },
}
for _code, (_names, _info) in VSYNC_TEXT.items():
    INFO_TEXT[_code]["vsync"] = _info
# The PS4 system language the game sees (system_language in tlou.ini; tools/probe_tlou.py passes it
# as GOW3_LANGUAGE). The game starts in it and offers Korean and Chinese only with it (issue #156).
# {id: name}, in the game's own language names; English (US) is the default.
SYSTEM_LANGUAGES = {"1": "English", "2": "Français", "3": "Español (España)", "20": "Español (Latinoamérica)",
                    "4": "Deutsch", "5": "Italiano", "6": "Nederlands", "7": "Português (Portugal)",
                    "17": "Português (Brasil)", "8": "Русский", "16": "Polski", "0": "日本語", "9": "한국어",
                    "10": "中文 (繁體)", "12": "Suomi", "13": "Svenska", "14": "Dansk", "15": "Norsk",
                    "19": "Türkçe", "23": "Čeština", "25": "Ελληνικά"}
SYSTEM_LANGUAGE_TEXT = {
    "pt": ("Idioma do jogo", "O idioma em que o jogo começa; depois ele pode ser trocado no menu do jogo. Coreano e chinês só aparecem no menu com eles escolhidos aqui. Dublagens além de inglês, francês, espanhol latino e português do Brasil precisam do arquivo <idioma>-sp.psarc da versão de outra região em build/ps4/main/sound1/streams/speech; sem ele essa dublagem não aparece em Diálogo."),
    "en": ("Game language", "The language the game starts in; it can then be changed in the game's menu. Korean and Chinese appear in the menu only when chosen here. Dubs other than English, French, Latin American Spanish and Brazilian Portuguese need the <language>-sp.psarc file of another region's release in build/ps4/main/sound1/streams/speech; without it that dub is not offered under Dialogue."),
    "es": ("Idioma del juego", "El idioma en que empieza el juego; después se puede cambiar en el menú del juego. El coreano y el chino solo aparecen en el menú si se eligen aquí. Los doblajes distintos de inglés, francés, español latino y portugués de Brasil necesitan el archivo <idioma>-sp.psarc de la versión de otra región en build/ps4/main/sound1/streams/speech; sin él ese doblaje no aparece en Diálogo."),
    "fr": ("Langue du jeu", "La langue dans laquelle le jeu démarre ; elle peut ensuite être changée dans le menu du jeu. Le coréen et le chinois n'apparaissent dans le menu que s'ils sont choisis ici. Les doublages autres que l'anglais, le français, l'espagnol d'Amérique latine et le portugais du Brésil demandent le fichier <langue>-sp.psarc de la version d'une autre région dans build/ps4/main/sound1/streams/speech ; sans lui ce doublage n'est pas proposé dans Dialogue."),
    "de": ("Spielsprache", "Die Sprache, in der das Spiel startet; danach lässt sie sich im Spielmenü ändern. Koreanisch und Chinesisch erscheinen im Menü nur, wenn sie hier gewählt sind. Synchronisationen außer Englisch, Französisch, lateinamerikanischem Spanisch und brasilianischem Portugiesisch brauchen die Datei <sprache>-sp.psarc der Version einer anderen Region in build/ps4/main/sound1/streams/speech; ohne sie wird diese Synchronisation unter Dialog nicht angeboten."),
    "it": ("Lingua del gioco", "La lingua in cui parte il gioco; poi si può cambiare nel menu del gioco. Coreano e cinese compaiono nel menu solo se scelti qui. I doppiaggi diversi da inglese, francese, spagnolo latinoamericano e portoghese brasiliano richiedono il file <lingua>-sp.psarc della versione di un'altra regione in build/ps4/main/sound1/streams/speech; senza, quel doppiaggio non compare in Dialogo."),
    "pl": ("Język gry", "Język, w którym gra się uruchamia; potem można go zmienić w menu gry. Koreański i chiński pojawiają się w menu tylko wtedy, gdy wybrano je tutaj. Dubbingi inne niż angielski, francuski, hiszpański latynoamerykański i portugalski brazylijski wymagają pliku <język>-sp.psarc z wersji z innego regionu w build/ps4/main/sound1/streams/speech; bez niego ten dubbing nie pojawia się w Dialogach."),
    "ru": ("Язык игры", "Язык, на котором запускается игра; потом его можно сменить в меню игры. Корейский и китайский появляются в меню, только если выбраны здесь. Озвучки, кроме английской, французской, латиноамериканской испанской и бразильской португальской, требуют файла <язык>-sp.psarc из версии другого региона в build/ps4/main/sound1/streams/speech; без него эта озвучка не появляется в пункте «Диалоги»."),
    "ja": ("ゲームの言語", "ゲームが起動する言語です。あとでゲームのメニューから変更できます。韓国語と中国語は、ここで選んだときだけメニューに表示されます。英語、フランス語、中南米スペイン語、ブラジルポルトガル語以外の音声には、他の地域版の <言語>-sp.psarc を build/ps4/main/sound1/streams/speech に置く必要があります。ない場合、その音声は「会話」に表示されません。"),
}
for _code, (_label, _info) in SYSTEM_LANGUAGE_TEXT.items():
    TEXTS[_code]["system_language"] = _label
    INFO_TEXT.setdefault(_code, {})["system_language"] = _info
FRAME_GEN_TEXT = {
    "pt": ("Geração de quadros", "Gera um quadro intermediário entre cada quadro real usando NVIDIA DLSS Frame Generation (RTX 40+) ou AMD FSR 3.1 Optical Flow."),
    "en": ("Frame Generation", "Generates an intermediate frame between rendered frames using NVIDIA DLSS Frame Generation (RTX 40+) or AMD FSR 3.1 Optical Flow."),
    "es": ("Generación de fotogramas", "Genera un fotograma intermedio entre cada fotograma real usando NVIDIA DLSS Frame Generation (RTX 40+) o AMD FSR 3.1 Optical Flow."),
    "fr": ("Génération d'images", "Génère une image intermédiaire entre chaque image rendue via NVIDIA DLSS Frame Generation (RTX 40+) ou le flux optique FSR 3.1."),
    "de": ("Frame Generation", "Erzeugt ein Zwischenbild pro gerendertem Frame mittels NVIDIA DLSS Frame Generation (RTX 40+) oder FSR 3.1 Optical Flow."),
    "it": ("Generazione fotogrammi", "Genera un fotograma intermedio tra quelli renderizzati tramite NVIDIA DLSS Frame Generation (RTX 40+) o FSR 3.1 Optical Flow."),
    "pl": ("Generowanie klatek", "Generuje dodatkową klatkę pośrednią między klatkami za pomocą NVIDIA DLSS Frame Generation (RTX 40+) lub FSR 3.1 Optical Flow."),
    "ru": ("Генерация кадров", "Создаёт промежуточный кадр между отрисованными с помощью NVIDIA DLSS Frame Generation (RTX 40+) или FSR 3.1 Optical Flow."),
    "ja": ("フレーム生成", "NVIDIA DLSS Frame Generation (RTX 40+) または FSR 3.1 オプティカルフローで補間フレームを生成します。"),
}
for _code, (_label, _info) in FRAME_GEN_TEXT.items():
    TEXTS[_code]["frame_gen"] = _label
    INFO_TEXT.setdefault(_code, {})["frame_gen"] = _info
FRAME_GEN_MODE_TEXT = {
    "pt": ("Motor Frame Gen", "Auto usa DLSS Frame Generation em GPUs RTX 40+ e FSR 3.1 nas demais. DLSS requer placa NVIDIA RTX 40+ e arquivos DLSS-G.", "Auto", "FSR 3.1", "NVIDIA DLSS"),
    "en": ("Frame Gen Backend", "Auto uses DLSS Frame Generation on RTX 40+ GPUs and falls back to FSR 3.1 elsewhere.", "Auto", "FSR 3.1", "NVIDIA DLSS"),
    "es": ("Motor Frame Gen", "Auto usa DLSS Frame Generation en GPUs RTX 40+ y FSR 3.1 en las demás. Si DLSS no es compatible, vuelve automáticamente a FSR 3.1.", "Auto", "FSR 3.1", "NVIDIA DLSS"),
}
for _code in TEXTS:
    _label, _info, _auto, _fsr3, _dlss = FRAME_GEN_MODE_TEXT.get(_code, FRAME_GEN_MODE_TEXT["en"])
    TEXTS[_code]["frame_gen_mode"] = _label
    TEXTS[_code]["fg_auto"] = _auto
    TEXTS[_code]["fg_fsr3"] = _fsr3
    TEXTS[_code]["fg_dlss"] = _dlss
    INFO_TEXT.setdefault(_code, {})["frame_gen_mode"] = _info
# Updates from the GitHub releases (launcher/updater.py): {} is the version, then the size in MB.
UPDATE_KEYS = "update_button update_available update_confirm update_downloading update_installing update_failed update_close_game".split()
UPDATE_TABLE = {
    "pt": ["ATUALIZAR PARA {}", "Versão {} disponível. Saves e configurações são mantidos.",
           "Instalar a versão {} (download de {} MB)?\n\nSaves, configurações e o cache de shaders são mantidos. "
           "O launcher fecha, instala a atualização e abre de novo.",
           "Baixando a atualização... {}", "Instalando a atualização...",
           "Não foi possível atualizar. A versão instalada continua a mesma.\n\n{}", "Feche o jogo antes de atualizar."],
    "en": ["UPDATE TO {}", "Version {} is available. Saves and settings are kept.",
           "Install version {} ({} MB download)?\n\nSaves, settings and the shader cache are kept. "
           "The launcher closes, installs the update and opens again.",
           "Downloading the update... {}", "Installing the update...",
           "The update could not be installed. The installed version is unchanged.\n\n{}", "Close the game before updating."],
    "es": ["ACTUALIZAR A {}", "Versión {} disponible. Se conservan partidas y ajustes.",
           "¿Instalar la versión {} (descarga de {} MB)?\n\nSe conservan las partidas, los ajustes y la caché de shaders. "
           "El launcher se cierra, instala la actualización y se abre de nuevo.",
           "Descargando la actualización... {}", "Instalando la actualización...",
           "No se pudo actualizar. La versión instalada no cambia.\n\n{}", "Cierra el juego antes de actualizar."],
    "fr": ["METTRE À JOUR EN {}", "Version {} disponible. Sauvegardes et réglages conservés.",
           "Installer la version {} (téléchargement de {} Mo) ?\n\nLes sauvegardes, les réglages et le cache des shaders "
           "sont conservés. Le launcher se ferme, installe la mise à jour et se rouvre.",
           "Téléchargement de la mise à jour... {}", "Installation de la mise à jour...",
           "La mise à jour n'a pas pu être installée. La version installée reste inchangée.\n\n{}",
           "Fermez le jeu avant la mise à jour."],
    "de": ["AUF {} AKTUALISIEREN", "Version {} ist verfügbar. Spielstände und Einstellungen bleiben erhalten.",
           "Version {} installieren ({} MB Download)?\n\nSpielstände, Einstellungen und der Shader-Cache bleiben erhalten. "
           "Der Launcher schließt sich, installiert das Update und startet neu.",
           "Update wird heruntergeladen... {}", "Update wird installiert...",
           "Das Update konnte nicht installiert werden. Die installierte Version bleibt unverändert.\n\n{}",
           "Schließe das Spiel vor dem Update."],
    "it": ["AGGIORNA A {}", "Versione {} disponibile. Salvataggi e impostazioni vengono mantenuti.",
           "Installare la versione {} (download di {} MB)?\n\nSalvataggi, impostazioni e cache degli shader vengono "
           "mantenuti. Il launcher si chiude, installa l'aggiornamento e si riapre.",
           "Download dell'aggiornamento... {}", "Installazione dell'aggiornamento...",
           "Impossibile installare l'aggiornamento. La versione installata non cambia.\n\n{}",
           "Chiudi il gioco prima di aggiornare."],
    "pl": ["AKTUALIZUJ DO {}", "Dostępna wersja {}. Zapisy i ustawienia zostaną zachowane.",
           "Zainstalować wersję {} (pobieranie {} MB)?\n\nZapisy, ustawienia i pamięć podręczna shaderów zostaną "
           "zachowane. Launcher zamknie się, zainstaluje aktualizację i uruchomi ponownie.",
           "Pobieranie aktualizacji... {}", "Instalowanie aktualizacji...",
           "Nie udało się zainstalować aktualizacji. Zainstalowana wersja się nie zmienia.\n\n{}",
           "Zamknij grę przed aktualizacją."],
    "ru": ["ОБНОВИТЬ ДО {}", "Доступна версия {}. Сохранения и настройки останутся.",
           "Установить версию {} (загрузка {} МБ)?\n\nСохранения, настройки и кэш шейдеров останутся. "
           "Лаунчер закроется, установит обновление и откроется снова.",
           "Загрузка обновления... {}", "Установка обновления...",
           "Не удалось установить обновление. Установленная версия не изменилась.\n\n{}",
           "Закройте игру перед обновлением."],
    "ja": ["{} に更新", "バージョン {} が利用可能です。セーブと設定は保持されます。",
           "バージョン {} をインストールしますか?({} MB のダウンロード)\n\nセーブ、設定、シェーダーキャッシュは保持されます。"
           "ランチャーは閉じてアップデートをインストールし、再び開きます。",
           "アップデートをダウンロード中... {}", "アップデートをインストール中...",
           "アップデートをインストールできませんでした。インストール済みのバージョンは変わりません。\n\n{}",
           "アップデートの前にゲームを閉じてください。"],
}
for _code, _values in UPDATE_TABLE.items():
    TEXTS[_code].update(zip(UPDATE_KEYS, _values))
# Shown on PLAY (which then stops) when the update was merged into the game folder but its eboot.bin is still 1.00's
# (tools/probe_tlou.py merged_with_base_executable); {} is the game folder's name.
MERGED_TEXT = {
    "pt": "Os arquivos da atualização 1.11 foram mesclados nesta pasta, mas o eboot.bin ainda é o da versão 1.00, "
          "e o port só roda o executável da 1.11.\n\nCopie eboot.bin, sce_module e sce_sys da atualização por cima "
          "dos do jogo (substituindo os arquivos), ou deixe a atualização numa pasta própria ao lado do jogo ({}-patch).",
    "en": "Update 1.11's files were merged into this folder, but its eboot.bin is still version 1.00's, and the port "
          "only runs 1.11's executable.\n\nCopy the update's eboot.bin, sce_module and sce_sys over the game's "
          "(replacing the files), or keep the update in its own folder next to the game ({}-patch).",
    "es": "Los archivos de la actualización 1.11 se combinaron en esta carpeta, pero su eboot.bin sigue siendo el de "
          "la versión 1.00, y el port solo ejecuta el de la 1.11.\n\nCopia eboot.bin, sce_module y sce_sys de la "
          "actualización sobre los del juego (reemplazando los archivos), o deja la actualización en su propia "
          "carpeta junto al juego ({}-patch).",
    "fr": "Les fichiers de la mise à jour 1.11 ont été fusionnés dans ce dossier, mais son eboot.bin est toujours "
          "celui de la version 1.00, et le port n'exécute que celui de la 1.11.\n\nCopiez eboot.bin, sce_module et "
          "sce_sys de la mise à jour par-dessus ceux du jeu (en remplaçant les fichiers), ou gardez la mise à jour "
          "dans son propre dossier à côté du jeu ({}-patch).",
    "de": "Die Dateien von Update 1.11 wurden in diesen Ordner kopiert, aber die eboot.bin ist noch die von Version "
          "1.00, und der Port startet nur die von 1.11.\n\nKopiere eboot.bin, sce_module und sce_sys des Updates "
          "über die des Spiels (Dateien ersetzen) oder lege das Update in einen eigenen Ordner neben dem Spiel "
          "({}-patch).",
    "it": "I file dell'aggiornamento 1.11 sono stati uniti in questa cartella, ma il suo eboot.bin è ancora quello "
          "della versione 1.00, e il port avvia solo quello della 1.11.\n\nCopia eboot.bin, sce_module e sce_sys "
          "dell'aggiornamento sopra quelli del gioco (sostituendo i file), oppure tieni l'aggiornamento in una "
          "cartella a parte accanto al gioco ({}-patch).",
    "pl": "Pliki aktualizacji 1.11 zostały scalone z tym folderem, ale jego eboot.bin to nadal wersja 1.00, a port "
          "uruchamia tylko plik z 1.11.\n\nSkopiuj eboot.bin, sce_module i sce_sys z aktualizacji na pliki gry "
          "(zastępując je) albo trzymaj aktualizację w osobnym folderze obok gry ({}-patch).",
    "ru": "Файлы обновления 1.11 объединены с этой папкой, но eboot.bin в ней всё ещё от версии 1.00, а порт "
          "запускает только файл версии 1.11.\n\nСкопируйте eboot.bin, sce_module и sce_sys из обновления поверх "
          "файлов игры (с заменой) или держите обновление в отдельной папке рядом с игрой ({}-patch).",
    "ja": "このフォルダーにはアップデート 1.11 のファイルが統合されていますが、eboot.bin はまだバージョン 1.00 のもので、"
          "移植版は 1.11 の実行ファイルでしか動きません。\n\nアップデートの eboot.bin、sce_module、sce_sys をゲームの"
          "ものに上書きコピーするか、アップデートをゲームの隣の専用フォルダー({}-patch)に置いてください。",
}
for _code, _value in MERGED_TEXT.items():
    TEXTS[_code]["merged_old_exe"] = _value


def merged_with_base_executable(game):
    """tools/probe_tlou.py's check; falls back to an inline check when it can't be loaded."""
    try:
        return bool(tool("probe_tlou").merged_with_base_executable(Path(game)))
    except Exception:
        game = Path(game)
        eboot = eboot_path(game)
        patch = find_ci(game, "patch.psarc")
        return patch is not None and patch.is_file() and eboot is not None and base_executable(eboot)


# Under the game folder (Folders window): green when the game's executable is 1.11's or update 1.11 is
# next to it (or chosen), red otherwise.
GAME_UPDATE_KEYS = ("game_update_found", "game_update_missing")
GAME_UPDATE_TEXT = {
    "pt": ["Jogo com atualização v1.11 achada",
           "O executável do jogo não tem a atualização v1.11, e nenhuma pasta com a atualização foi achada ao lado"],
    "en": ["Game with update v1.11 found",
           "The game's executable does not have update v1.11, and no folder with the update was found next to it"],
    "es": ["Juego con actualización v1.11 encontrado",
           "El ejecutable del juego no tiene la actualización v1.11, y no se encontró ninguna carpeta con la "
           "actualización junto a él"],
    "fr": ["Jeu avec mise à jour v1.11 trouvé",
           "L'exécutable du jeu n'a pas la mise à jour v1.11, et aucun dossier contenant la mise à jour n'a été "
           "trouvé à côté"],
    "de": ["Spiel mit Update v1.11 gefunden",
           "Die ausführbare Datei des Spiels hat nicht das Update v1.11, und daneben wurde kein Ordner mit dem "
           "Update gefunden"],
    "it": ["Gioco con aggiornamento v1.11 trovato",
           "L'eseguibile del gioco non ha l'aggiornamento v1.11, e accanto non è stata trovata nessuna cartella "
           "con l'aggiornamento"],
    "pl": ["Znaleziono grę z aktualizacją v1.11",
           "Plik wykonywalny gry nie ma aktualizacji v1.11, a obok nie znaleziono folderu z aktualizacją"],
    "ru": ["Игра с обновлением v1.11 найдена",
           "В исполняемом файле игры нет обновления v1.11, и рядом не найдено папки с обновлением"],
    "ja": ["アップデート v1.11 付きのゲームが見つかりました",
           "ゲームの実行ファイルにはアップデート v1.11 がなく、隣にアップデートのフォルダーも見つかりませんでした"],
}
for _code, _values in GAME_UPDATE_TEXT.items():
    TEXTS[_code].update(zip(GAME_UPDATE_KEYS, _values))


def tool(name):
    """A module of tools/ (probe_tlou, install_update)."""
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        return __import__(name)
    finally:
        sys.path.pop(0)


def sfo_values(path):
    """The entries of a param.sfo (strings and integers); tools/install_update.py's reader, kept here
    because the release package does not ship that tool."""
    data = Path(path).read_bytes()
    if len(data) < 20:
        raise ValueError("param.sfo is too small")
    magic, _, keys, values, count = struct.unpack_from("<IIIII", data)
    if magic != 0x46535000:
        raise ValueError("not a param.sfo")
    found = {}
    for i in range(count):
        key_at, kind, length, _, value_at = struct.unpack_from("<HHIII", data, 20 + i * 16)
        end = data.index(bytes(1), keys + key_at)
        key = data[keys + key_at:end].decode("ascii", "replace")
        raw = data[values + value_at:values + value_at + length]
        if kind == 0x0404:
            if len(raw) < 4:
                raise ValueError("truncated param.sfo integer")
            found[key] = struct.unpack("<I", raw[:4])[0]
        else:
            found[key] = raw.rstrip(bytes(1)).decode("utf-8", "replace")
    return found


def base_executable(eboot):
    """True when `eboot` is version 1.00's executable: it imports sceRemoteplayGetConnectionStatus
    (NID g3PNjYKWqnQ), which 1.11's no longer does (tools/probe_tlou.py base_executable)."""
    try:
        with open(eboot, "rb") as f:
            tail = b""
            while chunk := f.read(1 << 22):
                if b"g3PNjYKWqnQ" in tail + chunk:
                    return True
                tail = chunk[-10:]
    except OSError:
        pass
    return False


def check_update_folder(folder, game):
    """(update folder, None) when `folder` (or its uroot) holds update 1.11 of the game in `game`,
    else (None, (text key, values))."""
    root = resolve_update_folder(folder)
    if root is None:
        return None, ("update_no_files",)
    if root.resolve() == Path(game).resolve():
        return None, ("update_is_game",)
    try:
        upd_sfo = find_ci(root, "sce_sys", "param.sfo")
        base_sfo = find_ci(Path(game), "sce_sys", "param.sfo")
        update = sfo_values(upd_sfo)
        base = sfo_values(base_sfo) if (base_sfo is not None and base_sfo.is_file()) else {}
    except (OSError, ValueError, struct.error, IndexError) as error:
        return None, ("update_sfo_error", str(error))
    if update.get("CATEGORY") != "gp":
        return None, ("update_not_update",)
    if base.get("TITLE_ID") and update.get("TITLE_ID") != base.get("TITLE_ID"):
        return None, ("update_other_game", update.get("TITLE_ID", "?"), base["TITLE_ID"])
    if update.get("APP_VER") != "01.11":
        return None, ("update_version", update.get("APP_VER", "?"))
    return root, None


def find_ci(folder, *parts):
    """Case-insensitive child path lookup inside `folder`, safe against OSError."""
    cur = Path(folder)
    for part in parts:
        try:
            exact = cur / part
            if exact.exists():
                cur = exact
                continue
            target = part.lower()
            match = next((p for p in cur.iterdir() if p.name.lower() == target), None)
        except OSError:
            return None
        if match is None:
            return None
        cur = match
    return cur


def eboot_path(folder):
    """Case-insensitive eboot.bin path inside `folder`, or None."""
    eb = find_ci(folder, "eboot.bin")
    return eb if (eb is not None and eb.is_file()) else None


def resolve_game_folder(selected):
    """Resolve user-selected directory (direct, parent TLOU/, Image0/, or uroot/) to the eboot folder."""
    if not selected:
        return None
    base = Path(selected)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None
    if eboot_path(base) is not None:
        return base
    candidates = [base / "CUSA00552", base / "Image0", base / "uroot"]
    try:
        for child in sorted(base.iterdir()):
            try:
                if child.is_dir() and child not in candidates:
                    candidates.append(child)
            except OSError:
                continue
        for child in list(candidates):
            try:
                if child.is_dir():
                    for sub in sorted(child.iterdir()):
                        if sub.is_dir() and sub not in candidates:
                            candidates.append(sub)
            except OSError:
                continue
    except OSError:
        pass
    preferred, fallback = [], []
    for cand in candidates:
        try:
            if eboot_path(cand) is None:
                continue
            low = cand.name.lower()
            sfo_ok = bool(find_ci(cand, "sce_sys", "param.sfo"))
            is_patch = low.endswith(("-patch", "-update"))
            bucket = fallback if is_patch else preferred
            bucket.append((0 if (sfo_ok and "cusa00552" in low) else (1 if sfo_ok else 2), cand))
        except OSError:
            continue
    if preferred:
        preferred.sort(key=lambda item: item[0])
        return preferred[0][1]
    if fallback:
        fallback.sort(key=lambda item: item[0])
        return fallback[0][1]
    return None


def resolve_update_folder(selected):
    """Resolve selected update folder (uroot/, direct, or immediate child with eboot.bin + param.sfo)."""
    if not selected:
        return None
    base = Path(selected)
    try:
        if not base.is_dir():
            return None
    except OSError:
        return None
    roots = [base / "uroot", base]
    try:
        for child in sorted(base.iterdir()):
            if child.is_dir() and child not in roots:
                roots.append(child)
    except OSError:
        pass
    for root in roots:
        try:
            sfo_file = find_ci(root, "sce_sys", "param.sfo")
            if eboot_path(root) is not None and sfo_file is not None and sfo_file.is_file():
                return root
        except OSError:
            continue
    return None


def found_update(game, folders=None):
    """Explicit update folder if set, else the update found beside the game folder (-patch / -update)."""
    if folders and folders.get("update"):
        resolved = resolve_update_folder(folders["update"])
        if resolved is not None:
            return resolved
    game = Path(game)
    for candidate in (game.parent / (game.name + s) for s in ("-patch", "-update")):
        resolved = resolve_update_folder(candidate)
        if resolved is not None:
            return resolved
    return None


def game_has_update(folders):
    """True when the game folder's own eboot.bin is 1.11's (the update merged in), or when the update
    folder holds update 1.11 of this game."""
    game = game_folder(folders)
    eb = eboot_path(game)
    if eb is not None and not base_executable(eb):
        return True
    update = found_update(game, folders)
    return update is not None and check_update_folder(update, game)[1] is None

BG = "#0a0c10"
SIDEBAR_BG = "#0f131b"
PANEL = "#141923"
CARD_BG = "#141923"
CARD_ALT = "#1b2230"
BORDER = "#242c3d"
TEXT = "#f1f5f9"
MUTED = "#94a3b8"
SUBTLE = "#64748b"
ACCENT = "#e09f3e"
ACCENT_HOT = "#f2b857"
DISABLED = "#272e3d"
ERROR = "#f87171"
OK = "#4ade80"
INFO = "#38bdf8"


def read_ini(path=None):
    """{key: value} of the settings file; {} when it does not exist yet."""
    path = path or INI
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def write_ini(changes, path=None):
    """Sets these keys in place; every other line, comments included, stays as it is."""
    path = path or INI
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
    left = dict(changes)
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in left:
            lines[i] = f"{key}={left.pop(key)}"
    lines += [f"{key}={value}" for key, value in left.items()]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    os.replace(temporary, path)


def read_controls(ini):
    """{action: [(kind, name) or None] * CONTROL_SLOTS}: the defaults with the file's maps applied as
    runtime_pad.c applies them (an action's first entry in a map replaces its sources of that kind)."""
    bindings = {action: list(sources) for action, sources in DEFAULT_CONTROLS.items()}
    keys_only = {action for _, rows in CONTROLS for action, _, only in rows if only}
    for kind, spec in (("key", ini.get("key_map", "")), ("mouse", ini.get("mouse_map", ""))):
        replaced = set()
        for entry in spec.split(","):
            if "=" not in entry:
                continue
            action, name = (part.strip() for part in entry.split("=", 1))
            action = "touchpad_left" if action.lower() == "touchpad" else action.lower()
            if kind == "mouse":
                name = name.lower()
            if action not in bindings or (kind == "mouse" and (action in keys_only or name and name not in MOUSE_NAMES)):
                continue
            if action not in replaced:
                replaced.add(action)
                bindings[action] = [s for s in bindings[action] if s[0] != kind]
            if name:
                bindings[action].append((kind, name))
    return {action: (sources + [None] * CONTROL_SLOTS)[:CONTROL_SLOTS] for action, sources in bindings.items()}


def control_maps(bindings):
    """The key_map and mouse_map values of these bindings: complete, every action listed ("id=" for
    none), like the in-game menu writes them."""
    keys_only = {action for _, rows in CONTROLS for action, _, only in rows if only}
    keys, mouse = [], []
    for action, sources in bindings.items():
        names = {kind: [s[1] for s in sources if s and s[0] == kind] for kind in ("key", "mouse")}
        keys += [f"{action}={name}" for name in names["key"]] or [f"{action}="]
        if action not in keys_only:
            mouse += [f"{action}={name}" for name in names["mouse"]] or [f"{action}="]
    return ",".join(keys), ",".join(mouse)


def _linux_backend():
    """Which window system the launcher's Tk runs on, 'x11' or 'wayland'. It only decides how
    Tk's event.keycode is numbered: X11 key codes are Linux input key codes plus 8."""
    if os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        return "wayland"
    return "x11"


def _linux_key_name(keysym, keycode):
    """The SDL name of a Linux key Tk reported: the name the game's SDL3 driver assigns to the
    physical key, so a bind made here works in game and matches a bind made on Windows.

    Tk reports the character a key types and the X keysym name for the rest, both of which
    depend on the keyboard layout; the game's SDL3 X11/Wayland drivers instead number keys by
    hardware key code (event.keycode) through SDL3's xfree86_scancode_table2. The launcher
    follows that: the physical position names the keys that type a character, the keysym names
    the rest, and when the two disagree the keysym wins for non-character keys, exactly as
    SDL3's X11_InitKeyboard does - dead keys, accents and ISO/AZERTY boards included.
    """
    if not isinstance(keysym, str):
        return None
    sym = None if len(keysym) == 1 else LINUX_KEYSYM_NAMES.get(keysym)
    pos = None
    if isinstance(keycode, int):
        code = keycode - 8 if _linux_backend() == "x11" else keycode
        pos = LINUX_XFREE86_2.get(code)
    if pos is None:
        return sym if sym is not None else LINUX_CHAR_NAMES.get(keysym)
    if sym is None or sym == pos:
        return pos
    # Position and keysym disagree: SDL3 keeps the position for character keys (and for the
    # fixed modifier keys) and follows the keysym for the other non-character keys.
    if sym not in LINUX_CHAR_SC and sym not in ("Escape", "CapsLock", "Numlock", "Left Shift",
                                                "Right Shift", "Left Ctrl", "Right Ctrl",
                                                "Left Alt", "Right Alt", "Left GUI", "Right GUI"):
        return sym
    return pos


def key_from_event(keysym, keycode):
    """The SDL name of a key Tk reported (keycode: the Windows virtual key on Windows, the X11
    or Wayland key code on Linux); None if unknown."""
    if keysym in KEYSYM_NAMES:
        return KEYSYM_NAMES[keysym]
    if sys.platform == "win32":
        try:
            scan = ctypes.windll.user32.MapVirtualKeyW(keycode, 0)   # MAPVK_VK_TO_VSC
        except (AttributeError, OSError):
            return None
        return SCAN_NAMES.get(scan)
    return _linux_key_name(keysym, keycode)


def key_label(name):
    """A key's text in Portuguese (translated by the caller): the character the player's keyboard
    layout has at that place for letters, digits and signs, else the SDL name."""
    if name in KEY_LABELS:
        return KEY_LABELS[name]
    scan = next((s for s, n in SCAN_NAMES.items() if n.lower() == name.lower()), None)
    if scan is not None and len(SCAN_NAMES[scan]) == 1:
        try:
            user32 = ctypes.windll.user32
            char = user32.MapVirtualKeyW(user32.MapVirtualKeyW(scan, 1), 2) & 0x7FFF   # VSC_TO_VK, VK_TO_CHAR
            if char > 32:
                return chr(char).upper()
        except (AttributeError, OSError):
            pass
    return name.upper() if len(name) == 1 else name


def read_switches(path=None):
    path = path or SWITCHES
    values = dict(DEFAULT_SWITCHES)
    try:
        for k, v in json.loads(path.read_text(encoding="utf-8")).items():
            if k == "low_vram":
                values[k] = v if v in LOW_VRAM.values() else "auto"
            elif k in DEFAULT_SWITCHES:
                values[k] = bool(v)
    except (OSError, ValueError):
        pass
    return values


def read_overrides(path=None):
    """The debug menu's startup options that differ from their defaults: {variable: value}."""
    known = {option[1]: option[2:4] for _, options in STARTUP for option in options}
    for name, on_val, off_val in HARDWARE_OVERRIDES:
        known[name] = (on_val, off_val)
    try:
        saved = json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("overrides", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in saved.items() if k in known and v in known[k]}


def read_ui_language(path=None):
    try:
        saved = json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("ui_language")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_LANGUAGE
    return saved if saved in TEXTS else DEFAULT_LANGUAGE


def read_auto_hardware_done(path=None):
    try:
        saved = json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("auto_hardware_configured", False)
    except (OSError, ValueError, AttributeError):
        return False
    return bool(saved)


def read_ui_font_scale(path=None):
    """Reads saved launcher UI font percentage (85-150, default 100)."""
    try:
        val = int(json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("ui_font_scale", 100))
        return max(85, min(150, val))
    except (OSError, ValueError, TypeError, AttributeError):
        return 100


def read_auto_update_check(path=None):
    """Whether startup GitHub update prompt is enabled (defaults to True)."""
    try:
        val = json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("auto_update_check", True)
        return bool(val)
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def read_folders(path=None):
    """{key: folder} chosen in the launcher; a missing or empty one is the default."""
    try:
        saved = json.loads((path or SWITCHES).read_text(encoding="utf-8")).get("folders", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in saved.items() if k in FOLDERS and isinstance(v, str) and v} if isinstance(saved, dict) else {}


def game_folder(folders):
    return Path(folders.get("game") or GAME)


def discover_game_folder(folders=None, require_eboot=True):
    """Finds the CUSA00552 folder cleanly without hardcoded machine paths."""
    folders = folders or {}
    candidates = []
    if folders.get("game"):
        candidates.append(Path(folders["game"]))
    candidates.extend([GAME, ROOT / "CUSA00552"])
    search_roots = [ROOT.parent]
    for sub in ("Desktop", "Escritorio", "Games", "Downloads"):
        d = Path.home() / sub
        if d not in search_roots:
            search_roots.append(d)
    for base_dir in search_roots:
        try:
            if not base_dir.is_dir():
                continue
            for child in sorted(base_dir.iterdir()):
                try:
                    if child.is_dir():
                        cand = child / "CUSA00552"
                        if cand.is_dir() and cand not in candidates:
                            candidates.append(cand)
                        elif child.name.upper() == "CUSA00552" and child not in candidates:
                            candidates.append(child)
                except OSError:
                    continue
        except OSError:
            continue
    for cand in candidates:
        try:
            if require_eboot:
                resolved = resolve_game_folder(cand)
                if resolved is not None:
                    return resolved
            elif any((find_ci(cand, *Path(rel).parts) or cand / rel).is_file() for rel in (*ART, GAME_ICON)):
                return cand
        except OSError:
            continue
    return None


def game_command(python, folders, seconds=0):
    """The probe's command line; a default folder is not passed (--saves also changes what it records)."""
    command = [python, "tools/probe_tlou.py", "--boot", "--seconds", str(seconds)]
    if folders.get("game"):
        command += ["--game", folders["game"]]
    if folders.get("saves"):
        command += ["--saves", folders["saves"]]
    return command


def _existing_dir(path_str):
    """Returns `path_str` or its nearest existing parent directory (safe for filedialog initialdir)."""
    if path_str:
        cur = Path(path_str)
        for cand in (cur, *cur.parents):
            try:
                if cand.is_dir():
                    return cand
            except OSError:
                continue
    return ROOT if ROOT.is_dir() else Path.home()


def load_art(width, height, game=None):
    """The dump's key art, covering width x height and kept to its right edge; None without it."""
    folder = Path(game) if game else None
    candidates = [folder] if folder else []
    fallback = discover_game_folder(require_eboot=False)
    if fallback and fallback not in candidates:
        candidates.append(fallback)
    path = None
    for f in candidates:
        if not f:
            continue
        for rel in ART:
            match = find_ci(f, *Path(rel).parts)
            if match is not None and match.is_file():
                path = match
                break
        if path is not None:
            break
    if path is None:
        return None
    try:
        from PIL import Image, ImageTk
        image = Image.open(path).convert("RGB")
        scale = max(width / image.width, height / image.height)
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
        left, top = image.width - width, (image.height - height) // 2
        return ImageTk.PhotoImage(image.crop((left, top, left + width, top + height)))
    except ImportError:
        return tk.PhotoImage(file=str(path)).zoom(2).subsample(3)   # 1920x1080 -> 1280x720
    except (OSError, ValueError):
        return None


def starter_exe():
    """TLOU Launcher.exe: at the top of a package, beside this file in the repository."""
    return next((p for p in (ROOT / "TLOU Launcher.exe", HERE / "TLOU Launcher.exe") if p.is_file()), None)

def game_exe():
    """TLOU Game.exe: at the top of a package, beside this file in the repository."""
    return next((p for p in (ROOT / "TLOU Game.exe", HERE / "TLOU Game.exe") if p.is_file()), None)

def make_game_ico(game, destination):
    """The dump's icon as an .ico for the shortcut; False without the picture or Pillow."""
    picture = find_ci(Path(game), *Path(GAME_ICON).parts)
    if picture is None or not picture.is_file():
        return False
    try:
        from PIL import Image
        destination.parent.mkdir(parents=True, exist_ok=True)
        Image.open(picture).convert("RGBA").save(destination, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    except (ImportError, OSError, ValueError):
        return False
    return True


def make_shortcut(link, target, icon):
    """A Windows shortcut through the shell's own COM object: the paths go by environment."""
    command = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:TLOU_LINK); $s.TargetPath = $env:TLOU_TARGET; "
               "$s.WorkingDirectory = $env:TLOU_DIR; $s.IconLocation = $env:TLOU_ICON; $s.Save()")
    env = dict(os.environ, TLOU_LINK=str(link), TLOU_TARGET=str(target), TLOU_DIR=str(Path(target).parent), TLOU_ICON=str(icon))
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], env=env, timeout=30,
                              capture_output=True, creationflags=0x08000000).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def game_shortcut(game):
    """In a package, whose exe has no icon: a shortcut beside it with the icon of the player's game."""
    launcher_exe = starter_exe()
    g_exe = game_exe()

    if (launcher_exe is None or ICON.is_file()) or (g_exe is None or ICON.is_file()):
        return False
    ico = USER / "game-icon.ico"
    return make_game_ico(game, ico) and make_shortcut(launcher_exe.with_name("The Last of Us Remastered Launcher.lnk"), launcher_exe, ico) and make_shortcut(g_exe.with_name("The Last of Us Remastered.lnk"), g_exe, ico)


def toggle_mask(disabled):
    return sum(set(disabled))


def write_toggles(mask, path=None):
    """Writes the live toggles for the running game (read every 250 ms)."""
    path = path or TOGGLE_FILE
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(str(mask), encoding="ascii")
    os.replace(temporary, path)


def game_env(switches, base=None, overrides=None, folders=None):
    """The environment of a run with these switches."""
    env = dict(os.environ if base is None else base)
    overrides = overrides or {}
    env.update(overrides)
    if gow3_data is not None:
        gow3_data.apply_intel_linux_defaults(env)
    # This host's game build runs at the wrong speed with the monotonic fallback;
    # preserve the calibrated native clock unless Startup explicitly disables it.
    env["GOW3_NATIVE_TSC"] = overrides.get("GOW3_NATIVE_TSC", "1")
    env["GOW3_GUEST_PRIORITY"] = overrides.get("GOW3_GUEST_PRIORITY", "1")
    if folders and folders.get("cache"):
        env["GOW3_GPU_CACHE_DIR"] = folders["cache"]
    if folders and folders.get("update"):
        upd = resolve_update_folder(folders["update"]) or Path(folders["update"])
        env["TLOU_UPDATE"] = str(upd)
    env["TLOU_JOB_SLEEP"] = "1" if switches["job_sleep"] else "0"
    env["TLOU_PRO_SHADOWS"] = "1" if switches["pro_shadows"] else "0"
    env["TLOU_AMBIENT_SHADOWS"] = "half" if switches.get("ambient_half", True) else "quarter"
    env["GOW3_QUARTER_DEPTH"] = "1" if switches.get("quarter_depth", True) else "0"
    env["GOW3_VOLUMETRIC_RAYS"] = "1" if switches.get("volumetric_rays", False) else "0"
    env["GOW3_LOW_VRAM"] = {"on": "1", "off": "0"}.get(switches.get("low_vram", "auto"), "auto")
    if switches["background_shaders"]:
        # Draws are skipped while their pipeline compiles: it pauses less. It flashed white and
        # crashed the game on 22 Oct 2026 and this switch turns it off if that comes back.
        env["GOW3_ASYNC_SHADERS"] = "1"
        env["GOW3_ASYNC_SHADERS_LOCKED"] = "0"
    if switches["profile"]:
        env.update(PROFILE_ENV)
    return env


# The game's shader and pipeline caches in the cache folder: <serial> (shaders and pipeline
# binaries), <serial>.gpu-<n> (another GPU's, kept aside) and <serial>.zip (archived mode). Only
# these are cleared, never the rest of a folder the player chose.
CACHE_SERIAL = "CUSA00552"


def precompile_cache_cmd(cache_dir, game_dir=None, resolution=None, json_path=None, progress=True):
    """Build the command invoking tools/precompile_shaders.py to compile full-game shaders & warm cache."""
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "precompile_shaders.py"),
        "--cache-dir",
        str(Path(cache_dir) / CACHE_SERIAL),
        "--serial",
        CACHE_SERIAL,
        "--compile-gcn",
        "--all-psarcs",
        "--warm-cache",
        "--migrate-profile",
    ]
    if progress:
        cmd.append("--progress")
    resolved_game = resolve_game_folder(game_dir) if game_dir else None
    if resolved_game is not None:
        cmd += ["--game", str(resolved_game)]
    if resolution:
        cmd += ["--resolution", str(resolution)]
    if json_path:
        cmd += ["--json", str(json_path)]
    return cmd


def _parse_precompile_progress(line):
    """Parse 'PROGRESS <phase> <done> <total>' line if present."""
    if not line.startswith("PROGRESS "):
        return None
    parts = line.split()
    if len(parts) < 4:
        return None
    try:
        return parts[1], int(parts[2]), int(parts[3])
    except ValueError:
        return None


def run_precompile_cache(cache_dir, game_dir=None, resolution=None, progress_cb=None):
    """Run offline shader/pipeline precompilation and return (ok, stats_or_error)."""
    script = ROOT / "tools" / "precompile_shaders.py"
    if not script.is_file():
        return False, {"error": f"Missing {script}"}
    env = dict(os.environ)
    if gow3_data is not None:
        gow3_data.apply_intel_linux_defaults(env)
    env.setdefault("GOW3_DIRECT_MEMORY_ACCESS", "1")
    env.setdefault("GOW3_GPU_LOG", "off")
    env["PYTHONUNBUFFERED"] = "1"
    with tempfile.TemporaryDirectory(prefix="tlou-ui-precompile-") as tmp:
        report = Path(tmp) / "warm.json"
        cmd = precompile_cache_cmd(cache_dir, game_dir=game_dir, resolution=resolution, json_path=report)
        kwargs = {
            "env": env,
            "cwd": str(ROOT),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "bufsize": 1,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(cmd, **kwargs)
        tail = []
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            parsed = _parse_precompile_progress(line)
            if parsed is not None:
                if progress_cb is not None:
                    progress_cb(*parsed)
            elif line:
                tail.append(line)
                if len(tail) > 40:
                    tail.pop(0)
        rc = proc.wait()
        if rc != 0 or not report.is_file():
            err = "\n".join(tail).strip() or f"exit {rc}"
            return False, {"error": err}
        data = json.loads(report.read_text(encoding="utf-8"))
        gcn = data.get("gcn", {})
        warm = data.get("warm", {})
        gcn_ok = max(int(gcn.get("vk_pipelines_ok", 0)), int(gcn.get("vk_modules_ok", 0))) or int(gcn.get("compiled", 0))
        gcn_total = int(gcn.get("total", 0))
        warm_ok = int(warm.get("pipelines_warmed", 0))
        warm_total = int(warm.get("pipelines_total", 0))
        packed = int(warm.get("shaders_packed", 0)) + int(warm.get("binaries_packed", 0))
        return True, {
            "pipelines": gcn_ok + warm_ok,
            "pipelines_total": gcn_total + warm_total,
            "gcn_compiled": int(gcn.get("compiled", 0)),
            "gcn_ok": gcn_ok,
            "gcn_total": gcn_total,
            "warm_ok": warm_ok,
            "warm_total": warm_total,
            "packed": packed,
            "secs": float(data.get("elapsed_s", 0.0)),
        }


def cache_entries(folder):
    try:
        return sorted(p for p in Path(folder).iterdir()
                      if p.name == CACHE_SERIAL or p.name.startswith(CACHE_SERIAL + "."))
    except OSError:
        return []


def recycle(paths):
    """Moves the paths to the Recycle Bin (SHFileOperationW, FO_DELETE with FOF_ALLOWUNDO): never a
    permanent delete. True when it worked."""
    if not paths:
        return True
    if sys.platform != "win32":
        # The desktop's trash (gio, freedesktop.org Trash spec) when there is one; without it
        # these are deleted, as they are the player's regenerable shader and pipeline caches.
        import shutil

        gio = shutil.which("gio")
        if gio:
            try:
                if subprocess.run([gio, "trash", "--", *map(str, paths)], capture_output=True).returncode == 0:
                    return True
            except OSError:
                pass
        for path in paths:
            if not Path(path).exists():
                continue   # already in the trash (gio moved part of the list)
            try:
                if Path(path).is_dir():
                    shutil.rmtree(path)
                else:
                    Path(path).unlink()
            except OSError:
                return False
        return True
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    fo_delete, fof_silent, fof_noconfirmation, fof_allowundo, fof_noerrorui = 3, 0x4, 0x10, 0x40, 0x400
    files = "".join(str(Path(p).resolve()) + "\0" for p in paths) + "\0"
    op = SHFILEOPSTRUCTW(None, fo_delete, files, None,
                         fof_silent | fof_noconfirmation | fof_allowundo | fof_noerrorui, False, None, None)
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return result == 0 and not op.fAnyOperationsAborted and not any(Path(p).exists() for p in paths)


def python_exe():
    """python.exe beside this interpreter (pythonw has no output for the scripts it runs)."""
    candidate = Path(sys.executable).with_name("python.exe")
    return str(candidate if candidate.is_file() else sys.executable)


def game_running():
    if sys.platform == "win32":
        no_window = 0x08000000
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq gow3-probe.exe", "/NH"], capture_output=True,
                                 text=True, errors="replace", creationflags=no_window).stdout
        except OSError:
            return False
        return "gow3-probe" in out
    try:
        return subprocess.run(["pgrep", "-x", "gow3-probe"], capture_output=True).returncode == 0
    except OSError:
        return False


def key_for(options, value, fallback):
    return next((label for label, v in options.items() if v == value), fallback)


# The Controller tab reads the controller with the game's own SDL3 (gow3_pc/out in a Windows
# package, MSYS2's CLANG64 in a Windows source tree, the distro's on Linux), and only while the tab is shown.
SDL_INIT_GAMEPAD = 0x2000
# SDL_GamepadButton 0..14 (south east west north back guide start, sticks, shoulders, d-pad) and 20.
SDL_BUTTONS = ("cross", "circle", "square", "triangle", "share", "ps", "options", "l3", "r3", "l1", "r1",
               "up", "down", "left", "right")
SDL_TOUCHPAD, SDL_MISC1 = 20, 15   # MISC1: Share/Capture on Xbox Series pads, the game's shake


def sdl_candidates():
    yield ROOT / "gow3_pc/out/SDL3.dll"
    yield Path(os.environ.get("MSYS2_ROOT", "C:/msys64")) / "clang64/bin/SDL3.dll"
    if sys.platform != "win32":
        # The distro's SDL3: the Linux package does not ship it (it is the distro's, documented in
        # licenses/THIRD-PARTY.txt), so it is the loader's name resolved against the system.
        yield "libSDL3.so.0"


class PadReader:
    """The first connected controller through SDL3. ready is False without the library (SDL3.dll
    on Windows, the distro's libSDL3.so.0 on Linux)."""
    sdl = None

    @classmethod
    def library(cls):
        if cls.sdl is None:
            cls.sdl = False
            for path in sdl_candidates():
                if not Path(path).is_file() and sys.platform == "win32":
                    continue
                try:
                    sdl = ctypes.CDLL(str(path))
                except OSError:
                    continue
                c = ctypes
                for name, result, arguments in (
                        ("SDL_SetHint", c.c_bool, [c.c_char_p, c.c_char_p]),
                        ("SDL_InitSubSystem", c.c_bool, [c.c_uint32]), ("SDL_QuitSubSystem", None, [c.c_uint32]),
                        ("SDL_GetGamepads", c.POINTER(c.c_uint32), [c.POINTER(c.c_int)]), ("SDL_free", None, [c.c_void_p]),
                        ("SDL_OpenGamepad", c.c_void_p, [c.c_uint32]), ("SDL_CloseGamepad", None, [c.c_void_p]),
                        ("SDL_GamepadConnected", c.c_bool, [c.c_void_p]), ("SDL_GetGamepadName", c.c_char_p, [c.c_void_p]),
                        ("SDL_UpdateGamepads", None, []), ("SDL_FlushEvents", None, [c.c_uint32, c.c_uint32]),
                        ("SDL_GetGamepadButton", c.c_bool, [c.c_void_p, c.c_int]),
                        ("SDL_GetGamepadAxis", c.c_int16, [c.c_void_p, c.c_int]),
                        ("SDL_RumbleGamepad", c.c_bool, [c.c_void_p, c.c_uint16, c.c_uint16, c.c_uint32]),
                        # The accelerometer (shakes: ShakeDetector, as runtime_pad.c).
                        ("SDL_GamepadHasSensor", c.c_bool, [c.c_void_p, c.c_int]),
                        ("SDL_GamepadSensorEnabled", c.c_bool, [c.c_void_p, c.c_int]),
                        ("SDL_SetGamepadSensorEnabled", c.c_bool, [c.c_void_p, c.c_int, c.c_bool]),
                        ("SDL_GetGamepadSensorData", c.c_bool, [c.c_void_p, c.c_int, c.POINTER(c.c_float), c.c_int]),
                        # Raw joysticks (JoystickReader: the DirectInput remap window).
                        ("SDL_GetJoysticks", c.POINTER(c.c_uint32), [c.POINTER(c.c_int)]),
                        ("SDL_IsGamepad", c.c_bool, [c.c_uint32]),
                        ("SDL_OpenJoystick", c.c_void_p, [c.c_uint32]), ("SDL_CloseJoystick", None, [c.c_void_p]),
                        ("SDL_JoystickConnected", c.c_bool, [c.c_void_p]),
                        ("SDL_GetJoystickID", c.c_uint32, [c.c_void_p]),
                        ("SDL_GetJoystickName", c.c_char_p, [c.c_void_p]),
                        ("SDL_GetNumJoystickAxes", c.c_int, [c.c_void_p]),
                        ("SDL_GetNumJoystickButtons", c.c_int, [c.c_void_p]),
                        ("SDL_GetNumJoystickHats", c.c_int, [c.c_void_p]),
                        ("SDL_GetJoystickAxis", c.c_int16, [c.c_void_p, c.c_int]),
                        ("SDL_GetJoystickButton", c.c_bool, [c.c_void_p, c.c_int]),
                        ("SDL_GetJoystickHat", c.c_uint8, [c.c_void_p, c.c_int]),
                        ("SDL_GetJoystickAxisInitialState", c.c_bool,
                         [c.c_void_p, c.c_int, c.POINTER(c.c_int16)]),
                        ("SDL_UpdateJoysticks", None, [])):
                    function = getattr(sdl, name)
                    function.restype, function.argtypes = result, arguments
                cls.sdl = sdl
                break
        return cls.sdl or None

    def __init__(self):
        self.pad = None
        self.shake, self.has_motion = ShakeDetector(1.2), False
        sdl = self.library()
        self.ready = False
        if sdl:
            # No SDL window here: without this a controller is read only while one has focus.
            sdl.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
            self.ready = bool(sdl.SDL_InitSubSystem(SDL_INIT_GAMEPAD))

    def state(self):
        """(name, {pressed buttons}, (lx, ly, rx, ry) in -1..1, (l2, r2) in 0..1), or None without a controller."""
        if not self.ready:
            return None
        sdl = self.sdl
        sdl.SDL_UpdateGamepads()            # also finds controllers connected since
        sdl.SDL_FlushEvents(0, 0xFFFF)      # nobody reads the event queue here
        if self.pad and not sdl.SDL_GamepadConnected(self.pad):
            sdl.SDL_CloseGamepad(self.pad)
            self.pad = None
        if not self.pad:
            count = ctypes.c_int(0)
            ids = sdl.SDL_GetGamepads(ctypes.byref(count))
            if ids:
                if count.value > 0:
                    self.pad = sdl.SDL_OpenGamepad(ids[0])
                sdl.SDL_free(ids)
            if not self.pad:
                return None
        pad = self.pad
        pressed = {name for i, name in enumerate(SDL_BUTTONS) if sdl.SDL_GetGamepadButton(pad, i)}
        if sdl.SDL_GetGamepadButton(pad, SDL_TOUCHPAD):
            pressed.add("touchpad")
        if sdl.SDL_GetGamepadButton(pad, SDL_MISC1):
            pressed.add("shake")
        # Shaken for real: the game counts it as the shake too (runtime_pad.c, threshold 1.2 g).
        motion = accelerometer(sdl, pad)
        self.has_motion = motion is not None
        if motion is not None and self.shake.update(motion):
            pressed.add("shake")
        axes = tuple(max(-1.0, sdl.SDL_GetGamepadAxis(pad, i) / 32767) for i in range(4))
        triggers = tuple(max(0.0, sdl.SDL_GetGamepadAxis(pad, i) / 32767) for i in (4, 5))
        name = (sdl.SDL_GetGamepadName(pad) or b"").decode("utf-8", "replace")
        return name, pressed, axes, triggers

    def rumble(self, seconds):
        if self.ready and self.pad:
            self.sdl.SDL_RumbleGamepad(self.pad, 0xC000, 0xC000, int(seconds * 1000))

    def close(self):
        if self.ready:
            if self.pad:
                self.sdl.SDL_RumbleGamepad(self.pad, 0, 0, 0)
                self.sdl.SDL_CloseGamepad(self.pad)
            self.sdl.SDL_QuitSubSystem(SDL_INIT_GAMEPAD)
        self.pad, self.ready = None, False


# DirectInput controllers (gow3_pc/src/runtime_pad.c current_joystick): read as raw joysticks, their
# buttons and axes by number. tlou.ini: dinput (1: controllers SDL has no mapping for, force: every
# controller, 0: off), dinput_buttons (the PS4 button of each joystick button in order, "-" for
# none) and dinput_axes ("<left x>,<left y>,<right x>,<right y>", -1 for none).
# The buttons, then the d-pad: a pad whose d-pad is buttons maps them; its hat is always the d-pad.
DINPUT_ACTIONS = [action for group, rows in CONTROLS if group == "Botões" for action, _, _ in rows]
DINPUT_DPAD = [action for group, rows in CONTROLS if group == "Direcional" for action, _, _ in rows]
DINPUT_ACTIONS += DINPUT_DPAD
DINPUT_DEFAULT_BUTTONS = ("square,cross,circle,triangle,l1,r1,l2,r2,touchpad_right,options,l3,r3,-,"
                          "touchpad_left")
# dinput_axes in order: the sticks, L2 and R2 (-1: the triggers are buttons), then the shake axis
# (moved back and forth fast it shakes the controller; -1: none).
DINPUT_STICKS = ("Stick esquerdo, horizontal", "Stick esquerdo, vertical", "Stick direito, horizontal",
                 "Stick direito, vertical")
DINPUT_DEFAULT_AXES = [0, 1, 2, 3, -1, -1, -1]
DINPUT_AXIS_ACTIONS = {"l2": 4, "r2": 5, "shake": 6}   # buttons that may be an axis instead


def dinput_buttons(text):
    """{action: joystick button} of a dinput_buttons value (the default without one)."""
    names = [n.strip().lower() for n in (text or DINPUT_DEFAULT_BUTTONS).split(",")]
    found = {}
    for index, name in enumerate(names):
        name = "touchpad_left" if name == "touchpad" else name
        if name in DINPUT_ACTIONS and name not in found:
            found[name] = index
    return found


def dinput_buttons_text(buttons):
    """The dinput_buttons value of {action: joystick button}."""
    names = ["-"] * (max(buttons.values(), default=-1) + 1)
    for action, index in buttons.items():
        names[index] = action
    return ",".join(names) or "-"


def dinput_axes(text):
    """The seven axes of a dinput_axes value (four sticks, two triggers, the shake axis)."""
    try:
        axes = [int(v) for v in text.split(",")] if text else []
    except ValueError:
        axes = []
    if len(axes) in (4, 6):
        axes += [-1] * (7 - len(axes))
    return axes if len(axes) == 7 else list(DINPUT_DEFAULT_AXES)


class ShakeDetector:
    """runtime_pad.c shake_detect: how far a value (a number, or the accelerometer's vector in g)
    moved, decaying over 150 ms, and how many strong moves in a row (over 300 ms); past
    `threshold` with 2.5 of them the shake holds 0.4 s more."""

    def __init__(self, threshold):
        self.threshold, self.last, self.activity, self.swings, self.time, self.until = \
            threshold, None, 0.0, 0.0, 0.0, 0.0

    def update(self, value):
        now = time.monotonic()
        value = tuple(value) if isinstance(value, (tuple, list)) else (value,)
        if self.last is not None:
            dt = now - self.time
            moved = math.sqrt(sum((a - b) ** 2 for a, b in zip(value, self.last)))
            self.activity = self.activity * math.exp(-dt / 0.15) + moved
            self.swings = self.swings * math.exp(-dt / 0.3) + (1.0 if moved > 0.2 * self.threshold else 0.0)
        self.last, self.time = value, now
        if self.activity > self.threshold and self.swings >= 2.5:
            self.until = now + 0.4
        return now < self.until


SDL_SENSOR_ACCEL, SDL_STANDARD_GRAVITY = 1, 9.80665


def accelerometer(sdl, pad):
    """The gamepad's accelerometer in g after turning it on, or None without one."""
    if not sdl.SDL_GamepadHasSensor(pad, SDL_SENSOR_ACCEL):
        return None
    if not sdl.SDL_GamepadSensorEnabled(pad, SDL_SENSOR_ACCEL):
        sdl.SDL_SetGamepadSensorEnabled(pad, SDL_SENSOR_ACCEL, True)
    data = (ctypes.c_float * 3)()
    if not sdl.SDL_GetGamepadSensorData(pad, SDL_SENSOR_ACCEL, data, 3):
        return None
    return tuple(v / SDL_STANDARD_GRAVITY for v in data)


class JoystickReader:
    """A controller read as a raw joystick. pick: "unmapped" the first one SDL has no gamepad mapping
    for (the game's dinput=1), "any" the first one (dinput=force), "prefer_unmapped" the first
    unmapped one, else the first one (the remap window). ready is False without SDL3.dll."""

    def __init__(self, pick="prefer_unmapped"):
        self.stick, self.pick = None, pick
        # A controller SDL recognizes also opens as a gamepad: its accelerometer in g (None without).
        self.gamepad, self.motion = None, None
        sdl = PadReader.library()
        self.ready = False
        if sdl:
            sdl.SDL_SetHint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
            self.ready = bool(sdl.SDL_InitSubSystem(SDL_INIT_GAMEPAD))

    def state(self):
        """(name, mapped by SDL, [axes in -1..1], {pressed buttons}, hat), or None without a controller."""
        if not self.ready:
            return None
        sdl = PadReader.sdl
        sdl.SDL_UpdateJoysticks()
        sdl.SDL_FlushEvents(0, 0xFFFF)
        if self.stick and not sdl.SDL_JoystickConnected(self.stick):
            sdl.SDL_CloseJoystick(self.stick)
            self.stick = None
            if self.gamepad:
                sdl.SDL_CloseGamepad(self.gamepad)
                self.gamepad = None
        self.motion = None
        if not self.stick:
            count = ctypes.c_int(0)
            ids = sdl.SDL_GetJoysticks(ctypes.byref(count))
            if ids:
                found = [ids[i] for i in range(count.value)]
                sdl.SDL_free(ids)
                unmapped = [i for i in found if not sdl.SDL_IsGamepad(i)]
                choice = {"unmapped": unmapped, "any": found}.get(self.pick, unmapped or found)
                if choice:
                    self.stick = sdl.SDL_OpenJoystick(choice[0])
            if not self.stick:
                return None
        stick = self.stick
        axes = [max(-1.0, sdl.SDL_GetJoystickAxis(stick, i) / 32767) for i in range(sdl.SDL_GetNumJoystickAxes(stick))]
        pressed = {i for i in range(sdl.SDL_GetNumJoystickButtons(stick)) if sdl.SDL_GetJoystickButton(stick, i)}
        hat = sdl.SDL_GetJoystickHat(stick, 0) if sdl.SDL_GetNumJoystickHats(stick) > 0 else 0
        name = (sdl.SDL_GetJoystickName(stick) or b"").decode("utf-8", "replace")
        mapped = bool(sdl.SDL_IsGamepad(sdl.SDL_GetJoystickID(stick)))
        if mapped and not self.gamepad:
            self.gamepad = sdl.SDL_OpenGamepad(sdl.SDL_GetJoystickID(stick))
        if self.gamepad:
            self.motion = accelerometer(sdl, self.gamepad)
        return name, mapped, axes, pressed, hat

    def close(self):
        if self.ready:
            if self.gamepad:
                PadReader.sdl.SDL_CloseGamepad(self.gamepad)
            if self.stick:
                PadReader.sdl.SDL_CloseJoystick(self.stick)
            PadReader.sdl.SDL_QuitSubSystem(SDL_INIT_GAMEPAD)
        self.stick, self.gamepad, self.ready = None, None, False


class GameReader:
    """The controller as the game reads it (gow3_pc/src/runtime_pad.c), for the Controller tab's
    drawing; the same state() as PadReader. dinput "1": an SDL gamepad, else a controller SDL has no
    mapping for through the DirectInput map; "force": the first controller through the map; "0": SDL
    gamepads only. The map (dinput_buttons, dinput_axes) is read again every half second: the remap
    window changes it."""

    def __init__(self, mode):
        self.mode = mode
        self.pad = PadReader() if mode != "force" else None
        self.stick = JoystickReader("any" if mode == "force" else "unmapped") if mode != "0" else None
        self.ready = bool((self.pad and self.pad.ready) or (self.stick and self.stick.ready))
        self.loaded = 0.0
        self.buttons, self.axes = {}, list(DINPUT_DEFAULT_AXES)
        self.shake = ShakeDetector(2.5)

    def mapped(self):
        """The DirectInput controller's state through the map, or None without one."""
        read = self.stick.state() if self.stick and self.stick.ready else None
        if read is None:
            return None
        if time.monotonic() - self.loaded > 0.5:
            ini = read_ini()
            self.buttons = dinput_buttons(ini.get("dinput_buttons", ""))
            self.axes = dinput_axes(ini.get("dinput_axes", ""))
            self.loaded = time.monotonic()
        name, _, values, held, hat = read
        pressed = {action for action, index in self.buttons.items() if index in held}
        pressed |= {name for bit, name in ((1, "up"), (2, "right"), (4, "down"), (8, "left")) if hat & bit}

        def value(index):
            return values[index] if 0 <= index < len(values) else 0.0

        def trigger(index):
            if not 0 <= index < len(values):
                return 0.0
            rest = ctypes.c_int16(0)
            if PadReader.sdl.SDL_GetJoystickAxisInitialState(self.stick.stick, index, ctypes.byref(rest)) \
                    and rest.value < -16000:
                return (values[index] + 1) / 2   # rests at -1
            return max(0.0, values[index])

        sticks = tuple(value(i) for i in self.axes[:4])
        triggers = tuple(1.0 if button in pressed else trigger(i) for button, i in zip(("l2", "r2"), self.axes[4:6]))
        if 0 <= self.axes[6] < len(values) and self.shake.update(values[self.axes[6]]):
            pressed.add("shake")
        return name, pressed, sticks, triggers

    def state(self):
        self.through_map = False
        if self.pad:
            read = self.pad.state()
            if read:
                return read
        read = self.mapped()
        self.through_map = read is not None
        return read

    def rumble(self, seconds):
        if self.pad:   # a controller read through the map has no vibration in the game
            self.pad.rumble(seconds)

    def close(self):
        for reader in (self.pad, self.stick):
            if reader:
                reader.close()
        self.pad = self.stick = None
        self.ready = False


def rounded(canvas, x0, y0, x1, y1, r, **options):
    """A rounded rectangle (a smoothed polygon)."""
    points = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1, x0, y1,
              x0, y1 - r, x0, y0 + r, x0, y0]
    return canvas.create_polygon(points, smooth=True, **options)


class PadView:
    """The Controller tab's drawing: a controller whose buttons light up, sticks move and triggers
    fill. show() takes the combined state of the controller and the bound keys."""
    W, H = 720, 360
    FACE = {"triangle": "#4fd1a5", "circle": "#ff6b6b", "cross": "#7fa8ff", "square": "#e88bd7"}
    LIT_DIM = "#4a3517"   # the accent, dimmed: lit areas that carry text or other marks
    STICK_TRAVEL = 16

    def __init__(self, parent):
        c = self.canvas = tk.Canvas(parent, width=self.W, height=self.H, bg=PANEL, highlightthickness=0,
                                    takefocus=1)
        self.lights = {}    # name: [(item, idle options, lit options)]
        self.lit = {}
        self.offset = [0, 0]
        self.shake_until = 0.0
        self.sticks, self.triggers = {}, {}
        self.build()

    def light(self, name, item, idle, lit):
        self.canvas.itemconfigure(item, **idle)
        self.lights.setdefault(name, []).append((item, idle, lit))

    def build(self):
        c, W = self.canvas, self.W
        left = [(360, 92), (250, 88), (178, 82), (140, 98), (116, 150), (100, 240), (98, 300), (116, 340),
                (156, 346), (186, 326), (222, 282), (268, 266), (360, 264)]
        outline = left + [(W - x, y) for x, y in reversed(left[1:-1])]
        flat = [v for point in outline for v in point]
        c.create_polygon([v + (6 if i % 2 == 0 else 8) for i, v in enumerate(flat)], smooth=True, splinesteps=24,
                         fill="#050505")
        c.create_polygon(flat, smooth=True, splinesteps=24, fill="#1c1c1c", outline="#303030", width=2)
        small = ui_tk_font(8, "semibold")
        tiny = ui_tk_font(7)

        # Triggers (a gauge that fills) and shoulder buttons.
        for side, x0 in (("l", 150), ("r", W - 250)):
            rounded(c, x0, 18, x0 + 100, 46, 10, fill="#121212", outline="#303030", width=2)
            bar = c.create_rectangle(x0 + 4, 22, x0 + 4, 42, fill=ACCENT, width=0)
            self.triggers[side + "2"] = (bar, x0 + 4, x0 + 96)
            label = c.create_text(x0 + 50, 32, text=side.upper() + "2", font=small)
            self.light(side + "2", label, {"fill": MUTED}, {"fill": BG})
            bumper = rounded(c, x0, 56, x0 + 100, 78, 10, width=2)
            self.light(side + "1", bumper, {"fill": "#252525", "outline": "#333333"}, {"fill": ACCENT, "outline": ACCENT_HOT})
            label = c.create_text(x0 + 50, 67, text=side.upper() + "1", font=small)
            self.light(side + "1", label, {"fill": MUTED}, {"fill": BG})

        # D-pad: four arms pointing at its centre.
        cx, cy = 196, 160
        arms = {"up": [(-12, -36), (12, -36), (12, -14), (0, -4), (-12, -14)],
                "down": [(-12, 36), (12, 36), (12, 14), (0, 4), (-12, 14)],
                "left": [(-36, -12), (-36, 12), (-14, 12), (-4, 0), (-14, -12)],
                "right": [(36, -12), (36, 12), (14, 12), (4, 0), (14, -12)]}
        c.create_oval(cx - 46, cy - 46, cx + 46, cy + 46, fill="#181818", outline="")
        for name, points in arms.items():
            arm = c.create_polygon([v for x, y in points for v in (cx + x, cy + y)], width=2)
            self.light(name, arm, {"fill": "#2a2a2a", "outline": "#363636"}, {"fill": ACCENT, "outline": ACCENT_HOT})

        # Face buttons with their symbols.
        cx, cy, d, r = W - 196, 160, 34, 16
        c.create_oval(cx - 56, cy - 56, cx + 56, cy + 56, fill="#181818", outline="")
        for name, (dx, dy) in (("triangle", (0, -d)), ("circle", (d, 0)), ("cross", (0, d)), ("square", (-d, 0))):
            x, y, color = cx + dx, cy + dy, self.FACE[name]
            base = c.create_oval(x - r, y - r, x + r, y + r, width=2)
            self.light(name, base, {"fill": "#252525", "outline": "#363636"}, {"fill": color, "outline": color})
            if name == "triangle":
                marks = [c.create_polygon(x, y - 8, x + 8, y + 6, x - 8, y + 6, fill="", width=2)]
                key = "outline"
            elif name == "circle":
                marks = [c.create_oval(x - 7, y - 7, x + 7, y + 7, width=2)]
                key = "outline"
            elif name == "square":
                marks = [c.create_rectangle(x - 7, y - 7, x + 7, y + 7, width=2)]
                key = "outline"
            else:
                marks = [c.create_line(x - 7, y - 7, x + 7, y + 7, width=2, capstyle="round"),
                         c.create_line(x + 7, y - 7, x - 7, y + 7, width=2, capstyle="round")]
                key = "fill"
            for mark in marks:
                self.light(name, mark, {key: color}, {key: BG})

        # Touchpad (two halves, as the game sees its clicks), light bar, Share, Options, PS.
        rounded(c, 290, 96, 430, 176, 14, fill="#202020", outline="#333333", width=2)
        self.light_bar = rounded(c, 314, 89, 406, 93, 2, fill="#2a2a2a", outline="")
        for name, x0, x1 in (("touchpad_left", 296, 359), ("touchpad_right", 361, 424)):
            half = c.create_rectangle(x0, 102, x1, 170, width=0)
            self.light(name, half, {"fill": ""}, {"fill": self.LIT_DIM})
        c.create_line(360, 104, 360, 168, fill="#2c2c2c", dash=(2, 3))
        c.create_text(360, 136, text="TOUCHPAD", font=tiny, fill="#4a4a4a")
        for name, x, text in (("share", 266, "SHARE"), ("options", W - 266, "OPTIONS")):
            pill = rounded(c, x - 5, 98, x + 5, 120, 5, width=1)
            self.light(name, pill, {"fill": "#2a2a2a", "outline": "#3a3a3a"}, {"fill": ACCENT, "outline": ACCENT_HOT})
            c.create_text(x, 130, text=text, font=tiny, fill="#5a5a5a")
        ps = c.create_oval(349, 225, 371, 247, width=2)
        self.light("ps", ps, {"fill": "#222222", "outline": "#363636"}, {"fill": ACCENT, "outline": ACCENT_HOT})
        label = c.create_text(360, 236, text="PS", font=tiny)
        self.light("ps", label, {"fill": "#6a6a6a"}, {"fill": BG})

        # Sticks: a well, a ring for the walk key's reach, the cap and its dot.
        for side, x in (("l", 282), ("r", W - 282)):
            y = 228
            c.create_oval(x - 32, y - 32, x + 32, y + 32, fill="#111111", outline="#2e2e2e", width=2)
            ring = c.create_oval(x, y, x, y, outline=ACCENT, dash=(3, 3), state="hidden")
            cap = c.create_oval(x - 20, y - 20, x + 20, y + 20, width=2)
            self.light(side + "3", cap, {"fill": "#2b2b2b", "outline": "#3c3c3c"},
                       {"fill": self.LIT_DIM, "outline": ACCENT_HOT})
            dot = c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=MUTED, outline="")
            self.sticks[side] = (x, y, ring, cap, dot)

    def set_lit(self, name, on):
        if self.lit.get(name) == on:
            return
        self.lit[name] = on
        for item, idle, lit in self.lights.get(name, ()):
            self.canvas.itemconfigure(item, **(lit if on else idle))

    def shake(self, seconds):
        self.shake_until = max(self.shake_until, time.monotonic() + seconds)

    def show(self, pressed, sticks, triggers, walk=None, connected=False):
        """pressed: lit names; sticks: {"l"/"r": (x, y)} in -1..1; triggers: {"l2"/"r2": 0..1};
        walk: the left stick's reach while the walk key holds it back (0..1), or None."""
        c = self.canvas
        shaking = time.monotonic() < self.shake_until
        offset = [random.randint(-3, 3), random.randint(-2, 2)] if shaking else [0, 0]
        if offset != self.offset:
            c.move("all", offset[0] - self.offset[0], offset[1] - self.offset[1])
            self.offset = offset
        ox, oy = offset
        for name in self.lights:
            if name not in self.triggers:
                self.set_lit(name, name in pressed)
        for name, (bar, x0, x1) in self.triggers.items():
            value = triggers.get(name, 0.0)
            c.coords(bar, x0 + ox, 22 + oy, x0 + ox + (x1 - x0) * value, 42 + oy)
            c.itemconfigure(bar, state="normal" if value > 0.01 else "hidden")
            self.set_lit(name, value > 0.5)
        for side, (x, y, ring, cap, dot) in self.sticks.items():
            sx, sy = sticks.get(side, (0.0, 0.0))
            px, py = x + ox + sx * self.STICK_TRAVEL, y + oy + sy * self.STICK_TRAVEL
            c.coords(cap, px - 20, py - 20, px + 20, py + 20)
            c.coords(dot, px - 3, py - 3, px + 3, py + 3)
            c.itemconfigure(dot, fill=ACCENT if sx * sx + sy * sy > 0.04 else MUTED)
            if side == "l" and walk is not None:
                reach = self.STICK_TRAVEL * walk + 20
                c.coords(ring, x + ox - reach, y + oy - reach, x + ox + reach, y + oy + reach)
                c.itemconfigure(ring, state="normal")
            else:
                c.itemconfigure(ring, state="hidden")
        c.itemconfigure(self.light_bar, fill="#4b7bec" if connected else "#2a2a2a")


FORK_I18N = {
    "es": {
        "nav_overview": "Inicio",
        "nav_graphics": "Gráficos & Escalado",
        "nav_lighting": "Iluminación & FX",
        "nav_options": "Opciones & Monitoreo",
        "nav_optimizations": "Motor & Latencia",
        "nav_controls": "Controles",
        "nav_files": "Carpetas & Info",
        "update_folder": "Actualización v1.11 (Opcional)",
        "card_ui_options": "Interfaz del Launcher y Tamaño de Fuente",
        "ui_font_scale": "Tamaño de fuente base del launcher",
        "ui_font_note": "Escala todas las letras del launcher. Al maximizar o agrandar la ventana, el texto también crece automáticamente.",
        "card_monitoring": "Monitoreo de Rendimiento y Telemetría",
        "card_overview_game": "Carpeta del Juego y Arranque",
        "overview_game_hint": "Ruta actual: {}",
        "choose_game_btn": "Elegir carpeta del juego…",
        "choose_update_btn": "Elegir Update v1.11…",
        "overview_cache_subtitle": "Precompila pipelines y empaqueta shaders antes de jugar para reducir pausas y tirones al cargar zonas nuevas.",
        "no_eboot_smart": "No se encontró eboot.bin dentro de la carpeta elegida ni en subcarpetas CUSA00552.",
        "game_selected_ok": "Carpeta del juego guardada: {}",
        "update_selected_ok": "Carpeta de actualización guardada: {}",
        "card_hardware": "Hardware Detectado y Configuración Óptima",
        "hw_auto_desc": "Detecta GPU, VRAM, CPU, RAM y sistema en cualquier equipo para aplicar los ajustes recomendados.",
        "hw_apply_btn": "Detectar y aplicar mejor config",
        "hw_applied": "Configuración óptima aplicada para {}",
        "hw_tier_high": "Gama Alta",
        "hw_tier_mid": "Gama Media",
        "hw_tier_entry": "Eficiencia / Integrada",
        "hw_tuning_note": "Ajuste automático para {} ({})",
        "card_quick": "Ajustes Rápidos",
        "card_display": "Pantalla y Sincronización",
        "card_upscaling": "Escalado Temporal, DLSS / XeSS & FrameGen",
        "card_rcas": "FSR 1 Espacial & Nitidez RCAS (3D Aislado)",
        "card_memory": "Memoria de Vídeo, Filtrado y Sombras Base",
        "card_lighting": "Iluminación y Sombras Avanzadas",
        "card_distance": "Distancia de Dibujado (Experimental)",
        "card_post": "Efectos de Post-Procesado",
        "card_cache": "Caché de Shaders y Precompilación",
        "card_runtime": "Runtime, CPU y Readbacks de GPU",
        "card_hw_tuning": "Optimizaciones del Port y Drivers",
        "card_startup": "Opciones de Arranque del Port (Avanzado)",
        "card_live": "Toggles en Vivo (Sin Reiniciar)",
        "card_overlay": "Overlay de Rendimiento In-Game (Insert / LT+R3)",
        "card_overlay_items": "Métricas Visibles",
        "card_controls": "Controles y Correcciones de Gameplay",
        "card_folders": "Rutas del Juego, Partidas y Caché",
        "card_fork": "Acerca del Port y Tecnologías",
        "stat_game": "Estado del Juego",
        "stat_pipeline": "Pipeline Activo",
        "stat_cache": "Caché de Shaders",
        "stat_hardware": "Hardware",
        "game_ok_short": "Update v1.11 lista",
        "game_warn_short": "Falta Update v1.11",
        "game_missing_short": "Sin archivos del juego",
        "cache_empty_short": "Sin caché compilada",
        "cache_files_fmt": "{files} archivos · {mib:.1f} MiB",
        "cache_dirs_fmt": "{entries} dirs · {files} archivos · {mib:.1f} MiB",
        "frames_queued": "Fotogramas en cola (Latencia)",
        "fq_1": "1 (Baja latencia · Recomendado)",
        "fq_2": "2 (Más estable · Algo más de latencia)",
        "fq_0": "Sin límite (Automático)",
        "live_resolution": "Cambio de resolución/calidad en vivo",
        "lr_0": "Al iniciar (Parche rápido · Recomendado)",
        "lr_auto": "Automático (GPU potente)",
        "lr_1": "En vivo (Experimental)",
        "object_motion": "Vectores de movimiento de objetos",
        "object_motion_info": "Separa personajes y objetos móviles de la cámara usando el G-buffer de profundidad para evitar ghosting en FSR 3.1 y Frame Generation.",
        "fsr1": "Reescalado espacial FSR 1 (EASU)",
        "fsr1_info": "Aplica FSR 1 EASU cuando la imagen es menor que la ventana o en escenas/menús 2D sin cámara activa.",
        "rcas": "Nitidez RCAS (Aislada del HUD)",
        "rcas_info": "Aplica contraste adaptativo RCAS únicamente a la escena 3D antes de componer los menús y el HUD a resolución nativa.",
        "rcas_strength": "Intensidad RCAS",
        "sharpen": "Nitidez del Upscaler Temporal",
        "sharpen_info": "Activa el paso de nitidez integrado de FSR 3 / FSR 4 / DLSS / XeSS.",
        "sharpness": "Fuerza de nitidez temporal",
        "jitter": "Subpixel Jitter temporal",
        "jitter_info": "Desplazamiento subpíxel necesario para reconstruir detalle en FSR/DLSS/TAA.",
        "reactive": "Máscara reactiva FSR",
        "reactive_info": "Marca partículas y transparencia para reducir estelas temporales (desactivado por defecto en TLOU para evitar ruido).",
        "fade_distance": "Distancia de aparición de objetos",
        "sun_shadow_distance": "Distancia de sombras del sol",
        "light_shadow_distance": "Distancia de sombras de luces",
        "stale_readback": "Lectura GPU sin espera (Stale readback)",
        "stale_readback_info": "Gran ganancia de FPS evitando bloqueos CPU-GPU. Desactívalo si notas fallos de luz u objetos.",
        "deferred_readback": "Readbacks de GPU diferidos",
        "deferred_readback_info": "Reduce esperas al sincronizar lecturas desde GPU.",
        "post_all_on": "Activar todos",
        "post_all_off": "Modo FPS (Desactivar todos)",
        "open_controls_editor": "Abrir Editor Visual DS4, Teclado y Ratón…",
        "open_folder": "Abrir carpeta",
        "create_shortcut": "Crear acceso directo",
        "shortcut_ok": "Accesos directos creados junto al ejecutable.",
        "shortcut_na": "Disponible solo en paquetes Windows sin icono personalizado.",
        "aim_assist": "Asistencia de mira",
        "flashlight_fix": "Linterna nunca parpadea / apaga",
        "vibration": "Vibración del mando",
        "prompts": "Iconos de botones",
        "menu_shortcut": "Atajo de mando para menú PC",
        "sc_0": "LT + R3 (Puede coincidir con zoom)",
        "sc_1": "View + Menu juntos",
        "sc_2": "Solo teclado (Insert)",
        "pr_auto": "Automático",
        "pr_keyboard": "Teclado y ratón",
        "pr_playstation": "PlayStation",
        "pr_xbox": "Xbox",
        "pr_controller": "Del mando conectado",
        "ov_fps": "FPS",
        "ov_frametime": "Frametime (ms)",
        "ov_upscaler": "Upscaler / FG",
        "ov_gpu": "GPU y uso",
        "ov_cpu": "CPU del juego",
        "ov_ram": "RAM",
        "ov_vram": "VRAM",
        "ov_scale": "Tamaño de fuente del overlay",
        "ov_opacity": "Opacidad del fondo",
        "ov_corner": "Esquina",
        "ov_layout": "Disposición",
        "ov_c0": "Superior izquierda",
        "ov_c1": "Superior derecha",
        "ov_c2": "Inferior izquierda",
        "ov_c3": "Inferior derecha",
        "ov_l0": "En una línea",
        "ov_l1": "Apilado (una por línea)",
        "tri_auto": "Auto",
        "tri_on": "On",
        "tri_off": "Off",
        "hw_GOW3_SUBGROUP_PIN": "Alineación de subgroup de shaders",
        "hw_GOW3_ON_DEMAND_PIPELINES": "Compilación de pipelines bajo demanda",
        "hw_GOW3_PRESENT_SKIP_CLEAR": "Omitir limpieza innecesaria en Present",
        "hw_GOW3_READBACK_WAKE": "Despertar rápido en readbacks de GPU",
        "open_advanced_debug": "Abrir Diagnóstico Avanzado (Toggles en Vivo y Env)…",
        "controls_card_hint": "Configura todos los botones del DualShock 4, atajos de teclado, sensibilidad de ratón y prueba de vibración.",
        "version_label": "Versión instalada",
        "no_shortcuts_linux": "En Linux ejecuta ./TLOU-Launcher o ./TLOU-Game directamente.",
        "fork_desc": (
            "Port de PC de The Last of Us Remastered compatible con hardware NVIDIA, AMD e Intel en Windows y Linux.\n\n"
            "• AMD FSR 3.1 Super Resolution & Frame Generation (Optical Flow) con pacing anti-hitch.\n"
            "• NVIDIA DLSS Super Resolution & DLSS Frame Generation (DLSS-G) con cola baja (frames_queued=1) y control de latencia.\n"
            "• Composición nativa de interfaz, retícula de apuntado e intros sin artefactos de reescalado.\n"
            "• Detección automática de hardware, vectores de movimiento de objetos y precompilación de caché."
        ),
        "credits_title": "Créditos del Port Original y Herramientas",
        "credits_body": (
            "• Port original: ravencaio/tlou-remastered-pc (basado en shadPS4 video core)\n"
            "• Tecnologías integradas: AMD FidelityFX SDK (FSR 1 / 3.1 / RCAS), NVIDIA NGX DLSS / DLSS-G Bridge (IFreemz), Intel XeSS\n"
            "• Launcher & Updater base: Uncharted PC Port (BilalReloaded) / RecompLauncher"
        ),
        "card_updates": "Actualizaciones del Launcher (GitHub)",
        "updates_desc": "Busca automáticamente en MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl cada vez que abres el launcher y propone actualizar si hay una versión nueva.",
        "auto_update_check": "Buscar actualizaciones en GitHub al iniciar y proponer actualizar",
        "check_updates_btn": "Buscar actualizaciones ahora",
        "update_checking": "Consultando releases en GitHub...",
        "update_up_to_date": "Ya estás en la última versión (v{})",
        "update_latest_remote": "Última versión publicada en GitHub: v{} (ejecutándose desde código fuente)",
        "update_ready_fmt": "¡Nueva versión v{} disponible ({} MB)!",
        "update_check_err": "No se pudo consultar GitHub ({})",
        "update_prompt_msg": "¡Hay una nueva actualización del launcher disponible en GitHub!\n\nVersión instalada: v{}\nNueva versión: v{} ({} MB)\n\n{}\n¿Quieres descargarla e instalarla ahora?",
        "precompile_phase_scan": "Analizando archivos del juego: {done} / {total} ({pct}%)",
        "precompile_phase_gcn": "Compilando shaders y pipelines: {done} / {total} ({pct}%)",
        "precompile_phase_retranslate": "Actualizando shaders guardados: {done} / {total} ({pct}%)",
        "precompile_phase_pipelines": "Calentando caché de pipelines: {done} / {total} ({pct}%)",
        "precompile_done_counts": "Listo: {pipelines} / {pipelines_total} pipelines compilados, {packed} en paquete ({secs:.1f}s).",
        "precompile_empty_game": "Selecciona la carpeta del juego (con eboot.bin y archivos .psarc) para precompilar shaders.",
    },
    "en": {
        "nav_overview": "Overview",
        "nav_graphics": "Graphics & Scaling",
        "nav_lighting": "Lighting & FX",
        "nav_options": "Options & Monitoring",
        "nav_optimizations": "Engine & Latency",
        "nav_controls": "Controls",
        "nav_files": "Folders & Info",
        "update_folder": "Update v1.11 folder (Optional)",
        "card_ui_options": "Launcher Interface & Font Scale",
        "ui_font_scale": "Launcher base font size",
        "ui_font_note": "Adjusts text size across the launcher. Maximizing or enlarging the window also scales fonts up automatically.",
        "card_monitoring": "Performance Monitoring & Telemetry",
        "card_overview_game": "Game Location & Boot Readiness",
        "overview_game_hint": "Active path: {}",
        "choose_game_btn": "Choose Game Folder…",
        "choose_update_btn": "Choose Update v1.11…",
        "overview_cache_subtitle": "Pre-warm pipelines and pack shaders before playing to cut first-visit stutter and loading hitches.",
        "no_eboot_smart": "Could not find eboot.bin in the selected folder or CUSA00552 subfolders.",
        "game_selected_ok": "Game folder saved: {}",
        "update_selected_ok": "Update folder saved: {}",
        "card_hardware": "Detected Hardware & Auto-Configuration",
        "hw_auto_desc": "Detects GPU, VRAM, CPU, RAM and OS on any PC to apply the optimal performance and visual balance.",
        "hw_apply_btn": "Detect & Apply Optimal Config",
        "hw_applied": "Optimal config applied for {}",
        "hw_tier_high": "High-End GPU",
        "hw_tier_mid": "Mid-Range GPU",
        "hw_tier_entry": "Efficiency / Integrated",
        "hw_tuning_note": "Auto-tuning active for {} ({})",
        "card_quick": "Quick Essentials",
        "card_display": "Display & Sync",
        "card_upscaling": "Temporal Upscaling, DLSS / XeSS & FrameGen",
        "card_rcas": "Spatial FSR 1 & Isolated 3D RCAS Sharpening",
        "card_memory": "Video Memory, Filtering & Contact Shadows",
        "card_lighting": "Advanced Lighting & Shadows",
        "card_distance": "Draw Distance (Experimental)",
        "card_post": "Post-Processing Effects",
        "card_cache": "Shader Cache & Precompilation",
        "card_runtime": "Runtime, CPU & GPU Readbacks",
        "card_hw_tuning": "Port & Driver Optimizations",
        "card_startup": "Startup Environment Overrides (Advanced)",
        "card_live": "Live Debug Toggles (No Restart)",
        "card_overlay": "In-Game Performance Overlay (Insert / LT+R3)",
        "card_overlay_items": "Visible Metrics",
        "card_controls": "Controls & Gameplay Fixes",
        "card_folders": "Game, Saves & Shader Cache Paths",
        "card_fork": "About This Port & Technologies",
        "stat_game": "Game Status",
        "stat_pipeline": "Active Pipeline",
        "stat_cache": "Shader Cache",
        "stat_hardware": "Hardware",
        "game_ok_short": "Update v1.11 ready",
        "game_warn_short": "Update v1.11 missing",
        "game_missing_short": "Game files missing",
        "cache_empty_short": "No compiled cache",
        "cache_files_fmt": "{files} files · {mib:.1f} MiB",
        "cache_dirs_fmt": "{entries} dirs · {files} files · {mib:.1f} MiB",
        "frames_queued": "Frames queued (Input latency)",
        "fq_1": "1 (Low latency · Recommended)",
        "fq_2": "2 (Steadier · Slightly more delay)",
        "fq_0": "Unlimited (Unbounded)",
        "live_resolution": "Live resolution/preset switching",
        "lr_0": "At startup (Patch · Fastest)",
        "lr_auto": "Auto (Strong discrete GPU)",
        "lr_1": "Live (Experimental)",
        "object_motion": "Object motion vectors",
        "object_motion_info": "Tracks moving characters and objects separately from the camera via depth prepass G-buffer to prevent ghosting with FSR 3.1 & FrameGen.",
        "fsr1": "Spatial upscaling FSR 1 (EASU)",
        "fsr1_info": "Runs FSR 1 EASU when the game image is smaller than the window or on 2D menus without a camera.",
        "rcas": "RCAS sharpening (UI-isolated)",
        "rcas_info": "Applies RCAS sharpening strictly to the 3D scene before compositing UI/HUD at native resolution.",
        "rcas_strength": "RCAS strength",
        "sharpen": "Temporal upscaler sharpening",
        "sharpen_info": "Enables built-in sharpening for FSR 3 / FSR 4 / DLSS / XeSS.",
        "sharpness": "Temporal sharpness",
        "jitter": "Temporal subpixel jitter",
        "jitter_info": "Subpixel jitter required for temporal detail reconstruction.",
        "reactive": "FSR reactive mask",
        "reactive_info": "Marks transparency/particles (off by default in TLOU to prevent shimmer).",
        "fade_distance": "Object fade distance",
        "sun_shadow_distance": "Sun shadow distance",
        "light_shadow_distance": "Light shadow distance",
        "stale_readback": "Game reads GPU data without waiting",
        "stale_readback_info": "Major FPS boost by avoiding CPU-GPU stalls. Turn off if lighting or objects glitch.",
        "deferred_readback": "Deferred GPU readbacks",
        "deferred_readback_info": "Fewer synchronization waits for GPU readbacks.",
        "post_all_on": "Enable all",
        "post_all_off": "FPS Mode (Disable all)",
        "open_controls_editor": "Open Visual DS4, Keyboard & Mouse Editor…",
        "open_folder": "Open folder",
        "create_shortcut": "Create shortcut",
        "shortcut_ok": "Shortcuts created beside the executable.",
        "shortcut_na": "Available only in Windows packages without a custom icon.",
        "aim_assist": "Aim assist",
        "flashlight_fix": "Flashlight never flickers / dies",
        "vibration": "Controller vibration",
        "prompts": "Button prompts",
        "menu_shortcut": "Controller shortcut for PC menu",
        "sc_0": "LT + R3 (Can overlap sniper zoom)",
        "sc_1": "View + Menu together",
        "sc_2": "Keyboard only (Insert)",
        "pr_auto": "Automatic",
        "pr_keyboard": "Keyboard & mouse",
        "pr_playstation": "PlayStation",
        "pr_xbox": "Xbox",
        "pr_controller": "Connected controller",
        "ov_fps": "FPS",
        "ov_frametime": "Frametime (ms)",
        "ov_upscaler": "Upscaler / FG",
        "ov_gpu": "GPU & load",
        "ov_cpu": "Game CPU",
        "ov_ram": "RAM",
        "ov_vram": "VRAM",
        "ov_scale": "Overlay font scale",
        "ov_opacity": "Background opacity",
        "ov_corner": "Corner",
        "ov_layout": "Layout",
        "ov_c0": "Top left",
        "ov_c1": "Top right",
        "ov_c2": "Bottom left",
        "ov_c3": "Bottom right",
        "ov_l0": "One line",
        "ov_l1": "Stacked (one per line)",
        "tri_auto": "Auto",
        "tri_on": "On",
        "tri_off": "Off",
        "hw_GOW3_SUBGROUP_PIN": "Shader subgroup pinning",
        "hw_GOW3_ON_DEMAND_PIPELINES": "On-demand pipeline compilation",
        "hw_GOW3_PRESENT_SKIP_CLEAR": "Skip redundant Present clear",
        "hw_GOW3_READBACK_WAKE": "Fast GPU readback wake",
        "open_advanced_debug": "Open Advanced Diagnostics (Live Toggles & Startup Env)…",
        "controls_card_hint": "Customize DualShock 4 mappings, keyboard bindings, mouse sensitivity, and controller rumble test.",
        "version_label": "Installed version",
        "no_shortcuts_linux": "On Linux launch ./TLOU-Launcher or ./TLOU-Game directly.",
        "fork_desc": (
            "The Last of Us Remastered PC Port designed for NVIDIA, AMD, and Intel systems on Windows and Linux.\n\n"
            "• AMD FSR 3.1 Super Resolution & Frame Generation (Optical Flow) with anti-hitch pacing.\n"
            "• NVIDIA DLSS Super Resolution & DLSS Frame Generation (DLSS-G) inheriting low-latency frames_queued=1 & anti-stutter safeguards.\n"
            "• Native-resolution pre-composite HUD, reticle, and intro splashes (zero upscaler/FG smear on UI).\n"
            "• Automatic hardware profile detection, object motion vectors & offline shader cache warmup."
        ),
        "credits_title": "Original Port & Tools Credits",
        "credits_body": (
            "• Original port: ravencaio/tlou-remastered-pc (built on shadPS4 video core)\n"
            "• Integrated technologies: AMD FidelityFX SDK (FSR 1 / 3.1 / RCAS), NVIDIA NGX DLSS / DLSS-G Bridge (IFreemz), Intel XeSS\n"
            "• Base Launcher & Updater: Uncharted PC Port (BilalReloaded) / RecompLauncher"
        ),
        "card_updates": "Launcher Updates (GitHub)",
        "updates_desc": "Checks MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl on startup and prompts you whenever a newer release is published.",
        "auto_update_check": "Check GitHub for updates on startup and prompt to update",
        "check_updates_btn": "Check for updates now",
        "update_checking": "Checking GitHub releases...",
        "update_up_to_date": "You are on the latest version (v{})",
        "update_latest_remote": "Latest GitHub release: v{} (running from source tree)",
        "update_ready_fmt": "New version v{} available ({} MB)!",
        "update_check_err": "Could not reach GitHub ({})",
        "update_prompt_msg": "A new launcher update is available on GitHub!\n\nInstalled version: v{}\nNew version: v{} ({} MB)\n\n{}\nDo you want to download and install it now?",
        "precompile_phase_scan": "Scanning game packages: {done} / {total} ({pct}%)",
        "precompile_phase_gcn": "Compiling shaders & pipelines: {done} / {total} ({pct}%)",
        "precompile_phase_retranslate": "Updating cached shaders: {done} / {total} ({pct}%)",
        "precompile_phase_pipelines": "Warming pipeline cache: {done} / {total} ({pct}%)",
        "precompile_done_counts": "Ready: {pipelines} / {pipelines_total} pipelines compiled, {packed} packed ({secs:.1f}s).",
        "precompile_empty_game": "Select your game folder (with eboot.bin and .psarc archives) first to precompile shaders.",
    },
    "pt": {
        "nav_overview": "Início",
        "nav_graphics": "Gráficos & Escala",
        "nav_lighting": "Iluminação & FX",
        "nav_options": "Opções & Monitoramento",
        "nav_optimizations": "Motor & Latência",
        "nav_controls": "Controles",
        "nav_files": "Pastas & Info",
        "update_folder": "Atualização v1.11 (Opcional)",
        "card_ui_options": "Interface do Launcher e Tamanho da Fonte",
        "ui_font_scale": "Tamanho base da fonte do launcher",
        "ui_font_note": "Ajusta o tamanho dos textos do launcher. Ao maximizar a janela, a fonte também amplia automaticamente.",
        "card_monitoring": "Monitoramento de Desempenho e Telemetria",
        "card_overview_game": "Pasta do Jogo e Inicialização",
        "overview_game_hint": "Caminho atual: {}",
        "choose_game_btn": "Escolher pasta do jogo…",
        "choose_update_btn": "Escolher Update v1.11…",
        "overview_cache_subtitle": "Pré-compile pipelines e empacote shaders antes de jogar para reduzir engasgos em novas áreas.",
        "no_eboot_smart": "Não foi possível encontrar eboot.bin na pasta selecionada nem em subpastas CUSA00552.",
        "game_selected_ok": "Pasta do jogo salva: {}",
        "update_selected_ok": "Pasta de atualização salva: {}",
        "card_hardware": "Hardware Detectado e Configuração Ideal",
        "hw_auto_desc": "Detecta GPU, VRAM, CPU, RAM e sistema em qualquer PC para aplicar os ajustes recomendados.",
        "hw_apply_btn": "Detectar e aplicar melhor config",
        "hw_applied": "Configuração ideal aplicada para {}",
        "hw_tier_high": "Topo de Linha",
        "hw_tier_mid": "Intermediária",
        "hw_tier_entry": "Eficiência / Integrada",
        "hw_tuning_note": "Ajuste automático ativo para {} ({})",
        "card_quick": "Ajustes Rápidos",
        "card_display": "Tela e Sincronização",
        "card_upscaling": "Upscaling Temporal, DLSS / XeSS & FrameGen",
        "card_rcas": "FSR 1 Espacial & Nitidez RCAS (3D Isolado)",
        "card_memory": "Memória de Vídeo, Filtragem e Sombras",
        "card_lighting": "Iluminação e Sombras Avançadas",
        "card_distance": "Distância de Desenho (Experimental)",
        "card_post": "Efeitos de Pós-Processamento",
        "card_cache": "Cache de Shaders e Pré-compilação",
        "card_runtime": "Runtime, CPU e Leituras de GPU",
        "card_hw_tuning": "Otimizações do Port e Drivers",
        "card_startup": "Opções de Inicialização (Avançado)",
        "card_live": "Toggles ao Vivo (Sem Reiniciar)",
        "card_overlay": "Overlay de Desempenho no Jogo (Insert / LT+R3)",
        "card_overlay_items": "Métricas Visíveis",
        "card_controls": "Controles e Correções de Gameplay",
        "card_folders": "Pastas do Jogo, Saves e Cache",
        "card_fork": "Sobre o Port e Créditos",
        "stat_game": "Estado do Jogo",
        "stat_pipeline": "Pipeline Ativo",
        "stat_cache": "Cache de Shaders",
        "stat_hardware": "Hardware",
        "game_ok_short": "Update v1.11 pronto",
        "game_warn_short": "Falta Update v1.11",
        "game_missing_short": "Arquivos do jogo ausentes",
        "cache_empty_short": "Cache vazio",
        "cache_files_fmt": "{files} arquivos · {mib:.1f} MiB",
        "cache_dirs_fmt": "{entries} dirs · {files} arquivos · {mib:.1f} MiB",
        "frames_queued": "Quadros na fila (Latência)",
        "fq_1": "1 (Baixa latência · Recomendado)",
        "fq_2": "2 (Estável · Um pouco mais de atraso)",
        "fq_0": "Sem limite",
        "live_resolution": "Troca de resolução/qualidade ao vivo",
        "lr_0": "Ao iniciar (Patch · Mais rápido)",
        "lr_auto": "Automático (GPU forte)",
        "lr_1": "Ao vivo (Experimental)",
        "object_motion": "Vetores de movimento de objetos",
        "object_motion_info": "Rastreia personagens e objetos móveis separadamente da câmera para evitar ghosting no FSR 3.1 e FrameGen.",
        "fsr1": "Upscaling espacial FSR 1 (EASU)",
        "fsr1_info": "Aplica FSR 1 EASU quando a imagem é menor que a janela ou em menus 2D.",
        "rcas": "Nitidez RCAS (Isolada da UI)",
        "rcas_info": "Aplica nitidez RCAS somente na cena 3D antes de compor a UI/HUD em resolução nativa.",
        "rcas_strength": "Intensidade RCAS",
        "sharpen": "Nitidez do Upscaler Temporal",
        "sharpen_info": "Ativa a nitidez integrada do FSR 3 / FSR 4 / DLSS / XeSS.",
        "sharpness": "Força da nitidez temporal",
        "jitter": "Jitter temporal subpixel",
        "jitter_info": "Deslocamento subpixel usado na reconstrução temporal.",
        "reactive": "Máscara reativa FSR",
        "reactive_info": "Marca transparências/partículas (desligado por padrão no TLOU).",
        "fade_distance": "Distância de surgimento dos objetos",
        "sun_shadow_distance": "Distância das sombras do sol",
        "light_shadow_distance": "Distância das sombras das luzes",
        "stale_readback": "Leitura GPU sem esperar",
        "stale_readback_info": "Grande ganho de FPS evitando esperas CPU-GPU.",
        "deferred_readback": "Readbacks de GPU adiados",
        "deferred_readback_info": "Menos pausas de sincronização de leitura da GPU.",
        "post_all_on": "Ligar todos",
        "post_all_off": "Modo FPS (Desligar todos)",
        "open_controls_editor": "Abrir Editor Visual DS4, Teclado e Mouse…",
        "open_folder": "Abrir pasta",
        "create_shortcut": "Criar atalho",
        "shortcut_ok": "Atalhos criados ao lado do executável.",
        "shortcut_na": "Disponível apenas em pacotes Windows.",
        "aim_assist": "Assistência de mira",
        "flashlight_fix": "Lanterna nunca falha",
        "vibration": "Vibração do controle",
        "prompts": "Ícones dos botões",
        "menu_shortcut": "Atalho do controle para menu PC",
        "sc_0": "LT + R3",
        "sc_1": "View + Menu juntos",
        "sc_2": "Apenas teclado (Insert)",
        "pr_auto": "Automático",
        "pr_keyboard": "Teclado e mouse",
        "pr_playstation": "PlayStation",
        "pr_xbox": "Xbox",
        "pr_controller": "Do controle conectado",
        "ov_fps": "FPS",
        "ov_frametime": "Frametime (ms)",
        "ov_upscaler": "Upscaler / FG",
        "ov_gpu": "GPU e uso",
        "ov_cpu": "CPU do jogo",
        "ov_ram": "RAM",
        "ov_vram": "VRAM",
        "ov_scale": "Tamanho da fonte do overlay",
        "ov_opacity": "Opacidade do fundo",
        "ov_corner": "Canto",
        "ov_layout": "Layout",
        "ov_c0": "Superior esquerdo",
        "ov_c1": "Superior direito",
        "ov_c2": "Inferior esquerdo",
        "ov_c3": "Inferior direito",
        "ov_l0": "Uma linha",
        "ov_l1": "Empilhado (um por linha)",
        "tri_auto": "Auto",
        "tri_on": "On",
        "tri_off": "Off",
        "hw_GOW3_SUBGROUP_PIN": "Alinhamento de subgroup de shaders",
        "hw_GOW3_ON_DEMAND_PIPELINES": "Compilação de pipelines sob demanda",
        "hw_GOW3_PRESENT_SKIP_CLEAR": "Pular limpeza redundante no Present",
        "hw_GOW3_READBACK_WAKE": "Despertar rápido em readbacks de GPU",
        "open_advanced_debug": "Abrir Diagnóstico Avançado (Toggles ao Vivo & Env)…",
        "controls_card_hint": "Configure botões do DualShock 4, atalhos de teclado, sensibilidade do mouse e teste de vibração.",
        "version_label": "Versão instalada",
        "no_shortcuts_linux": "No Linux execute ./TLOU-Launcher ou ./TLOU-Game diretamente.",
        "fork_desc": (
            "Port para PC de The Last of Us Remastered projetado para sistemas NVIDIA, AMD e Intel em Windows e Linux.\n\n"
            "• AMD FSR 3.1 Super Resolution & Frame Generation (Optical Flow) com pacing anti-engasgos.\n"
            "• NVIDIA DLSS Super Resolution & DLSS Frame Generation (DLSS-G) com baixa latência (frames_queued=1).\n"
            "• Composição pré-UI/HUD, mira e telas de intro em resolução nativa.\n"
            "• Detecção automática de hardware, vetores de movimento de objetos e pré-compilação de shaders."
        ),
        "credits_title": "Créditos do Port Original e Ferramentas",
        "credits_body": (
            "• Port original: ravencaio/tlou-remastered-pc (baseado no video core do shadPS4)\n"
            "• Tecnologias integradas: AMD FidelityFX SDK (FSR 1 / 3.1 / RCAS), NVIDIA NGX DLSS / DLSS-G Bridge (IFreemz), Intel XeSS\n"
            "• Launcher & Updater base: Uncharted PC Port (BilalReloaded) / RecompLauncher"
        ),
        "card_updates": "Atualizações do Launcher (GitHub)",
        "updates_desc": "Verifica em MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl ao iniciar e propõe atualizar quando houver uma nova versão.",
        "auto_update_check": "Verificar atualizações no GitHub ao iniciar e propor atualizar",
        "check_updates_btn": "Verificar atualizações agora",
        "update_checking": "Consultando versões no GitHub...",
        "update_up_to_date": "Você já está na versão mais recente (v{})",
        "update_latest_remote": "Última versão no GitHub: v{} (rodando do código-fonte)",
        "update_ready_fmt": "Nova versão v{} disponível ({} MB)!",
        "update_check_err": "Não foi possível consultar o GitHub ({})",
        "update_prompt_msg": "Uma nova atualização do launcher está disponível no GitHub!\n\nVersão instalada: v{}\nNova versão: v{} ({} MB)\n\n{}\nDeseja baixar e instalar agora?",
        "precompile_phase_scan": "Analisando arquivos do jogo: {done} / {total} ({pct}%)",
        "precompile_phase_gcn": "Compilando shaders e pipelines: {done} / {total} ({pct}%)",
        "precompile_phase_retranslate": "Atualizando shaders em cache: {done} / {total} ({pct}%)",
        "precompile_phase_pipelines": "Aquecendo cache de pipelines: {done} / {total} ({pct}%)",
        "precompile_done_counts": "Pronto: {pipelines} / {pipelines_total} pipelines compilados, {packed} em pacote ({secs:.1f}s).",
        "precompile_empty_game": "Selecione a pasta do jogo (com eboot.bin e arquivos .psarc) para pré-compilar shaders.",
    },
}


def available_upscalers(ini):
    upscalers = dict(UPSCALERS)
    if (ROOT / "gow3_pc/fsr4_shaders").is_dir() or ini.get("upscaler") in ("fsr4", "fsr411"):
        upscalers = {"off": "off", "FSR 3": "fsr3", **EXTRA_UPSCALERS, "TAA": "taa", "DLSS": "dlss", "XeSS": "xess"}
    has_xess = (ROOT / "gow3_pc/out/libxess.dll").is_file() or (ROOT / "gow3_pc/out/libxess.so").is_file()
    if not has_xess and ini.get("upscaler") != "xess":
        upscalers.pop("XeSS", None)
    return upscalers


def _parse_vulkaninfo_gpus():
    """Returns detected non-CPU Vulkan GPUs via vulkaninfo --summary (fast)."""
    vk_bin = shutil.which("vulkaninfo")
    if not vk_bin:
        return []
    try:
        res = subprocess.run([vk_bin, "--summary"], capture_output=True, text=True, timeout=2.0)
        if res.returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []
    gpus, cur = [], None
    for raw in res.stdout.splitlines():
        line = raw.strip()
        if line.startswith("GPU") and line.endswith(":"):
            if cur:
                gpus.append(cur)
            cur = {}
        elif "=" in line and cur is not None:
            k, v = [p.strip() for p in line.split("=", 1)]
            cur[k] = v
    if cur:
        gpus.append(cur)
    parsed = []
    for g in gpus:
        dt = g.get("deviceType", "")
        if "PHYSICAL_DEVICE_TYPE_CPU" in dt:
            continue
        vid = g.get("vendorID", "").lower()
        name = g.get("deviceName", "").strip()
        if not name or "llvmpipe" in name.lower() or "lavapipe" in name.lower():
            continue
        vendor = "nvidia" if "10de" in vid else ("amd" if "1002" in vid else ("intel" if "8086" in vid else "other"))
        dev_type = "discrete" if "DISCRETE" in dt else ("integrated" if "INTEGRATED" in dt else "unknown")
        parsed.append({"name": name, "vendor": vendor, "device_type": dev_type, "vram_gb": 0.0, "driver": g.get("driverName", "")})
    return parsed


def _infer_vram_gb(name, vendor, device_type, ram_gb):
    up = name.upper()
    hints = (
        ("5090", 32.0), ("4090", 24.0), ("3090", 24.0), ("7900 XTX", 24.0), ("7900 XT", 20.0),
        ("5080", 16.0), ("4080", 16.0), ("4070 TI SUPER", 16.0), ("6950", 16.0), ("6900", 16.0),
        ("6800", 16.0), ("7800 XT", 16.0), ("7600 XT", 16.0), ("4060 TI 16", 16.0), ("A770", 16.0),
        ("5070 TI", 16.0), ("5070", 12.0), ("4070", 12.0), ("3080 TI", 12.0), ("3080", 10.0),
        ("3060 12", 12.0), ("3060", 12.0), ("6750", 12.0), ("6700 XT", 12.0), ("7700 XT", 12.0), ("B580", 12.0),
        ("4060", 8.0), ("3070", 8.0), ("3060 TI", 8.0), ("2080", 8.0), ("2070", 8.0),
        ("6650", 8.0), ("6600", 8.0), ("7600", 8.0), ("A750", 8.0), ("A580", 8.0), ("RX 580", 8.0), ("1070", 8.0), ("1080", 8.0),
        ("3050", 6.0), ("4050", 6.0), ("2060", 6.0), ("1660", 6.0), ("A380", 6.0),
        ("1650", 4.0), ("1050 TI", 4.0), ("6500", 4.0), ("6400", 4.0), ("5500", 4.0), ("1050", 2.0), ("1030", 2.0),
    )
    for token, vram in hints:
        if token in up:
            return vram
    if device_type == "integrated" and ram_gb > 0:
        return round(min(4.0, max(1.0, ram_gb / 4.0)), 1)
    return 0.0


def _classify_gpu(name, vendor, device_type, vram_gb, ram_gb, cpus):
    up = name.upper()
    high_tokens = (
        "5090", "5080", "5070", "4090", "4080", "4070", "4060 TI", "3090", "3080", "3070", "3060 TI",
        "7900", "7800", "7700", "6950", "6900", "6800", "6750", "6700 XT", "A770", "A750", "B580",
    )
    mid_tokens = (
        "5060", "4060", "4050", "3060", "3050", "2080", "2070", "2060", "1660", "1080", "1070",
        "7600", "6650", "6600", "5700", "5600", "RX 590", "RX 580", "A580", "A380",
    )
    igpu_tokens = (
        "UHD", "IRIS", "HD GRAPHICS", "ADL GT", "RPL", "MTL", "VEGA", "610M", "660M", "680M",
        "740M", "760M", "780M", "880M", "890M", "RAPHAEL", "RENOIR", "CEZANNE", "BARCELO",
    )
    rtx_dlss = vendor == "nvidia" and "RTX" in up
    rtx_fg = vendor == "nvidia" and any(k in up for k in ("RTX 40", "RTX 50", "RTX PRO 50"))
    is_igpu = device_type == "integrated" or any(t in up for t in igpu_tokens)
    if not is_igpu and (any(t in up for t in high_tokens) or (device_type == "discrete" and vram_gb >= 8.0 and not any(t in up for t in mid_tokens))):
        tier = "high" if ram_gb >= 12 else "mid"
    elif not is_igpu and (any(t in up for t in mid_tokens) or (device_type == "discrete" and vram_gb >= 4.0)):
        tier = "mid" if ram_gb >= 8 else "entry"
    elif device_type == "discrete" and vram_gb >= 4.0 and "1050" not in up and "1030" not in up:
        tier = "mid"
    else:
        tier = "entry"
    strong_entry = tier == "entry" and (any(t in up for t in ("IRIS", "ARC", "680M", "780M", "880M", "890M", "1650", "1050 TI")) or (ram_gb >= 16 and cpus >= 8))
    return tier, rtx_dlss, rtx_fg, is_igpu, strong_entry


def detect_hardware_profile():
    """Cross-platform neutral hardware profiler (Windows/Linux, NVIDIA/AMD/Intel)."""
    os_name = "Windows" if sys.platform == "win32" else "Linux"
    cpus = os.cpu_count() or 4
    cpu_name = ""
    ram_gb = 0
    gpus = []

    if sys.platform == "win32":
        cpu_name = os.environ.get("PROCESSOR_IDENTIFIER", "")
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu_name = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except Exception:
            pass
        try:
            class _MEM(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = _MEM(dwLength=ctypes.sizeof(_MEM))
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                ram_gb = round(m.ullTotalPhys / (1024 ** 3))
        except Exception:
            pass
        try:
            import winreg
            cls_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as root_k:
                for idx in range(20):
                    try:
                        sub_name = winreg.EnumKey(root_k, idx)
                        if not sub_name.isdigit():
                            continue
                        with winreg.OpenKey(root_k, sub_name) as sk:
                            desc = str(winreg.QueryValueEx(sk, "DriverDesc")[0]).strip()
                            if not desc or any(bad in desc.lower() for bad in ("microsoft basic", "virtual", "remote", "parsec")):
                                continue
                            vram_b = 0
                            try:
                                raw_m = winreg.QueryValueEx(sk, "HardwareInformation.qwMemorySize")[0]
                                if isinstance(raw_m, int):
                                    vram_b = raw_m
                                elif isinstance(raw_m, (bytes, bytearray)) and len(raw_m) >= 4:
                                    vram_b = int.from_bytes(raw_m[:8], "little")
                            except OSError:
                                pass
                            dl = desc.lower()
                            vendor = "nvidia" if "nvidia" in dl or "geforce" in dl or "quadro" in dl else (
                                "amd" if "amd" in dl or "radeon" in dl else ("intel" if "intel" in dl else "other")
                            )
                            is_intel_igpu = "intel" in dl and "arc" not in dl
                            dev_type = "integrated" if (is_intel_igpu or any(t in dl for t in ("uhd", "iris", "hd graphics", "vega", "radeon(tm) graphics"))) else "discrete"
                            gpus.append({
                                "name": desc, "vendor": vendor, "device_type": dev_type,
                                "vram_gb": round(vram_b / (1024 ** 3), 1) if vram_b > 0 else 0.0,
                                "driver": "",
                            })
                    except OSError:
                        continue
        except Exception:
            pass
        if not gpus:
            gpus = _parse_vulkaninfo_gpus()
    else:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("model name") and ":" in line:
                    cpu_name = line.split(":", 1)[1].strip()
                    break
        except OSError:
            pass
        try:
            for line in Path("/proc/meminfo").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    ram_gb = round(int(line.split()[1]) / (1024 * 1024))
                    break
        except OSError:
            pass
        gpus = _parse_vulkaninfo_gpus()
        amd_vram = 0.0
        try:
            for vf in Path("/sys/class/drm").glob("card*/device/mem_info_vram_total"):
                amd_vram = max(amd_vram, round(int(vf.read_text(encoding="ascii").strip()) / (1024 ** 3), 1))
        except (OSError, ValueError):
            pass
        nv_smi = shutil.which("nvidia-smi")
        if nv_smi:
            try:
                out = subprocess.run(
                    [nv_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=1.5
                )
                if out.returncode == 0 and out.stdout.strip():
                    for row in out.stdout.strip().splitlines():
                        parts = [p.strip() for p in row.split(",")]
                        nv_name = parts[0]
                        nv_gb = round(float(parts[1]) / 1024.0, 1) if len(parts) > 1 and parts[1].replace(".", "", 1).isdigit() else 0.0
                        matched = next((g for g in gpus if g["vendor"] == "nvidia"), None)
                        if matched:
                            matched["vram_gb"] = max(matched["vram_gb"], nv_gb)
                        else:
                            gpus.append({"name": nv_name, "vendor": "nvidia", "device_type": "discrete", "vram_gb": nv_gb, "driver": "nvidia"})
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        for g in gpus:
            if g["vendor"] == "amd" and amd_vram > 0 and g["vram_gb"] == 0:
                g["vram_gb"] = amd_vram
        if not gpus:
            vendors = set()
            try:
                for vf in Path("/sys/class/drm").glob("card*/device/vendor"):
                    vendors.add(vf.read_text(encoding="ascii", errors="ignore").strip().lower())
            except OSError:
                pass
            if "0x10de" in vendors:
                gpus.append({"name": "NVIDIA GPU", "vendor": "nvidia", "device_type": "discrete", "vram_gb": 0.0, "driver": ""})
            elif "0x1002" in vendors:
                gpus.append({"name": "AMD Radeon", "vendor": "amd", "device_type": "discrete" if amd_vram >= 4 else "unknown", "vram_gb": amd_vram, "driver": ""})
            elif "0x8086" in vendors:
                gpus.append({"name": "Intel Graphics", "vendor": "intel", "device_type": "integrated", "vram_gb": 0.0, "driver": ""})

    if not gpus:
        gpus = [{"name": "Vulkan GPU", "vendor": "other", "device_type": "unknown", "vram_gb": 0.0, "driver": ""}]

    best = None
    best_score = (-1, -1, -1.0)
    for g in gpus:
        vgb = g["vram_gb"] or _infer_vram_gb(g["name"], g["vendor"], g["device_type"], ram_gb)
        tier, rtx_dlss, rtx_fg, is_igpu, strong_entry = _classify_gpu(g["name"], g["vendor"], g["device_type"], vgb, ram_gb, cpus)
        tier_rank = {"high": 3, "mid": 2, "entry": 1}[tier]
        disc_rank = 1 if (g["device_type"] == "discrete" and not is_igpu) else 0
        score = (disc_rank, tier_rank, vgb)
        if score > best_score:
            best_score = score
            best = {
                **g, "vram_gb": vgb, "tier": tier, "dlss_capable": rtx_dlss, "rtx_framegen": rtx_fg,
                "is_igpu": is_igpu, "strong_entry": strong_entry,
            }

    intel_linux = bool(gow3_data is not None and gow3_data.is_intel_only_linux())
    return {
        "os": os_name, "cpus": cpus, "cpu_name": cpu_name, "ram_gb": ram_gb,
        "gpu": best["name"], "vendor": best["vendor"], "device_type": best["device_type"],
        "vram_gb": best["vram_gb"], "tier": best["tier"], "dlss_capable": best["dlss_capable"],
        "rtx_framegen": best["rtx_framegen"], "is_igpu": best["is_igpu"],
        "strong_entry": best["strong_entry"], "intel_linux": intel_linux,
    }


def detect_hardware_summary():
    """Compatibility wrapper returning hardware profile fields."""
    return detect_hardware_profile()


def recommend_hardware_config(hw, upscalers=None, current_ini=None):
    """Computes the optimal TLOU ini + launcher switches for the detected hardware."""
    upscalers = upscalers or available_upscalers(current_ini or {})
    current_ini = current_ini or {}
    dlss_ok = "DLSS" in upscalers
    fsr3_ok = "FSR 3" in upscalers
    rtx_dlss = dlss_ok and hw.get("dlss_capable", False)
    rtx_fg = dlss_ok and hw.get("rtx_framegen", False)
    tier = hw["tier"]
    vram = hw.get("vram_gb", 0.0)
    ram = hw.get("ram_gb", 16)

    if tier == "high":
        res = current_ini.get("output_res", "1920x1080")
        if res not in ("2560x1440", "3840x2160"):
            res = "1920x1080"
        up = "dlss" if rtx_dlss else ("fsr3" if fsr3_ok else "taa")
        fg = 1 if (rtx_fg or fsr3_ok) else 0
        fg_mode = "dlss" if rtx_fg else "auto"
        ini = {
            "display_mode": "borderless", "output_res": res, "fps_limit": "60",
            "upscaler": up, "preset": "1", "frame_gen": fg, "frame_gen_mode": fg_mode,
            "frames_queued": "1", "live_resolution": "0", "object_motion": 1, "jitter": 1,
            "reactive": 0, "sharpen": 1, "sharpness": "0.25", "fsr1": 1, "rcas": 1,
            "rcas_strength": 30, "anisotropic_filter": "16", "fire_shadows": 1,
            "deferred_readback": 1, "stale_readback": 1,
        }
        sw = {"pro_shadows": True, "ambient_half": False, "quarter_depth": False,
              "low_vram": "off", "volumetric_rays": True, "background_shaders": True, "job_sleep": True}
    elif tier == "mid":
        up = "dlss" if rtx_dlss else ("fsr3" if fsr3_ok else "taa")
        preset = "1" if (vram >= 8.0 or up == "dlss") else "2"
        fg = 1 if (rtx_fg or fsr3_ok) else 0
        fg_mode = "dlss" if rtx_fg else "auto"
        low_vram = "on" if (0.0 < vram <= 3.5) else "auto"
        ini = {
            "display_mode": "borderless", "output_res": "1920x1080", "fps_limit": "60",
            "upscaler": up, "preset": preset, "frame_gen": fg, "frame_gen_mode": fg_mode,
            "frames_queued": "1", "live_resolution": "0", "object_motion": 1, "jitter": 1,
            "reactive": 0, "sharpen": 1, "sharpness": "0.30", "fsr1": 1, "rcas": 1,
            "rcas_strength": 35, "anisotropic_filter": "8", "fire_shadows": 0,
            "deferred_readback": 1, "stale_readback": 1,
        }
        sw = {"pro_shadows": bool(vram >= 6.0), "ambient_half": True, "quarter_depth": bool(vram < 6.0),
              "low_vram": low_vram, "volumetric_rays": False, "background_shaders": True, "job_sleep": True}
    else:
        up = "dlss" if rtx_dlss else ("fsr3" if fsr3_ok else "taa")
        preset = "3" if hw.get("strong_entry") else "4"
        fg = 1 if (fsr3_ok or rtx_fg) else 0
        low_vram = "on" if (ram <= 8 or (0.0 < vram <= 3.5)) else "auto"
        ini = {
            "display_mode": "borderless", "output_res": "1280x720", "fps_limit": "60",
            "upscaler": up, "preset": preset, "frame_gen": fg, "frame_gen_mode": "auto",
            "frames_queued": "1", "live_resolution": "0", "object_motion": 1, "jitter": 1,
            "reactive": 0, "sharpen": 1, "sharpness": "0.35", "fsr1": 1, "rcas": 1,
            "rcas_strength": 35, "anisotropic_filter": "4", "fire_shadows": 0,
            "deferred_readback": 1, "stale_readback": 1,
        }
        sw = {"pro_shadows": False, "ambient_half": True, "quarter_depth": True,
              "low_vram": low_vram, "volumetric_rays": False, "background_shaders": True, "job_sleep": True}
    return ini, sw


def format_hw_spec(hw):
    vram_s = f" · {hw['vram_gb']:.0f} GB VRAM" if hw.get("vram_gb", 0) >= 1 else ""
    return f"{hw['gpu']}{vram_s} · {hw['cpus']} CPU · {hw['ram_gb']} GB RAM · {hw['os']}"


def cache_stats(folder):
    """Total size (MiB) and file count for CUSA00552* shader cache entries."""
    entries = cache_entries(folder)
    total_bytes = 0
    files = 0
    for entry in entries:
        if entry.is_file():
            try:
                total_bytes += entry.stat().st_size
                files += 1
            except OSError:
                pass
        elif entry.is_dir():
            try:
                for p in entry.rglob("*"):
                    if p.is_file():
                        total_bytes += p.stat().st_size
                        files += 1
            except OSError:
                pass
    return {"entries": len(entries), "files": files, "mib": total_bytes / (1024 * 1024)}


FONTS_DIR = HERE / "fonts"
_REGISTERED_FONTS = False
_UI_TK_FAMILY = None


def register_bundled_fonts():
    """Registers bundled Fira Sans TTF files privately on Windows so native widgets use them."""
    global _REGISTERED_FONTS
    if _REGISTERED_FONTS:
        return True
    if sys.platform == "win32" and FONTS_DIR.is_dir():
        try:
            for ttf in sorted(FONTS_DIR.glob("*.ttf")):
                ctypes.windll.gdi32.AddFontResourceExW(str(ttf), 0x10, 0)  # FR_PRIVATE
        except Exception:
            pass
    _REGISTERED_FONTS = True
    return True


def tk_ui_font_family():
    """Distinctive typography for native Tk widgets across Windows & Linux (not stock Segoe UI)."""
    global _UI_TK_FAMILY
    if _UI_TK_FAMILY is not None:
        return _UI_TK_FAMILY
    register_bundled_fonts()
    preferred = (
        "Fira Sans", "Fira Sans SemiBold", "Bahnschrift", "Rubik",
        "Ubuntu", "Liberation Sans", "Noto Sans", "Verdana", "DejaVu Sans",
    )
    try:
        available = list(tkfont.families())
        lower_map = {name.lower(): name for name in available}
        for name in preferred:
            if name.lower() in lower_map:
                _UI_TK_FAMILY = lower_map[name.lower()]
                return _UI_TK_FAMILY
    except Exception:
        pass
    _UI_TK_FAMILY = "Fira Sans" if sys.platform == "win32" else "Sans"
    return _UI_TK_FAMILY


def ui_tk_font(size=10, weight="regular", scale=1.0, underline=False):
    sz = max(7, round(size * max(0.80, min(1.85, scale))))
    styles = []
    if weight in ("bold", "semibold"):
        styles.append("bold")
    if underline:
        styles.append("underline")
    fam = tk_ui_font_family()
    return (fam, sz, *styles) if styles else (fam, sz)


def _blend_hex(hex_a, hex_b, t):
    """Linear RGB blend between two #rrggbb hex colors for smooth UI transitions."""
    t = max(0.0, min(1.0, float(t)))
    a = hex_a.lstrip("#")
    b = hex_b.lstrip("#")
    r0, g0, b0 = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
    r1, g1, b1 = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
    return f"#{round(r0 + (r1 - r0) * t):02x}{round(g0 + (g1 - g0) * t):02x}{round(b0 + (b1 - b0) * t):02x}"


class FontEngine:
    """Crisp Fira Sans TrueType renderer via Pillow across Windows & Linux (distinct fork typography)."""

    def __init__(self, scale=1.0):
        register_bundled_fonts()
        self.scale = scale
        self.pil = False
        self.has_tk_ttf = False
        self.paths = {}
        self._fonts = {}
        self._photos = {}
        self._art_cache = {}
        self._toggle_cache = {}
        self._probe_draw = None
        try:
            self.has_tk_ttf = len(tkfont.families()) > 4
        except (tk.TclError, RuntimeError):
            self.has_tk_ttf = False
        try:
            from PIL import Image, ImageDraw, ImageFont, ImageTk
            self.Image = Image
            self.ImageDraw = ImageDraw
            self.ImageFont = ImageFont
            self.ImageTk = ImageTk
            self._probe_draw = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
            self._discover()
            self.pil = bool(self.paths)
        except ImportError:
            pass

    def _discover(self):
        bundled = {
            "regular": [FONTS_DIR / "FiraSans-Regular.ttf"],
            "semibold": [FONTS_DIR / "FiraSans-SemiBold.ttf", FONTS_DIR / "FiraSans-Bold.ttf"],
            "bold": [FONTS_DIR / "FiraSans-Bold.ttf", FONTS_DIR / "FiraSansCondensed-Bold.ttf"],
            "mono": [],
        }
        if sys.platform == "win32":
            win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
            candidates = {
                "regular": [*bundled["regular"], win / "bahnschrift.ttf", win / "verdana.ttf", win / "arial.ttf"],
                "semibold": [*bundled["semibold"], win / "bahnschrift.ttf", win / "verdanab.ttf", win / "arialbd.ttf"],
                "bold": [*bundled["bold"], win / "bahnschrift.ttf", win / "verdanab.ttf", win / "arialbd.ttf"],
                "mono": [win / "consola.ttf", *bundled["regular"], win / "cour.ttf"],
            }
        else:
            candidates = {
                "regular": [
                    *bundled["regular"],
                    Path("/usr/share/fonts/TTF/FiraSans-Regular.ttf"),
                    Path("/usr/share/fonts/TTF/Ubuntu-R.ttf"),
                    Path("/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf"),
                    Path("/usr/share/fonts/TTF/DejaVuSans.ttf"),
                    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
                ],
                "semibold": [
                    *bundled["semibold"],
                    Path("/usr/share/fonts/TTF/FiraSans-SemiBold.ttf"),
                    Path("/usr/share/fonts/TTF/FiraSans-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/ubuntu/Ubuntu-M.ttf"),
                    Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
                ],
                "bold": [
                    *bundled["bold"],
                    Path("/usr/share/fonts/TTF/FiraSans-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf"),
                    Path("/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
                    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
                ],
                "mono": [
                    Path("/usr/share/fonts/Adwaita/AdwaitaMono-Regular.ttf"),
                    Path("/usr/share/fonts/TTF/DejaVuSansMono.ttf"),
                    Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
                    *bundled["regular"],
                ],
            }
        for weight, paths in candidates.items():
            for path in paths:
                if path.is_file():
                    self.paths[weight] = str(path)
                    break
        if "regular" in self.paths:
            self.paths.setdefault("semibold", self.paths["regular"])
            self.paths.setdefault("bold", self.paths["semibold"])
            self.paths.setdefault("mono", self.paths["regular"])

    def scaled(self, size, cap=1.80):
        return max(8, round(size * max(0.80, min(cap, self.scale))))

    def tk_font(self, size=10, weight="regular", underline=False, cap=1.90):
        return ui_tk_font(size, weight=weight, scale=max(0.80, min(cap, self.scale)), underline=underline)

    def font(self, weight="regular", size=13):
        actual = self.scaled(size, cap=2.2)
        key = (weight, actual)
        if key not in self._fonts:
            path = self.paths.get(weight) or self.paths.get("regular")
            try:
                self._fonts[key] = self.ImageFont.truetype(path, actual)
            except Exception:
                self._fonts[key] = self.ImageFont.load_default()
        return self._fonts[key]

    @staticmethod
    def rgba(hex_color, alpha=255):
        h = hex_color.lstrip("#")
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)

    def wrap_lines(self, draw, text, fnt, max_width):
        text = "" if text is None else str(text)
        if max_width <= 0:
            return text.splitlines() or [""]
        lines = []
        for para in text.splitlines() or [""]:
            if not para:
                lines.append("")
                continue
            cur = ""
            for word in para.split(" "):
                cand = word if not cur else f"{cur} {word}"
                if draw.textlength(cand, font=fnt) <= max_width:
                    cur = cand
                else:
                    if cur:
                        lines.append(cur)
                    cur = word
            if cur:
                lines.append(cur)
        return lines or [""]

    def text_photo(self, text, weight="regular", size=13, fg=TEXT, bg=CARD_BG, wrap=0, align="left", pad_y=2):
        key = ("txt", round(self.scale, 3), text, weight, size, fg, bg, wrap, align, pad_y)
        cached = self._photos.get(key)
        if cached is not None:
            return cached
        fnt = self.font(weight, size)
        probe = self._probe_draw or self.ImageDraw.Draw(self.Image.new("RGBA", (4, 4)))
        wrap_eff = round(wrap * max(1.0, min(1.65, self.scale))) if wrap > 0 else 0
        lines = self.wrap_lines(probe, text, fnt, wrap_eff)
        widths = [max(1, int(math.ceil(probe.textlength(line, font=fnt)))) for line in lines]
        bbox = probe.textbbox((0, 0), "Ágy|", font=fnt)
        line_h = max(self.scaled(size) + 3, (bbox[3] - bbox[1]) + 4)
        w = max(4, (max(widths) if align == "left" else max(wrap_eff, max(widths))) + 4)
        h = max(line_h + pad_y * 2, len(lines) * line_h + pad_y * 2)
        im = self.Image.new("RGBA", (w, h), self.rgba(bg))
        draw = self.ImageDraw.Draw(im)
        fg_c = self.rgba(fg)
        y = pad_y - bbox[1] + 1
        for line, lw in zip(lines, widths):
            x = 1 if align == "left" else ((w - lw) // 2 if align == "center" else max(1, w - lw - 1))
            draw.text((x, y), line, font=fnt, fill=fg_c)
            y += line_h
        photo = self.ImageTk.PhotoImage(im)
        if len(self._photos) > 400:
            self._photos.clear()
        self._photos[key] = photo
        return photo

    def pill_button_photo(self, width, height, text, bg_fill, fg_color, border_color=None,
                          radius=10, weight="semibold", size=13, outer_bg=BG):
        key = ("btn", round(self.scale, 3), width, height, text, bg_fill, fg_color, border_color, radius, weight, size, outer_bg)
        cached = self._photos.get(key)
        if cached is not None:
            return cached
        ss = 2
        s_btn = max(0.85, min(1.45, self.scale))
        fnt = self.font(weight, size * ss)
        probe = self._probe_draw or self.ImageDraw.Draw(self.Image.new("RGBA", (4, 4)))
        tw = probe.textlength(text, font=fnt)
        bbox = probe.textbbox((0, 0), text or "Ag", font=fnt)
        th = bbox[3] - bbox[1]
        bw = max(round(width * s_btn), int(math.ceil(tw / ss)) + 28)
        bh = max(round(height * min(1.38, s_btn)), int(math.ceil(th / ss)) + 14)
        sw, sh = bw * ss, bh * ss
        im = self.Image.new("RGBA", (sw, sh), self.rgba(outer_bg))
        draw = self.ImageDraw.Draw(im)
        b_col = self.rgba(border_color) if border_color else None
        draw.rounded_rectangle((1, 1, sw - 2, sh - 2), radius=round(radius * ss * s_btn),
                               fill=self.rgba(bg_fill), outline=b_col, width=ss if b_col else 0)
        tx = (sw - tw) / 2
        ty = (sh - th) / 2 - bbox[1]
        draw.text((tx, ty), text, font=fnt, fill=self.rgba(fg_color))
        photo = self.ImageTk.PhotoImage(im.resize((bw, bh), self.Image.LANCZOS))
        if len(self._photos) > 400:
            self._photos.clear()
        self._photos[key] = photo
        return photo

    def dropdown_photo(self, width, height, text, bg_fill, border_color, fg_color, arrow_color,
                       radius=10, weight="regular", size=14, outer_bg=CARD_BG):
        key = ("drp", round(self.scale, 3), width, height, text, bg_fill, border_color, fg_color, arrow_color, radius, weight, size, outer_bg)
        cached = self._photos.get(key)
        if cached is not None:
            return cached
        ss = 2
        s_ui = max(0.85, min(1.50, self.scale))
        fnt = self.font(weight, size * ss)
        bw = max(90, int(width))
        bh = max(28, int(height))
        sw, sh = bw * ss, bh * ss
        im = self.Image.new("RGBA", (sw, sh), self.rgba(outer_bg))
        draw = self.ImageDraw.Draw(im)
        rad = round(radius * ss * min(1.3, s_ui))
        draw.rounded_rectangle((1, 1, sw - 2, sh - 2), radius=rad,
                               fill=self.rgba(bg_fill), outline=self.rgba(border_color), width=ss)
        pad_x = round(14 * ss * min(1.25, s_ui))
        arrow_space = round(32 * ss * min(1.25, s_ui))
        max_tw = max(40, sw - pad_x - arrow_space)
        shown = "" if text is None else str(text)
        if draw.textlength(shown, font=fnt) > max_tw:
            while len(shown) > 1 and draw.textlength(shown + "…", font=fnt) > max_tw:
                shown = shown[:-1]
            shown += "…"
        bbox = draw.textbbox((0, 0), shown or "Ag", font=fnt)
        th = bbox[3] - bbox[1]
        ty = (sh - th) / 2 - bbox[1]
        draw.text((pad_x, ty), shown, font=fnt, fill=self.rgba(fg_color))
        # Crisp downward chevron
        cx = sw - round(17 * ss * min(1.2, s_ui))
        cy = sh // 2 + ss
        cw = round(5 * ss * min(1.25, s_ui))
        ch = round(3.5 * ss * min(1.25, s_ui))
        draw.line([(cx - cw, cy - ch), (cx, cy + ch), (cx + cw, cy - ch)],
                  fill=self.rgba(arrow_color), width=max(2, round(1.8 * ss)), joint="curve")
        photo = self.ImageTk.PhotoImage(im.resize((bw, bh), self.Image.LANCZOS))
        if len(self._photos) > 400:
            self._photos.clear()
        self._photos[key] = photo
        return photo

    def sidebar_item_photo(self, width, height, icon_kind, label, active, hover, outer_bg=SIDEBAR_BG, hover_t=None):
        scale = 2
        s_ui = max(0.85, min(1.38, self.scale))
        sw, sh = width * scale, height * scale
        im = self.Image.new("RGBA", (sw, sh), self.rgba(outer_bg))
        draw = self.ImageDraw.Draw(im)
        ht = (1.0 if hover else 0.0) if hover_t is None else max(0.0, min(1.0, float(hover_t)))
        if active:
            fill_c = _blend_hex("#1a2232", "#202a3e", ht * 0.65)
            draw.rounded_rectangle((2, 2, sw - 4, sh - 4), radius=10 * scale,
                                   fill=self.rgba(fill_c), outline=self.rgba("#2f3b52"), width=2)
            draw.rounded_rectangle((2, 10 * scale, 5 * scale, sh - 10 * scale), radius=3,
                                   fill=self.rgba(ACCENT))
        elif ht > 0.02:
            draw.rounded_rectangle((2, 2, sw - 4, sh - 4), radius=10 * scale,
                                   fill=self.rgba(_blend_hex(outer_bg, "#141925", ht)))
        col = self.rgba(ACCENT if active else _blend_hex(MUTED, TEXT, ht))
        ix, iy = round(20 * scale * min(1.25, s_ui)), sh // 2
        s = round(7 * scale * min(1.25, s_ui))
        if icon_kind == "home":
            draw.polygon([(ix, iy - s), (ix + s, iy - 1), (ix + s - 3, iy - 1), (ix + s - 3, iy + s),
                          (ix - s + 3, iy + s), (ix - s + 3, iy - 1), (ix - s, iy - 1)], outline=col, width=3)
        elif icon_kind == "gfx":
            draw.rounded_rectangle((ix - s, iy - s + 2, ix + s, iy + s - 2), radius=4, outline=col, width=3)
            draw.line((ix - 4, iy + s + 3, ix + 4, iy + s + 3), fill=col, width=3)
        elif icon_kind == "sun":
            draw.ellipse((ix - 5 * scale, iy - 5 * scale, ix + 5 * scale, iy + 5 * scale), outline=col, width=3)
            for dx, dy in ((0, -s - 2), (0, s + 2), (-s - 2, 0), (s + 2, 0)):
                draw.line((ix + dx * 0.65, iy + dy * 0.65, ix + dx, iy + dy), fill=col, width=3)
        elif icon_kind == "bolt":
            draw.polygon([(ix + 2, iy - s - 2), (ix - s + 3, iy + 2), (ix, iy + 2),
                          (ix - 2, iy + s + 2), (ix + s - 3, iy - 2), (ix, iy - 2)], outline=col, width=3)
        elif icon_kind == "opts":
            draw.ellipse((ix - 5 * scale, iy - 5 * scale, ix + 5 * scale, iy + 5 * scale), outline=col, width=3)
            draw.ellipse((ix - 2 * scale, iy - 2 * scale, ix + 2 * scale, iy + 2 * scale), fill=col)
        elif icon_kind == "pad":
            draw.rounded_rectangle((ix - s - 2, iy - s + 3, ix + s + 2, iy + s - 3), radius=6, outline=col, width=3)
            draw.ellipse((ix - 6, iy - 2, ix - 2, iy + 2), fill=col)
            draw.ellipse((ix + 2, iy - 2, ix + 6, iy + 2), fill=col)
        else:
            draw.rounded_rectangle((ix - s, iy - s + 2, ix + s, iy + s - 2), radius=4, outline=col, width=3)
            draw.line((ix - s, iy - 3, ix, iy - 3), fill=col, width=3)
        fnt = self.font("semibold" if active else "regular", 13 * scale)
        bbox = draw.textbbox((0, 0), label, font=fnt)
        ty = (sh - (bbox[3] - bbox[1])) / 2 - bbox[1]
        txt_col = TEXT if active else _blend_hex(MUTED, TEXT, ht)
        draw.text((round(38 * scale * min(1.25, s_ui)), ty), label, font=fnt, fill=self.rgba(txt_col))
        return self.ImageTk.PhotoImage(im.resize((width, height), self.Image.LANCZOS))

    def toggle_photo(self, value, width=None, height=None, bg=CARD_BG, pos=None):
        s_tog = max(0.90, min(1.50, self.scale))
        w = round((width or 46) * s_tog) if width is None else width
        h = round((height or 25) * s_tog) if height is None else height
        p = (1.0 if value else 0.0) if pos is None else max(0.0, min(1.0, float(pos)))
        cache_key = (w, h, bg, round(p, 2))
        cached = self._toggle_cache.get(cache_key)
        if cached is not None:
            return cached
        scale = 2
        sw, sh = w * scale, h * scale
        im = self.Image.new("RGBA", (sw, sh), self.rgba(bg))
        draw = self.ImageDraw.Draw(im)
        r = sh // 2 - 2
        track = self.rgba(_blend_hex("#242c3d", ACCENT, p))
        border = self.rgba(_blend_hex("#3a465e", ACCENT_HOT, p))
        draw.rounded_rectangle((2, 2, sw - 3, sh - 3), radius=r, fill=track, outline=border, width=2)
        pad = round(6 * min(1.3, s_tog))
        diam = sh - pad * 2
        kx = pad + (sw - pad * 2 - diam) * p
        knob = self.rgba(_blend_hex("#e2e8f0", "#0b0d12", p))
        draw.ellipse((kx, pad, kx + diam, pad + diam), fill=knob)
        photo = self.ImageTk.PhotoImage(im.resize((w, h), self.Image.LANCZOS))
        if len(self._toggle_cache) > 128:
            self._toggle_cache.clear()
        self._toggle_cache[cache_key] = photo
        return photo

    def logo_badge_photo(self, game_dir, size=42, bg=SIDEBAR_BG):
        scale = 2
        ss = size * scale
        im = self.Image.new("RGBA", (ss, ss), self.rgba(bg))
        icon_path = Path(game_dir) / GAME_ICON if game_dir else None
        if icon_path and icon_path.is_file():
            try:
                key = str(icon_path)
                base_src = self._art_cache.get(key)
                if base_src is None:
                    base_src = self.Image.open(icon_path).convert("RGBA")
                    self._art_cache[key] = base_src
                src = base_src.resize((ss, ss), self.Image.LANCZOS)
                mask = self.Image.new("L", (ss, ss), 0)
                self.ImageDraw.Draw(mask).rounded_rectangle((0, 0, ss - 1, ss - 1), radius=10 * scale, fill=255)
                im.paste(src, (0, 0), mask)
                self.ImageDraw.Draw(im).rounded_rectangle((1, 1, ss - 2, ss - 2), radius=10 * scale,
                                                          outline=self.rgba("#3a455a"), width=2)
                return self.ImageTk.PhotoImage(im.resize((size, size), self.Image.LANCZOS))
            except Exception:
                pass
        draw = self.ImageDraw.Draw(im)
        draw.rounded_rectangle((1, 1, ss - 2, ss - 2), radius=10 * scale, fill=self.rgba("#1a2232"),
                               outline=self.rgba(ACCENT), width=3)
        fnt = self.font("bold", 14 * scale)
        tw = draw.textlength("TLOU", font=fnt)
        bbox = draw.textbbox((0, 0), "TLOU", font=fnt)
        draw.text(((ss - tw) / 2, (ss - (bbox[3] - bbox[1])) / 2 - bbox[1]), "TLOU",
                  font=fnt, fill=self.rgba(ACCENT))
        return self.ImageTk.PhotoImage(im.resize((size, size), self.Image.LANCZOS))

    def hero_banner_photo(self, width, height, game_dir, title_text, subtitle_text, hw_badge=None,
                          status_badge=None, status_color=OK):
        im = self.Image.new("RGBA", (width, height), self.rgba(BG))
        if LAUNCHER_BANNER.is_file():
            art_path = LAUNCHER_BANNER
        else:
            candidates = [Path(game_dir)] if game_dir else []
            fallback = discover_game_folder(require_eboot=False)
            if fallback and fallback not in candidates:
                candidates.append(fallback)
            art_path = next((f / p for f in candidates if f for p in ART if (f / p).is_file()), None)
        if art_path is not None:
            try:
                key = str(art_path)
                raw_art = self._art_cache.get(key)
                if raw_art is None:
                    raw_art = self.Image.open(art_path).convert("RGBA")
                    self._art_cache[key] = raw_art
                scale = max(width / raw_art.width, height / raw_art.height)
                aw, ah = max(width, round(raw_art.width * scale)), max(height, round(raw_art.height * scale))
                art = raw_art.resize((aw, ah), self.Image.BILINEAR)
                top = int((ah - height) * 0.52) if art_path == LAUNCHER_BANNER else (ah - height) // 2
                art = art.crop((aw - width, top, aw, top + height))
                h_strip = self.Image.new("RGBA", (width, 1), (0, 0, 0, 0))
                h_strip.putdata([
                    (11, 14, 21, int(242 * (1.0 - max(0.0, min(1.0, (x - width * 0.14) / (width * 0.56))))
                                     + 28 * max(0.0, min(1.0, (x - width * 0.14) / (width * 0.56)))))
                    for x in range(width)
                ])
                im = self.Image.alpha_composite(art, h_strip.resize((width, height), self.Image.NEAREST))
                fade_h = min(42, height)
                v_strip = self.Image.new("RGBA", (1, fade_h), (0, 0, 0, 0))
                v_strip.putdata([(10, 12, 16, int(220 * y / max(1, fade_h))) for y in range(fade_h)])
                bot_full = self.Image.new("RGBA", (width, height), (0, 0, 0, 0))
                bot_full.paste(v_strip.resize((width, fade_h), self.Image.NEAREST), (0, height - fade_h))
                im = self.Image.alpha_composite(im, bot_full)
            except Exception:
                pass
        else:
            s_strip = self.Image.new("RGBA", (width, 1), (0, 0, 0, 0))
            s_strip.putdata([
                (224, 159, 62, max(0, int(26 * (1.0 - abs(x - width * 0.78) / (width * 0.42)))))
                for x in range(width)
            ])
            im = self.Image.alpha_composite(im, s_strip.resize((width, height), self.Image.NEAREST))
        draw = self.ImageDraw.Draw(im)
        draw.line((0, height - 1, width, height - 1), fill=self.rgba(BORDER), width=1)
        s_ui = max(0.85, min(1.38, self.scale))
        bh = round(25 * s_ui)
        b_pad = round(16 * s_ui)
        bf = self.font("semibold", 11)
        if hw_badge:
            pad_hw = round(26 * min(1.3, s_ui))
            hw_w = int(draw.textlength(hw_badge, font=bf)) + pad_hw
            draw.rounded_rectangle((28, b_pad, 28 + hw_w, b_pad + bh), radius=round(11 * s_ui), fill=self.rgba("#141a26", 220),
                                   outline=self.rgba("#323d52"), width=1)
            hb = draw.textbbox((0, 0), hw_badge, font=bf)
            draw.text((28 + pad_hw // 2, b_pad + (bh - (hb[3] - hb[1])) / 2 - hb[1]), hw_badge,
                      font=bf, fill=self.rgba(MUTED))
        if status_badge:
            pad_l = round(26 * min(1.3, s_ui))
            pad_r = round(14 * min(1.3, s_ui))
            sb_w = int(draw.textlength(status_badge, font=bf)) + pad_l + pad_r
            margin_r = round(24 * min(1.3, s_ui))
            sx0 = max(320, width - margin_r - sb_w)
            draw.rounded_rectangle((sx0, b_pad, sx0 + sb_w, b_pad + bh), radius=round(12 * s_ui), fill=self.rgba("#111724", 230),
                                   outline=self.rgba(status_color, 185), width=1)
            sbb = draw.textbbox((0, 0), status_badge, font=bf)
            dy = b_pad + bh // 2
            dr = max(4, round(4 * min(1.3, s_ui)))
            dx = sx0 + round(12 * min(1.3, s_ui))
            draw.ellipse((dx - dr, dy - dr, dx + dr, dy + dr), fill=self.rgba(status_color))
            draw.text((sx0 + pad_l, b_pad + (bh - (sbb[3] - sbb[1])) / 2 - sbb[1]), status_badge,
                      font=bf, fill=self.rgba(TEXT))
        tf = self.font("bold", 28)
        y_title = round(46 * s_ui)
        draw.text((28, y_title), "THE LAST OF US", font=tf, fill=self.rgba(TEXT))
        sf = self.font("semibold", 13)
        y_sub = round(84 * s_ui)
        draw.text((30, y_sub), title_text, font=sf, fill=self.rgba(ACCENT))
        pf = self.font("regular", 12)
        lines = self.wrap_lines(draw, subtitle_text, pf, max(240, width - 300))
        y = round(114 * s_ui)
        for line in lines[:2]:
            draw.text((30, y), line, font=pf, fill=self.rgba("#dbe3ef"))
            y += round(18 * s_ui)
        return self.ImageTk.PhotoImage(im)


class CrispLabel(tk.Label):
    """Label rendered with Pillow TrueType when available, else standard Tk label."""

    def __init__(self, parent, engine, text="", bg=CARD_BG, fg=TEXT, weight="regular", size=13, wrap=0, align="left"):
        self.engine = engine
        self._opts = {"text": text, "bg": bg, "fg": fg, "weight": weight, "size": size, "wrap": wrap, "align": align}
        super().__init__(parent, bg=bg, bd=0, highlightthickness=0, justify=align, anchor="w" if align == "left" else "center")
        self._render()

    def _render(self):
        o = self._opts
        if self.engine and self.engine.pil:
            self._img = self.engine.text_photo(o["text"], o["weight"], o["size"], o["fg"], o["bg"], o["wrap"], o["align"])
            self.configure(image=self._img, text="")
        else:
            sz = self.engine.scaled(max(8, o["size"] - 3), 1.65) if self.engine else max(8, o["size"] - 3)
            fnt = ui_tk_font(sz, weight=o["weight"])
            wrap_eff = round(o["wrap"] * self.engine.scale) if (o["wrap"] > 0 and self.engine) else o["wrap"]
            self.configure(image="", text=o["text"], fg=o["fg"], bg=o["bg"], font=fnt,
                           wraplength=wrap_eff if wrap_eff > 0 else 0)

    def set_text(self, text, fg=None, bg=None):
        changed = text != self._opts["text"] or (fg and fg != self._opts["fg"]) or (bg and bg != self._opts["bg"])
        if not changed:
            return
        self._opts["text"] = text
        if fg:
            self._opts["fg"] = fg
        if bg:
            self._opts["bg"] = bg
        self._render()


class ModernButton(tk.Label):
    """Rounded Pillow-rendered CTA or secondary button with .config(state=, text=, bg=) support."""

    def __init__(self, parent, engine, text, command, width=160, height=38, bg=CARD_ALT, fg=TEXT,
                 hover_bg=None, active_fg=None, border=BORDER, outer_bg=BG, weight="semibold", size=13, radius=10):
        self.engine = engine
        self._command = command
        self._text = text
        self._btn_w, self._btn_h = width, height
        self._bg = bg
        self._fg = fg
        self._hover_bg = hover_bg or ("#f2b754" if bg == ACCENT else "#242d3f")
        self._active_fg = active_fg or fg
        self._border = border
        self._outer_bg = outer_bg
        self._weight = weight
        self._size = size
        self._radius = radius
        self._state = "normal"
        self._hover = False
        self._hover_t = 0.0
        self._hover_job = None
        super().__init__(parent, bg=outer_bg, bd=0, highlightthickness=0, cursor="hand2")
        self._draw()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, event):
        if event.widget is self and self._hover_job is not None:
            try:
                self.after_cancel(self._hover_job)
            except tk.TclError:
                pass
            self._hover_job = None

    def _draw(self):
        if self._state == "disabled":
            bg, fg, border = DISABLED, SUBTLE, BORDER
            super().configure(cursor="")
        else:
            base_border = ACCENT_HOT if self._bg == ACCENT else self._border
            hover_border = ACCENT_HOT if self._bg == ACCENT else "#475878"
            t = self._hover_t
            bg = _blend_hex(self._bg, self._hover_bg, t)
            fg = _blend_hex(self._fg, self._active_fg, t)
            border = _blend_hex(base_border, hover_border, t)
            super().configure(cursor="hand2")
        if self.engine and self.engine.pil:
            self._img = self.engine.pill_button_photo(
                self._btn_w, self._btn_h, self._text, bg, fg, border_color=border,
                radius=self._radius, weight=self._weight, size=self._size, outer_bg=self._outer_bg,
            )
            super().configure(image=self._img, text="")
        else:
            sz = self.engine.scaled(max(9, self._size - 3), 1.65) if self.engine else max(9, self._size - 3)
            super().configure(image="", text=self._text, bg=bg, fg=fg, padx=12, pady=6,
                              font=ui_tk_font(sz, weight="semibold"))

    def _animate_hover(self):
        self._hover_job = None
        if not self.winfo_exists():
            return
        target = 1.0 if (self._hover and self._state != "disabled") else 0.0
        diff = target - self._hover_t
        if abs(diff) <= 0.12:
            self._hover_t = target
            self._draw()
            return
        self._hover_t += (0.25 if diff > 0 else -0.25)
        self._hover_t = max(0.0, min(1.0, self._hover_t))
        self._draw()
        self._hover_job = self.after(16, self._animate_hover)

    def _on_enter(self, _):
        self._hover = True
        if self._hover_job is None:
            self._hover_job = self.after(16, self._animate_hover)

    def _on_leave(self, _):
        self._hover = False
        if self._hover_job is None:
            self._hover_job = self.after(16, self._animate_hover)

    def _on_click(self, e):
        if self._state != "disabled" and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            if self._command:
                self._command()

    def config(self, cnf=None, **kw):
        self.configure(cnf, **kw)

    def configure(self, cnf=None, **kw):
        kw = dict(cnf or {}, **kw)
        redraw = False
        if "state" in kw:
            self._state = kw.pop("state")
            redraw = True
        if "text" in kw:
            self._text = kw.pop("text")
            redraw = True
        if "bg" in kw:
            new_bg = kw.pop("bg")
            self._bg = new_bg
            self._hover_bg = "#f2b754" if new_bg == ACCENT else ("#242d3f" if new_bg != DISABLED else DISABLED)
            redraw = True
        if "fg" in kw:
            self._fg = kw.pop("fg")
            redraw = True
        if kw:
            super().configure(**kw)
        if redraw:
            self._draw()


class ModernToggle(tk.Frame):
    """Sleek pill toggle switch with smooth glide transition synchronized cleanly with a BooleanVar."""

    def __init__(self, parent, engine, text, variable, command=None, bg=CARD_BG, info_cb=None, wrap=300):
        super().__init__(parent, bg=bg)
        self.engine = engine
        self.variable = variable
        self.command = command
        self._bg = bg
        self._pos = 1.0 if bool(variable.get()) else 0.0
        self._anim_job = None
        self.columnconfigure(0, weight=1)

        left = tk.Frame(self, bg=bg)
        left.grid(row=0, column=0, sticky="w")
        self.label = CrispLabel(left, engine, text=text, bg=bg, fg=TEXT, size=14, wrap=wrap)
        self.label.pack(side="left", anchor="w")
        self.label.configure(cursor="hand2")
        self.label.bind("<Button-1>", lambda _: self.toggle())
        if info_cb is not None:
            info_cb(left).pack(side="left", padx=(6, 0))

        self.pill = tk.Label(self, bg=bg, bd=0, highlightthickness=0, cursor="hand2")
        self.pill.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.pill.bind("<Button-1>", lambda _: self.toggle())

        self._trace_id = self.variable.trace_add("write", lambda *_: self._refresh())
        self.bind("<Destroy>", self._cleanup, add="+")
        self._draw_pos(self._pos)

    def _cleanup(self, event):
        if event.widget is self:
            if self._anim_job is not None:
                try:
                    self.after_cancel(self._anim_job)
                except tk.TclError:
                    pass
                self._anim_job = None
            if self._trace_id:
                try:
                    self.variable.trace_remove("write", self._trace_id)
                except tk.TclError:
                    pass
                self._trace_id = None

    def toggle(self):
        self.variable.set(not bool(self.variable.get()))
        if self.command:
            self.command()

    def _draw_pos(self, pos):
        if not self.winfo_exists():
            return
        val = pos >= 0.5
        if self.engine and self.engine.pil:
            self._pill_img = self.engine.toggle_photo(val, bg=self._bg, pos=pos)
            self.pill.configure(image=self._pill_img, text="")
        else:
            self.pill.configure(image="", text="ON" if val else "OFF",
                                bg=ACCENT if val else BORDER, fg=BG if val else MUTED, padx=8, pady=2)

    def _animate(self):
        self._anim_job = None
        if not self.winfo_exists():
            return
        target = 1.0 if bool(self.variable.get()) else 0.0
        diff = target - self._pos
        if abs(diff) <= 0.08:
            self._pos = target
            self._draw_pos(self._pos)
            return
        self._pos += diff * 0.42
        self._draw_pos(self._pos)
        self._anim_job = self.after(15, self._animate)

    def _refresh(self):
        if not self.winfo_exists():
            return
        if self._anim_job is None:
            self._anim_job = self.after(15, self._animate)


class ModernSlider(tk.Frame):
    """Smooth dark slider with amber progress track and exact cursor tracking."""

    def __init__(self, parent, engine, text, variable, lo, hi, step=5, suffix="%",
                 command=None, bg=CARD_BG, info_cb=None, track_w=176):
        super().__init__(parent, bg=bg)
        self.engine = engine
        self.variable = variable
        self.lo, self.hi, self.step, self.suffix = lo, hi, step, suffix
        self.command = command
        self._bg = bg
        self._tw = engine.scaled(track_w, 1.50) if engine else track_w
        self._ch = engine.scaled(24, 1.40) if engine else 24
        self._pending = None
        self._dragging = False
        self.columnconfigure(0, weight=1)

        top = tk.Frame(self, bg=bg)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        top.columnconfigure(0, weight=1)
        left = tk.Frame(top, bg=bg)
        left.grid(row=0, column=0, sticky="w")
        CrispLabel(left, engine, text=text, bg=bg, fg=TEXT, size=14).pack(side="left")
        if info_cb is not None:
            info_cb(left).pack(side="left", padx=(6, 0))
        self.readout = CrispLabel(top, engine, text=f"{variable.get()}{suffix}", bg=bg, fg=ACCENT,
                                  weight="semibold", size=14, align="right")
        self.readout.grid(row=0, column=1, sticky="e")

        self.canvas = tk.Canvas(self, width=self._tw, height=self._ch, bg=bg, highlightthickness=0, cursor="hand2")
        self.canvas.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self._trace_id = self.variable.trace_add("write", lambda *_: self._redraw())
        self.bind("<Destroy>", self._cleanup, add="+")
        self._redraw()

    def _track_geom(self):
        cw = self.canvas.winfo_width()
        w = cw if cw > 24 else self._tw
        r = max(6, round(self._ch * 0.34))
        pad = r + 3
        cy = self._ch // 2
        bh = max(3, round(self._ch * 0.14))
        return w, pad, cy, r, bh

    def _cleanup(self, event):
        if event.widget is self:
            if self._pending:
                try:
                    self.after_cancel(self._pending)
                except tk.TclError:
                    pass
                self._pending = None
            if self._trace_id:
                try:
                    self.variable.trace_remove("write", self._trace_id)
                except tk.TclError:
                    pass
                self._trace_id = None

    def _schedule_command(self, delay_ms=200):
        if not self.command:
            return
        if self._pending:
            try:
                self.after_cancel(self._pending)
            except tk.TclError:
                pass
        self._pending = self.after(delay_ms, self.command)

    def _on_press(self, event):
        self._dragging = True
        self._drag(event)

    def _on_release(self, event):
        self._dragging = False
        self._drag(event)
        self._schedule_command(delay_ms=40)

    def _drag(self, event):
        w, pad, _cy, _r, _bh = self._track_geom()
        ratio = max(0.0, min(1.0, (event.x - pad) / max(1, w - pad * 2)))
        raw = self.lo + ratio * (self.hi - self.lo)
        snapped = int(round((raw - self.lo) / self.step) * self.step + self.lo)
        snapped = max(self.lo, min(self.hi, snapped))
        if snapped != self.variable.get():
            self.variable.set(snapped)
        self._redraw()
        if not self._dragging:
            self._schedule_command(delay_ms=160)

    def _redraw(self):
        if not self.winfo_exists():
            return
        val = max(self.lo, min(self.hi, int(self.variable.get())))
        self.readout.set_text(f"{val}{self.suffix}")
        c = self.canvas
        c.delete("all")
        w, pad, cy, r, bh = self._track_geom()
        span = max(1, w - pad * 2)
        ratio = (val - self.lo) / max(1, self.hi - self.lo)
        kx = pad + ratio * span
        rounded(c, pad, cy - bh, w - pad, cy + bh, bh, fill="#242c3d", outline="")
        if kx > pad + 2:
            rounded(c, pad, cy - bh, kx, cy + bh, bh, fill=ACCENT, outline="")
        c.create_oval(kx - r, cy - r, kx + r, cy + r, fill="#f8fafc", outline=ACCENT, width=2)


class ModernProgressBar(tk.Frame):
    """Sleek rounded canvas progress bar with smooth animated fill easing."""

    def __init__(self, parent, engine, bg=CARD_BG, height=10):
        super().__init__(parent, bg=bg)
        self.engine = engine
        self._bg = bg
        self._fraction = 0.0
        self._target_fraction = 0.0
        self._color = ACCENT
        self._anim_job = None
        h = max(8, engine.scaled(height) if engine else height)
        self.canvas = tk.Canvas(self, height=h, bg=bg, bd=0, highlightthickness=0)
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", lambda _: self._draw())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.after_idle(self._draw)

    def _on_destroy(self, event):
        if event.widget is self and self._anim_job is not None:
            try:
                self.after_cancel(self._anim_job)
            except tk.TclError:
                pass
            self._anim_job = None

    def set_progress(self, fraction, color=ACCENT):
        self._target_fraction = max(0.0, min(1.0, float(fraction)))
        self._color = color
        if self._target_fraction <= 0.01 or self._target_fraction < self._fraction:
            self._fraction = self._target_fraction
            self._draw()
            return
        if self._anim_job is None:
            self._anim_job = self.after(16, self._step)

    def _step(self):
        self._anim_job = None
        if not self.winfo_exists():
            return
        diff = self._target_fraction - self._fraction
        if abs(diff) <= 0.008:
            self._fraction = self._target_fraction
            self._draw()
            return
        self._fraction += diff * 0.35
        self._draw()
        self._anim_job = self.after(16, self._step)

    def _draw(self):
        c = self.canvas
        if not c.winfo_exists():
            return
        w = max(80, c.winfo_width() if c.winfo_width() > 10 else 420)
        h = max(8, c.winfo_height() if c.winfo_height() > 4 else 10)
        r = max(3, (h - 2) // 2)
        c.delete("all")
        cy = h // 2
        rounded(c, 1, cy - r, w - 1, cy + r, r, fill="#242c3d", outline="")
        fill_w = round((w - 2) * self._fraction)
        if fill_w >= 2 * r:
            rounded(c, 1, cy - r, 1 + fill_w, cy + r, r, fill=self._color, outline="")
        elif fill_w > 0:
            rounded(c, 1, cy - r, 1 + max(2 * r, fill_w), cy + r, r, fill=self._color, outline="")


class ModernDropdown(tk.Frame):
    """Scaled dark dropdown selector & crisp sandwich popup menu matching ModernButton/Toggle."""

    def __init__(self, parent, engine, variable, values, command=None, width=28, size=14,
                 bg=CARD_ALT, outer_bg=CARD_BG, height=38):
        super().__init__(parent, bg=outer_bg)
        self.engine = engine
        self.variable = variable
        self.values = list(values)
        self.command = command
        self._size = size
        self._bg = bg
        self._outer_bg = outer_bg
        s_ui = max(0.85, min(1.55, engine.scale if engine else 1.0))
        self._min_w = round(max(130, width * 9.5) * min(1.38, max(0.95, s_ui)))
        self._box_w = self._min_w
        self._box_h = round(height * min(1.42, max(0.92, s_ui)))
        self._hover = False
        self._hover_t = 0.0
        self._hover_job = None
        self._popup = None
        self._outside_bind = None

        self._btn = tk.Label(self, bg=outer_bg, bd=0, highlightthickness=0, cursor="hand2")
        self._btn.pack(fill="both", expand=True)
        self._btn.bind("<Enter>", self._on_enter)
        self._btn.bind("<Leave>", self._on_leave)
        self._btn.bind("<ButtonRelease-1>", lambda _e: self._toggle_popup())
        self.bind("<Configure>", self._on_cfg)
        self._trace_id = self.variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", self._cleanup, add="+")
        self._draw()

    def get(self):
        return self.variable.get()

    def _cleanup(self, event):
        if event.widget is self:
            self._close_popup()
            if self._hover_job is not None:
                try:
                    self.after_cancel(self._hover_job)
                except tk.TclError:
                    pass
                self._hover_job = None
            if self._trace_id:
                try:
                    self.variable.trace_remove("write", self._trace_id)
                except tk.TclError:
                    pass
                self._trace_id = None

    def _on_cfg(self, event):
        if event.width > 40 and abs(event.width - self._box_w) > 3:
            self._box_w = max(self._min_w, event.width)
            self._draw()

    def _draw(self):
        if not self.winfo_exists() or not self._btn.winfo_exists():
            return
        t = 1.0 if self._popup is not None else self._hover_t
        bg = _blend_hex(self._bg, "#20293a", t)
        border = _blend_hex(BORDER, ACCENT if self._popup is not None else "#475878", t)
        arrow = _blend_hex(MUTED, ACCENT, t)
        txt = self.variable.get()
        if self.engine and self.engine.pil:
            self._img = self.engine.dropdown_photo(
                self._box_w, self._box_h, txt, bg, border, TEXT, arrow,
                radius=10, weight="regular", size=self._size, outer_bg=self._outer_bg,
            )
            self._btn.configure(image=self._img, text="")
        else:
            sz = self.engine.scaled(max(9, self._size - 3), 1.65) if self.engine else max(9, self._size - 3)
            self._btn.configure(
                image="", text=f" {txt}   ▾", anchor="w", bg=bg, fg=TEXT,
                font=ui_tk_font(sz), padx=10, pady=6,
                highlightthickness=1, highlightbackground=border,
            )

    def _animate_hover(self):
        self._hover_job = None
        if not self.winfo_exists():
            return
        target = 1.0 if (self._hover or self._popup is not None) else 0.0
        diff = target - self._hover_t
        if abs(diff) <= 0.14:
            self._hover_t = target
            self._draw()
            return
        self._hover_t += (0.28 if diff > 0 else -0.28)
        self._hover_t = max(0.0, min(1.0, self._hover_t))
        self._draw()
        self._hover_job = self.after(16, self._animate_hover)

    def _on_enter(self, _):
        self._hover = True
        if self._hover_job is None:
            self._hover_job = self.after(16, self._animate_hover)

    def _on_leave(self, _):
        self._hover = False
        if self._hover_job is None:
            self._hover_job = self.after(16, self._animate_hover)

    def _close_popup(self):
        pop = self._popup
        self._popup = None
        top = None
        try:
            top = self.winfo_toplevel()
        except tk.TclError:
            pass
        if top is not None and self._outside_bind is not None:
            try:
                top.unbind("<Button-1>", self._outside_bind)
            except tk.TclError:
                pass
        self._outside_bind = None
        if pop is not None:
            try:
                pop.destroy()
            except tk.TclError:
                pass
        if self.winfo_exists():
            self._draw()

    def _toggle_popup(self):
        if self._popup is not None and self._popup.winfo_exists():
            self._close_popup()
            return
        self._open_popup()

    def _open_popup(self):
        top = self.winfo_toplevel()
        prev = getattr(top, "_active_dropdown", None)
        if prev is not None and prev is not self:
            prev._close_popup()
        top._active_dropdown = self

        s_ui = max(0.85, min(1.55, self.engine.scale if self.engine else 1.0))
        pop_w = max(self._box_w, self.winfo_width() or self._box_w)
        item_pad_y = max(5, round(7 * min(1.35, s_ui)))
        row_h_est = round(max(30, (self._size + 14) * min(1.45, s_ui)))
        max_h = min(self.winfo_screenheight() - 90, round(360 * min(1.35, s_ui)))
        need_h = len(self.values) * row_h_est + 10
        use_scroll = need_h > max_h
        pop_h = max_h if use_scroll else max(row_h_est + 8, need_h)

        pop = tk.Toplevel(self)
        pop.wm_overrideredirect(True)
        pop.attributes("-topmost", True)
        pop.configure(bg=ACCENT)
        self._popup = pop
        self._draw()

        outer = tk.Frame(pop, bg="#121722", padx=2, pady=4)
        outer.pack(fill="both", expand=True, padx=1, pady=1)

        if use_scroll:
            canvas = tk.Canvas(outer, bg="#121722", bd=0, highlightthickness=0,
                               width=max(40, pop_w - 18), height=pop_h - 10)
            sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview,
                               style="Dark.Vertical.TScrollbar")
            canvas.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            host = tk.Frame(canvas, bg="#121722")
            win_id = canvas.create_window((0, 0), window=host, anchor="nw")
            host.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
            canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

            def _wheel(ev):
                if not canvas.winfo_exists():
                    return
                d = -2 if getattr(ev, "num", None) == 4 else (2 if getattr(ev, "num", None) == 5 else (-1 if ev.delta > 0 else 1))
                canvas.yview_scroll(d, "units")

            for w in (pop, canvas, host):
                w.bind("<MouseWheel>", _wheel)
                w.bind("<Button-4>", _wheel)
                w.bind("<Button-5>", _wheel)
        else:
            host = outer

        cur_val = self.variable.get()
        for val in self.values:
            is_cur = (val == cur_val)
            row_bg = "#1b2435" if is_cur else "#121722"
            row = tk.Frame(host, bg=row_bg, cursor="hand2")
            row.pack(fill="x", padx=4, pady=1)
            prefix = "✓  " if is_cur else "    "
            lbl = CrispLabel(
                row, self.engine, text=f"{prefix}{val}", bg=row_bg,
                fg=ACCENT if is_cur else TEXT,
                weight="semibold" if is_cur else "regular",
                size=self._size, wrap=max(140, round((pop_w - 28) / max(1.0, s_ui))),
            )
            lbl.pack(fill="x", anchor="w", padx=8, pady=item_pad_y)
            lbl.configure(cursor="hand2")

            def _enter(_e, r=row, l=lbl, c=is_cur):
                r.configure(bg="#222d42")
                l.set_text(l._opts["text"], fg=ACCENT if c else TEXT, bg="#222d42")

            def _leave(_e, r=row, l=lbl, c=is_cur, orig=row_bg):
                r.configure(bg=orig)
                l.set_text(l._opts["text"], fg=ACCENT if c else TEXT, bg=orig)

            def _pick(_e, chosen=val):
                self._close_popup()
                if self.variable.get() != chosen:
                    self.variable.set(chosen)
                if self.command is not None:
                    self.command()

            for w in (row, lbl):
                w.bind("<Enter>", _enter)
                w.bind("<Leave>", _leave)
                w.bind("<ButtonRelease-1>", _pick)

        pop.update_idletasks()
        actual_h = min(pop_h, pop.winfo_reqheight())
        rx = self.winfo_rootx()
        ry = self.winfo_rooty() + (self.winfo_height() or self._box_h) + 3
        sh = self.winfo_screenheight()
        if ry + actual_h > sh - 24:
            ry = max(12, self.winfo_rooty() - actual_h - 3)
        sw = self.winfo_screenwidth()
        rx = min(rx, max(12, sw - pop_w - 12))
        pop.wm_geometry(f"{pop_w}x{actual_h}+{rx}+{ry}")
        pop.bind("<Escape>", lambda _e: self._close_popup())

        def _on_top_click(ev):
            if self._popup is None or not self._popup.winfo_exists():
                return
            wx, wy = ev.x_root, ev.y_root
            px0, py0 = self._popup.winfo_rootx(), self._popup.winfo_rooty()
            px1, py1 = px0 + self._popup.winfo_width(), py0 + self._popup.winfo_height()
            bx0, by0 = self.winfo_rootx(), self.winfo_rooty()
            bx1, by1 = bx0 + self.winfo_width(), by0 + self.winfo_height()
            if not ((px0 <= wx <= px1 and py0 <= wy <= py1) or (bx0 <= wx <= bx1 and by0 <= wy <= by1)):
                self._close_popup()

        self._outside_bind = top.bind("<Button-1>", _on_top_click, add="+")


class Launcher(tk.Tk):
    WIDTH, HEIGHT = 1200, 824

    def __init__(self, seconds=0):
        # Its own taskbar entry and icon, not those of pythonw.exe (a Windows thing).
        if sys.platform == "win32":
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TLOU.Remastered.Launcher")
        register_bundled_fonts()
        super().__init__()
        self.seconds = seconds
        self.process = None
        self.overrides = read_overrides()
        self.disabled = set()   # live toggles switched off in the debug menu
        self.was_running = False
        self.debug_window = None
        self.folders_window = None
        self.post_window = None
        self.light_window = None
        self.controls_window = None
        self.language = read_ui_language()
        self.folders = read_folders()
        if self.folders.get("game"):
            resolved = resolve_game_folder(self.folders["game"])
            if resolved is not None and str(resolved) != self.folders["game"]:
                self.folders["game"] = str(resolved)
        elif eboot_path(GAME) is None:
            discovered = discover_game_folder(self.folders, require_eboot=True)
            if discovered is not None:
                self.folders["game"] = str(discovered)
        self.hw_profile = detect_hardware_profile()
        self.auto_hw_configured = read_auto_hardware_done()
        self.ui_font_scale_val = read_ui_font_scale()
        self.active_tab = "overview"
        self.saving_blocked = False
        self._status_flash = None
        self._status_flash_after = None
        self._hero_w = 946
        self._hero_resize_job = None
        self._scale_resize_job = None
        self._tab_anim_job = None
        self._idle_prebuild_job = None
        self._shell = None
        self._theme_ready = False
        self._cmb_tk_font = None
        self._sidebar_cmb_font = None
        self._lst_tk_font = None
        self._tab_builders = {}
        self._last_root_size = (self.WIDTH, self.HEIGHT)
        self._was_zoomed = False
        self._install_cache = None
        self._update_prompted = False
        self._check_updates_busy = False
        self._precompile_busy = False
        self._precompile_state = None
        self._folder_cache_callbacks = []
        self.update_status_text = ""
        self.update_status_color = MUTED
        self.fonts = FontEngine(scale=self.ui_font_scale_val / 100.0)
        # Keep author signature strictly in the window frame title bar as requested.
        self.title(f"The Last of Us Remastered · {FORK_SIGNATURE}")
        self.configure(bg=BG)
        self.minsize(1060, 720)
        self.resizable(True, True)
        self.geometry(f"{self.WIDTH}x{self.HEIGHT}")
        gdir = game_folder(self.folders)
        has_art = any((find_ci(gdir, *Path(p).parts) or gdir / p).is_file() for p in ART)
        art_dir = gdir if has_art else (discover_game_folder(self.folders, require_eboot=False) or gdir)
        self.art = load_art(self.WIDTH, self.HEIGHT, art_dir)
        self.game_icon = None
        self.set_icon()
        self.style()
        self.ready_message = None
        self.update_release = None
        self.update_busy = False
        self.update_note = None
        if not self.auto_hw_configured:
            self._auto_configure_initial()
        self.build()
        self.refresh()
        self._bind_wheel_once()
        self.bind("<Configure>", self._on_root_configure)
        self.bind("<Destroy>", self._on_root_destroy, add="+")
        self.after(3000, lambda: threading.Thread(target=updater.cleanup, args=(ROOT,), daemon=True).start())
        self.after(900, lambda: self.check_updates(prompt_user=bool(self.auto_update_check.get())))

    def _on_root_destroy(self, event):
        if event.widget is self:
            self._cancel_build_jobs()
            if getattr(self, "_scale_resize_job", None) is not None:
                try:
                    self.after_cancel(self._scale_resize_job)
                except tk.TclError:
                    pass
                self._scale_resize_job = None

    def _bind_wheel_once(self):
        def _on_wheel(event):
            canvas = getattr(self, "content_canvas", None)
            if canvas is None or not canvas.winfo_exists():
                return
            w = self.winfo_containing(event.x_root, event.y_root)
            if w is not None and w.winfo_toplevel() is not self:
                return
            if getattr(event, "num", None) == 4:
                delta = -2
            elif getattr(event, "num", None) == 5:
                delta = 2
            else:
                delta = -1 if event.delta > 0 else 1
            canvas.yview_scroll(delta, "units")

        self.bind("<MouseWheel>", _on_wheel)
        self.bind("<Button-4>", _on_wheel)
        self.bind("<Button-5>", _on_wheel)

    def _compute_ui_scale(self, width=None, height=None):
        base = max(85, min(150, int(getattr(self, "ui_font_scale_val", 100)))) / 100.0
        w = width if width and width > 100 else (self.winfo_width() if self.winfo_exists() and self.winfo_width() > 100 else self.WIDTH)
        h = height if height and height > 100 else (self.winfo_height() if self.winfo_exists() and self.winfo_height() > 100 else self.HEIGHT)
        zoomed = False
        if self.winfo_exists():
            try:
                zoomed = self.state() == "zoomed" or bool(self.attributes("-zoomed"))
            except (tk.TclError, AttributeError):
                pass
        rw, rh = w / self.WIDTH, h / self.HEIGHT
        if rw > 1.03 or rh > 1.03 or zoomed:
            win_factor = max(1.12 if zoomed else 1.0, min(1.52, (rw + rh) / 2.0, rw * 0.92))
        else:
            win_factor = 1.0
        return round(max(0.85, min(1.80, base * win_factor)), 3)

    def _on_root_configure(self, event):
        if event.widget is not self or not self.winfo_exists():
            return
        cur_sz = (event.width, event.height)
        prev_sz = getattr(self, "_last_root_size", None)
        if cur_sz == prev_sz:
            return
        zoomed = False
        try:
            zoomed = self.state() == "zoomed" or bool(self.attributes("-zoomed"))
        except (tk.TclError, AttributeError):
            pass
        jump = (zoomed != getattr(self, "_was_zoomed", False)) or (
            prev_sz is not None and (abs(event.width - prev_sz[0]) >= 100 or abs(event.height - prev_sz[1]) >= 80)
        )
        self._last_root_size = cur_sz
        self._was_zoomed = zoomed
        target = self._compute_ui_scale(event.width, event.height)
        if abs(target - self.fonts.scale) >= 0.04:
            if self._scale_resize_job is not None:
                try:
                    self.after_cancel(self._scale_resize_job)
                except tk.TclError:
                    pass
            delay = 15 if jump else 140
            self._scale_resize_job = self.after(delay, self._apply_responsive_scale)

    def _apply_responsive_scale(self):
        self._scale_resize_job = None
        if not self.winfo_exists():
            return
        target = self._compute_ui_scale()
        if abs(target - self.fonts.scale) < 0.04:
            return
        frac = 0.0
        if hasattr(self, "content_canvas") and self.content_canvas.winfo_exists():
            try:
                frac = self.content_canvas.yview()[0]
            except tk.TclError:
                pass
        self.fonts.scale = target
        self.build(scroll_frac=frac)

    def _on_ui_font_scale_changed(self):
        self.ui_font_scale_val = max(85, min(150, int(self.ui_font_scale.get())))
        self.save()
        target = self._compute_ui_scale()
        if abs(target - self.fonts.scale) >= 0.015:
            frac = 0.0
            if hasattr(self, "content_canvas") and self.content_canvas.winfo_exists():
                try:
                    frac = self.content_canvas.yview()[0]
                except tk.TclError:
                    pass
            self.fonts.scale = target
            self.build(scroll_frac=frac)

    def set_icon(self):
        """The window's icon, also for the windows opened from this one."""
        if ICON.is_file():
            if sys.platform == "win32":
                self.iconbitmap(default=str(ICON))
                return
            try:
                import io
                from PIL import Image
                buffer = io.BytesIO()
                Image.open(ICON).convert("RGBA").save(buffer, format="PNG")
                self.game_icon = tk.PhotoImage(data=buffer.getvalue())
                self.iconphoto(True, self.game_icon)
                return
            except (ImportError, OSError, ValueError, tk.TclError):
                pass
        game = game_folder(self.folders)
        picture = find_ci(game, *Path(GAME_ICON).parts)
        if picture is not None and picture.is_file():
            try:
                self.game_icon = tk.PhotoImage(file=str(picture))
                self.iconphoto(True, self.game_icon)
            except tk.TclError:
                pass
            threading.Thread(target=game_shortcut, args=(game,), daemon=True).start()

    def t(self, key):
        fork_lang = FORK_I18N.get(self.language, FORK_I18N["en"])
        if key in fork_lang:
            return fork_lang[key]
        if key in FORK_I18N["en"]:
            return FORK_I18N["en"][key]
        lang_map = TEXTS.get(self.language, TEXTS["en"])
        if key in lang_map:
            return lang_map[key]
        return TEXTS["en"].get(key, key)

    def labels(self, options):
        """{text on screen: value} of a table keyed by text keys (other keys stay literal)."""
        known = (
            set(TEXTS.get(self.language, {}))
            | set(TEXTS["en"])
            | set(FORK_I18N.get(self.language, {}))
            | set(FORK_I18N["en"])
        )
        return {self.t(k) if k in known else k: v for k, v in options.items()}

    def _init_vars(self):
        """Reads tlou.ini + launcher.json once per build so every tab shares synchronized Tk vars."""
        ini = read_ini()
        switches = read_switches()
        self.saving_blocked = True

        self.ui_labels = {name: code for code, name in UI_LANGUAGES.items()}
        self.ui_language = tk.StringVar(value=UI_LANGUAGES[self.language])
        self.system_labels = {name: code for code, name in SYSTEM_LANGUAGES.items()}
        sys_code = ini.get("system_language", "1")
        self.system_language = tk.StringVar(value=SYSTEM_LANGUAGES.get(sys_code, SYSTEM_LANGUAGES["1"]))

        self.display_labels = self.labels(DISPLAY)
        self.display = tk.StringVar(value=key_for(self.display_labels, ini.get("display_mode"), self.t("borderless")))
        res = ini.get("output_res", "1920x1080")
        self.resolution_labels = {
            resolution_label(size): size for size in RESOLUTIONS + ([res] if res not in RESOLUTIONS else [])
        }
        self.resolution = tk.StringVar(value=resolution_label(res))
        fps = ini.get("fps_limit", "60")
        self.fps_choices = FPS if fps in FPS else FPS + [fps]
        self.fps = tk.StringVar(value=fps)

        upscalers = available_upscalers(ini)
        self.upscaler_labels = self.labels(upscalers)
        self.upscaler = tk.StringVar(value=key_for(self.upscaler_labels, ini.get("upscaler"), self.t("off")))
        self.preset_labels = self.labels(PRESETS)
        self.preset = tk.StringVar(value=key_for(self.preset_labels, ini.get("preset"), self.t("q_native")))

        self.frame_gen = tk.BooleanVar(value=ini.get("frame_gen", "0") == "1")
        self.fg_mode_labels = self.labels(FRAME_GEN_MODES)
        self.frame_gen_mode = tk.StringVar(
            value=key_for(self.fg_mode_labels, ini.get("frame_gen_mode"), self.t("fg_auto"))
        )

        self.vsync_labels = {self.t(key): key for key in VSYNC_MODES}
        vs_on = ini.get("vsync", "0") == "1"
        vs_mode = ini.get("vsync_on_mode", "fifo") if vs_on else ini.get("vsync_off_mode", "mailbox")
        vs_cur = next((k for k, (st, _, val) in VSYNC_MODES.items() if st == vs_on and val == vs_mode),
                      "vs_fifo" if vs_on else "vs_mailbox")
        self.vsync = tk.StringVar(value=self.t(vs_cur))
        self.show_fps = tk.BooleanVar(value=ini.get("show_fps", "1") == "1")

        self.fq_labels = {self.t("fq_" + c): c for c in FRAMES_QUEUED_CHOICES}
        self.frames_queued = tk.StringVar(value=key_for(self.fq_labels, ini.get("frames_queued", "1"), self.t("fq_1")))
        lr_map = {"0": "lr_0", "-1": "lr_auto", "auto": "lr_auto", "1": "lr_1"}
        lr_val = "-1" if ini.get("live_resolution", "0") == "auto" else ini.get("live_resolution", "0")
        self.lr_labels = {self.t("lr_0"): "0", self.t("lr_auto"): "-1", self.t("lr_1"): "1"}
        self.live_resolution = tk.StringVar(value=self.t(lr_map.get(lr_val, "lr_0")))

        self.object_motion = tk.BooleanVar(value=ini.get("object_motion", "1") != "0")
        self.jitter = tk.BooleanVar(value=ini.get("jitter", "1") != "0")
        self.reactive = tk.BooleanVar(value=ini.get("reactive", "0") == "1")
        self.sharpen = tk.BooleanVar(value=ini.get("sharpen", "1") != "0")
        try:
            sharp_f = float(ini.get("sharpness", "0.3") or 0.3)
        except ValueError:
            sharp_f = 0.3
        self.sharpness_pct = tk.IntVar(value=max(0, min(200, int(round(sharp_f * 100)))))

        self.fsr1 = tk.BooleanVar(value=ini.get("fsr1", "1") != "0")
        self.rcas = tk.BooleanVar(value=ini.get("rcas", "1") != "0")
        try:
            rcas_v = int(ini.get("rcas_strength", "35") or 35)
        except ValueError:
            rcas_v = 35
        self.rcas_strength = tk.IntVar(value=max(0, min(100, rcas_v)))
        self.aniso_labels = {self.t("aniso_off"): "0", **{level + "x": level for level in ANISO_LEVELS}}
        self.aniso = tk.StringVar(value=key_for(self.aniso_labels, ini.get("anisotropic_filter"), self.t("aniso_off")))

        self.ambient_half = tk.BooleanVar(value=switches["ambient_half"])
        self.quarter_depth = tk.BooleanVar(value=switches["quarter_depth"])
        self.vram_labels = {self.t(k): v for k, v in LOW_VRAM.items()}
        self.low_vram = tk.StringVar(value=key_for(self.vram_labels, switches["low_vram"], self.t("vram_auto")))
        self.pro_shadows = tk.BooleanVar(value=switches["pro_shadows"])
        self.volumetric_rays = tk.BooleanVar(value=switches.get("volumetric_rays", False))
        self.extra_shadows = tk.BooleanVar(value=ini.get("fire_shadows", "0") == "1")

        def int_clamped(key_name, default_v, lo, hi):
            try:
                return max(lo, min(hi, int(ini.get(key_name, str(default_v)) or default_v)))
            except ValueError:
                return default_v

        self.fade_distance = tk.IntVar(value=int_clamped("fade_distance", 100, 100, 400))
        self.sun_shadow_distance = tk.IntVar(value=int_clamped("sun_shadow_distance", 100, 100, 300))
        self.light_shadow_distance = tk.IntVar(value=int_clamped("light_shadow_distance", 100, 100, 300))

        self.post_off = post_effects_off(ini, switches)
        self.post_vars = {name: tk.BooleanVar(value=name not in self.post_off) for name in POST_EFFECTS}

        self.job_sleep = tk.BooleanVar(value=switches["job_sleep"])
        self.profile = tk.BooleanVar(value=switches["profile"])
        self.background_shaders = tk.BooleanVar(value=switches["background_shaders"])
        self.deferred_readback = tk.BooleanVar(value=ini.get("deferred_readback", "1") != "0")
        self.stale_readback = tk.BooleanVar(value=ini.get("stale_readback", "1") != "0")

        self.tri_labels = {self.t("tri_auto"): "auto", self.t("tri_on"): "on", self.t("tri_off"): "off"}
        self.hw_override_vars = {}
        for env_name, on_v, off_v in HARDWARE_OVERRIDES:
            cur = self.overrides.get(env_name)
            state_key = "tri_on" if cur == on_v else ("tri_off" if cur == off_v else "tri_auto")
            self.hw_override_vars[env_name] = tk.StringVar(value=self.t(state_key))

        self.overlay_vars = {
            k: tk.BooleanVar(value=ini.get(k, "1" if k == "overlay_fps" else "0") == "1")
            for k in OVERLAY_KEYS
        }
        self.overlay_scale = tk.IntVar(value=int_clamped("overlay_scale", 100, 75, 200))
        self.overlay_opacity = tk.IntVar(value=int_clamped("overlay_opacity", 70, 0, 100))
        self.ov_corner_labels = {self.t("ov_c" + c): c for c in OVERLAY_CORNERS}
        self.overlay_corner = tk.StringVar(value=key_for(self.ov_corner_labels, ini.get("overlay_corner", "0"), self.t("ov_c0")))
        self.ov_layout_labels = {self.t("ov_l" + c): c for c in OVERLAY_LAYOUTS}
        self.overlay_layout = tk.StringVar(value=key_for(self.ov_layout_labels, ini.get("overlay_layout", "0"), self.t("ov_l0")))

        self.aim_assist = tk.BooleanVar(value=ini.get("aim_assist", "1") != "0")
        self.flashlight_fix = tk.BooleanVar(value=ini.get("flashlight_fix", "1") != "0")
        self.vibration = tk.BooleanVar(value=ini.get("vibration", "1") != "0")
        self.prompt_labels = {self.t("pr_" + p): p for p in ("auto", "keyboard", "playstation", "xbox", "controller")}
        pr_val = ini.get("prompts", "auto").strip().lower()
        self.prompts = tk.StringVar(value=key_for(self.prompt_labels, pr_val, self.t("pr_auto")))
        self.shortcut_labels = {self.t("sc_" + c): name for c, name in (("0", "lt_rs"), ("1", "view_menu"), ("2", "keyboard"))}
        sc_raw = ini.get("menu_shortcut", "keyboard").strip().lower()
        self.menu_shortcut = tk.StringVar(value=key_for(self.shortcut_labels, sc_raw, self.t("sc_2")))
        self.ui_font_scale = tk.IntVar(value=max(85, min(150, int(getattr(self, "ui_font_scale_val", read_ui_font_scale())))))
        self.auto_update_check = tk.BooleanVar(value=read_auto_update_check())
        self.saving_blocked = False

    def _cancel_build_jobs(self):
        for attr in ("_hero_resize_job", "_tab_anim_job", "_idle_prebuild_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _ensure_tab(self, tab_id):
        if tab_id not in self._tab_frames:
            builder = self._tab_builders.get(tab_id)
            if builder is not None:
                self._tab_frames[tab_id] = builder()
        return self._tab_frames.get(tab_id)

    def _schedule_tab_prewarm(self):
        def _step():
            self._idle_prebuild_job = None
            if not self.winfo_exists():
                return
            for tid in self._tab_builders:
                if tid not in self._tab_frames:
                    self._ensure_tab(tid)
                    self._idle_prebuild_job = self.after(45, _step)
                    return

        self._idle_prebuild_job = self.after(70, _step)

    def build(self, scroll_frac=0.0):
        """Double-buffered responsive shell: zero black-flash swap, lazy tabs & smooth animations."""
        self._cancel_build_jobs()
        old_shell = getattr(self, "_shell", None)
        if old_shell is not None and not old_shell.winfo_exists():
            old_shell = None

        self._install_cache = None
        self.fonts.scale = self._compute_ui_scale()
        self.style()
        self._init_vars()
        self._nav_buttons = {}
        self._tab_frames = {}

        new_shell = tk.Frame(self, bg=BG)
        new_shell.place(x=0, y=0, relwidth=1, relheight=1)
        if old_shell is not None:
            new_shell.lower(old_shell)
            old_shell.lift()
        new_shell.columnconfigure(1, weight=1)
        new_shell.rowconfigure(0, weight=1)

        s_ui = max(0.85, min(1.42, self.fonts.scale))
        sb_w = round(252 * s_ui)
        root_w = self.winfo_width() if self.winfo_width() > 100 else self.WIDTH
        self._hero_w = max(620, root_w - sb_w - 1)

        # ---- Left Sidebar Navigation Rail ----
        sidebar = tk.Frame(new_shell, bg=SIDEBAR_BG, width=sb_w)
        sidebar.grid(row=0, column=0, rowspan=2, sticky="ns")
        sidebar.grid_propagate(False)
        tk.Frame(new_shell, bg=BORDER, width=1).grid(row=0, column=0, rowspan=2, sticky="nse")

        brand = tk.Frame(sidebar, bg=SIDEBAR_BG)
        brand.pack(fill="x", padx=18, pady=(18, 12))
        logo_lbl = tk.Label(brand, bg=SIDEBAR_BG, bd=0)
        if self.fonts.pil:
            logo_sz = round(44 * min(1.30, s_ui))
            self._logo_img = self.fonts.logo_badge_photo(game_folder(self.folders), size=logo_sz, bg=SIDEBAR_BG)
            logo_lbl.configure(image=self._logo_img)
        else:
            logo_lbl.configure(text="TLOU", fg=ACCENT, font=self.fonts.tk_font(11, "semibold"))
        logo_lbl.pack(side="left")

        brand_txt = tk.Frame(brand, bg=SIDEBAR_BG)
        brand_txt.pack(side="left", padx=(12, 0), fill="x", expand=True)
        CrispLabel(brand_txt, self.fonts, text="THE LAST OF US", bg=SIDEBAR_BG, fg=TEXT,
                   weight="bold", size=14).pack(anchor="w")
        CrispLabel(brand_txt, self.fonts, text="REMASTERED · PC PORT", bg=SIDEBAR_BG, fg=ACCENT,
                   weight="semibold", size=10).pack(anchor="w")

        tk.Frame(sidebar, bg=BORDER, height=1).pack(fill="x", padx=16, pady=(2, 10))

        nav_items = (
            ("overview", "home", self.t("nav_overview")),
            ("graphics", "gfx", self.t("nav_graphics")),
            ("lighting", "sun", self.t("nav_lighting")),
            ("options", "opts", self.t("nav_options")),
            ("optimizations", "bolt", self.t("nav_optimizations")),
            ("controls", "pad", self.t("nav_controls")),
            ("files", "folders", self.t("nav_files")),
        )
        nav_box = tk.Frame(sidebar, bg=SIDEBAR_BG)
        nav_box.pack(fill="x", padx=12)
        for tab_id, icon_kind, label_text in nav_items:
            item_lbl = tk.Label(nav_box, bg=SIDEBAR_BG, bd=0, highlightthickness=0, cursor="hand2")
            item_lbl.pack(fill="x", pady=3)
            self._nav_buttons[tab_id] = (item_lbl, icon_kind, label_text, {"hover": False, "hover_t": 0.0, "job": None})
            item_lbl.bind("<Enter>", lambda _e, tid=tab_id: self._set_nav_hover(tid, True))
            item_lbl.bind("<Leave>", lambda _e, tid=tab_id: self._set_nav_hover(tid, False))
            item_lbl.bind("<ButtonRelease-1>", lambda _e, tid=tab_id: self._switch_tab(tid))

        # Bottom sidebar utility card (Languages + Version)
        side_bottom = tk.Frame(sidebar, bg=SIDEBAR_BG)
        side_bottom.pack(side="bottom", fill="x", padx=16, pady=14)
        tk.Frame(side_bottom, bg=BORDER, height=1).pack(fill="x", pady=(0, 10))

        CrispLabel(side_bottom, self.fonts, text=self.t("ui_language"), bg=SIDEBAR_BG, fg=MUTED,
                   weight="semibold", size=11).pack(anchor="w", pady=(0, 3))
        ui_box = ModernDropdown(side_bottom, self.fonts, self.ui_language, list(self.ui_labels),
                                command=self.change_language, width=18, size=12, bg=CARD_ALT, outer_bg=SIDEBAR_BG, height=34)
        ui_box.pack(fill="x", pady=(0, 8))

        CrispLabel(side_bottom, self.fonts, text=self.t("system_language"), bg=SIDEBAR_BG, fg=MUTED,
                   weight="semibold", size=11).pack(anchor="w", pady=(0, 3))
        sys_box = ModernDropdown(side_bottom, self.fonts, self.system_language, list(self.system_labels),
                                 command=self.save, width=18, size=12, bg=CARD_ALT, outer_bg=SIDEBAR_BG, height=34)
        sys_box.pack(fill="x", pady=(0, 8))

        ver_tup = updater.installed_version(ROOT)
        ver = f"v{updater.version_text(ver_tup)}" if ver_tup else "dev-source"
        CrispLabel(side_bottom, self.fonts, text=ver, bg=SIDEBAR_BG, fg=SUBTLE,
                   weight="regular", size=11).pack(anchor="w")

        # ---- Main Panel: Persistent Game Artwork Backdrop + Scrollable Content ----
        main_wrap = tk.Frame(new_shell, bg=BG)
        main_wrap.grid(row=0, column=1, sticky="nsew")
        main_wrap.rowconfigure(1, weight=1)
        main_wrap.columnconfigure(0, weight=1)

        self.hero_label = tk.Label(main_wrap, bg=BG, bd=0, highlightthickness=0, anchor="nw")
        self.hero_label.grid(row=0, column=0, columnspan=2, sticky="ew")
        if not self.fonts.pil:
            self.hero_label.configure(
                text="THE LAST OF US · REMASTERED", bg=CARD_BG, fg=ACCENT,
                font=self.fonts.tk_font(15, "bold"), pady=24
            )

        self.content_canvas = tk.Canvas(main_wrap, bg=BG, highlightthickness=0, bd=0)
        vbar = ttk.Scrollbar(main_wrap, orient="vertical", command=self.content_canvas.yview,
                             style="Dark.Vertical.TScrollbar")
        self.content_canvas.configure(yscrollcommand=vbar.set)
        vbar.grid(row=1, column=1, sticky="ns")
        self.content_canvas.grid(row=1, column=0, sticky="nsew")

        self.page_host = tk.Frame(self.content_canvas, bg=BG)
        self._page_win = self.content_canvas.create_window((0, 0), window=self.page_host, anchor="nw")
        self.page_host.columnconfigure(0, weight=1)

        def _sync_scroll(_event=None):
            if self.content_canvas.winfo_exists():
                self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))

        def _on_canvas_cfg(event):
            if self.content_canvas.winfo_exists():
                self.content_canvas.itemconfigure(self._page_win, width=max(560, event.width))

        def _on_wrap_cfg(event):
            new_w = max(620, event.width)
            if abs(new_w - self._hero_w) > 10:
                self._hero_w = new_w
                if self._hero_resize_job is not None:
                    try:
                        self.after_cancel(self._hero_resize_job)
                    except tk.TclError:
                        pass
                self._hero_resize_job = self.after(70, self._update_hero_art)

        self.page_host.bind("<Configure>", _sync_scroll)
        self.content_canvas.bind("<Configure>", _on_canvas_cfg)
        main_wrap.bind("<Configure>", _on_wrap_cfg)

        self._tab_builders = {
            "overview": self._build_overview_tab,
            "graphics": self._build_graphics_tab,
            "lighting": self._build_lighting_tab,
            "options": self._build_options_tab,
            "optimizations": self._build_optimizations_tab,
            "controls": self._build_controls_tab,
            "files": self._build_files_tab,
        }

        # ---- Sticky Footer Bar ----
        foot_h = round(74 * min(1.38, s_ui))
        footer = tk.Frame(new_shell, bg=SIDEBAR_BG, height=foot_h)
        footer.grid(row=1, column=1, sticky="ew")
        footer.grid_propagate(False)
        tk.Frame(new_shell, bg=BORDER, height=1).grid(row=1, column=1, sticky="new")

        footer_left = tk.Frame(footer, bg=SIDEBAR_BG)
        footer_left.pack(side="left", fill="y", padx=24, pady=10)
        status_row = tk.Frame(footer_left, bg=SIDEBAR_BG)
        status_row.pack(anchor="w")
        self.status_dot = tk.Canvas(status_row, width=10, height=10, bg=SIDEBAR_BG, highlightthickness=0)
        self.status_dot.create_oval(1, 1, 9, 9, fill=OK, outline="", tags="dot")
        self.status_dot.pack(side="left", padx=(0, 8), pady=3)
        self.status_label = CrispLabel(status_row, self.fonts, text=self.t("ready"), bg=SIDEBAR_BG, fg=TEXT,
                                       weight="semibold", size=13, wrap=460)
        self.status_label.pack(side="left")
        self.footer_summary = CrispLabel(footer_left, self.fonts, text="", bg=SIDEBAR_BG, fg=MUTED,
                                         weight="regular", size=11, wrap=520)
        self.footer_summary.pack(anchor="w", pady=(2, 0))

        footer_right = tk.Frame(footer, bg=SIDEBAR_BG)
        footer_right.pack(side="right", fill="y", padx=22, pady=14)

        self.update_button = ModernButton(
            footer_right, self.fonts, "", self.install_update,
            width=176, height=42, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=SIDEBAR_BG, size=12, radius=10
        )
        ModernButton(
            footer_right, self.fonts, self.t("log"), self.open_log,
            width=102, height=42, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=SIDEBAR_BG, size=12, radius=10
        ).pack(side="left", padx=(0, 10))
        self.play_button = ModernButton(
            footer_right, self.fonts, self.t("play"), self.play,
            width=196, height=42, bg=ACCENT, fg="#0b0d12", active_fg="#0b0d12",
            border=ACCENT_HOT, outer_bg=SIDEBAR_BG, weight="bold", size=14, radius=10
        )
        self.play_button.pack(side="left")

        target_tab = self.active_tab if self.active_tab in self._tab_builders else "overview"
        self.ready_message = self.check_install()
        self.sync_update_button()
        self._switch_tab(target_tab, animate=False)
        self._update_live_summaries()
        self.show_state(self.process is not None and self.process.poll() is None)

        self.update_idletasks()
        if scroll_frac > 0.0 and self.content_canvas.winfo_exists():
            try:
                self.content_canvas.yview_moveto(scroll_frac)
            except tk.TclError:
                pass
        new_shell.lift()
        self._shell = new_shell
        if old_shell is not None and old_shell.winfo_exists():
            old_shell.destroy()
        self._schedule_tab_prewarm()

    def _set_nav_hover(self, tab_id, hovering):
        entry = self._nav_buttons.get(tab_id)
        if not entry:
            return
        state = entry[3]
        state["hover"] = hovering
        if not self.fonts.pil:
            self._render_nav_button(tab_id)
            return
        if state.get("job") is not None:
            return

        def _step():
            state["job"] = None
            lbl = entry[0]
            if not lbl.winfo_exists():
                return
            target = 1.0 if state["hover"] else 0.0
            diff = target - state["hover_t"]
            if abs(diff) <= 0.14:
                state["hover_t"] = target
                self._render_nav_button(tab_id)
                return
            state["hover_t"] += (0.28 if diff > 0 else -0.28)
            state["hover_t"] = max(0.0, min(1.0, state["hover_t"]))
            self._render_nav_button(tab_id)
            state["job"] = lbl.after(16, _step)

        state["job"] = entry[0].after(16, _step)

    def _render_nav_button(self, tab_id):
        lbl, icon_kind, label_text, state = self._nav_buttons[tab_id]
        if not lbl.winfo_exists():
            return
        active = tab_id == self.active_tab
        hover = state["hover"]
        s_ui = max(0.85, min(1.42, self.fonts.scale))
        if self.fonts.pil:
            nav_w = round(226 * s_ui)
            nav_h = round(42 * min(1.36, s_ui))
            img = self.fonts.sidebar_item_photo(
                nav_w, nav_h, icon_kind, label_text, active, hover, SIDEBAR_BG, hover_t=state.get("hover_t", 0.0)
            )
            lbl._nav_img = img
            lbl.configure(image=img, text="")
        else:
            lbl.configure(
                image="", text=f"  {label_text}", anchor="w", padx=12, pady=9,
                bg="#1a2232" if active else ("#141925" if hover else SIDEBAR_BG),
                fg=ACCENT if active else (TEXT if hover else MUTED),
                font=self.fonts.tk_font(10, "semibold" if active else "regular"),
            )

    def _switch_tab(self, tab_id, animate=True):
        prev_tab = getattr(self, "active_tab", None)
        self.active_tab = tab_id
        incoming = self._ensure_tab(tab_id)
        if self._tab_anim_job is not None:
            try:
                self.after_cancel(self._tab_anim_job)
            except tk.TclError:
                pass
            self._tab_anim_job = None

        if incoming is not None:
            start_top = 38 if (animate and prev_tab != tab_id) else 22
            incoming.grid(row=0, column=0, sticky="nsew", padx=26, pady=(start_top, 22))
            incoming.lift()
        for tid, frame in self._tab_frames.items():
            if tid != tab_id:
                frame.grid_remove()
        for tid in self._nav_buttons:
            self._render_nav_button(tid)

        if animate:
            self.content_canvas.update_idletasks()
        self.content_canvas.configure(scrollregion=self.content_canvas.bbox("all"))
        self.content_canvas.yview_moveto(0.0)

        if animate and incoming is not None and prev_tab != tab_id:
            step_idx = [0]
            total_steps = 8

            def _slide_step():
                self._tab_anim_job = None
                if not incoming.winfo_exists() or self.active_tab != tab_id:
                    return
                step_idx[0] += 1
                p = min(1.0, step_idx[0] / total_steps)
                eased = 1.0 - (1.0 - p) ** 3
                top_pad = round(38 - 16 * eased)
                incoming.grid_configure(pady=(top_pad, 22))
                if step_idx[0] < total_steps:
                    self._tab_anim_job = self.after(16, _slide_step)

            self._tab_anim_job = self.after(16, _slide_step)

    def _make_card(self, parent, title, subtitle=None, col_span=1):
        card = tk.Frame(parent, bg=CARD_BG, highlightbackground=BORDER, highlightthickness=1)
        head = tk.Frame(card, bg=CARD_BG)
        head.pack(fill="x", padx=18, pady=(14, 8))
        bar = tk.Frame(head, bg=ACCENT, width=3, height=16)
        bar.pack(side="left", padx=(0, 10), pady=2)
        CrispLabel(head, self.fonts, text=title, bg=CARD_BG, fg=TEXT, weight="bold", size=15).pack(side="left")
        if subtitle:
            CrispLabel(card, self.fonts, text=subtitle, bg=CARD_BG, fg=MUTED, weight="regular", size=12, wrap=780).pack(
                anchor="w", padx=18, pady=(0, 8)
            )
        body = tk.Frame(card, bg=CARD_BG)
        body.pack(fill="x", padx=18, pady=(0, 14))
        body.columnconfigure(0, weight=1)
        return card, body

    def _info_widget(self, parent, key, bg=CARD_BG):
        texts = INFO_TEXT.get(self.language, INFO_TEXT["en"])
        fork_texts = FORK_I18N.get(self.language, FORK_I18N["en"])
        text = fork_texts.get(key) or texts.get(key) or INFO_TEXT["en"].get(key) or FORK_I18N["en"].get(key)
        icon = tk.Label(parent, text="ⓘ", bg=bg, fg=MUTED, font=self._sidebar_cmb_font or self.fonts.tk_font(11), cursor="question_arrow")
        if not text:
            return icon
        tip = {}

        def show(_):
            window = tk.Toplevel(self)
            window.wm_overrideredirect(True)
            window.attributes("-topmost", True)
            tk.Label(window, text=text, bg=CARD_ALT, fg=TEXT, font=self.fonts.tk_font(9), justify="left",
                     wraplength=self.fonts.scaled(340, 1.4), padx=12, pady=8,
                     highlightbackground=ACCENT, highlightthickness=1).pack()
            window.update_idletasks()
            x = min(self.winfo_screenwidth() - 360, icon.winfo_rootx() + icon.winfo_width() + 8)
            y = icon.winfo_rooty() - 4
            window.wm_geometry(f"+{x}+{y}")
            icon.configure(fg=ACCENT)
            tip["window"] = window

        def hide(_):
            if tip.get("window"):
                tip.pop("window").destroy()
            icon.configure(fg=MUTED)

        icon.bind("<Enter>", show)
        icon.bind("<Leave>", hide)
        return icon

    def _row_combo(self, body, row, text, variable, values, info_key=None, command=None, width=30):
        s_ui = max(0.85, min(1.55, self.fonts.scale))
        pady_v = round(6 * min(1.45, s_ui))
        left = tk.Frame(body, bg=CARD_BG)
        left.grid(row=row, column=0, sticky="w", pady=pady_v)
        CrispLabel(left, self.fonts, text=text, bg=CARD_BG, fg=TEXT, size=14, wrap=440).pack(side="left")
        if info_key:
            self._info_widget(left, info_key, CARD_BG).pack(side="left", padx=(6, 0))
        body.columnconfigure(1, weight=0, minsize=round(290 * min(1.45, max(0.95, s_ui))))
        box = ModernDropdown(body, self.fonts, variable, values, command=command or self.save,
                             width=width, size=14, bg=CARD_ALT, outer_bg=CARD_BG, height=38)
        box.grid(row=row, column=1, sticky="ew", pady=pady_v, padx=(14, 0))
        return box

    def _row_toggle(self, body, row, text, variable, info_key=None, command=None, wrap=460):
        info_cb = (lambda p, k=info_key: self._info_widget(p, k, CARD_BG)) if info_key else None
        tog = ModernToggle(body, self.fonts, text, variable, command=command or self.save,
                           bg=CARD_BG, info_cb=info_cb, wrap=wrap)
        tog.grid(row=row, column=0, columnspan=2, sticky="ew", pady=4)
        return tog

    def _row_slider(self, body, row, text, variable, lo, hi, step=5, suffix="%", info_key=None, command=None):
        info_cb = (lambda p, k=info_key: self._info_widget(p, k, CARD_BG)) if info_key else None
        slider = ModernSlider(body, self.fonts, text, variable, lo, hi, step=step, suffix=suffix,
                              command=command or self.save, bg=CARD_BG, info_cb=info_cb, track_w=220)
        slider.grid(row=row, column=0, columnspan=2, sticky="ew", pady=6)
        return slider

    def _pipeline_summary(self):
        up = self.upscaler.get() if hasattr(self, "upscaler") else "FSR 3"
        up_val = self.upscaler_labels.get(up, "off") if hasattr(self, "upscaler_labels") else "off"
        q = self.preset.get() if hasattr(self, "preset") else ""
        fg_on = bool(self.frame_gen.get()) if hasattr(self, "frame_gen") else False
        fg_mode = self.frame_gen_mode.get() if hasattr(self, "frame_gen_mode") else "Auto"
        res_raw = self.resolution_labels.get(self.resolution.get(), "1920x1080") if hasattr(self, "resolution_labels") else "1920x1080"
        fps_v = self.fps.get() if hasattr(self, "fps") else "60"
        if up_val == "off":
            up_str = self.t("off")
        elif up_val == "taa":
            up_str = "TAA Native"
        else:
            up_str = f"{up} ({q})"
        fg_str = f"FG: {fg_mode}" if fg_on else "FG: Off"
        return f"{res_raw} · {fps_v} FPS · {up_str} · {fg_str}"

    def _auto_configure_initial(self):
        ini_now = read_ini()
        hw = self.hw_profile
        rec_ini, rec_sw = recommend_hardware_config(hw, available_upscalers(ini_now), ini_now)
        write_ini(rec_ini)
        merged_sw = {**read_switches(), **rec_sw, "ui_language": self.language, "folders": self.folders,
                     "overrides": self.overrides, "auto_hardware_configured": True, "auto_hardware_tier": hw["tier"]}
        SWITCHES.parent.mkdir(parents=True, exist_ok=True)
        SWITCHES.write_text(json.dumps(merged_sw, indent=2) + "\n", encoding="utf-8")
        self.auto_hw_configured = True

    def _install_snapshot(self):
        snap = getattr(self, "_install_cache", None)
        if snap is not None:
            return snap
        game = game_folder(self.folders)
        eboot_ok = eboot_path(game) is not None
        upd_ok = game_has_update(self.folders) if eboot_ok else False
        snap = (game, eboot_ok, upd_ok)
        self._install_cache = snap
        return snap

    def _update_hero_art(self):
        self._hero_resize_job = None
        if not (hasattr(self, "hero_label") and self.hero_label.winfo_exists() and self.fonts.pil):
            return
        game, eboot_ok, ok_upd = self._install_snapshot()
        if not any((find_ci(game, *Path(p).parts) or game / p).is_file() for p in ART):
            game = discover_game_folder(self.folders, require_eboot=False) or game
        ok_install = eboot_ok and not self.ready_message
        badge = self.t("game_ok_short") if (ok_install and ok_upd) else (
            self.t("game_warn_short") if ok_install else self.t("game_missing_short")
        )
        col = OK if (ok_install and ok_upd) else (ACCENT if ok_install else ERROR)
        tier_lbl = self.t("hw_tier_" + self.hw_profile["tier"])
        hw_badge = f"{self.hw_profile['gpu']} · {tier_lbl}"
        hero_h = round(166 * min(1.28, max(0.90, self.fonts.scale)))
        self._hero_img = self.fonts.hero_banner_photo(
            self._hero_w, hero_h, game, "REMASTERED · PC PORT", self._pipeline_summary(),
            hw_badge=hw_badge, status_badge=badge, status_color=col
        )
        self.hero_label.configure(image=self._hero_img)

    def _update_live_summaries(self):
        summary = self._pipeline_summary()
        if hasattr(self, "footer_summary") and self.footer_summary.winfo_exists():
            self.footer_summary.set_text(summary)
        if hasattr(self, "stat_pipeline_val") and self.stat_pipeline_val.winfo_exists():
            up = self.upscaler.get()
            fg_on = self.frame_gen.get()
            fg_mode = self.fg_mode_labels.get(self.frame_gen_mode.get(), "auto").upper()
            self.stat_pipeline_val.set_text(f"{up} + {fg_mode} FG" if fg_on else up)
        if hasattr(self, "hw_rec_lbl") and self.hw_rec_lbl.winfo_exists():
            tier_txt = self.t("hw_tier_" + self.hw_profile["tier"])
            self.hw_rec_lbl.set_text(f"{tier_txt} · {summary}")
        self._update_hero_art()

    def _write_switches_file(self):
        SWITCHES.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            **self.switches(),
            "ui_language": self.language,
            "ui_font_scale": int(self.ui_font_scale.get()) if hasattr(self, "ui_font_scale") else int(getattr(self, "ui_font_scale_val", 100)),
            "auto_update_check": bool(self.auto_update_check.get()) if hasattr(self, "auto_update_check") else read_auto_update_check(),
            "folders": self.folders,
            "overrides": self.overrides,
            "auto_hardware_configured": True,
            "auto_hardware_tier": self.hw_profile["tier"],
        }
        SWITCHES.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def _find_matching_update_in_container(self, raw_root, game_dir):
        """When selecting a parent folder containing both base & update, locates the update sibling cleanly."""
        root = Path(raw_root)
        cand_dirs = []
        try:
            if root.is_dir():
                for child in sorted(root.iterdir()):
                    if child.is_dir() and child.resolve() != Path(game_dir).resolve():
                        cand_dirs.append(child)
        except OSError:
            return None
        for cand in cand_dirs:
            upd = resolve_update_folder(cand)
            if upd is not None and upd.resolve() != Path(game_dir).resolve():
                ok, _ = check_update_folder(upd, game_dir)
                if ok is not None:
                    return ok
        return None

    def _apply_selected_folder(self, key, raw_value):
        """Resolves, validates, persists and activates a chosen folder path without failing on subfolders/case."""
        value = (raw_value or "").strip()
        if value:
            if key == "game":
                resolved = resolve_game_folder(value)
                if resolved is None:
                    return False, self.t("no_eboot_smart"), ""
                orig = value
                value = str(resolved)
                if not self.folders.get("update") and not game_has_update({"game": value}):
                    matched_upd = self._find_matching_update_in_container(orig, resolved)
                    if matched_upd is not None:
                        self.folders["update"] = str(matched_upd)
            elif key == "update":
                upd = resolve_update_folder(value)
                checked, err = check_update_folder(upd or value, game_folder(self.folders))
                if checked is None:
                    ekey, *ev = err
                    return False, self.t(ekey).format(*ev), ""
                value = str(checked)
        if value:
            self.folders[key] = value
        else:
            self.folders.pop(key, None)
        self._write_switches_file()
        if not getattr(self, "saving_blocked", False):
            self.save()
        if key in ("game", "update"):
            gdir = game_folder(self.folders)
            has_art = any((find_ci(gdir, *Path(p).parts) or gdir / p).is_file() for p in ART)
            art_dir = gdir if has_art else (discover_game_folder(self.folders, require_eboot=False) or gdir)
            self.art = load_art(self.WIDTH, self.HEIGHT, art_dir)
            self.set_icon()
            self.ready_message = self.check_install()
            msg_key = "game_selected_ok" if key == "game" else "update_selected_ok"
            shown_path = value or str(FOLDERS[key][1])
            msg = self.t(msg_key).format(shown_path)
            self._flash_status(msg)
            return True, msg, value
        return True, "", value

    def _browse_folder_and_apply(self, key, default_path, parent=None, rebuild=True):
        """Opens native folder picker rooted at an existing ancestor and persists/rebuilds immediately."""
        cur = self.folders.get(key) or str(default_path)
        chosen = filedialog.askdirectory(parent=parent or self, initialdir=str(_existing_dir(cur)))
        if not chosen:
            return False, ""
        ok, msg, resolved = self._apply_selected_folder(key, str(Path(chosen)))
        if not ok:
            messagebox.showerror(self.title(), msg, parent=parent or self)
            return False, msg
        if rebuild and key in ("game", "update"):
            self.build()
        return True, resolved

    def _refresh_all_cache_labels(self):
        cache_dir = self.folders.get("cache") or USER / "cache"
        st = cache_stats(cache_dir)
        short_txt = self.t("cache_files_fmt").format(**st) if st["files"] else self.t("cache_empty_short")
        full_txt = self.t("cache_dirs_fmt").format(**st) if st["files"] else self.t("cache_empty_short")
        if hasattr(self, "stat_cache_val") and self.stat_cache_val.winfo_exists():
            self.stat_cache_val.set_text(short_txt, fg=INFO if st["files"] else MUTED)
        for attr in ("_overview_cache_status", "_tab_cache_status"):
            lbl = getattr(self, attr, None)
            if lbl is not None and lbl.winfo_exists():
                lbl.set_text(full_txt, fg=MUTED)

    def _format_precompile_progress(self, phase, done, total):
        pct = min(100, int(done * 100 / total)) if total > 0 else 0
        key = f"precompile_phase_{phase}"
        if key in FORK_I18N.get(self.language, FORK_I18N["en"]) or key in TEXTS.get(self.language, {}):
            return self.t(key).format(done=done, total=total, pct=pct)
        if total > 0:
            return f"{self.t('precompile_working')} {done} / {total} ({pct}%)"
        return self.t("precompile_working")

    def _format_precompile_done(self, info):
        if int(info.get("pipelines_total", 0)) > 0 and "precompile_done_counts" in FORK_I18N.get(self.language, {}):
            return self.t("precompile_done_counts").format(**info)
        return self.t("precompile_done").format(**info)

    def _apply_precompile_ui(self, text=None, fg=MUTED, fraction=None, bar_color=ACCENT, show_bar=True):
        self._precompile_state = {
            "text": text,
            "fg": fg,
            "fraction": fraction,
            "bar_color": bar_color,
            "show_bar": show_bar,
        }
        if not self.winfo_exists():
            return
        for attr in ("_overview_cache_status", "_tab_cache_status"):
            lbl = getattr(self, attr, None)
            if lbl is not None and lbl.winfo_exists() and text is not None:
                lbl.set_text(text, fg=fg)
        for attr in ("_overview_cache_progress", "_tab_cache_progress"):
            bar = getattr(self, attr, None)
            if bar is not None and bar.winfo_exists():
                if show_bar and fraction is not None:
                    if not bar.winfo_ismapped():
                        bar.grid()
                    bar.set_progress(fraction, color=bar_color)
                else:
                    bar.grid_remove()
        alive = []
        for cb in getattr(self, "_folder_cache_callbacks", []):
            try:
                if cb(text=text, fg=fg, fraction=fraction, bar_color=bar_color, show_bar=show_bar):
                    alive.append(cb)
            except tk.TclError:
                pass
        self._folder_cache_callbacks = alive

    def _start_precompile_job(self, cache_dir, game_dir=None, resolution=None):
        if game_running():
            self._apply_precompile_ui(self.t("precompile_running"), fg=ERROR, fraction=None, show_bar=False)
            return
        if self._precompile_busy:
            return
        cdir = cache_dir or self.folders.get("cache") or str(USER / "cache")
        gdir = game_dir or self.folders.get("game") or str(GAME)
        if not cache_stats(cdir)["files"] and resolve_game_folder(gdir) is None:
            msg = self.t("precompile_empty_game") if "precompile_empty_game" in FORK_I18N.get(self.language, {}) else self.t("precompile_failed")
            self._apply_precompile_ui(msg, fg=ERROR, fraction=None, show_bar=False)
            return
        self._precompile_busy = True
        self._apply_precompile_ui(self.t("precompile_working"), fg=ACCENT, fraction=0.02, bar_color=ACCENT, show_bar=True)

        def on_progress(phase, done, total):
            frac = (done / total) if total > 0 else 0.05
            if phase == "scan":
                frac = min(0.30, frac * 0.30)
            elif phase == "gcn":
                frac = 0.30 + frac * 0.62
            elif phase == "retranslate":
                frac = 0.92 + frac * 0.04
            elif phase == "pipelines":
                frac = 0.92 + frac * 0.08
            msg = self._format_precompile_progress(phase, done, total)
            q.put(("progress", msg, frac))

        def finish(ok, info):
            self._precompile_busy = False
            if not self.winfo_exists():
                return
            if ok:
                self._refresh_all_cache_labels()
                self._apply_precompile_ui(
                    self._format_precompile_done(info), fg=OK, fraction=1.0, bar_color=OK, show_bar=True
                )
            else:
                self._apply_precompile_ui(self.t("precompile_failed"), fg=ERROR, fraction=None, show_bar=False)

        q = queue.SimpleQueue()
        self._precompile_queue = q

        def poll_queue():
            latest_prog = None
            finished = None
            while True:
                try:
                    ev = q.get_nowait()
                except queue.Empty:
                    break
                if ev[0] == "progress":
                    latest_prog = (ev[1], ev[2])
                elif ev[0] == "done":
                    finished = (ev[1], ev[2])
            if latest_prog is not None and finished is None:
                self._apply_precompile_ui(latest_prog[0], fg=ACCENT, fraction=latest_prog[1], bar_color=ACCENT, show_bar=True)
            if finished is not None:
                finish(finished[0], finished[1])
                return
            if self._precompile_busy and self.winfo_exists():
                self.after(40, poll_queue)

        def worker():
            try:
                ok, info = run_precompile_cache(cdir, game_dir=gdir, resolution=resolution, progress_cb=on_progress)
            except Exception as exc:
                ok, info = False, {"error": str(exc)}
            q.put(("done", ok, info))

        self.after(40, poll_queue)
        threading.Thread(target=worker, daemon=True).start()

    def _build_cache_controls(self, body, start_row=0, track_attr="_tab_cache_status"):
        """Shared shader cache warmup & maintenance controls (reused cleanly across Overview & Optimizations)."""
        self._row_toggle(body, start_row, self.t("background_shaders"), self.background_shaders, "background_shaders")
        cache_dir = self.folders.get("cache") or str(USER / "cache")
        stats = cache_stats(cache_dir)
        state = getattr(self, "_precompile_state", None)
        cache_txt = (state["text"] if (state and state.get("text"))
                     else (self.t("cache_dirs_fmt").format(**stats) if stats["files"] else self.t("cache_empty_short")))
        cache_fg = state["fg"] if (state and state.get("text")) else MUTED
        status_lbl = CrispLabel(body, self.fonts, text=cache_txt, bg=CARD_BG, fg=cache_fg, size=11, wrap=700)
        status_lbl.grid(row=start_row + 1, column=0, columnspan=2, sticky="w", pady=(6, 4))
        setattr(self, track_attr, status_lbl)

        prog_attr = "_overview_cache_progress" if track_attr == "_overview_cache_status" else "_tab_cache_progress"
        prog_bar = ModernProgressBar(body, self.fonts, bg=CARD_BG, height=10)
        prog_bar.grid(row=start_row + 2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        setattr(self, prog_attr, prog_bar)
        if state and state.get("show_bar") and state.get("fraction") is not None:
            prog_bar.set_progress(state["fraction"], color=state.get("bar_color", ACCENT))
        else:
            prog_bar.grid_remove()

        c_btns = tk.Frame(body, bg=CARD_BG)
        c_btns.grid(row=start_row + 3, column=0, columnspan=2, sticky="w", pady=(2, 0))

        def run_inline_precompile():
            self._start_precompile_job(
                self.folders.get("cache") or str(USER / "cache"),
                game_dir=self.folders.get("game") or str(GAME),
            )

        def run_inline_clear():
            if game_running():
                self._apply_precompile_ui(self.t("clear_running"), fg=ERROR, fraction=None, show_bar=False)
                return
            cdir = self.folders.get("cache") or str(USER / "cache")
            entries = cache_entries(cdir)
            if not entries:
                self._apply_precompile_ui(self.t("clear_empty"), fg=MUTED, fraction=None, show_bar=False)
                return
            if not messagebox.askyesno(self.t("cache_folder"), self.t("clear_confirm"), parent=self):
                return
            ok = recycle(entries)
            self._refresh_all_cache_labels()
            self._apply_precompile_ui(self.t("clear_done" if ok else "clear_failed"), fg=OK if ok else ERROR, fraction=None, show_bar=False)

        ModernButton(c_btns, self.fonts, self.t("precompile_cache"), run_inline_precompile,
                     width=230, height=38, bg=ACCENT, fg="#0b0d12", active_fg="#0b0d12",
                     border=ACCENT_HOT, outer_bg=CARD_BG, weight="bold", size=12
                     ).pack(side="left", padx=(0, 10))
        ModernButton(c_btns, self.fonts, self.t("clear_cache"), run_inline_clear,
                     width=155, height=38, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=11
                     ).pack(side="left")

    def _build_overview_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure((0, 1), weight=1)

        # ---- 4 Stat Summary Cards Row ----
        stats_row = tk.Frame(frame, bg=BG)
        stats_row.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        stats_row.columnconfigure((0, 1, 2, 3), weight=1, uniform="stat")

        game, eboot_ok, upd_ok = self._install_snapshot()
        game_val = self.t("game_ok_short") if upd_ok else (self.t("game_warn_short") if eboot_ok else self.t("game_missing_short"))
        game_col = OK if upd_ok else (ACCENT if eboot_ok else ERROR)

        cstats = cache_stats(self.folders.get("cache") or USER / "cache")
        cache_val = (
            self.t("cache_files_fmt").format(**cstats)
            if cstats["files"] else self.t("cache_empty_short")
        )
        hw = self.hw_profile
        hw_val = f"{hw['gpu']}\n{hw['cpus']} CPU · {hw['ram_gb']} GB RAM"

        cards_meta = [
            (self.t("stat_game"), game_val, game_col, "stat_game_val"),
            (self.t("stat_pipeline"), "", ACCENT_HOT, "stat_pipeline_val"),
            (self.t("stat_cache"), cache_val, INFO if cstats["files"] else MUTED, "stat_cache_val"),
            (self.t("stat_hardware"), hw_val, TEXT, "stat_hw_val"),
        ]
        for idx, (st_title, st_val, st_col, attr) in enumerate(cards_meta):
            sc = tk.Frame(stats_row, bg=CARD_BG, highlightbackground=BORDER, highlightthickness=1)
            sc.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0))
            CrispLabel(sc, self.fonts, text=st_title.upper(), bg=CARD_BG, fg=SUBTLE, weight="bold", size=10).pack(
                anchor="w", padx=14, pady=(10, 2)
            )
            lbl = CrispLabel(sc, self.fonts, text=st_val or "—", bg=CARD_BG, fg=st_col, weight="semibold", size=12, wrap=180)
            lbl.pack(anchor="w", padx=14, pady=(0, 11))
            if attr:
                setattr(self, attr, lbl)

        # ---- Game Folder & Update Location Card (Front-and-Center on Inicio) ----
        game_card, game_body = self._make_card(frame, self.t("card_overview_game"),
                                               subtitle=self.t("overview_game_hint").format(game))
        game_card.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        game_body.columnconfigure(0, weight=1)
        g_status_txt = (
            self.t("game_update_found") if upd_ok
            else (self.t("game_update_missing") if eboot_ok else self.t("no_eboot_smart"))
        )
        g_status_col = OK if upd_ok else (ACCENT if eboot_ok else ERROR)
        CrispLabel(game_body, self.fonts, text=g_status_txt, bg=CARD_BG, fg=g_status_col,
                   weight="semibold", size=11, wrap=760).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        g_btns = tk.Frame(game_body, bg=CARD_BG)
        g_btns.grid(row=1, column=0, columnspan=2, sticky="w")
        ModernButton(
            g_btns, self.fonts, self.t("choose_game_btn"),
            lambda: self._browse_folder_and_apply("game", GAME),
            width=220, height=36, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=CARD_BG, size=11
        ).pack(side="left", padx=(0, 10))
        ModernButton(
            g_btns, self.fonts, self.t("choose_update_btn"),
            lambda: self._browse_folder_and_apply("update", game.parent / (game.name + "-patch")),
            width=190, height=36, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=11
        ).pack(side="left")

        # ---- Shader Cache Precompilation Card RIGHT ON INICIO ----
        sh_card, sh_body = self._make_card(frame, self.t("card_cache"), subtitle=self.t("overview_cache_subtitle"))
        sh_card.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        self._build_cache_controls(sh_body, start_row=0, track_attr="_overview_cache_status")

        # ---- Automatic Hardware Detection & Optimal Config Card ----
        hw_card, hw_body = self._make_card(frame, self.t("card_hardware"), subtitle=self.t("hw_auto_desc"))
        hw_card.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        hw_body.columnconfigure(0, weight=1)
        info_col = tk.Frame(hw_body, bg=CARD_BG)
        info_col.grid(row=0, column=0, sticky="w")
        self.hw_info_lbl = CrispLabel(info_col, self.fonts, text=format_hw_spec(hw), bg=CARD_BG, fg=TEXT, weight="semibold", size=12, wrap=480)
        self.hw_info_lbl.pack(anchor="w", pady=(0, 3))
        self.hw_rec_lbl = CrispLabel(info_col, self.fonts, text="", bg=CARD_BG, fg=ACCENT, weight="regular", size=11, wrap=480)
        self.hw_rec_lbl.pack(anchor="w")
        ModernButton(hw_body, self.fonts, self.t("hw_apply_btn"), self.apply_hardware_config,
                     width=248, height=38, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=CARD_BG, size=11
                     ).grid(row=0, column=1, sticky="e", padx=(14, 0))

        # ---- Quick Essentials Card ----
        q_card, q_body = self._make_card(frame, self.t("card_quick"))
        q_card.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._row_combo(q_body, 0, self.t("display"), self.display, list(self.display_labels))
        self._row_combo(q_body, 1, self.t("resolution"), self.resolution, list(self.resolution_labels))
        self._row_combo(q_body, 2, self.t("fps"), self.fps, self.fps_choices)
        self._row_combo(q_body, 3, self.t("upscaler"), self.upscaler, list(self.upscaler_labels), "upscaler")
        self._row_combo(q_body, 4, self.t("quality"), self.preset, list(self.preset_labels), "quality")
        self._row_toggle(q_body, 5, self.t("frame_gen"), self.frame_gen, "frame_gen")
        self._row_combo(q_body, 6, self.t("frame_gen_mode"), self.frame_gen_mode,
                        list(self.fg_mode_labels), "frame_gen_mode")
        self._row_combo(q_body, 7, self.t("vsync"), self.vsync, list(self.vsync_labels), "vsync")
        return frame

    def apply_hardware_config(self):
        """Re-detects host hardware and applies the optimal configuration cleanly."""
        self.hw_profile = detect_hardware_profile()
        hw = self.hw_profile
        rec_ini, rec_sw = recommend_hardware_config(hw, available_upscalers(read_ini()), read_ini())
        self.saving_blocked = True
        try:
            self.display.set(key_for(self.display_labels, rec_ini["display_mode"], self.t("borderless")))
            self.resolution.set(resolution_label(rec_ini["output_res"]))
            self.fps.set(rec_ini["fps_limit"])
            self.upscaler.set(key_for(self.upscaler_labels, rec_ini["upscaler"], self.t("off")))
            self.preset.set(key_for(self.preset_labels, rec_ini["preset"], self.t("q_native")))
            self.frame_gen.set(bool(rec_ini["frame_gen"]))
            self.frame_gen_mode.set(key_for(self.fg_mode_labels, rec_ini["frame_gen_mode"], self.t("fg_auto")))
            self.frames_queued.set(key_for(self.fq_labels, rec_ini["frames_queued"], self.t("fq_1")))
            self.live_resolution.set(key_for(self.lr_labels, rec_ini["live_resolution"], self.t("lr_0")))
            self.object_motion.set(bool(rec_ini["object_motion"]))
            self.jitter.set(bool(rec_ini["jitter"]))
            self.reactive.set(bool(rec_ini["reactive"]))
            self.sharpen.set(bool(rec_ini["sharpen"]))
            self.sharpness_pct.set(int(round(float(rec_ini["sharpness"]) * 100)))
            self.fsr1.set(bool(rec_ini["fsr1"]))
            self.rcas.set(bool(rec_ini["rcas"]))
            self.rcas_strength.set(int(rec_ini["rcas_strength"]))
            self.aniso.set(key_for(self.aniso_labels, rec_ini["anisotropic_filter"], self.t("aniso_off")))
            self.extra_shadows.set(bool(rec_ini["fire_shadows"]))
            self.deferred_readback.set(bool(rec_ini["deferred_readback"]))
            self.stale_readback.set(bool(rec_ini["stale_readback"]))
            self.pro_shadows.set(bool(rec_sw["pro_shadows"]))
            self.ambient_half.set(bool(rec_sw["ambient_half"]))
            self.quarter_depth.set(bool(rec_sw["quarter_depth"]))
            self.low_vram.set(key_for(self.vram_labels, rec_sw["low_vram"], self.t("vram_auto")))
            self.volumetric_rays.set(bool(rec_sw["volumetric_rays"]))
            self.background_shaders.set(bool(rec_sw["background_shaders"]))
            self.job_sleep.set(bool(rec_sw["job_sleep"]))
        finally:
            self.saving_blocked = False
        self.auto_hw_configured = True
        if hasattr(self, "hw_info_lbl") and self.hw_info_lbl.winfo_exists():
            self.hw_info_lbl.set_text(format_hw_spec(hw))
        if hasattr(self, "stat_hw_val") and self.stat_hw_val.winfo_exists():
            self.stat_hw_val.set_text(f"{hw['gpu']}\n{hw['cpus']} CPU · {hw['ram_gb']} GB RAM")
        self.save()
        self._flash_status(self.t("hw_applied").format(hw["gpu"]))

    def _flash_status(self, message):
        self._status_flash = message
        if self._status_flash_after is not None:
            try:
                self.after_cancel(self._status_flash_after)
            except tk.TclError:
                pass
        self.show_state(self.process is not None and self.process.poll() is None)

        def _clear():
            self._status_flash = None
            self._status_flash_after = None
            if self.winfo_exists():
                self.show_state(self.process is not None and self.process.poll() is None)

        self._status_flash_after = self.after(3200, _clear)

    def _build_graphics_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        c1, b1 = self._make_card(frame, self.t("card_display"))
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self._row_combo(b1, 0, self.t("display"), self.display, list(self.display_labels))
        self._row_combo(b1, 1, self.t("resolution"), self.resolution, list(self.resolution_labels))
        self._row_combo(b1, 2, self.t("fps"), self.fps, self.fps_choices)
        self._row_combo(b1, 3, self.t("vsync"), self.vsync, list(self.vsync_labels), "vsync")
        self._row_combo(b1, 4, self.t("frames_queued"), self.frames_queued, list(self.fq_labels))
        self._row_combo(b1, 5, self.t("live_resolution"), self.live_resolution, list(self.lr_labels))

        c2, b2 = self._make_card(frame, self.t("card_upscaling"))
        c2.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self._row_combo(b2, 0, self.t("upscaler"), self.upscaler, list(self.upscaler_labels), "upscaler")
        self._row_combo(b2, 1, self.t("quality"), self.preset, list(self.preset_labels), "quality")
        self._row_toggle(b2, 2, self.t("frame_gen"), self.frame_gen, "frame_gen")
        self._row_combo(b2, 3, self.t("frame_gen_mode"), self.frame_gen_mode,
                        list(self.fg_mode_labels), "frame_gen_mode")
        self._row_toggle(b2, 4, self.t("object_motion"), self.object_motion, "object_motion_info")
        self._row_toggle(b2, 5, self.t("jitter"), self.jitter, "jitter_info")
        self._row_toggle(b2, 6, self.t("reactive"), self.reactive, "reactive_info")
        self._row_toggle(b2, 7, self.t("sharpen"), self.sharpen, "sharpen_info")
        self._row_slider(b2, 8, self.t("sharpness"), self.sharpness_pct, 0, 200, step=5, suffix="%")

        c3, b3 = self._make_card(frame, self.t("card_rcas"))
        c3.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self._row_toggle(b3, 0, self.t("fsr1"), self.fsr1, "fsr1_info")
        self._row_toggle(b3, 1, self.t("rcas"), self.rcas, "rcas_info")
        self._row_slider(b3, 2, self.t("rcas_strength"), self.rcas_strength, 0, 100, step=5, suffix="%")
        self._row_combo(b3, 3, self.t("aniso"), self.aniso, list(self.aniso_labels), "aniso")
        return frame

    def _build_lighting_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        c1, b1 = self._make_card(frame, self.t("card_memory"))
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self._row_combo(b1, 0, self.t("vram"), self.low_vram, list(self.vram_labels), "vram",
                        command=self.change_vram)
        self._row_toggle(b1, 1, self.t("ambient_half"), self.ambient_half, "ambient_half")
        self._row_toggle(b1, 2, self.t("quarter_depth"), self.quarter_depth, "quarter_depth")

        c2, b2 = self._make_card(frame, self.t("card_lighting"))
        c2.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self._row_toggle(b2, 0, self.t("pro_shadows"), self.pro_shadows, "pro_shadows")
        self._row_toggle(b2, 1, self.t("volumetric_rays"), self.volumetric_rays, "volumetric_rays")
        self._row_toggle(b2, 2, self.t("extra_shadows"), self.extra_shadows, "extra_shadows")

        c3, b3 = self._make_card(frame, self.t("card_distance"))
        c3.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        self._row_slider(b3, 0, self.t("fade_distance"), self.fade_distance, 100, 400, step=25, suffix="%")
        self._row_slider(b3, 1, self.t("sun_shadow_distance"), self.sun_shadow_distance, 100, 300, step=25, suffix="%")
        self._row_slider(b3, 2, self.t("light_shadow_distance"), self.light_shadow_distance, 100, 300, step=25, suffix="%")

        c4, b4 = self._make_card(frame, self.t("card_post"), subtitle=self.t("post_note"))
        c4.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        for idx, name in enumerate(POST_EFFECTS):
            def on_post(n=name):
                if self.post_vars[n].get():
                    self.post_off.discard(n)
                else:
                    self.post_off.add(n)
                self.save_post_effects()
            self._row_toggle(b4, idx, self.t("post_" + name), self.post_vars[name], command=on_post)

        btn_row = tk.Frame(b4, bg=CARD_BG)
        btn_row.grid(row=len(POST_EFFECTS), column=0, columnspan=2, sticky="w", pady=(10, 0))

        def set_all_post(enabled):
            self.saving_blocked = True
            for n in POST_EFFECTS:
                self.post_vars[n].set(enabled)
                (self.post_off.discard if enabled else self.post_off.add)(n)
            self.saving_blocked = False
            self.save_post_effects()

        ModernButton(btn_row, self.fonts, self.t("post_all_on"), lambda: set_all_post(True),
                     width=155, height=34, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=11
                     ).pack(side="left", padx=(0, 10))
        ModernButton(btn_row, self.fonts, self.t("post_all_off"), lambda: set_all_post(False),
                     width=210, height=34, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=CARD_BG, size=11
                     ).pack(side="left")
        return frame

    def _build_options_tab(self):
        """Global launcher UI options (font size, language, auto-updater) + in-game overlay & monitoring."""
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        # ---- 1. Launcher Font Size & Languages ----
        c1, b1 = self._make_card(frame, self.t("card_ui_options"), subtitle=self.t("ui_font_note"))
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self._row_slider(b1, 0, self.t("ui_font_scale"), self.ui_font_scale, 85, 150, step=5, suffix="%",
                         command=self._on_ui_font_scale_changed)
        self._row_combo(b1, 1, self.t("ui_language"), self.ui_language, list(self.ui_labels),
                        command=self.change_language)
        self._row_combo(b1, 2, self.t("system_language"), self.system_language, list(self.system_labels))

        # ---- 2. GitHub Auto-Update Check ----
        c_upd, b_upd = self._make_card(frame, self.t("card_updates"), subtitle=self.t("updates_desc"))
        c_upd.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self._row_toggle(b_upd, 0, self.t("auto_update_check"), self.auto_update_check)
        ver_tup = updater.installed_version(ROOT)
        default_upd_txt = (
            f"{self.t('version_label')}: v{updater.version_text(ver_tup)}" if ver_tup
            else f"{self.t('version_label')}: dev-source"
        )
        upd_txt = self.update_status_text or default_upd_txt
        upd_col = self.update_status_color if self.update_status_text else MUTED
        self._updates_status_lbl = CrispLabel(b_upd, self.fonts, text=upd_txt, bg=CARD_BG, fg=upd_col, size=11, wrap=700)
        self._updates_status_lbl.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 8))
        u_btns = tk.Frame(b_upd, bg=CARD_BG)
        u_btns.grid(row=2, column=0, columnspan=2, sticky="w")
        ModernButton(
            u_btns, self.fonts, self.t("check_updates_btn"),
            lambda: self.check_updates(manual=True, prompt_user=True),
            width=220, height=36, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=CARD_BG, size=11
        ).pack(side="left", padx=(0, 10))
        if self.update_release:
            ver_new = updater.version_text(self.update_release["version"])
            ModernButton(
                u_btns, self.fonts, self.t("update_button").format(ver_new),
                self.install_update,
                width=200, height=36, bg=ACCENT, fg="#0b0d12", active_fg="#0b0d12",
                border=ACCENT_HOT, outer_bg=CARD_BG, weight="bold", size=11
            ).pack(side="left")

        # ---- 3. Performance Monitoring & Telemetry Toggles ----
        c2, b2 = self._make_card(frame, self.t("card_monitoring"))
        c2.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        self._row_toggle(b2, 0, self.t("show_fps"), self.show_fps)
        self._row_toggle(b2, 1, self.t("profile"), self.profile, "profile")
        ModernButton(
            b2, self.fonts, self.t("log"), self.open_log,
            width=150, height=34, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=11
        ).grid(row=2, column=0, sticky="w", pady=(8, 0))

        # ---- 4. Overlay Style & Layout ----
        c3, b3 = self._make_card(frame, self.t("card_overlay"))
        c3.grid(row=3, column=0, sticky="ew", pady=(0, 14))
        self._row_slider(b3, 0, self.t("ov_scale"), self.overlay_scale, 75, 200, step=5, suffix="%")
        self._row_slider(b3, 1, self.t("ov_opacity"), self.overlay_opacity, 0, 100, step=5, suffix="%")
        self._row_combo(b3, 2, self.t("ov_corner"), self.overlay_corner, list(self.ov_corner_labels))
        self._row_combo(b3, 3, self.t("ov_layout"), self.overlay_layout, list(self.ov_layout_labels))

        # ---- 5. Overlay Metrics ----
        c4, b4 = self._make_card(frame, self.t("card_overlay_items"))
        c4.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        b4.columnconfigure((0, 1), weight=1)
        ov_label_keys = {
            "overlay_fps": "ov_fps", "overlay_frametime": "ov_frametime", "overlay_upscaler": "ov_upscaler",
            "overlay_gpu": "ov_gpu", "overlay_cpu": "ov_cpu", "overlay_ram": "ov_ram", "overlay_vram": "ov_vram",
        }
        for i, key in enumerate(OVERLAY_KEYS):
            tog = ModernToggle(b4, self.fonts, self.t(ov_label_keys[key]), self.overlay_vars[key],
                               command=self.save, bg=CARD_BG, wrap=240)
            tog.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0 if i % 2 == 0 else 14, 0), pady=4)
        return frame

    def _build_optimizations_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        c1, b1 = self._make_card(frame, self.t("card_cache"))
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self._build_cache_controls(b1, start_row=0, track_attr="_tab_cache_status")

        c2, b2 = self._make_card(frame, self.t("card_runtime"))
        c2.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self._row_toggle(b2, 0, self.t("job_sleep"), self.job_sleep, "job_sleep")
        self._row_toggle(b2, 1, self.t("stale_readback"), self.stale_readback, "stale_readback_info")
        self._row_toggle(b2, 2, self.t("deferred_readback"), self.deferred_readback, "deferred_readback_info")

        hw = self.hw_profile
        hw_note = self.t("hw_tuning_note").format(hw["gpu"], hw["os"])
        c3, b3 = self._make_card(frame, self.t("card_hw_tuning"), subtitle=hw_note)
        c3.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        for idx, (env_name, on_v, off_v) in enumerate(HARDWARE_OVERRIDES):
            var = self.hw_override_vars[env_name]

            def on_hw(e=env_name, on_val=on_v, off_val=off_v, v=var):
                chosen = self.tri_labels.get(v.get(), "auto")
                if chosen == "on":
                    self.overrides[e] = on_val
                elif chosen == "off":
                    self.overrides[e] = off_val
                else:
                    self.overrides.pop(e, None)
                self.save()

            self._row_combo(b3, idx, self.t("hw_" + env_name), var, list(self.tri_labels), command=on_hw, width=14)

        c4, b4 = self._make_card(frame, self.t("card_startup"))
        c4.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        ModernButton(b4, self.fonts, self.t("open_advanced_debug"), self.open_debug,
                     width=340, height=38, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=12
                     ).grid(row=0, column=0, sticky="w", pady=4)
        return frame

    def _build_controls_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        c3, b3 = self._make_card(frame, self.t("card_controls"), subtitle=self.t("controls_card_hint"))
        c3.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self._row_toggle(b3, 0, self.t("aim_assist"), self.aim_assist)
        self._row_toggle(b3, 1, self.t("flashlight_fix"), self.flashlight_fix)
        self._row_toggle(b3, 2, self.t("vibration"), self.vibration)
        self._row_combo(b3, 3, self.t("prompts"), self.prompts, list(self.prompt_labels))
        self._row_combo(b3, 4, self.t("menu_shortcut"), self.menu_shortcut, list(self.shortcut_labels))
        ModernButton(b3, self.fonts, self.t("open_controls_editor"), self.open_controls,
                     width=340, height=40, bg=CARD_ALT, fg=ACCENT, border=ACCENT, outer_bg=CARD_BG, size=12
                     ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        return frame

    def _build_files_tab(self):
        frame = tk.Frame(self.page_host, bg=BG)
        frame.columnconfigure(0, weight=1)

        c1, b1 = self._make_card(frame, self.t("card_fork"))
        c1.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        CrispLabel(b1, self.fonts, text=self.t("fork_desc"), bg=CARD_BG, fg=TEXT, size=12, wrap=800).pack(
            anchor="w", pady=(0, 10)
        )
        tk.Frame(b1, bg=BORDER, height=1).pack(fill="x", pady=(4, 10))
        CrispLabel(b1, self.fonts, text=self.t("credits_title"), bg=CARD_BG, fg=ACCENT, weight="semibold", size=12).pack(
            anchor="w", pady=(0, 4)
        )
        CrispLabel(b1, self.fonts, text=self.t("credits_body"), bg=CARD_BG, fg=MUTED, size=11, wrap=800).pack(anchor="w")

        c2, b2 = self._make_card(frame, self.t("card_folders"), subtitle=self.t("folders_note"))
        c2.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        for idx, (key, (label_key, default_path)) in enumerate(FOLDERS.items()):
            self.folder_row(b2, idx, key, label_key, default_path, bg=CARD_BG)

        sc_bar = tk.Frame(b2, bg=CARD_BG)
        sc_bar.grid(row=len(FOLDERS), column=0, sticky="ew", pady=(10, 0))
        sc_msg = CrispLabel(sc_bar, self.fonts, text="", bg=CARD_BG, fg=MUTED, size=11, wrap=460)

        def make_sc():
            ok = bool(game_shortcut(game_folder(self.folders)))
            sc_msg.set_text(self.t("shortcut_ok" if ok else "shortcut_na"), fg=OK if ok else MUTED)

        ModernButton(sc_bar, self.fonts, self.t("create_shortcut"), make_sc,
                     width=210, height=34, bg=CARD_ALT, fg=TEXT, border=BORDER, outer_bg=CARD_BG, size=11
                     ).pack(side="left", padx=(0, 12))
        sc_msg.pack(side="left")
        return frame

    def style(self):
        style = ttk.Style(self)
        if not getattr(self, "_theme_ready", False):
            style.theme_use("clam")
            self._theme_ready = True
        s_ui = max(0.85, min(1.65, self.fonts.scale))
        cmb_px = self.fonts.scaled(15, cap=2.05)
        side_px = self.fonts.scaled(13, cap=1.80)
        fam = tk_ui_font_family()
        if getattr(self, "_cmb_tk_font", None) is None:
            self._cmb_tk_font = tkfont.Font(root=self, family=fam, size=-cmb_px)
            self._sidebar_cmb_font = tkfont.Font(root=self, family=fam, size=-side_px)
            self._lst_tk_font = tkfont.Font(root=self, family=fam, size=-cmb_px)
        else:
            self._cmb_tk_font.configure(family=fam, size=-cmb_px)
            self._sidebar_cmb_font.configure(family=fam, size=-side_px)
            self._lst_tk_font.configure(family=fam, size=-cmb_px)
        self.option_add("*Font", self._cmb_tk_font)
        pad_x = max(8, round(10 * min(1.45, s_ui)))
        pad_y = max(5, round(7 * min(1.50, s_ui)))
        arr_sz = max(12, round(15 * min(1.45, s_ui)))
        style.configure("TCombobox", fieldbackground=CARD_ALT, background=BORDER, foreground=TEXT,
                        arrowcolor=ACCENT, bordercolor=BORDER, lightcolor=CARD_ALT, darkcolor=CARD_ALT,
                        selectbackground=CARD_ALT, selectforeground=TEXT, padding=(pad_x, pad_y),
                        arrowsize=arr_sz, font=self._cmb_tk_font)
        style.map("TCombobox", fieldbackground=[("readonly", CARD_ALT)], foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", CARD_ALT)], selectforeground=[("readonly", TEXT)],
                  bordercolor=[("focus", ACCENT), ("hover", "#3b4760")])
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=CARD_BG, foreground=MUTED, padding=(14, 6),
                        borderwidth=0, font=self._cmb_tk_font)
        style.map("TNotebook.Tab", background=[("selected", CARD_ALT)], foreground=[("selected", ACCENT)])
        style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=SIDEBAR_BG, arrowcolor=MUTED,
                        bordercolor=SIDEBAR_BG, relief="flat")
        style.configure("Dark.Vertical.TScrollbar", background=BORDER, troughcolor=BG, arrowcolor=MUTED,
                        bordercolor=BG, relief="flat")
        style.map("Dark.Vertical.TScrollbar", background=[("active", ACCENT)])
        self.option_add("*TCombobox*Listbox.background", CARD_ALT)
        self.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.option_add("*TCombobox*Listbox.font", self._lst_tk_font)
        self.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.option_add("*TCombobox*Listbox.selectForeground", BG)

    def change_language(self):
        self.language = self.ui_labels[self.ui_language.get()]
        self.save()
        window = self.debug_window
        if window is not None and window.winfo_exists():
            window.destroy()
        for window in (self.folders_window, self.controls_window, self.post_window, self.light_window):
            if window is not None and window.winfo_exists():
                window.destroy()
        self.build()

    def check_install(self):
        game = game_folder(self.folders)
        if eboot_path(game) is None:
            return self.t("no_game").format(game)
        if not (ROOT / "gow3_pc/out" / ("gow3-probe.exe" if sys.platform == "win32" else "gow3-probe")).is_file():
            return self.t("no_exe")
        return ""

    def switches(self):
        return {"motion_blur": "motion_blur" not in self.post_off, "job_sleep": self.job_sleep.get(), "profile": self.profile.get(),
                "background_shaders": self.background_shaders.get(), "pro_shadows": self.pro_shadows.get(),
                "ambient_half": self.ambient_half.get(), "quarter_depth": self.quarter_depth.get(),
                "low_vram": self.vram_labels.get(self.low_vram.get(), "auto"),
                "volumetric_rays": self.volumetric_rays.get()}

    def change_vram(self):
        """Video memory: 2-3 GB also unticks the PS4 Pro's larger shadow maps."""
        if self.vram_labels.get(self.low_vram.get()) == "on":
            self.pro_shadows.set(False)
        self.save()

    def vsync_ini(self):
        """The VSync list's entry as tlou.ini keys: vsync and that state's mode."""
        state, key, value = VSYNC_MODES[self.vsync_labels.get(self.vsync.get(), "vs_mailbox")]
        return {"vsync": state, key: value}

    def save(self):
        if getattr(self, "saving_blocked", False):
            return
        ini_updates = {
            "display_mode": self.display_labels[self.display.get()],
            "output_res": self.resolution_labels[self.resolution.get()],
            "fps_limit": self.fps.get(),
            "upscaler": self.upscaler_labels[self.upscaler.get()],
            "preset": self.preset_labels[self.preset.get()],
            "frame_gen": int(self.frame_gen.get()),
            "frame_gen_mode": self.fg_mode_labels[self.frame_gen_mode.get()],
            **self.vsync_ini(),
            "frames_queued": self.fq_labels[self.frames_queued.get()],
            "live_resolution": self.lr_labels[self.live_resolution.get()],
            "object_motion": int(self.object_motion.get()),
            "jitter": int(self.jitter.get()),
            "reactive": int(self.reactive.get()),
            "sharpen": int(self.sharpen.get()),
            "sharpness": f"{self.sharpness_pct.get() / 100.0:.2f}",
            "fsr1": int(self.fsr1.get()),
            "rcas": int(self.rcas.get()),
            "rcas_strength": int(self.rcas_strength.get()),
            "anisotropic_filter": self.aniso_labels[self.aniso.get()],
            "show_fps": int(self.show_fps.get()),
            "fire_shadows": int(self.extra_shadows.get()),
            "fade_distance": int(self.fade_distance.get()),
            "sun_shadow_distance": int(self.sun_shadow_distance.get()),
            "light_shadow_distance": int(self.light_shadow_distance.get()),
            "deferred_readback": int(self.deferred_readback.get()),
            "stale_readback": int(self.stale_readback.get()),
            "overlay_scale": int(self.overlay_scale.get()),
            "overlay_opacity": int(self.overlay_opacity.get()),
            "overlay_corner": self.ov_corner_labels[self.overlay_corner.get()],
            "overlay_layout": self.ov_layout_labels[self.overlay_layout.get()],
            "aim_assist": int(self.aim_assist.get()),
            "flashlight_fix": int(self.flashlight_fix.get()),
            "vibration": int(self.vibration.get()),
            "prompts": self.prompt_labels[self.prompts.get()],
            "menu_shortcut": self.shortcut_labels[self.menu_shortcut.get()],
            "system_language": self.system_labels[self.system_language.get()],
        }
        for key in OVERLAY_KEYS:
            ini_updates[key] = int(self.overlay_vars[key].get())
        write_ini(ini_updates)
        self._write_switches_file()
        self._update_live_summaries()

    def refresh(self):
        """Keeps PLAY and the status bar current, also for a game started some other way."""
        def check():
            running = self.process is not None and self.process.poll() is None or game_running()
            try:
                if self.winfo_exists():
                    self.after(0, lambda: self.winfo_exists() and self.show_state(running))
            except (tk.TclError, RuntimeError):
                pass
        threading.Thread(target=check, daemon=True).start()
        try:
            if self.winfo_exists():
                self.after(2000, self.refresh)
        except (tk.TclError, RuntimeError):
            pass

    def show_state(self, running):
        if running and not self.was_running and self.disabled:
            self.after(3000, lambda: write_toggles(toggle_mask(self.disabled)))
        self.was_running = running
        if self.ready_message:
            self.status_dot.itemconfigure("dot", fill=ERROR)
            self.status_label.set_text(self.ready_message, fg=ERROR)
            self.play_button.config(state="disabled", text=self.t("play"), bg=DISABLED)
        elif self.update_busy and self.update_note:
            self.status_dot.itemconfigure("dot", fill=INFO)
            self.status_label.set_text(self.note(), fg=MUTED)
            self.play_button.config(state="disabled", text=self.t("play"), bg=DISABLED)
        elif running:
            self.status_dot.itemconfigure("dot", fill=INFO)
            self.status_label.set_text(self.t("running").capitalize(), fg=MUTED)
            self.play_button.config(state="disabled", text=self.t("running"), bg=DISABLED)
        elif self._status_flash:
            self.status_dot.itemconfigure("dot", fill=ACCENT)
            self.status_label.set_text(self._status_flash, fg=ACCENT_HOT)
            self.play_button.config(state="normal", text=self.t("play"), bg=ACCENT)
        elif self.update_note:
            self.status_dot.itemconfigure("dot", fill=ACCENT)
            self.status_label.set_text(self.note(), fg=ACCENT)
            self.play_button.config(state="normal", text=self.t("play"), bg=ACCENT)
        else:
            self.status_dot.itemconfigure("dot", fill=OK)
            self.status_label.set_text(self.t("ready"), fg=TEXT)
            self.play_button.config(state="normal", text=self.t("play"), bg=ACCENT)

    def play(self):
        self.save()
        game = game_folder(self.folders)
        if merged_with_base_executable(game):
            messagebox.showerror(self.title(), self.t("merged_old_exe").format(game.name), parent=self)
            return
        self.play_button.config(state="disabled", text=self.t("starting"), bg=DISABLED)
        env = game_env(self.switches(), overrides=self.overrides, folders=self.folders)
        if self.profile.get():
            Path(PROFILE_ENV["GOW3_DUMP_DIR"]).mkdir(parents=True, exist_ok=True)
        RUN_LOG.parent.mkdir(parents=True, exist_ok=True)
        kwargs = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
        with RUN_LOG.open("w", encoding="utf-8") as output:
            self.process = subprocess.Popen(
                game_command(python_exe(), self.folders, self.seconds), cwd=ROOT, env=env,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, **kwargs)

    def note(self):
        key, *values = self.update_note
        return self.t(key).format(*values)

    def _set_update_status_ui(self, text, color=MUTED):
        self.update_status_text = text
        self.update_status_color = color
        lbl = getattr(self, "_updates_status_lbl", None)
        if lbl is not None and lbl.winfo_exists():
            lbl.set_text(text, fg=color)

    def check_updates(self, manual=False, prompt_user=False):
        current = updater.installed_version(ROOT)
        if not manual and (current is None or not self.auto_update_check.get()):
            return
        if self.update_busy or self._check_updates_busy or updater.managed():
            return
        self._check_updates_busy = True
        if manual:
            self._set_update_status_ui(self.t("update_checking"), ACCENT)
        base_ver = current if current is not None else (0, 0, 0)
        result = []

        def work():
            try:
                result.append(("ok", updater.latest_release(base_ver)))
            except Exception as exc:
                result.append(("err", str(exc) or exc.__class__.__name__))

        def done():
            if not self.winfo_exists():
                self._check_updates_busy = False
                return
            if not result:
                self.after(200, done)
                return
            self._check_updates_busy = False
            kind, payload = result[0]
            if kind == "err":
                err_txt = self.t("update_check_err").format(payload)
                self._set_update_status_ui(err_txt, ERROR if manual else MUTED)
                if manual:
                    messagebox.showerror(self.title(), err_txt, parent=self)
                return
            release = payload
            if release and not self.update_busy:
                new_ver = updater.version_text(release["version"])
                size_mb = max(1, round(release["size"] / 1e6))
                self.update_release = release
                if current is not None:
                    self.update_note = ("update_available", new_ver)
                    self.sync_update_button()
                    self.show_state(self.process is not None and self.process.poll() is None)
                    self._set_update_status_ui(self.t("update_ready_fmt").format(new_ver, size_mb), ACCENT_HOT)
                    should_prompt = manual or (prompt_user and not self._update_prompted)
                    if should_prompt:
                        self._update_prompted = True
                        cur_ver = updater.version_text(current)
                        notes = (release.get("notes") or "").strip()
                        snippet = ("\n".join(notes.splitlines()[:4]) + "\n") if notes else ""
                        msg = self.t("update_prompt_msg").format(cur_ver, new_ver, size_mb, snippet)
                        if messagebox.askyesno(self.title(), msg, parent=self):
                            self.install_update(skip_confirm=True)
                else:
                    msg = self.t("update_latest_remote").format(new_ver)
                    self._set_update_status_ui(msg, INFO)
                    if manual:
                        messagebox.showinfo(self.title(), msg + f"\n\n{release['page']}", parent=self)
            else:
                ver_txt = updater.version_text(current) if current is not None else "dev-source"
                msg = self.t("update_up_to_date").format(ver_txt)
                self._set_update_status_ui(msg, OK)
                if manual:
                    messagebox.showinfo(self.title(), msg, parent=self)

        threading.Thread(target=work, daemon=True).start()
        self.after(200, done)

    def sync_update_button(self):
        """Shows the update button beside PLAY once a newer release was found."""
        if not self.update_release:
            self.update_button.pack_forget()
            return
        self.update_button.config(
            text=self.t("update_button").format(updater.version_text(self.update_release["version"])),
            state="disabled" if self.update_busy else "normal"
        )
        self.update_button.pack(side="left", padx=(0, 10), before=self.play_button)

    def install_update(self, skip_confirm=False):
        release = self.update_release
        if not release or self.update_busy:
            return
        if self.process is not None and self.process.poll() is None or game_running():
            messagebox.showinfo(self.title(), self.t("update_close_game"), parent=self)
            return
        version = updater.version_text(release["version"])
        if not skip_confirm and not messagebox.askyesno(
            self.title(), self.t("update_confirm").format(version, round(release["size"] / 1e6))
            + f"\n\n{release['page']}", parent=self
        ):
            return
        self.save()   # settings live in analysis/, which the update never touches
        self.update_busy = True
        self.update_note = ("update_downloading", "0%")
        self.sync_update_button()
        self.show_state(False)
        state = {"progress": (0, release["size"]), "error": None, "staged": None}

        def progress(done, total):
            state["progress"] = (done, total)

        def work():
            try:
                archive = updater.download(release, ROOT, progress)
                state["staged"] = updater.stage(archive, ROOT, release["version"])
            except Exception as error:
                state["error"] = str(error) or error.__class__.__name__

        def tick():
            if state["error"]:
                self.update_busy = False
                self.update_note = ("update_available", version)
                self.sync_update_button()
                self.show_state(False)
                messagebox.showerror(self.title(), self.t("update_failed").format(state["error"]), parent=self)
                return
            if state["staged"]:
                self.update_note = ("update_installing",)
                self.show_state(False)
                try:
                    updater.start_apply(ROOT, state["staged"])
                except OSError as error:
                    state["error"] = str(error)
                    tick()
                    return
                self.destroy()   # apply_update.py waits for this process to exit
                return
            done, total = state["progress"]
            self.update_note = ("update_downloading", f"{100 * done / total:.0f}%" if total else f"{done / 1e6:.0f} MB")
            self.show_state(False)
            self.after(200, tick)

        threading.Thread(target=work, daemon=True).start()
        self.after(200, tick)

    def open_debug(self):
        if self.debug_window is not None and self.debug_window.winfo_exists():
            self.debug_window.lift()
            return
        self.debug_window = window = tk.Toplevel(self, bg=BG)
        window.title(self.t("debug"))
        window.geometry(f"640x640+{self.winfo_rootx() + 40}+{self.winfo_rooty() + 20}")
        tk.Label(window, text=self.t("warn"), bg=BG, fg=ERROR, font=self.fonts.tk_font(10)).pack(anchor="w", padx=14, pady=(12, 8))
        tabs = ttk.Notebook(window)
        tabs.pack(fill="both", expand=True, padx=14)
        self.live_tab(tabs)
        self.startup_tab(tabs)

    def scroll_area(self, tabs, title, note):
        outer = tk.Frame(tabs, bg=PANEL)
        tabs.add(outer, text=title)
        tk.Label(outer, text=note, bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), justify="left").pack(anchor="w", padx=10, pady=(8, 4))
        canvas = tk.Canvas(outer, bg=PANEL, highlightthickness=0)
        bar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        body = tk.Frame(canvas, bg=PANEL)
        body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.bind("<Enter>", lambda _: canvas.bind_all(
            "<MouseWheel>", lambda e: canvas.winfo_exists() and canvas.yview_scroll(-e.delta // 120, "units")))
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True, padx=(10, 0), pady=(0, 8))
        return outer, body

    def debug_text(self, text):
        """A debug or controls window text in the launcher's language."""
        table = DEBUG_TEXT if text in DEBUG_TEXT else CONTROL_TEXT
        if self.language in DEBUG_LANGUAGES and text in table:
            return table[text][DEBUG_LANGUAGES.index(self.language)]
        return text

    def group(self, body, title):
        tk.Label(body, text=self.debug_text(title), bg=PANEL, fg=ACCENT, font=self.fonts.tk_font(10, "semibold")).pack(anchor="w", pady=(8, 2))

    def option(self, body, text, variable, command):
        tk.Checkbutton(body, text=self.debug_text(text), variable=variable, command=command, bg=PANEL, fg=TEXT, selectcolor=BG,
                       activebackground=PANEL, activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0,
                       highlightthickness=0, anchor="w").pack(anchor="w")

    def reset_link(self, outer, command):
        button = tk.Button(outer, text=self.t("reset"), command=command, bg=BG, fg=TEXT, bd=0, cursor="hand2",
                           activebackground=BG, activeforeground=ACCENT, font=self.fonts.tk_font(9))
        button.place(relx=1.0, x=-30, y=6, anchor="ne")

    def live_tab(self, tabs):
        outer, body = self.scroll_area(tabs, self.t("tab_live"), self.t("note_live"))
        variables = {}

        def apply(bit):
            (self.disabled.discard if variables[bit].get() else self.disabled.add)(bit)
            write_toggles(toggle_mask(self.disabled))

        for title, items in TOGGLES:
            self.group(body, title)
            for text, bit in items:
                variables[bit] = tk.BooleanVar(value=bit not in self.disabled)
                self.option(body, text, variables[bit], lambda b=bit: apply(b))

        def reset():
            self.disabled.clear()
            write_toggles(0)
            for variable in variables.values():
                variable.set(True)

        self.reset_link(outer, reset)

    def startup_tab(self, tabs):
        outer, body = self.scroll_area(tabs, self.t("tab_startup"), self.t("note_startup"))
        variables = {}

        def apply(option):
            name, on_value, off_value, default = option[1:]
            wanted = variables[name].get()
            if wanted == default:
                self.overrides.pop(name, None)
            else:
                self.overrides[name] = on_value if wanted else off_value
            self.save()

        for title, items in STARTUP:
            self.group(body, title)
            for option in items:
                text, name, on_value, _, default = option
                current = self.overrides.get(name)
                variables[name] = tk.BooleanVar(value=default if current is None else current == on_value)
                self.option(body, text, variables[name], lambda o=option: apply(o))

        def reset():
            self.overrides.clear()
            self.save()
            for _, items in STARTUP:
                for _, name, _, _, default in items:
                    variables[name].set(default)

        self.reset_link(outer, reset)

    def open_controls(self):
        if self.controls_window is not None and self.controls_window.winfo_exists():
            self.controls_window.lift()
            return
        self.controls_window = window = tk.Toplevel(self, bg=BG)
        window.title(self.t("controls"))
        height = min(940, self.winfo_screenheight() - 80)   # the Controller tab's cards fit at 940
        window.geometry(f"780x{height}+{self.winfo_rootx() + 40}+{max(0, min(self.winfo_rooty() + 20, self.winfo_screenheight() - height - 60))}")
        tabs = ttk.Notebook(window)
        tabs.pack(fill="both", expand=True, padx=14, pady=14)
        # Aim assist (aim_assist in tlou.ini; tools/probe_tlou.py patches the game's aim settings
        # at start): one switch, shown in the Controller and Mouse tabs (synced with main tab).
        ini_now = read_ini()
        if hasattr(self, "aim_assist") and isinstance(self.aim_assist, tk.BooleanVar):
            self.aim_assist.set(ini_now.get("aim_assist", "1") != "0")
        else:
            self.aim_assist = tk.BooleanVar(value=ini_now.get("aim_assist", "1") != "0")
        self.pad_tab(window, tabs)
        self.keys_tab(window, tabs)
        self.mouse_tab(tabs)

    def save_aim_assist(self):
        write_ini({"aim_assist": int(self.aim_assist.get())})

    def pad_tab(self, window, tabs):
        """A drawn controller that follows the controller (SDL3, while the tab is shown) and the bound keys
        and mouse buttons, and the controller's vibration (vibration in tlou.ini, runtime_pad.c)."""
        outer = tk.Frame(tabs, bg=PANEL)
        tabs.add(outer, text=self.debug_text("Controle"))
        tk.Label(outer, text=self.debug_text("Mexa no controle ou aperte as teclas e os botões do mouse configurados: "
                                             "o desenho mostra cada comando."),
                 bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), wraplength=560, justify="left").pack(anchor="w", padx=10, pady=(8, 2))
        view = PadView(outer)
        view.canvas.pack(padx=10, pady=(6, 0))
        status = tk.Label(outer, bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9))
        status.pack(pady=(2, 0))

        card = tk.Frame(outer, bg=BG, highlightthickness=1, highlightbackground="#262626")
        card.pack(fill="x", padx=10, pady=(16, 0))
        tk.Label(card, text=self.debug_text("Vibração").upper(), bg=BG, fg=ACCENT,
                 font=self.fonts.tk_font(9, "semibold")).pack(anchor="w", padx=14, pady=(10, 2))
        row = tk.Frame(card, bg=BG)
        row.pack(anchor="w", fill="x", padx=12, pady=(0, 12))
        vibration = self.vibration if hasattr(self, "vibration") else tk.BooleanVar(value=read_ini().get("vibration", "1") != "0")
        vibration.set(read_ini().get("vibration", "1") != "0")
        state = {"reader": None, "held": set(), "flash": {}, "lookup": {}, "walk_toggle": False, "walk_speed": 0.75,
                 "walking": False, "walk_was": False, "job": None}

        def test():
            view.shake(0.6)
            if state["reader"]:
                state["reader"].rumble(0.6)

        def save():
            write_ini({"vibration": int(vibration.get())})
            tester.config(state="normal" if vibration.get() else "disabled")

        tk.Checkbutton(row, text=self.debug_text("Vibração do controle"), variable=vibration, command=save, bg=BG,
                       fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT, font=self.fonts.tk_font(10),
                       bd=0, highlightthickness=0, takefocus=0).pack(side="left")
        tester = tk.Button(row, text=self.debug_text("Testar vibração"), command=test, bg=PANEL, fg=TEXT, bd=0,
                           cursor="hand2", activebackground="#222", activeforeground=ACCENT, font=self.fonts.tk_font(9),
                           padx=12, pady=3, takefocus=0, disabledforeground="#555")
        tester.pack(side="left", padx=(14, 0))
        tk.Label(row, text=self.debug_text("Vale na próxima vez que o jogo abrir."), bg=BG, fg=MUTED,
                 font=self.fonts.tk_font(9)).pack(side="left", padx=(14, 0))
        tester.config(state="normal" if vibration.get() else "disabled")

        # Aim assist and the flashlight side by side: the tab fits in the window.
        pair = tk.Frame(outer, bg=PANEL)
        pair.pack(fill="x", padx=10, pady=(10, 0))
        pair.columnconfigure((0, 1), weight=1, uniform="pair")
        aim_card = tk.Frame(pair, bg=BG, highlightthickness=1, highlightbackground="#262626")
        aim_card.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        tk.Label(aim_card, text=self.debug_text("Mira").upper(), bg=BG, fg=ACCENT,
                 font=self.fonts.tk_font(9, "semibold")).pack(anchor="w", padx=14, pady=(10, 2))
        tk.Checkbutton(aim_card, text=self.debug_text("Assistência de mira"), variable=self.aim_assist,
                       command=self.save_aim_assist, bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG,
                       activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0, highlightthickness=0,
                       takefocus=0).pack(anchor="w", padx=12)
        tk.Label(aim_card, text=self.debug_text("Desligada: o jogo não ajuda a mira a seguir os inimigos. "
                                                "Vale na próxima vez que o jogo abrir."),
                 bg=BG, fg=MUTED, font=self.fonts.tk_font(9), wraplength=330, justify="left").pack(anchor="w", padx=14,
                                                                                              pady=(0, 10))

        # Flashlight (flashlight_fix in tlou.ini; tools/probe_tlou.py applies the "Flashlight Does Not
        # Turn Off" cheat at start when on, the default).
        flashlight = self.flashlight_fix if hasattr(self, "flashlight_fix") else tk.BooleanVar(value=read_ini().get("flashlight_fix", "1") != "0")
        flashlight.set(read_ini().get("flashlight_fix", "1") != "0")

        def save_flashlight():
            write_ini({"flashlight_fix": int(flashlight.get())})

        light_card = tk.Frame(pair, bg=BG, highlightthickness=1, highlightbackground="#262626")
        light_card.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        tk.Label(light_card, text=self.debug_text("Lanterna").upper(), bg=BG, fg=ACCENT,
                 font=self.fonts.tk_font(9, "semibold")).pack(anchor="w", padx=14, pady=(10, 2))
        tk.Checkbutton(light_card, text=self.debug_text("Lanterna nunca falha"), variable=flashlight,
                       command=save_flashlight, bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG,
                       activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0, highlightthickness=0,
                       takefocus=0).pack(anchor="w", padx=12)
        tk.Label(light_card, text=self.debug_text("Ligada: a lanterna não pisca nem apaga, sem precisar agitar o "
                                                  "controle. Vale na próxima vez que o jogo abrir."),
                 bg=BG, fg=MUTED, font=self.fonts.tk_font(9), wraplength=330, justify="left").pack(anchor="w", padx=14,
                                                                                              pady=(0, 10))

        # DirectInput controllers (dinput in tlou.ini; the buttons and sticks in open_dinput).
        dinput_card = tk.Frame(outer, bg=BG, highlightthickness=1, highlightbackground="#262626")
        dinput_card.pack(fill="x", padx=10, pady=(10, 0))
        tk.Label(dinput_card, text=self.debug_text("Controle DirectInput").upper(), bg=BG, fg=ACCENT,
                 font=self.fonts.tk_font(9, "semibold")).pack(anchor="w", padx=14, pady=(10, 2))
        dinput_row = tk.Frame(dinput_card, bg=BG)
        dinput_row.pack(anchor="w", fill="x", padx=12)
        mode = read_ini().get("dinput", "1").strip().lower()
        dinput = tk.StringVar(value=mode if mode in ("1", "force", "0") else "1")

        def save_dinput():
            write_ini({"dinput": dinput.get()})
            if state["reader"]:   # the drawing reads the controller as the game will
                state["reader"].close()
                state["reader"] = GameReader(dinput.get())

        for value, text in (("1", "Só controles não reconhecidos"), ("force", "Todos os controles"),
                            ("0", "Desligado")):
            tk.Radiobutton(dinput_row, text=self.debug_text(text), variable=dinput, value=value, command=save_dinput,
                           bg=BG, fg=TEXT, selectcolor=PANEL, activebackground=BG, activeforeground=TEXT,
                           font=self.fonts.tk_font(10), bd=0, highlightthickness=0, takefocus=0).pack(side="left", padx=(0, 12))
        tk.Button(dinput_row, text=self.debug_text("Remapear…"), command=lambda: self.open_dinput(window), bg=PANEL,
                  fg=TEXT, bd=0, cursor="hand2", activebackground="#222", activeforeground=ACCENT, font=self.fonts.tk_font(9),
                  padx=12, pady=3, takefocus=0).pack(side="right")
        tk.Label(dinput_card, text=self.debug_text("Para controles que o jogo não reconhece. \"Todos os controles\" usa "
                                                   "este mapeamento também nos reconhecidos (sem vibração). Vale na "
                                                   "próxima vez que o jogo abrir."),
                 bg=BG, fg=MUTED, font=self.fonts.tk_font(9), wraplength=560, justify="left").pack(anchor="w", padx=14,
                                                                                              pady=(2, 10))

        # Button icons (prompts in tlou.ini, gow3_settings.cpp; the in-game menu has the same choice):
        # auto follows the device used last, the others are fixed.
        icons_card = tk.Frame(outer, bg=BG, highlightthickness=1, highlightbackground="#262626")
        icons_card.pack(fill="x", padx=10, pady=(10, 0))
        tk.Label(icons_card, text=self.debug_text("Ícones dos botões").upper(), bg=BG, fg=ACCENT,
                 font=self.fonts.tk_font(9, "semibold")).pack(anchor="w", padx=14, pady=(10, 2))
        icons_row = tk.Frame(icons_card, bg=BG)
        icons_row.pack(anchor="w", padx=12)
        known_icons = ("auto", "keyboard", "playstation", "xbox", "controller")
        older = {"1": "keyboard", "0": "controller", "gamepad": "controller"}   # GOW3_PROMPTS's older values
        current = read_ini().get("prompts", "auto").strip().lower()
        current = older.get(current, current)
        icons = tk.StringVar(value=current if current in known_icons else "auto")

        def save_icons():
            val = icons.get()
            write_ini({"prompts": val})
            if hasattr(self, "prompts") and hasattr(self, "prompt_labels"):
                self.prompts.set(key_for(self.prompt_labels, val, self.t("pr_auto")))

        for value, text in (("auto", "Automático"), ("keyboard", "Teclado e mouse"), ("playstation", "PlayStation"),
                            ("xbox", "Xbox"), ("controller", "Do controle conectado")):
            tk.Radiobutton(icons_row, text=self.debug_text(text), variable=icons, value=value,
                           command=save_icons, bg=BG, fg=TEXT, selectcolor=PANEL,
                           activebackground=BG, activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0,
                           highlightthickness=0, takefocus=0).pack(side="left", padx=(0, 12))
        tk.Label(icons_card, text=self.debug_text(
                     'Automático troca entre teclado e controle conforme o que você usa. "Do controle conectado" segue o '
                     'tipo do controle (letras da Nintendo, por exemplo). Vale na próxima vez que o jogo abrir.'),
                 bg=BG, fg=MUTED, font=self.fonts.tk_font(9), wraplength=560, justify="left").pack(anchor="w", padx=14,
                                                                                              pady=(2, 10))

        def shown():
            return outer.winfo_exists() and tabs.select() == str(outer)

        def source_key(kind, name):
            return kind, name.lower()

        def load_bindings():
            ini = read_ini()
            state["lookup"] = {source_key(*source): action for action, sources in read_controls(ini).items()
                               for source in sources if source}
            state["walk_toggle"] = ini.get("walk_toggle", "0") == "1"
            try:
                state["walk_speed"] = min(max(float(ini.get("walk_speed", "0.75")), 0.1), 1.0)
            except ValueError:
                state["walk_speed"] = 0.75

        def key_press(event):
            name = key_from_event(event.keysym, event.keycode)
            if name:
                state["held"].add(source_key("key", name))
            return "break"    # no focus moves, no Space on a button, no Alt menu while trying keys

        def key_release(event):
            name = key_from_event(event.keysym, event.keycode)
            if name:
                state["held"].discard(source_key("key", name))
            return "break"

        def mouse(event, down):
            name = MOUSE_BUTTONS.get(event.num)
            if name:
                (state["held"].add if down else state["held"].discard)(source_key("mouse", name))
            view.canvas.focus_set()

        def wheel(event):
            state["flash"][source_key("mouse", "wheel_up" if event.delta > 0 else "wheel_down")] = time.monotonic() + 0.15

        canvas = view.canvas
        canvas.bind("<KeyPress>", key_press)
        canvas.bind("<KeyRelease>", key_release)
        canvas.bind("<ButtonPress>", lambda e: mouse(e, True))
        canvas.bind("<ButtonRelease>", lambda e: mouse(e, False))
        canvas.bind("<MouseWheel>", wheel)
        canvas.bind("<FocusOut>", lambda _: state["held"].clear())

        def axis(actions, negative, positive):
            return (positive in actions) - (negative in actions)

        def tick():
            state["job"] = None
            if not shown():
                return
            now = time.monotonic()
            state["flash"] = {s: until for s, until in state["flash"].items() if until > now}
            actions = {state["lookup"][s] for s in state["held"] | set(state["flash"]) if s in state["lookup"]}
            pad = state["reader"].state() if state["reader"] else None
            pressed, (lx, ly, rx, ry), (l2, r2) = (pad[1], pad[2], pad[3]) if pad else (set(), (0, 0, 0, 0), (0, 0))
            pressed = set(pressed) | (actions & {"cross", "circle", "square", "triangle", "l1", "r1", "l3", "r3",
                                                 "options", "touchpad_left", "touchpad_right", "up", "down", "left",
                                                 "right"})
            if "touchpad" in pressed:
                pressed |= {"touchpad_left", "touchpad_right"}
            if "share" in pressed:      # Back/View/Share: the right side of the touchpad (runtime_pad.c)
                pressed.add("touchpad_right")
            l2, r2 = max(l2, 1.0 if "l2" in actions else 0.0), max(r2, 1.0 if "r2" in actions else 0.0)
            lx, ly = lx + axis(actions, "ls_left", "ls_right"), ly + axis(actions, "ls_up", "ls_down")
            rx, ry = rx + axis(actions, "rs_left", "rs_right"), ry + axis(actions, "rs_up", "rs_down")
            walk_held = "walk" in actions
            if state["walk_toggle"]:
                if walk_held and not state["walk_was"]:
                    state["walking"] = not state["walking"]
            else:
                state["walking"] = walk_held
            state["walk_was"] = walk_held
            sticks = {}
            for side, x, y, limit in (("l", lx, ly, state["walk_speed"] if state["walking"] else 1.0), ("r", rx, ry, 1.0)):
                length = (x * x + y * y) ** 0.5
                scale = limit / length if length > limit else 1.0
                sticks[side] = (x * scale, y * scale)
            if "shake" in actions or "shake" in pressed:
                view.shake(0.1)
            view.show(pressed, sticks, {"l2": l2, "r2": r2}, state["walk_speed"] if state["walking"] else None,
                      connected=bool(pad))
            if state["reader"] is None or not state["reader"].ready:
                if sys.platform == "win32":
                    text = self.debug_text("Leitura do controle indisponível (SDL3.dll não encontrado).")
                else:
                    text = self.debug_text("Leitura do controle indisponível (biblioteca SDL3 não encontrada).")
            elif pad:
                text = self.debug_text("Controle conectado: {}").format(pad[0] or "?")
                if getattr(state["reader"], "through_map", False):
                    text += " (DirectInput)"
            else:
                text = self.debug_text("Nenhum controle conectado.")
            if status.cget("text") != text:
                status.config(text=text)
            state["job"] = outer.after(16, tick)

        def stop():
            if state["job"]:
                outer.after_cancel(state["job"])
                state["job"] = None
            if state["reader"]:
                state["reader"].close()
                state["reader"] = None
            state["held"].clear()

        def changed(_=None):
            if shown():
                load_bindings()
                if state["reader"] is None:
                    state["reader"] = GameReader(dinput.get())
                canvas.after_idle(canvas.focus_set)
                if state["job"] is None:
                    tick()
            else:
                stop()

        tabs.bind("<<NotebookTabChanged>>", changed, add="+")
        outer.after_idle(changed)
        outer.bind("<Destroy>", lambda e: stop() if e.widget is outer else None)

        def reset():
            vibration.set(True)
            save()
            self.aim_assist.set(True)
            self.save_aim_assist()
            flashlight.set(True)
            save_flashlight()
            dinput.set("1")
            save_dinput()
            icons.set("auto")
            write_ini({"prompts": "auto"})

        self.reset_link(outer, reset)
        window.pad_view, window.pad_state = view, state   # (tests)

    def open_dinput(self, parent):
        """The DirectInput controller's buttons and sticks (dinput_buttons, dinput_axes in tlou.ini): click
        a box, then press the controller's button or move its stick (Esc cancels, Delete clears)."""
        if getattr(self, "dinput_window", None) is not None and self.dinput_window.winfo_exists():
            self.dinput_window.lift()
            return
        self.dinput_window = window = tk.Toplevel(parent, bg=PANEL)
        window.title(self.debug_text("Remapear controle DirectInput"))
        window.geometry(f"560x{min(820, self.winfo_screenheight() - 80)}+{parent.winfo_rootx() + 60}+"
                        f"{max(0, parent.winfo_rooty() + 20)}")
        ini = read_ini()
        buttons = dinput_buttons(ini.get("dinput_buttons", ""))
        axes = dinput_axes(ini.get("dinput_axes", ""))
        reader = JoystickReader()
        state = {"capture": None, "base": None, "job": None}
        labels = {action: text for _, rows in CONTROLS for action, text, _ in rows}

        tk.Label(window, text=self.debug_text("Clique numa caixa e aperte o botão do controle, ou mova o stick. "
                                              "Esc cancela, Delete limpa. O direcional do controle é sempre o "
                                              "direcional."),
                 bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), wraplength=500, justify="left").pack(anchor="w", padx=14,
                                                                                                pady=(10, 4))
        status = tk.Label(window, bg=PANEL, fg=TEXT, font=self.fonts.tk_font(9), wraplength=500, justify="left")
        status.pack(anchor="w", padx=14)
        live = tk.Label(window, bg=PANEL, fg=MUTED, font=("Consolas", 9), justify="left")
        live.pack(anchor="w", padx=14, pady=(2, 6))
        body = tk.Frame(window, bg=PANEL)
        body.pack(fill="both", expand=True, padx=14)
        boxes, names = {}, {}

        # L2 and R2 take a button or a trigger axis (dinput_axes 4 and 5): many pads have analog triggers.
        # The shake takes a button or an axis that moves when the controller is shaken (dinput_axes 6).
        trigger_axes = DINPUT_AXIS_ACTIONS
        shake_seen = ShakeDetector(2.5)
        motion_seen = ShakeDetector(1.2)

        def box_text(key):
            if state["capture"] == key:
                if key[0] == "axis":
                    return self.debug_text("Mova o stick…")
                if key[1] == "shake":
                    return self.debug_text("Aperte um botão ou mexa o eixo…")
                return self.debug_text("Aperte um botão ou gatilho…" if key[1] in trigger_axes else
                                       "Aperte um botão…")
            if key[0] == "button":
                if key[1] in trigger_axes and axes[trigger_axes[key[1]]] >= 0:
                    return self.debug_text("Eixo {}").format(axes[trigger_axes[key[1]]])
                index = buttons.get(key[1])
                if index is None and key[1] in DINPUT_DPAD:
                    return self.debug_text("Direcional (hat)")
                return "—" if index is None else self.debug_text("Botão {}").format(index)
            index = axes[key[1]]
            return "—" if index < 0 else self.debug_text("Eixo {}").format(index)

        def show():
            for key, box in boxes.items():
                box.config(text=box_text(key), fg=ACCENT if state["capture"] == key else TEXT)

        def save():
            write_ini({"dinput_buttons": dinput_buttons_text(buttons), "dinput_axes": ",".join(map(str, axes))})
            show()

        def start(key):
            state["capture"] = None if state["capture"] == key else key
            state["base"] = None   # taken at the next read
            show()
            window.focus_set()

        def row(parent_frame, key, text):
            line = tk.Frame(parent_frame, bg=PANEL)
            line.pack(fill="x", pady=1)
            names[key] = tk.Label(line, text=self.debug_text(text), width=30, anchor="w", bg=PANEL, fg=TEXT,
                                  font=self.fonts.tk_font(10))
            names[key].pack(side="left")
            boxes[key] = tk.Button(line, width=18, command=lambda: start(key), bg=BG, fg=TEXT, bd=0, cursor="hand2",
                                   activebackground="#222", activeforeground=ACCENT, font=self.fonts.tk_font(9), takefocus=0)
            boxes[key].pack(side="left")

        self.group(body, "Botões")
        for action in DINPUT_ACTIONS:
            if action not in DINPUT_DPAD:
                row(body, ("button", action), labels[action])
        self.group(body, "Direcional")
        for action in DINPUT_DPAD:
            row(body, ("button", action), labels[action])
        self.group(body, "Sticks")
        for i, text in enumerate(DINPUT_STICKS[:4]):
            row(body, ("axis", i), text)

        def key(event):
            capture = state["capture"]
            if not capture:
                return
            if event.keysym == "Escape":
                state["capture"] = None
                show()
            elif event.keysym == "Delete":
                if capture[0] == "button":
                    buttons.pop(capture[1], None)
                    if capture[1] in trigger_axes:
                        axes[trigger_axes[capture[1]]] = -1
                else:
                    axes[capture[1]] = -1
                state["capture"] = None
                save()

        window.bind("<Key>", key)

        def tick():
            state["job"] = None
            if not window.winfo_exists():
                return
            read = reader.state() if reader.ready else None
            if not reader.ready:
                status.config(text=self.debug_text("Leitura do controle indisponível (SDL3.dll não encontrado)."))
            elif read is None:
                status.config(text=self.debug_text("Nenhum controle conectado."))
                live.config(text="")
            else:
                name, mapped, values, pressed, hat = read
                # A recognized controller's accelerometer: shaken, the game already counts the shake
                # (runtime_pad.c), so there is nothing to map. Said only once a shake was seen: some
                # clones report a sensor that never moves.
                motion_shaking = reader.motion is not None and motion_seen.update(reader.motion)
                if motion_shaking:
                    state["motion_ok"] = True
                    if state["capture"] == ("button", "shake"):
                        state["capture"] = None
                        show()
                note = self.debug_text("O jogo reconhece este controle: o mapeamento só vale para ele com \"Todos "
                                       "os controles\".") if mapped else ""
                if state.get("motion_ok"):
                    note += "\n" + self.debug_text("Sensor de movimento funcionando: agitar o controle já conserta a "
                                                   "lanterna no jogo, sem mapear nada (menos com \"Todos os "
                                                   "controles\").")
                status.config(text=f"{name}  ({len(values)} {self.debug_text('eixos')}, "
                                   f"{reader_buttons(read)} {self.debug_text('botões')})\n{note}".strip())
                live.config(text=self.debug_text("Apertados agora: {}").format(
                    " ".join(map(str, sorted(pressed))) or "—") + "\n" +
                    "  ".join(f"{i}:{v:+.2f}" for i, v in enumerate(values)))
                hat_actions = {a for bit, a in ((1, "up"), (2, "right"), (4, "down"), (8, "left")) if hat & bit}
                for action in DINPUT_ACTIONS:
                    index = buttons.get(action)
                    lit = (index is not None and index in pressed) or action in hat_actions
                    if action == "shake" and motion_shaking:
                        lit = True
                    if action in trigger_axes:
                        axis_index = axes[trigger_axes[action]]
                        if not 0 <= axis_index < len(values):
                            pass
                        elif action == "shake":   # lit while the axis swings as the game counts a shake
                            lit = shake_seen.update(values[axis_index]) or lit
                        else:   # a trigger may rest at -1: it lights up past the middle
                            lit = lit or values[axis_index] > 0.2
                    names[("button", action)].config(fg=ACCENT if lit else TEXT)
                for i, index in enumerate(axes[:4]):
                    moved = 0 <= index < len(values) and abs(values[index]) > 0.5
                    names[("axis", i)].config(fg=ACCENT if moved else TEXT)
                capture = state["capture"]
                if capture:
                    if state["base"] is None:
                        state["base"] = (set(pressed), list(values))
                        state["hat"] = hat
                    held, rest = state["base"]
                    if capture[0] == "button" and capture[1] in DINPUT_DPAD and hat and hat != state["hat"]:
                        # The hat: the d-pad direction comes from it again (no button).
                        buttons.pop(capture[1], None)
                        state["capture"] = None
                        save()
                        capture = None
                    state["hat"] = hat
                if capture:
                    if capture[0] == "button":
                        state["base"] = (held & pressed, rest)   # buttons held at the click count once released
                        fresh = sorted(pressed - held)
                        moves = [(abs(v - rest[i]), i) for i, v in enumerate(values) if i < len(rest)]
                        if fresh:
                            for action in [a for a, i in buttons.items() if i == fresh[0]]:
                                del buttons[action]
                            buttons[capture[1]] = fresh[0]
                            if capture[1] in trigger_axes:
                                axes[trigger_axes[capture[1]]] = -1
                            state["capture"] = None
                            save()
                        elif capture[1] in trigger_axes and moves and max(moves)[0] > 0.6:
                            # An analog trigger: its axis, and no button.
                            axes[trigger_axes[capture[1]]] = max(moves)[1]
                            buttons.pop(capture[1], None)
                            state["capture"] = None
                            save()
                    else:
                        moves = [(abs(v - rest[i]), i) for i, v in enumerate(values) if i < len(rest)]
                        if moves and max(moves)[0] > 0.6:
                            axes[capture[1]] = max(moves)[1]
                            state["capture"] = None
                            save()
            state["job"] = window.after(30, tick)

        def reader_buttons(read):
            return PadReader.sdl.SDL_GetNumJoystickButtons(reader.stick) if reader.stick else len(read[3])

        def reset():
            buttons.clear()
            buttons.update(dinput_buttons(""))
            axes[:] = DINPUT_DEFAULT_AXES
            state["capture"] = None
            save()

        def closed(event):
            if event.widget is window:
                if state["job"]:
                    window.after_cancel(state["job"])
                reader.close()

        window.bind("<Destroy>", closed, add="+")
        self.reset_link(window, reset)
        show()
        tick()

    def keys_tab(self, window, tabs):
        """Two keys or mouse buttons per action: click a box, then press it (Esc cancels, Delete clears)."""
        outer, body = self.scroll_area(tabs, self.debug_text("Teclado e mouse"), self.debug_text(
            "Clique numa caixa e pressione a tecla ou o botão do mouse. Esc cancela, Delete limpa.\n"
            "Movimento e câmera aceitam só teclas. Vale na próxima vez que o jogo abrir."))
        bindings = read_controls(read_ini())
        keys_only = {action for _, rows in CONTROLS for action, _, only in rows if only}
        boxes = {}
        capture = []   # [action, slot] while a box waits for its key or button

        def show():
            for (action, slot), box in boxes.items():
                source = bindings[action][slot]
                if source is None:
                    box.config(text="—", fg=MUTED)
                else:
                    kind, name = source
                    box.config(text=self.debug_text(MOUSE_NAMES[name] if kind == "mouse" else key_label(name)), fg=TEXT)

        def assign(source):
            action, slot = capture
            capture.clear()
            if source is not None:   # a key or button does one thing: it leaves the action that had it
                same = (source[0], source[1].lower())
                for sources in bindings.values():
                    sources[:] = [None if s and (s[0], s[1].lower()) == same else s for s in sources]
            bindings[action][slot] = source
            write_ini(dict(zip(("key_map", "mouse_map"), control_maps(bindings))))
            show()

        def press_box(event, action, slot):
            if capture:
                return press_mouse(MOUSE_BUTTONS.get(event.num))
            if event.num == 1:
                capture[:] = [action, slot]
                boxes[action, slot].config(text=self.debug_text("Pressione..."), fg=ACCENT)
                boxes[action, slot].focus_set()
            return "break"

        def press_mouse(name):
            if not capture:
                return None
            if name is not None and capture[0] not in keys_only:
                assign(("mouse", name))
            return "break"

        def press_key(event):
            if not capture:
                return None
            if event.keysym == "Escape":
                capture.clear()
                show()
            elif event.keysym == "Delete":
                assign(None)
            else:
                name = key_from_event(event.keysym, event.keycode)
                if name:
                    assign(("key", name))
            return "break"

        for title, rows in CONTROLS:
            self.group(body, title)
            for action, text, _ in rows:
                row = tk.Frame(body, bg=PANEL)
                row.pack(anchor="w", pady=1)
                tk.Label(row, text=self.debug_text(text), width=32, anchor="w", bg=PANEL, fg=TEXT,
                         font=self.fonts.tk_font(10)).pack(side="left")
                for slot in range(CONTROL_SLOTS):
                    box = tk.Label(row, width=26, bg=BG, fg=TEXT, font=self.fonts.tk_font(9), cursor="hand2", pady=2,
                                   highlightthickness=1, highlightbackground="#2c2c2c")
                    box.pack(side="left", padx=(6, 0))
                    box.bind("<ButtonPress>", lambda e, a=action, s=slot: press_box(e, a, s))
                    boxes[action, slot] = box
        window.bind("<KeyPress>", press_key)
        window.bind("<ButtonPress>", lambda e: press_mouse(MOUSE_BUTTONS.get(e.num)))
        window.bind("<MouseWheel>", lambda e: press_mouse("wheel_up" if e.delta > 0 else "wheel_down"))
        walk_toggle, walk_speed, save_walk = self.walk_options(body)

        def reset():
            capture.clear()
            write_ini({"key_map": "", "mouse_map": ""})
            bindings.clear()
            bindings.update(read_controls({}))
            walk_toggle.set(0)
            walk_speed.set(75)
            save_walk()
            show()

        self.reset_link(outer, reset)
        show()
        window.press_key, window.press_box = press_key, press_box   # (tests)

    def walk_options(self, body):
        """The walk key (runtime_pad.c "walk"): held or toggled by each press (walk_toggle), and how far
        the left stick goes while walking (walk_speed). Returns the variables and their save."""
        ini = read_ini()
        try:
            speed = round(float(ini.get("walk_speed", "0.75")) * 100)
        except ValueError:
            speed = 75
        toggle = tk.IntVar(value=1 if ini.get("walk_toggle", "0") == "1" else 0)
        speed = tk.IntVar(value=min(max(speed, 10), 100))
        pending = []

        def save():
            write_ini({"walk_toggle": toggle.get(), "walk_speed": f"{speed.get() / 100:.2f}"})

        def save_later(_=None):   # the slider writes once it rests
            for job in pending:
                self.after_cancel(job)
            pending[:] = [self.after(300, save)]

        self.group(body, "Tecla de andar")
        for value, text in ((0, "Segurar a tecla"), (1, "Alternar ao apertar")):
            tk.Radiobutton(body, text=self.debug_text(text), variable=toggle, value=value, command=save, bg=PANEL,
                           fg=TEXT, selectcolor=BG, activebackground=PANEL, activeforeground=TEXT,
                           font=self.fonts.tk_font(10), bd=0, highlightthickness=0, anchor="w").pack(anchor="w")
        self.group(body, "Velocidade ao andar (quanto o analógico esquerdo vai)")
        row = tk.Frame(body, bg=PANEL)
        row.pack(anchor="w")
        tk.Scale(row, from_=10, to=100, resolution=5, orient="horizontal", length=420, variable=speed,
                 showvalue=False, command=save_later, bg=PANEL, fg=TEXT, troughcolor=BG, activebackground=ACCENT,
                 highlightthickness=0, bd=0).pack(side="left")
        tk.Label(row, textvariable=speed, width=5, anchor="e", bg=PANEL, fg=TEXT, font=self.fonts.tk_font(10)).pack(side="left")
        tk.Label(row, text="%", bg=PANEL, fg=MUTED, font=self.fonts.tk_font(10)).pack(side="left")
        return toggle, speed, save

    def mouse_tab(self, tabs):
        outer, body = self.scroll_area(tabs, self.debug_text("Mouse"), self.debug_text("Vale na próxima vez que o jogo abrir."))
        ini = read_ini()

        def percent(key, default=1.0):
            try:
                return round(float(ini.get(key, str(default))) * 100)
            except ValueError:
                return round(default * 100)

        enabled = tk.BooleanVar(value=ini.get("mouse", "1") != "0")
        invert = tk.BooleanVar(value=ini.get("mouse_invert", "0") == "1")
        invert_x = tk.BooleanVar(value=ini.get("mouse_invert_x", "0") == "1")
        sens, aim = tk.IntVar(value=percent("mouse_sens")), tk.IntVar(value=percent("mouse_aim_sens"))
        scope = tk.IntVar(value=percent("mouse_scope_sens"))
        scope_on = tk.BooleanVar(value=ini.get("mouse_scope_on", "1") != "0")
        push_classic = tk.BooleanVar(value=ini.get("push_steer_classic", "0") == "1")
        pending = []

        def save():
            write_ini({"mouse": int(enabled.get()), "mouse_sens": f"{sens.get() / 100:.2f}",
                       "mouse_aim_sens": f"{aim.get() / 100:.2f}", "mouse_scope_sens": f"{scope.get() / 100:.2f}",
                       "mouse_scope_on": int(scope_on.get()),
                       "mouse_invert": int(invert.get()),
                       "mouse_invert_x": int(invert_x.get()), "push_steer_classic": int(push_classic.get())})

        def save_later(_=None):   # a slider writes once it rests
            for job in pending:
                self.after_cancel(job)
            pending[:] = [self.after(300, save)]

        tk.Frame(body, bg=PANEL, height=6).pack()
        self.option(body, "Usar o mouse", enabled, save)
        for text, variable, bottom, top in (("Sensibilidade do mouse", sens, 10, 500), ("Sensibilidade ao mirar", aim, 10, 500),
                                            ("Sensibilidade com luneta", scope, 10, 200)):
            self.group(body, text)
            row = tk.Frame(body, bg=PANEL)
            row.pack(anchor="w")
            tk.Scale(row, from_=bottom, to=top, resolution=5, orient="horizontal", length=420, variable=variable,
                     showvalue=False, command=save_later, bg=PANEL, fg=TEXT, troughcolor=BG, activebackground=ACCENT,
                     highlightthickness=0, bd=0).pack(side="left")
            tk.Label(row, textvariable=variable, width=5, anchor="e", bg=PANEL, fg=TEXT, font=self.fonts.tk_font(10)).pack(side="left")
            tk.Label(row, text="%", bg=PANEL, fg=MUTED, font=self.fonts.tk_font(10)).pack(side="left")
        self.option(body, "Sensibilidade própria com luneta", scope_on, save)
        tk.Label(body, text=self.debug_text("Desligada: a luneta usa a mesma sensibilidade de quando se mira."),
                 bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), wraplength=520, justify="left").pack(anchor="w", padx=(22, 0))
        tk.Frame(body, bg=PANEL, height=8).pack()
        self.option(body, "Inverter eixo vertical", invert, save)
        self.option(body, "Inverter eixo horizontal", invert_x, save)
        tk.Frame(body, bg=PANEL, height=8).pack()
        # GitHub #211: off (default) = Part I style free camera while pushing (src/runtime_mouselook.c).
        self.option(body, "Direção antiga de pallets e lixeiras", push_classic, save)
        tk.Label(body, text=self.debug_text("Ligada: ao empurrar, o mouse vira o objeto e a câmera o segue (como antes). "
                                            "Desligada: a câmera fica livre e o objeto vira para onde ela olha, como no Part I."),
                 bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), wraplength=520, justify="left").pack(anchor="w", padx=(22, 0))
        tk.Frame(body, bg=PANEL, height=8).pack()
        self.option(body, "Assistência de mira", self.aim_assist, self.save_aim_assist)
        tk.Label(body, text=self.debug_text("Desligada: o jogo não ajuda a mira a seguir os inimigos. "
                                            "Vale na próxima vez que o jogo abrir."),
                 bg=PANEL, fg=MUTED, font=self.fonts.tk_font(9), wraplength=520, justify="left").pack(anchor="w", padx=(22, 0))

        def reset():
            enabled.set(True)
            invert.set(False)
            invert_x.set(False)
            push_classic.set(False)
            sens.set(100)
            aim.set(100)
            scope.set(100)
            scope_on.set(True)
            save()

        self.reset_link(outer, reset)

    def save_post_effects(self):
        """Only this key: the game writes the file too (PC SETTINGS), so the launcher's other
        saves leave it alone."""
        write_ini({"post_effects_off": ",".join(n for n in POST_EFFECTS if n in self.post_off) or "none"})
        self.save()

    def open_post_effects(self):
        """The post-processing effects, one switch each (ticked: the game draws it)."""
        if self.post_window is not None and self.post_window.winfo_exists():
            self.post_window.lift()
            return
        self.post_window = window = tk.Toplevel(self, bg=BG)
        window.title(self.t("post_effects").rstrip("."))
        window.resizable(False, False)
        window.geometry(f"+{self.winfo_rootx() + 60}+{self.winfo_rooty() + 90}")
        # The game may have changed them (PC SETTINGS) since the launcher started.
        self.post_off = post_effects_off(read_ini(), self.switches())
        tk.Label(window, text=self.t("post_note"), bg=BG, fg=MUTED, font=self.fonts.tk_font(9), justify="left",
                 wraplength=420).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))
        window.switches = {}
        for row, name in enumerate(POST_EFFECTS, start=1):
            variable = tk.BooleanVar(value=name not in self.post_off)

            def changed(name=name, variable=variable):
                if variable.get():
                    self.post_off.discard(name)
                else:
                    self.post_off.add(name)
                self.save_post_effects()

            tk.Checkbutton(window, text=self.t("post_" + name), variable=variable, command=changed, bg=BG, fg=TEXT,
                           selectcolor=PANEL, activebackground=BG, activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0,
                           highlightthickness=0, anchor="w").grid(row=row, column=0, sticky="w", padx=16)
            window.switches[name] = variable    # (tests)
        tk.Frame(window, bg=BG, height=12).grid(row=len(POST_EFFECTS) + 1, column=0)

    def open_light_options(self):
        """The PS4 Pro's shadows, the camera-ray volumetric light and the extra shadows, each with
        what it does (the main screen's info texts) under it."""
        if self.light_window is not None and self.light_window.winfo_exists():
            self.light_window.lift()
            return
        self.light_window = window = tk.Toplevel(self, bg=BG)
        window.title(self.t("light_options").rstrip("."))
        window.resizable(False, False)
        window.geometry(f"+{self.winfo_rootx() + 60}+{self.winfo_rooty() + 90}")
        tk.Label(window, text=self.t("light_note"), bg=BG, fg=MUTED, font=self.fonts.tk_font(9), justify="left",
                 wraplength=460).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 6))
        infos = INFO_TEXT.get(self.language, INFO_TEXT["en"])
        variables = {"pro_shadows": self.pro_shadows, "volumetric_rays": self.volumetric_rays,
                     "extra_shadows": self.extra_shadows}
        for index, name in enumerate(LIGHT_OPTIONS):
            tk.Checkbutton(window, text=self.t(name), variable=variables[name], command=self.save, bg=BG, fg=TEXT,
                           selectcolor=PANEL, activebackground=BG, activeforeground=TEXT, font=self.fonts.tk_font(10), bd=0,
                           highlightthickness=0, anchor="w").grid(row=1 + 2 * index, column=0, sticky="w", padx=16,
                                                                  pady=(6, 0))
            tk.Label(window, text=infos.get(name) or INFO_TEXT["en"].get(name, ""), bg=BG, fg=MUTED,
                     font=self.fonts.tk_font(9), justify="left", wraplength=460).grid(row=2 + 2 * index, column=0,
                                                                                sticky="w", padx=(40, 16))
        window.switches = variables    # (tests)
        tk.Frame(window, bg=BG, height=12).grid(row=2 + 2 * len(LIGHT_OPTIONS), column=0)

    def open_folders(self):
        if self.folders_window is not None and self.folders_window.winfo_exists():
            self.folders_window.lift()
            return
        self.folders_window = window = tk.Toplevel(self, bg=BG)
        window.title(self.t("folders"))
        window.resizable(False, False)
        window.geometry(f"+{self.winfo_rootx() + 60}+{self.winfo_rooty() + 90}")
        window.columnconfigure(0, weight=1)
        for row, (key, (text, default)) in enumerate(FOLDERS.items()):
            self.folder_row(window, row, key, text, default)
        tk.Label(window, text=self.t("folders_note"), bg=BG, fg=MUTED, font=self.fonts.tk_font(9), justify="left",
                 wraplength=640).grid(row=len(FOLDERS), column=0, columnspan=3, sticky="w", padx=16, pady=(4, 14))

    def folder_row(self, window, row, key, text, default, bg=BG):
        area = tk.Frame(window, bg=bg)
        area.grid(row=row, column=0, sticky="ew", padx=0 if bg == CARD_BG else 16, pady=(10, 4))
        area.columnconfigure(0, weight=1)
        entry_bg = CARD_ALT if bg == CARD_BG else PANEL
        tk.Label(area, text=text and self.t(text), bg=bg, fg=ACCENT, font=self.fonts.tk_font(9, "semibold")).grid(
            row=0, column=0, sticky="w", pady=(0, 3)
        )
        shown = tk.StringVar(value=self.folders.get(key) or str(default))
        tk.Entry(area, textvariable=shown, state="readonly", readonlybackground=entry_bg, fg=TEXT, bd=0,
                 highlightthickness=1, highlightbackground=BORDER, relief="flat", width=62,
                 font=self.fonts.tk_font(10)).grid(row=1, column=0, sticky="ew", ipady=5)
        btn_bar = tk.Frame(area, bg=bg)
        btn_bar.grid(row=2, column=0, sticky="w", pady=(6, 0))
        error = tk.Label(area, bg=bg, fg=ERROR, font=self.fonts.tk_font(9), justify="left", wraplength=640)
        error.grid(row=3, column=0, sticky="w", pady=(3, 0))

        def sync_cache_widgets():
            if key != "cache":
                return
            st = cache_stats(shown.get())
            if hasattr(self, "stat_cache_val") and self.stat_cache_val.winfo_exists():
                txt = self.t("cache_files_fmt").format(**st) if st["files"] else self.t("cache_empty_short")
                self.stat_cache_val.set_text(txt, fg=INFO if st["files"] else MUTED)
            for attr in ("_overview_cache_status", "_tab_cache_status"):
                lbl = getattr(self, attr, None)
                if lbl is not None and lbl.winfo_exists():
                    txt = self.t("cache_dirs_fmt").format(**st) if st["files"] else self.t("cache_empty_short")
                    lbl.set_text(txt, fg=MUTED)

        def change(value):
            ok, msg, resolved = self._apply_selected_folder(key, value)
            if not ok:
                error.config(text=msg, fg=ERROR)
                return False
            error.config(text=msg if key in ("game", "update") and value else "", fg=OK)
            shown.set(resolved or str(default))
            sync_cache_widgets()
            if key in ("game", "update"):
                if getattr(window, "game_status", None) and window.winfo_exists():
                    window.game_status()
                self.build()
                if self.folders_window is not None and self.folders_window.winfo_exists():
                    self.folders_window.destroy()
                    self.open_folders()
            return True

        if key == "game":
            status = tk.Label(area, font=self.fonts.tk_font(9, "semibold"), bg=bg, justify="left", wraplength=640)
            status.grid(row=4, column=0, sticky="w", pady=(2, 0))

            def game_status():
                """Green when the game's executable is 1.11's or update 1.11 sits next to it, else red."""
                if not status.winfo_exists():
                    return
                found = game_has_update(self.folders)
                status.config(text=self.t("game_update_found" if found else "game_update_missing"),
                              fg=OK if found else ERROR)

            window.game_status = game_status
            game_status()

        def browse():
            chosen = filedialog.askdirectory(parent=window.winfo_toplevel(), initialdir=str(_existing_dir(shown.get())))
            if chosen:
                ok = change(str(Path(chosen)))
                if not ok:
                    messagebox.showerror(self.title(), error.cget("text"), parent=window.winfo_toplevel())

        def open_dir():
            target = Path(shown.get())
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(target)
            else:
                try:
                    subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    pass

        def clear():
            if game_running():
                error.config(text=self.t("clear_running"), fg=ERROR)
                return
            entries = cache_entries(shown.get())
            if not entries:
                error.config(text=self.t("clear_empty"), fg=MUTED)
                return
            if not messagebox.askyesno(self.t("cache_folder"), self.t("clear_confirm"), parent=window.winfo_toplevel()):
                return
            ok = recycle(entries)
            if error.winfo_exists():
                error.config(text=self.t("clear_done" if ok else "clear_failed"), fg=OK if ok else ERROR)
            sync_cache_widgets()

        if key == "cache":
            prog_bar = ModernProgressBar(area, self.fonts, bg=bg, height=8)
            prog_bar.grid(row=4, column=0, sticky="ew", pady=(4, 0))
            prog_bar.grid_remove()

            def folder_cache_cb(text=None, fg=MUTED, fraction=None, bar_color=ACCENT, show_bar=False):
                if not window.winfo_exists() or not error.winfo_exists():
                    return False
                if text is not None:
                    error.config(text=text, fg=fg)
                if show_bar and fraction is not None:
                    prog_bar.grid()
                    prog_bar.set_progress(fraction, color=bar_color)
                else:
                    prog_bar.grid_remove()
                return True

            self._folder_cache_callbacks.append(folder_cache_cb)

        def precompile():
            self._start_precompile_job(
                shown.get(),
                game_dir=self.folders.get("game") or str(GAME),
            )

        buttons = [
            (self.t("browse"), browse),
            (self.t("open_folder"), open_dir),
            (self.t("default_folder"), lambda: change("")),
        ]
        if key == "cache":
            buttons.append((self.t("clear_cache"), clear))
            buttons.append((self.t("precompile_cache"), precompile))
        for column, (label, command) in enumerate(buttons):
            tk.Button(btn_bar, text=label, command=command, bg=CARD_ALT, fg=TEXT, bd=0, cursor="hand2",
                      activebackground=BORDER, activeforeground=ACCENT, font=self.fonts.tk_font(9),
                      highlightthickness=1, highlightbackground=BORDER, padx=10, pady=3).grid(
                row=0, column=column, padx=(0, 8)
            )
        area.change = change    # (tests)

    def open_log(self):
        if LOG.is_file():
            if sys.platform == "win32":
                os.startfile(LOG)
            else:
                try:
                    subprocess.Popen(["xdg-open", str(LOG)], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                except OSError:
                    pass   # no xdg-open (a bare console): the log stays at analysis/tlou/boot.log


def main():
    seconds = 0
    if "--seconds" in sys.argv:
        seconds = int(sys.argv[sys.argv.index("--seconds") + 1])
    app = Launcher(seconds)
    if "--close-after" in sys.argv:
        app.after(int(sys.argv[sys.argv.index("--close-after") + 1]) * 1000, app.destroy)
    app.mainloop()


if __name__ == "__main__":
    main()
