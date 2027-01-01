#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
==============================================================================
  Zefoy TikTok Engagement Bot — Discord Edition (Railway Ready)
==============================================================================
  Base real de:
    - xtekky/zefoy              (endpoints base64, decrypt, key_1/key_2)
    - xtekky/TikTok-ViewBot     (servidor OCR externo, flujo de likes)
    - zebbern/Zefoy-Automation  (EasyOCR + spellcheck, ban detection)
    - kangoka/tiktodv3          (Tesseract PSM 8 pipeline)
    - simonfarah/tiktok-bot     (parse de servicios disponibles en HTML)
    - marvin3dp/betlo           (multi-config OCR agresivo)
    - 5k-omar/Zefoy-Bot         (request-only, sin navegador)
==============================================================================
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import random
import re
import string
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

import discord
from discord import app_commands
from discord.ext import commands
import requests
from requests.adapters import HTTPAdapter

# ---------------------------------------------------------------------------
# Solvers OCR (opcionales, se cargan si están instalados)
# ---------------------------------------------------------------------------
try:
    import pytesseract
    from PIL import Image, ImageFilter
    HAS_TESSERACT = True
except Exception:
    HAS_TESSERACT = False

try:
    import easyocr
    HAS_EASYOCR = True
except Exception:
    HAS_EASYOCR = False

# ---------------------------------------------------------------------------
# Logging estructurado a stdout (Railway lo captura)
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
    force=True,
)
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass
log = logging.getLogger("zefoy")

# ---------------------------------------------------------------------------
# Configuración global
# ---------------------------------------------------------------------------
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "8080"))
PREFIX = os.getenv("PREFIX", "!")
# Endpoint del servidor OCR externo (usado como fallback, tomado de xtekky)
EXTERNAL_OCR_URL = os.getenv(
    "EXTERNAL_OCR_URL",
    "https://platipus9999.pythonanywhere.com/"
)
# Proxy opcional (formato http://user:pass@host:port)
PROXY_URL = os.getenv("PROXY_URL", "").strip()
# Máximo de envíos por comando para evitar abusos
MAX_COUNT = int(os.getenv("MAX_COUNT", "100"))
# Tiempo máximo por ciclo completo (segundos)
CYCLE_TIMEOUT = int(os.getenv("CYCLE_TIMEOUT", "600"))
# Cooldown global entre comandos (segundos)
CMD_COOLDOWN = float(os.getenv("CMD_COOLDOWN", "5"))
# Canal(es) permitidos separados por coma. Vacío = todos
ALLOWED_CHANNELS = [
    int(x) for x in os.getenv("ALLOWED_CHANNELS", "").split(",") if x.strip().isdigit()
]

# Endpoints base64 de Zefoy (extraídos de xtekky/zefoy y TikTok-ViewBot)
ENDPOINTS: Dict[str, str] = {
    "views":          "c2VuZC9mb2xsb3dlcnNfdGlrdG9V",
    "hearts":         "c2VuZE9nb2xsb3dlcnNfdGlrdG9r",
    "followers":      "c2VuZF9mb2xsb3dlcnNfdGlrdG9r",
    "favorites":      "c2VuZF9mb2xsb3dlcnNfdGlrdG9L",
    "shares":         "c2VuZC9mb2xsb3dlcnNfdGlrdG9s",
    "comment_hearts": "Y29tbWVudF9oZWFydHNfdGlrdG9r",
}

# Nombres amigables
SERVICE_NAMES = {
    "hearts": "❤️ Hearts (Likes)",
    "views": "👁️ Views",
    "followers": "👥 Followers",
    "favorites": "⭐ Favorites",
    "shares": "🔁 Shares",
    "comment_hearts": "💬 Comment Hearts",
}

BASE_URL = "https://zefoy.com"
CAPTCHA_IMAGE_PATH = "/a1ef290e2636bf553f39817628b6ca49.php"
CAPTCHA_POST_PATH = "/"

# Headers base (copiados de xtekky/zefoy)
BASE_HEADERS = {
    "host": "zefoy.com",
    "connection": "keep-alive",
    "sec-ch-ua": '"Chromium";v="106", "Google Chrome";v="106", "Not;A=Brand";v="99"',
    "accept": "*/*",
    "x-requested-with": "XMLHttpRequest",
    "sec-ch-ua-mobile": "?0",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/106.0.0.0 Safari/537.36"
    ),
    "sec-ch-ua-platform": '"Windows"',
    "origin": "https://zefoy.com",
    "sec-fetch-site": "same-origin",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
    "accept-language": "en-US,en;q=0.9",
}

# ---------------------------------------------------------------------------
# Estadísticas globales en memoria
# ---------------------------------------------------------------------------
@dataclass
class GlobalStats:
    started_at: float = field(default_factory=time.time)
    commands: int = 0
    likes_sent: int = 0
    views_sent: int = 0
    shares_sent: int = 0
    followers_sent: int = 0
    favorites_sent: int = 0
    comment_hearts_sent: int = 0
    captcha_ok: int = 0
    captcha_fail: int = 0
    bans_detected: int = 0
    last_error: str = ""

    def as_dict(self) -> Dict[str, Any]:
        uptime = int(time.time() - self.started_at)
        return {
            "uptime_s": uptime,
            "uptime": f"{uptime//3600}h {(uptime%3600)//60}m {uptime%60}s",
            "commands": self.commands,
            "likes": self.likes_sent,
            "views": self.views_sent,
            "shares": self.shares_sent,
            "followers": self.followers_sent,
            "favorites": self.favorites_sent,
            "comment_hearts": self.comment_hearts_sent,
            "captcha_ok": self.captcha_ok,
            "captcha_fail": self.captcha_fail,
            "bans": self.bans_detected,
            "last_error": self.last_error,
        }


STATS = GlobalStats()

# ---------------------------------------------------------------------------
# Health server para Railway (evita que mate el worker por falta de puerto)
# ---------------------------------------------------------------------------
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({
            "status": "ok",
            "bot": "zefoy-discord",
            "stats": STATS.as_dict(),
            "time": datetime.utcnow().isoformat() + "Z",
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        # Silenciar los access logs del health server
        pass


def start_health_server():
    """Levanta el servidor HTTP en segundo plano (thread daemon)."""
    try:
        srv = HTTPServer(("0.0.0.0", PORT), _HealthHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        log.info(f"Health server escuchando en :{PORT}")
    except Exception as e:
        log.warning(f"No se pudo iniciar health server en :{PORT}: {e}")

# ---------------------------------------------------------------------------
# Helpers criptográficos (extraídos de xtekky/zefoy)
# ---------------------------------------------------------------------------
def zefoy_decrypt(data: str) -> str:
    """Decodifica respuesta de Zefoy: base64 + reverse + unquote."""
    try:
        return base64.b64decode(unquote(data[::-1])).decode("utf-8", errors="ignore")
    except Exception as e:
        log.debug(f"zefoy_decrypt error: {e}")
        return ""


def extract_key(text: str) -> Optional[str]:
    """Extrae key_1 (16 chars) de la respuesta del submit de captcha."""
    m = re.search(r'(?<=")[a-z0-9]{16}', text)
    return m.group(0) if m else None


def extract_hidden(decrypted: str) -> Optional[Tuple[str, str]]:
    """Extrae (key_2, aweme_id) de los inputs hidden."""
    m = re.findall(r'name="(.*)" value="(.*)" hidden', decrypted)
    if m:
        return m[0]
    return None


def extract_timer(decrypted: str) -> Optional[int]:
    """Extrae el rate-limit en segundos (`ltm=NN;`)."""
    m = re.search(r"ltm=(\d+);", decrypted)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


def extract_captcha_token_field(html: str) -> Optional[str]:
    """Busca el nombre del campo hidden del captcha en el HTML de Zefoy."""
    try:
        src = html.replace("&amp;", "&")
        m = re.findall(r'<input type="hidden" name="(.*)">', src)
        return m[0] if m else None
    except Exception:
        return None


def parse_available_services(html: str) -> Dict[str, bool]:
    """
    Detecta qué servicios están online parseando el HTML de Zefoy.
    Basado en los selectores de simonfarah/tiktok-bot:
      t-hearts-button, t-views-button, t-followers-button, ...
    """
    out = {k: False for k in ENDPOINTS.keys()}
    try:
        src = html.lower()
        # Botones habilitados suelen tener el nombre sin 'disabled'
        mapping = {
            "hearts": "t-hearts-button",
            "views": "t-views-button",
            "followers": "t-followers-button",
            "favorites": "t-favorites-button",
            "shares": "t-shares-button",
            "comment_hearts": "t-comment-hearts-button",
        }
        for svc, cls in mapping.items():
            # Si aparece la clase y NO seguida de disabled -> disponible
            idx = src.find(cls)
            if idx != -1:
                window = src[max(0, idx - 120): idx + 120]
                out[svc] = "disabled" not in window
        # Fallback: si no encontramos ninguno, marcamos todos como True
        if not any(out.values()):
            out = {k: True for k in ENDPOINTS.keys()}
    except Exception as e:
        log.debug(f"parse_available_services error: {e}")
    return out


def is_banned(html: str) -> bool:
    """Detecta ban de 24h+ por IP."""
    low = html.lower()
    return (
        "too many requests" in low
        or "you have been banned" in low
        or "please try again after" in low
        or "temporarily blocked" in low
    )

# ---------------------------------------------------------------------------
# CaptchaSolver — Tesseract + EasyOCR + servidor externo
# ---------------------------------------------------------------------------
class CaptchaSolver:
    """
    Cadena de solvers:
      1) Tesseract (fast) con múltiples configs (betlo style)
      2) EasyOCR (preciso, ~600MB RAM)
      3) Servidor OCR externo (fallback de xtekky)
    """

    TESS_CONFIGS = [
        "--psm 8 --oem 3 -c tessedit_char_whitelist=abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        "--psm 7 --oem 3 -c tessedit_char_whitelist=abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        "--psm 13 --oem 3",
        "--psm 6 --oem 3",
    ]

    def __init__(self):
        self.easyocr_reader = None
        if HAS_EASYOCR:
            try:
                log.info("Inicializando EasyOCR (gpu=False)...")
                self.easyocr_reader = easyocr.Reader(["en"], gpu=False, verbose=False)
                log.info("EasyOCR listo")
            except Exception as e:
                log.warning(f"EasyOCR init falló: {e}")

    # ------------------------------------------------------------------
    def _preprocess(self, image_bytes: bytes) -> List[Any]:
        """Genera varias versiones preprocesadas de la imagen (betlo-style)."""
        if not HAS_TESSERACT:
            return []
        versions = []
        try:
            im = Image.open(io.BytesIO(image_bytes)).convert("L")
            # 1) threshold 140
            versions.append(im.point(lambda x: 0 if x < 140 else 255))
            # 2) threshold 100
            versions.append(im.point(lambda x: 0 if x < 100 else 255))
            # 3) threshold 180
            versions.append(im.point(lambda x: 0 if x < 180 else 255))
            # 4) median filter + threshold
            versions.append(im.filter(ImageFilter.MedianFilter(3)).point(lambda x: 0 if x < 140 else 255))
            # 5) upscale x2
            big = im.resize((im.width * 2, im.height * 2))
            versions.append(big.point(lambda x: 0 if x < 140 else 255))
        except Exception as e:
            log.debug(f"preprocess error: {e}")
        return versions

    # ------------------------------------------------------------------
    def solve_with_tesseract(self, image_bytes: bytes) -> Optional[str]:
        if not HAS_TESSERACT:
            return None
        for idx, img in enumerate(self._preprocess(image_bytes)):
            for cfg in self.TESS_CONFIGS:
                try:
                    text = pytesseract.image_to_string(img, config=cfg).strip()
                    # Limpiar: solo alfanuméricos
                    text = re.sub(r"[^a-zA-Z0-9]", "", text)
                    if 4 <= len(text) <= 10:
                        log.info(f"Tesseract ok (pre#{idx}): '{text}'")
                        return text
                except Exception as e:
                    log.debug(f"tess cfg err: {e}")
        return None

    # ------------------------------------------------------------------
    def solve_with_easyocr(self, image_bytes: bytes) -> Optional[str]:
        if not self.easyocr_reader:
            return None
        try:
            results = self.easyocr_reader.readtext(image_bytes)
            if results:
                text = "".join(r[1] for r in results)
                text = re.sub(r"[^a-zA-Z0-9]", "", text)
                if 4 <= len(text) <= 10:
                    log.info(f"EasyOCR ok: '{text}'")
                    return text
        except Exception as e:
            log.debug(f"easyocr err: {e}")
        return None

    # ------------------------------------------------------------------
    def solve_with_external(self, image_bytes: bytes) -> Optional[str]:
        if not EXTERNAL_OCR_URL:
            return None
        try:
            encoded = base64.b64encode(image_bytes).decode()
            r = requests.post(
                EXTERNAL_OCR_URL,
                json={"captcha": encoded, "current_time": datetime.now().strftime("%H:%M:%S")},
                timeout=20,
            )
            if r.ok:
                result = r.json().get("result")
                if result:
                    result = re.sub(r"[^a-zA-Z0-9]", "", str(result))
                    log.info(f"Servidor externo ok: '{result}'")
                    return result
        except Exception as e:
            log.debug(f"externo err: {e}")
        return None

    # ------------------------------------------------------------------
    def solve(self, image_bytes: bytes) -> Optional[str]:
        """Intenta todos los solvers en orden de velocidad/precisión."""
        ans = self.solve_with_tesseract(image_bytes)
        if ans:
            STATS.captcha_ok += 1
            return ans
        ans = self.solve_with_easyocr(image_bytes)
        if ans:
            STATS.captcha_ok += 1
            return ans
        ans = self.solve_with_external(image_bytes)
        if ans:
            STATS.captcha_ok += 1
            return ans
        STATS.captcha_fail += 1
        log.error("No se pudo resolver el captcha con ningún solver")
        return None

# ---------------------------------------------------------------------------
# ZefoySession — flujo HTTP completo (request-only)
# ---------------------------------------------------------------------------
class ZefoySession:
    """
    Sesión completa contra Zefoy:
      init -> captcha -> key_1 -> search -> key_2/aweme -> send

    Reutilizable entre varias operaciones (evita re-resolver captcha).
    """

    def __init__(self, proxy: Optional[str] = None):
        self.session = requests.Session()
        self.proxy = proxy or (PROXY_URL or None)
        self.key_1: Optional[str] = None
        self.key_2: Optional[str] = None
        self.aweme_id: Optional[str] = None
        self.captcha_token_field: Optional[str] = None
        self.services_online: Dict[str, bool] = {}
        self.solver = CaptchaSolver()
        self.initialized = False
        self.banned = False

        if self.proxy:
            self.session.proxies = {"http": self.proxy, "https": self.proxy}

        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=2)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    # ------------------------------------------------------------------
    def _headers(self, extra: Optional[Dict] = None) -> Dict[str, str]:
        h = dict(BASE_HEADERS)
        if extra:
            h.update(extra)
        return h

    # ------------------------------------------------------------------
    def init(self) -> bool:
        """GET a la home de Zefoy: cookies + token del captcha + servicios."""
        try:
            r = self.session.get(BASE_URL, headers=self._headers(), timeout=20)
            log.info(f"GET / -> {r.status_code} ({len(r.text)} bytes)")
            if r.status_code != 200:
                return False

            if is_banned(r.text):
                log.warning("Zefoy devolvió ban de IP")
                STATS.bans_detected += 1
                self.banned = True
                return False

            self.captcha_token_field = extract_captcha_token_field(r.text)
            self.services_online = parse_available_services(r.text)
            online = [k for k, v in self.services_online.items() if v]
            log.info(f"Servicios online: {online}")
            self.initialized = True
            return True
        except Exception as e:
            log.error(f"init error: {e}")
            return False

    # ------------------------------------------------------------------
    def get_captcha_image(self) -> Optional[bytes]:
        try:
            params = {
                "_CAPTCHA": "",
                "t": f"{round(random.random(), 8)} {int(time.time())}",
            }
            r = self.session.get(
                BASE_URL + CAPTCHA_IMAGE_PATH,
                headers=self._headers(),
                params=params,
                timeout=20,
            )
            if r.status_code == 200 and len(r.content) > 100:
                log.info(f"Captcha descargado ({len(r.content)} bytes)")
                return r.content
            log.warning(f"Captcha inválido status={r.status_code} len={len(r.content)}")
            return None
        except Exception as e:
            log.error(f"get_captcha error: {e}")
            return None

    # ------------------------------------------------------------------
    def submit_captcha(self, answer: str) -> bool:
        if not self.captcha_token_field:
            log.error("Sin captcha_token_field; init() primero")
            return False
        try:
            r = self.session.post(
                BASE_URL + CAPTCHA_POST_PATH,
                headers=self._headers(),
                data={
                    "captcha_secure": answer,
                    self.captcha_token_field: "",
                },
                timeout=20,
            )
            self.key_1 = extract_key(r.text)
            if self.key_1:
                log.info(f"key_1={self.key_1}")
                return True
            log.warning("No se encontró key_1")
            return False
        except Exception as e:
            log.error(f"submit_captcha error: {e}")
            return False

    # ------------------------------------------------------------------
    def solve_captcha(self) -> bool:
        """Descarga + resuelve + envía el captcha."""
        img = self.get_captcha_image()
        if not img:
            return False
        ans = self.solver.solve(img)
        if not ans:
            return False
        return self.submit_captcha(ans)

    # ------------------------------------------------------------------
    def search_video(self, video_url: str, service: str = "hearts") -> bool:
        """
        Busca el video y obtiene key_2 + aweme_id.
        Respeta rate limit (`ltm=`) y reintenta si Zefoy está ocupado.
        """
        if not self.key_1:
            log.error("Sin key_1; solve_captcha() primero")
            return False
        endpoint = ENDPOINTS.get(service)
        if not endpoint:
            log.error(f"Servicio desconocido: {service}")
            return False
        if not self.services_online.get(service, True):
            log.warning(f"Servicio {service} no está online ahora")
            return False

        try:
            r = self.session.post(
                BASE_URL + "/" + endpoint,
                headers=self._headers(),
                data={self.key_1: video_url},
                timeout=20,
            )
            decrypted = zefoy_decrypt(r.text)
            log.debug(f"search response: {decrypted[:200]!r}")

            if "please try again later" in decrypted.lower() or \
               "currently not working" in decrypted.lower():
                log.warning("Zefoy ocupado; esperando 45s")
                time.sleep(45)
                return self.search_video(video_url, service)

            timer = extract_timer(decrypted)
            if timer and timer > 0:
                log.info(f"Rate limit: durmiendo {timer}s")
                time.sleep(min(timer, 90))
                return self.search_video(video_url, service)

            hidden = extract_hidden(decrypted)
            if hidden:
                self.key_2, self.aweme_id = hidden
                log.info(f"key_2={self.key_2} aweme_id={self.aweme_id}")
                return True

            log.warning("No se encontraron key_2/aweme_id")
            return False
        except Exception as e:
            log.error(f"search_video error: {e}")
            return False

    # ------------------------------------------------------------------
    def send_engagement(self, service: str = "hearts") -> bool:
        if not self.key_2 or not self.aweme_id:
            log.error("Sin key_2/aweme_id")
            return False
        endpoint = ENDPOINTS.get(service)
        if not endpoint:
            log.error(f"Servicio desconocido: {service}")
            return False
        try:
            r = self.session.post(
                BASE_URL + "/" + endpoint,
                headers=self._headers(),
                data={self.key_2: self.aweme_id},
                timeout=20,
            )
            ok = r.status_code == 200
            if ok:
                log.info(f"{service} enviado (200)")
            else:
                log.warning(f"{service} status={r.status_code}")
            return ok
        except Exception as e:
            log.error(f"send_engagement error: {e}")
            return False

    # ------------------------------------------------------------------
    def full_cycle(
        self,
        video_url: str,
        service: str = "hearts",
        count: int = 1,
        progress_cb=None,
    ) -> int:
        """
        Ciclo completo: init -> captcha -> search -> send * count.
        progress_cb(step, total, info) opcional para feedback en Discord.
        """
        def cb(step: int, total: int, info: str = ""):
            if progress_cb:
                try:
                    progress_cb(step, total, info)
                except Exception:
                    pass

        if not self.initialized:
            cb(0, count, "init")
            if not self.init():
                return 0

        if self.banned:
            return 0

        if not self.key_1:
            cb(0, count, "captcha")
            if not self.solve_captcha():
                return 0

        sent = 0
        for i in range(count):
            cb(i, count, f"search {i+1}/{count}")
            if not self.search_video(video_url, service):
                log.warning("Fallo search_video; abortando ciclo")
                break
            if self.send_engagement(service):
                sent += 1
                # contabilizar stats
                if service == "hearts":
                    STATS.likes_sent += 1
                elif service == "views":
                    STATS.views_sent += 1
                elif service == "shares":
                    STATS.shares_sent += 1
                elif service == "followers":
                    STATS.followers_sent += 1
                elif service == "favorites":
                    STATS.favorites_sent += 1
                elif service == "comment_hearts":
                    STATS.comment_hearts_sent += 1
            # Delay humano
            time.sleep(random.uniform(3.5, 6.5))
        return sent

# ---------------------------------------------------------------------------
# Session manager — reutiliza sesiones y rotación de proxy
# ---------------------------------------------------------------------------
class SessionManager:
    """
    Mantiene una sesión activa de Zefoy y la reutiliza entre comandos
    hasta que expire/ban. Rotación simple de proxies si se provee lista.
    """

    def __init__(self):
        self.session: Optional[ZefoySession] = None
        self.proxies: List[str] = []
        if PROXY_URL:
            self.proxies = [p.strip() for p in PROXY_URL.split(",") if p.strip()]
        self._proxy_idx = 0

    def _next_proxy(self) -> Optional[str]:
        if not self.proxies:
            return None
        p = self.proxies[self._proxy_idx % len(self.proxies)]
        self._proxy_idx += 1
        return p

    def get(self, force_new: bool = False) -> ZefoySession:
        if self.session and not force_new and self.session.initialized and not self.session.banned:
            return self.session
        self.session = ZefoySession(proxy=self._next_proxy())
        return self.session

    def invalidate(self):
        self.session = None

# ---------------------------------------------------------------------------
# Discord Bot
# ---------------------------------------------------------------------------
class ZefoyDiscordBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        # help_command=None: el cog define su propio !help
        super().__init__(command_prefix=PREFIX, intents=intents, help_command=None)
        self.sm = SessionManager()

    async def setup_hook(self):
        await self.add_cog(ZefoyCog(self))
        # Sync slash commands (opcional; en guild tarda 1h, mejor con copy_global_to)
        try:
            synced = await self.tree.sync()
            log.info(f"Slash commands sincronizados: {len(synced)}")
        except Exception as e:
            log.warning(f"No se pudieron sync slash commands: {e}")

    async def on_ready(self):
        log.info(f"Bot conectado como {self.user} (ID {self.user.id})")
        try:
            await self.change_presence(
                activity=discord.Game(name=f"{PREFIX}like <url> <count>")
            )
        except Exception:
            pass

    async def on_command_error(self, ctx: commands.Context, error):
        if isinstance(error, commands.CommandOnCooldown):
            await ctx.send(f"⏳ Cooldown: {error.retry_after:.1f}s")
        elif isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(f"⚠️ Faltan argumentos. Usa `{PREFIX}help`")
        else:
            log.exception(f"on_command_error: {error}")
            await ctx.send(f"❌ Error: `{error}`")

# ---------------------------------------------------------------------------
# Cog principal
# ---------------------------------------------------------------------------
class ZefoyCog(commands.Cog):
    def __init__(self, bot: ZefoyDiscordBot):
        self.bot = bot

    # ------------------------------------------------------------------
    async def _check_channel(self, ctx_or_inter) -> bool:
        ch = getattr(ctx_or_inter, "channel", None)
        if ALLOWED_CHANNELS and ch and ch.id not in ALLOWED_CHANNELS:
            msg = "⛔ Este canal no está autorizado."
            if isinstance(ctx_or_inter, discord.Interaction):
                await ctx_or_inter.response.send_message(msg, ephemeral=True)
            else:
                await ctx_or_inter.send(msg)
            return False
        return True

    # ------------------------------------------------------------------
    async def _run_service(
        self,
        ctx_or_inter,
        service: str,
        url: str,
        count: int,
        progress_msg: Optional[discord.Message] = None,
    ) -> Tuple[int, float]:
        """Ejecuta el ciclo en un executor y va actualizando el embed."""
        STATS.commands += 1
        start = time.time()

        # Comprobar si hay otro comando corriendo (locks por servicio)
        if getattr(self.bot, "_busy", False):
            text = "🚧 Ya hay una operación en curso. Espera."
            if isinstance(ctx_or_inter, discord.Interaction):
                await ctx_or_inter.response.send_message(text, ephemeral=True)
            else:
                await ctx_or_inter.send(text)
            return -1, 0.0
        self.bot._busy = True

        # El progreso se actualiza desde el hilo del executor → usamos loop.call_soon_threadsafe
        loop = asyncio.get_event_loop()
        last_edit = {"t": 0.0}

        def progress_cb(step: int, total: int, info: str):
            nonlocal progress_msg
            if not progress_msg:
                return
            now = time.time()
            if now - last_edit["t"] < 2.0:
                return
            last_edit["t"] = now
            embed = discord.Embed(
                title=f"{SERVICE_NAMES.get(service, service)}",
                description=f"Paso: **{info}**\nProgreso: `{step}/{total}`\nURL: <{url}>",
                color=discord.Color.purple(),
                timestamp=datetime.utcnow(),
            )
            fut = asyncio.run_coroutine_threadsafe(progress_msg.edit(embed=embed), loop)
            try:
                fut.result(timeout=3)
            except Exception:
                pass

        def _work():
            try:
                session = self.bot.sm.get()
                return session.full_cycle(url, service, count, progress_cb)
            except Exception as e:
                log.exception(f"ciclo error: {e}")
                STATS.last_error = str(e)
                return 0

        try:
            sent = await asyncio.wait_for(loop.run_in_executor(None, _work), timeout=CYCLE_TIMEOUT)
            return sent, time.time() - start
        except asyncio.TimeoutError:
            STATS.last_error = "timeout"
            return 0, time.time() - start
        except Exception as e:
            STATS.last_error = str(e)
            log.exception(f"_run_service error: {e}")
            return 0, time.time() - start
        finally:
            self.bot._busy = False

    # ------------------------------------------------------------------
    @commands.command(name="like")
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def like_cmd(self, ctx: commands.Context, url: str, count: int = 10):
        """!like <url> <cantidad>"""
        if not await self._check_channel(ctx):
            return
        if count > MAX_COUNT:
            await ctx.send(f"⚠️ Máximo {MAX_COUNT} por comando.")
            return
        await self._generic_cmd(ctx, "hearts", url, count)

    # ------------------------------------------------------------------
    @commands.command(name="views")
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def views_cmd(self, ctx: commands.Context, url: str, count: int = 5):
        if not await self._check_channel(ctx):
            return
        if count > MAX_COUNT:
            await ctx.send(f"⚠️ Máximo {MAX_COUNT}.")
            return
        await self._generic_cmd(ctx, "views", url, count)

    # ------------------------------------------------------------------
    @commands.command(name="shares")
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def shares_cmd(self, ctx: commands.Context, url: str, count: int = 5):
        if not await self._check_channel(ctx):
            return
        await self._generic_cmd(ctx, "shares", url, min(count, MAX_COUNT))

    # ------------------------------------------------------------------
    @commands.command(name="favorites")
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def favorites_cmd(self, ctx: commands.Context, url: str, count: int = 5):
        if not await self._check_channel(ctx):
            return
        await self._generic_cmd(ctx, "favorites", url, min(count, MAX_COUNT))

    # ------------------------------------------------------------------
    @commands.command(name="followers")
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def followers_cmd(self, ctx: commands.Context, url: str, count: int = 1):
        if not await self._check_channel(ctx):
            return
        await self._generic_cmd(ctx, "followers", url, min(count, MAX_COUNT))

    # ------------------------------------------------------------------
    @commands.command(name="commenthearts", aliases=["chearts"])
    @commands.cooldown(1, CMD_COOLDOWN, commands.BucketType.channel)
    async def chearts_cmd(self, ctx: commands.Context, url: str, count: int = 5):
        if not await self._check_channel(ctx):
            return
        await self._generic_cmd(ctx, "comment_hearts", url, min(count, MAX_COUNT))

    # ------------------------------------------------------------------
    async def _generic_cmd(self, ctx: commands.Context, service: str, url: str, count: int):
        # Validación básica de URL
        if "tiktok.com" not in url:
            await ctx.send("❌ URL de TikTok inválida.")
            return

        name = SERVICE_NAMES.get(service, service)
        embed = discord.Embed(
            title=f"⏳ {name}",
            description=f"Iniciando...\nURL: <{url}>\nCantidad: `{count}`",
            color=discord.Color.dark_purple(),
            timestamp=datetime.utcnow(),
        )
        progress_msg = await ctx.send(embed=embed)

        sent, dur = await self._run_service(ctx, service, url, count, progress_msg)
        if sent < 0:
            return

        # Editar el mensaje final
        if sent > 0:
            result = discord.Embed(
                title=f"✅ {name} completado",
                description=(
                    f"Envíos aceptados: **{sent}** / {count}\n"
                    f"URL: <{url}>\n"
                    f"Duración: `{dur:.1f}s`"
                ),
                color=discord.Color.green(),
                timestamp=datetime.utcnow(),
            )
        else:
            result = discord.Embed(
                title=f"❌ {name} falló",
                description=(
                    "No se pudo completar ningún envío.\n"
                    "Zefoy puede estar caído, el captcha falló o la IP está baneada.\n"
                    f"Último error: `{STATS.last_error or 'desconocido'}`"
                ),
                color=discord.Color.red(),
                timestamp=datetime.utcnow(),
            )
        try:
            await progress_msg.edit(embed=result)
        except Exception:
            await ctx.send(embed=result)

    # ------------------------------------------------------------------
    @commands.command(name="services")
    async def services_cmd(self, ctx: commands.Context):
        """!services — Muestra qué servicios están online en Zefoy."""
        loop = asyncio.get_event_loop()
        def _fetch():
            s = self.bot.sm.get(force_new=True)
            if not s.init():
                return None
            return s.services_online
        try:
            online = await loop.run_in_executor(None, _fetch)
        except Exception as e:
            await ctx.send(f"❌ Error consultando servicios: {e}")
            return
        if not online:
            await ctx.send("❌ No se pudo consultar Zefoy (posible ban o caída).")
            return
        lines = []
        for svc, ok in online.items():
            lines.append(f"{'🟢' if ok else '🔴'} {SERVICE_NAMES.get(svc, svc)}")
        embed = discord.Embed(
            title="Servicios Zefoy",
            description="\n".join(lines),
            color=discord.Color.blurple(),
            timestamp=datetime.utcnow(),
        )
        await ctx.send(embed=embed)

    # ------------------------------------------------------------------
    @commands.command(name="status")
    async def status_cmd(self, ctx: commands.Context):
        """!status — Estado del bot y estadísticas."""
        d = STATS.as_dict()
        embed = discord.Embed(
            title="📊 Estado del bot",
            color=discord.Color.blurple(),
            timestamp=datetime.utcnow(),
        )
        embed.add_field(name="Uptime", value=d["uptime"], inline=True)
        embed.add_field(name="Comandos", value=d["commands"], inline=True)
        embed.add_field(name="Bans detectados", value=d["bans"], inline=True)
        embed.add_field(name="Likes", value=d["likes"], inline=True)
        embed.add_field(name="Views", value=d["views"], inline=True)
        embed.add_field(name="Shares", value=d["shares"], inline=True)
        embed.add_field(name="Followers", value=d["followers"], inline=True)
        embed.add_field(name="Favorites", value=d["favorites"], inline=True)
        embed.add_field(name="Comment Hearts", value=d["comment_hearts"], inline=True)
        embed.add_field(name="Captcha OK", value=d["captcha_ok"], inline=True)
        embed.add_field(name="Captcha FAIL", value=d["captcha_fail"], inline=True)
        if d["last_error"]:
            embed.add_field(name="Último error", value=f"`{d['last_error'][:100]}`", inline=False)
        await ctx.send(embed=embed)

    # ------------------------------------------------------------------
    @commands.command(name="reset")
    async def reset_cmd(self, ctx: commands.Context):
        """!reset — Fuerza una nueva sesión de Zefoy."""
        self.bot.sm.invalidate()
        await ctx.send("♻️ Sesión de Zefoy invalidada. Se creará una nueva en el próximo comando.")

    # ------------------------------------------------------------------
    @commands.command(name="help")
    async def help_cmd(self, ctx: commands.Context):
        embed = discord.Embed(
            title="Zefoy TikTok Engagement Bot",
            description="Comandos disponibles:",
            color=discord.Color.purple(),
        )
        cmds = [
            ("!like <url> <n>", "Hearts (Likes) — default 10"),
            ("!views <url> <n>", "Views — default 5"),
            ("!shares <url> <n>", "Shares — default 5"),
            ("!favorites <url> <n>", "Favorites — default 5"),
            ("!followers <url> <n>", "Followers — default 1"),
            ("!commenthearts <url> <n>", "Comment Hearts — default 5"),
            ("!services", "Lista de servicios online en Zefoy"),
            ("!status", "Estadísticas del bot"),
            ("!reset", "Invalida la sesión actual de Zefoy"),
            ("!help", "Este menú"),
        ]
        for name, val in cmds:
            embed.add_field(name=name, value=val, inline=False)
        embed.set_footer(text=f"Máximo {MAX_COUNT} por comando · cooldown {CMD_COOLDOWN}s")
        await ctx.send(embed=embed)

# ---------------------------------------------------------------------------
# Slash commands (app_commands)
# ---------------------------------------------------------------------------
@discord.app_commands.command(name="like", description="Dar likes a un video de TikTok vía Zefoy")
@app_commands.describe(url="URL del video de TikTok", count="Cantidad de likes (máx 100)")
async def slash_like(interaction: discord.Interaction, url: str, count: int = 10):
    await interaction.response.send_message("⏳ Procesando...", ephemeral=True)
    cog: ZefoyCog = interaction.client.get_cog("ZefoyCog")
    if not cog:
        await interaction.followup.send("❌ Cog no cargado")
        return
    count = max(1, min(count, MAX_COUNT))
    sent, dur = await cog._run_service(interaction, "hearts", url, count)
    if sent > 0:
        await interaction.followup.send(f"✅ Enviados {sent}/{count} likes en {dur:.1f}s")
    else:
        await interaction.followup.send(f"❌ Falló. Error: `{STATS.last_error or 'desconocido'}`")


@discord.app_commands.command(name="status", description="Estado del bot y estadísticas")
async def slash_status(interaction: discord.Interaction):
    d = STATS.as_dict()
    embed = discord.Embed(title="📊 Estado", color=discord.Color.blurple())
    embed.add_field(name="Uptime", value=d["uptime"], inline=True)
    embed.add_field(name="Comandos", value=d["commands"], inline=True)
    embed.add_field(name="Likes", value=d["likes"], inline=True)
    embed.add_field(name="Views", value=d["views"], inline=True)
    embed.add_field(name="Captcha OK/FAIL", value=f"{d['captcha_ok']}/{d['captcha_fail']}", inline=True)
    embed.add_field(name="Bans", value=d["bans"], inline=True)
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def main():
    # Validación de entorno
    if not DISCORD_TOKEN or DISCORD_TOKEN == "TU_TOKEN_AQUI":
        log.error("Falta DISCORD_TOKEN en variables de entorno")
        sys.exit(1)

    log.info(f"Starting bot (PORT={PORT}, MAX_COUNT={MAX_COUNT}, COOLDOWN={CMD_COOLDOWN}s)")
    if PROXY_URL:
        log.info(f"Proxy configurado: {PROXY_URL[:40]}...")

    # Health server para Railway
    start_health_server()

    # Comprobar dependencias críticas
    log.info(f"Tesseract: {'OK' if HAS_TESSERACT else 'NO'}")
    log.info(f"EasyOCR: {'OK' if HAS_EASYOCR else 'NO'}")
    log.info(f"Servidor OCR externo: {'OK' if EXTERNAL_OCR_URL else 'NO'}")

    # Crear bot y registrar slash commands
    bot = ZefoyDiscordBot()
    bot.tree.add_command(slash_like)
    bot.tree.add_command(slash_status)

    try:
        bot.run(DISCORD_TOKEN, log_handler=None)  # usamos nuestro logger
    except KeyboardInterrupt:
        log.info("Bot detenido por teclado")
    except Exception as e:
        log.exception(f"Error fatal del bot: {e}")
        print(traceback.format_exc(), flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
