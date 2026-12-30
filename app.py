import asyncio
import fractions
import hashlib
import hmac
import json
import logging
import os
import random
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import av
import httpx
import numpy as np
from av import AudioFrame
from aiortc import (
    MediaStreamTrack,
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("whatsapp-auto-pickup")

VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "my-secret-token")
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
APP_SECRET = os.getenv("APP_SECRET", "")
GRAPH_URL = os.getenv("GRAPH_URL", "https://graph.facebook.com/v24.0").rstrip("/")
STUN_URL = os.getenv("STUN_URL", "stun:stun.l.google.com:19302")
TURN_URL = os.getenv("TURN_URL", "")
TURN_USERNAME = os.getenv("TURN_USERNAME", "")
TURN_CREDENTIAL = os.getenv("TURN_CREDENTIAL", "")
AUDIO_URL = os.getenv("AUDIO_URL", "").strip()
AUDIO_FILE = os.getenv("AUDIO_FILE", "song.mp3").strip()
audio_volume = max(0.0, min(2.0, float(os.getenv("AUDIO_VOLUME", "0.1"))))
WAKE_WORDS = [
    w.strip().lower()
    for w in os.getenv("WAKE_WORDS", "call karna").split(",")
    if w.strip()
]
STOP_WORDS = [
    w.strip().lower()
    for w in os.getenv("STOP_WORDS", "stop,ruk,band kar,cancel").split(",")
    if w.strip()
]
MAX_CALL_RETRIES = int(os.getenv("MAX_CALL_RETRIES", "10"))
CALL_RETRY_DELAY = float(os.getenv("CALL_RETRY_DELAY", "2.0"))
BOT_ENABLED = os.getenv("BOT_ENABLED", "true").strip().lower() in ("1", "true", "yes")
CHATBOT_ENABLED = os.getenv("CHATBOT_ENABLED", "true").strip().lower() in ("1", "true", "yes")
AUTO_SCHEDULE_ENABLED = os.getenv("AUTO_SCHEDULE_ENABLED", "true").strip().lower() in ("1", "true", "yes")
AUTO_DAILY_CALLS = int(os.getenv("AUTO_DAILY_CALLS", "3"))
AUTO_DAILY_MSGS = int(os.getenv("AUTO_DAILY_MSGS", "6"))
MEMORY_FILE = os.getenv("MEMORY_FILE", "bot_memory.json").strip()
IST = timezone(timedelta(hours=5, minutes=30))
TYPING_DELAY_ENABLED = os.getenv("TYPING_DELAY_ENABLED", "true").strip().lower() in ("1", "true", "yes")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini").strip()
AI_SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    (
        "You are a warm, natural, friendly person texting on WhatsApp in casual Hinglish. "
        "Always answer the exact question or message asked directly and naturally in 1-2 short sentences. "
        "NEVER use pet names like 'jaan', 'babu', 'baby', 'sweetheart', or 'darling'. "
        "Sound like a real human friend/partner, never robotic."
    ),
)

GREETING_REPLIES = [
    "Hey! Main badhiya hu, tum batao kaise ho?",
    "Hii! Sab theek chal raha hai, tum sunao?",
    "Hello! Aaj ka din kaisa raha tumhara?",
]

ACTIVITY_REPLIES = [
    "Bas free baithi thi, phone chala rahi thi. Tum batao kya chal raha hai?",
    "Abhi just thoda relax kar rahi hu, tum free ho kya?",
    "Kuch khas nahi, bas chai pi rahi hu. Tum kahan ho abhi?",
]

MEET_REPLIES = [
    "Haan chal milte hain, batao kab aur kahan free ho?",
    "Done, coffee peene chalte hain. Tum time batao apna!",
    "Bilkul, iss week milte hain pakka. Kab free ho tum?",
]

FOOD_REPLIES = [
    "Haan maine toh kha liya, tumne khaya?",
    "Abhi nahi khaya, thodi der me khaungi. Tumne dinner kar liya?",
]

GENERAL_REPLIES = [
    "Haan batao, kya hua? Sab theek hai na?",
    "Accha aisa kya, poori baat batao na!",
    "Sahi hai! Waise tumhara aaj ka plan kya hai?",
    "Hmm samajh gayi, aur batao kya naya chal raha hai?",
    "Accha, aur phir aage kya hua?",
    "Haan bilkul, jab free ho tab baat karte hain aaram se.",
]

last_chatbot_reply: dict[str, str] = {}
chat_histories: dict[str, list[dict[str, str]]] = {}
chat_logs: dict[str, list[dict[str, str]]] = {}
recent_calls: list[dict[str, str]] = []
stats = {
    "calls_inbound": 0,
    "calls_outbound": 0,
    "calls_rejected": 0,
    "messages_in": 0,
    "messages_out": 0,
    "last_error": "",
}
daily_auto_state: dict[str, object] = {
    "date": "",
    "calls_done": 0,
    "msgs_done": 0,
    "next_call_ts": 0.0,
    "next_msg_ts": 0.0,
}


def save_memory() -> None:
    if not MEMORY_FILE:
        return
    try:
        payload = {
            "chat_histories": chat_histories,
            "chat_logs": chat_logs,
            "last_chatbot_reply": last_chatbot_reply,
            "recent_calls": recent_calls,
            "stats": stats,
            "daily_auto_state": daily_auto_state,
        }
        with open(MEMORY_FILE, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except Exception as exc:
        logger.warning("Failed to save memory to %s: %s", MEMORY_FILE, exc)


def load_memory() -> None:
    if not MEMORY_FILE or not os.path.exists(MEMORY_FILE):
        return
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if not isinstance(payload, dict):
            return
        if isinstance(payload.get("chat_histories"), dict):
            chat_histories.update(payload["chat_histories"])
        if isinstance(payload.get("chat_logs"), dict):
            chat_logs.update(payload["chat_logs"])
        if isinstance(payload.get("last_chatbot_reply"), dict):
            last_chatbot_reply.update(payload["last_chatbot_reply"])
        if isinstance(payload.get("recent_calls"), list):
            recent_calls[:] = payload["recent_calls"][:25]
        if isinstance(payload.get("stats"), dict):
            for k in stats:
                if k in payload["stats"]:
                    stats[k] = payload["stats"][k]
        if isinstance(payload.get("daily_auto_state"), dict):
            daily_auto_state.update(payload["daily_auto_state"])
        logger.info("Loaded memory from %s (%d contacts)", MEMORY_FILE, len(chat_histories))
    except Exception as exc:
        logger.warning("Failed to load memory from %s: %s", MEMORY_FILE, exc)


def log_chat_message(number: str, direction: str, text: str) -> None:
    if not number:
        return
    entries = chat_logs.setdefault(number, [])
    entries.append(
        {
            "direction": direction,
            "text": text,
            "time": time.strftime("%H:%M:%S"),
        }
    )
    if len(entries) > 50:
        entries[:] = entries[-50:]
    save_memory()


def log_call_event(number: str, direction: str, status: str, call_id: str = "") -> None:
    recent_calls.insert(
        0,
        {
            "time": time.strftime("%H:%M:%S"),
            "number": number,
            "direction": direction,
            "status": status,
            "call_id": call_id,
        },
    )
    if len(recent_calls) > 25:
        del recent_calls[25:]
    save_memory()

ALLOW_ALL_NUMBERS = os.getenv("ALLOW_ALL_NUMBERS", "").strip().lower() in ("1", "true", "yes")
RAW_ALLOWED = os.getenv("ALLOWED_NUMBERS", "")
ALLOW_WILDCARD = "*" in RAW_ALLOWED

# Comma-separated digits with country code, e.g. "919811111111,919822222222" (or "*" for all)
ALLOWED_NUMBERS = {
    "".join(ch for ch in n if ch.isdigit())
    for n in RAW_ALLOWED.split(",")
    if n.strip() and "*" not in n
}


def is_caller_allowed(caller: str) -> bool:
    if ALLOW_ALL_NUMBERS or ALLOW_WILDCARD:
        return True
    if not caller:
        return False
    if caller in ALLOWED_NUMBERS:
        return True
    # Allow 10+ digit local number match (e.g. "8239900206" matches "918239900206")
    return any(len(n) >= 10 and caller.endswith(n) for n in ALLOWED_NUMBERS)

# Keep active RTCPeerConnection instances alive so GC doesn't close them
active_calls: dict[str, RTCPeerConnection] = {}
pending_outbound_calls: dict[str, str] = {}
outbound_loop_targets: dict[str, str] = {}
outbound_retry_counts: dict[str, int] = {}
outbound_call_meta: dict[str, tuple[str, str, float, bool]] = {}
http_client: httpx.AsyncClient | None = None


def build_rtc_configuration() -> RTCConfiguration:
    ice_servers: list[RTCIceServer] = []
    if STUN_URL:
        ice_servers.append(RTCIceServer(urls=[STUN_URL]))
    if TURN_URL:
        ice_servers.append(
            RTCIceServer(
                urls=[TURN_URL],
                username=TURN_USERNAME or None,
                credential=TURN_CREDENTIAL or None,
            )
        )
    return RTCConfiguration(iceServers=ice_servers)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global http_client
    load_memory()
    http_client = httpx.AsyncClient(timeout=15)
    if not APP_SECRET:
        logger.warning("APP_SECRET is not set; POST /webhook signatures will not be verified")
    if not WHATSAPP_TOKEN:
        logger.warning("WHATSAPP_TOKEN is not set; Meta Call API requests will fail")
    scheduler_task = asyncio.create_task(daily_scheduler_loop())
    try:
        yield
    finally:
        scheduler_task.cancel()
        save_memory()
        for call_id, pc in list(active_calls.items()):
            active_calls.pop(call_id, None)
            try:
                await pc.close()
            except Exception as exc:
                logger.warning("Error closing peer connection %s on shutdown: %s", call_id, exc)
        if http_client is not None:
            await http_client.aclose()
            http_client = None


app = FastAPI(title="WhatsApp Auto-Pickup", lifespan=lifespan)


class SilenceTrack(MediaStreamTrack):
    """Sends silent 48kHz Opus frames so WhatsApp keeps the call connected."""

    kind = "audio"

    def __init__(self) -> None:
        super().__init__()
        self._sample_rate = 48000
        self._samples = 960  # 20ms frame at 48kHz
        self._pts = 0
        self._start = time.time()

    async def recv(self) -> AudioFrame:
        target = self._start + (self._pts / self._sample_rate)
        delay = target - time.time()
        if delay > 0:
            await asyncio.sleep(delay)

        frame = AudioFrame.from_ndarray(
            np.zeros((1, self._samples), dtype=np.int16),
            format="s16",
            layout="mono",
        )
        frame.sample_rate = self._sample_rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._sample_rate)
        self._pts += self._samples
        return frame


class AudioFileTrack(MediaStreamTrack):
    """Loops an audio file or URL as 48kHz mono s16 frames for WebRTC."""

    kind = "audio"

    def __init__(self, source: str) -> None:
        super().__init__()
        self._source = source
        self._sample_rate = 48000
        self._samples = 960  # 20ms frame at 48kHz
        self._pts = 0
        self._start = time.time()
        self._container = None
        self._packet_iter = None
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=self._sample_rate)
        self._fifo = av.AudioFifo()
        self._open_source()

    def _open_source(self) -> None:
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
        self._container = av.open(self._source)
        audio_stream = next((s for s in self._container.streams if s.type == "audio"), None)
        if audio_stream is None:
            raise ValueError(f"No audio stream found in {self._source}")
        self._packet_iter = self._container.demux(audio_stream)

    def _next_audio_frame(self) -> AudioFrame:
        while self._fifo.samples < self._samples:
            try:
                packet = next(self._packet_iter)
                for decoded in packet.decode():
                    for resampled in self._resampler.resample(decoded):
                        resampled.pts = None
                        self._fifo.write(resampled)
            except StopIteration:
                # Loop from the beginning when the track ends
                self._open_source()
                break

        frame = self._fifo.read(self._samples)
        if frame is None:
            frame = AudioFrame.from_ndarray(
                np.zeros((1, self._samples), dtype=np.int16),
                format="s16",
                layout="mono",
            )
        return frame

    async def recv(self) -> AudioFrame:
        target = self._start + (self._pts / self._sample_rate)
        delay = target - time.time()
        if delay > 0:
            await asyncio.sleep(delay)

        try:
            frame = self._next_audio_frame()
        except Exception as exc:
            logger.warning("Audio decode error (%s); sending silence frame", exc)
            frame = AudioFrame.from_ndarray(
                np.zeros((1, self._samples), dtype=np.int16),
                format="s16",
                layout="mono",
            )

        if audio_volume != 1.0:
            arr = frame.to_ndarray()
            scaled = np.clip(arr.astype(np.float32) * audio_volume, -32768, 32767).astype(np.int16)
            frame = AudioFrame.from_ndarray(scaled, format="s16", layout="mono")

        frame.sample_rate = self._sample_rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._sample_rate)
        self._pts += self._samples
        return frame

    def stop(self) -> None:
        super().stop()
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
            self._container = None


def create_audio_track() -> MediaStreamTrack:
    source = AUDIO_URL or (AUDIO_FILE if AUDIO_FILE and os.path.exists(AUDIO_FILE) else "")
    if source:
        try:
            logger.info("Using AudioFileTrack source=%s", source)
            return AudioFileTrack(source)
        except Exception as exc:
            logger.warning("Failed to open audio source %s (%s); falling back to silence", source, exc)
    return SilenceTrack()


def verify_signature(body: bytes, signature_header: str | None) -> bool:
    if not APP_SECRET:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(APP_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature_header.split("=", 1)[1]
    return hmac.compare_digest(expected, provided)


async def meta_api_post(phone_id: str, endpoint: str, payload: dict) -> tuple[bool, dict]:
    if not WHATSAPP_TOKEN:
        logger.error("WHATSAPP_TOKEN is not set; skipping %s", endpoint)
        return False, {}

    url = f"{GRAPH_URL}/{phone_id}/{endpoint}"
    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    body = {"messaging_product": "whatsapp", **payload}

    try:
        if http_client is not None:
            resp = await http_client.post(url, headers=headers, json=body)
        else:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(url, headers=headers, json=body)
        logger.info(
            "Meta %s action=%s status=%s body=%s",
            endpoint,
            payload.get("action") or payload.get("type"),
            resp.status_code,
            resp.text,
        )
        try:
            data = resp.json()
        except Exception:
            data = {}
        ok = 200 <= resp.status_code < 300
        if ok:
            stats["last_error"] = ""
        else:
            stats["last_error"] = f"Meta {endpoint} {resp.status_code}: {resp.text[:200]}"
        return ok, data
    except httpx.HTTPError as exc:
        logger.error("Meta %s request failed: %s", endpoint, exc)
        stats["last_error"] = f"Meta {endpoint} error: {exc}"
        return False, {}


async def meta_call_action(phone_id: str, payload: dict) -> bool:
    ok, _ = await meta_api_post(phone_id, "calls", payload)
    return ok


def pick_girlfriend_reply(text_body: str, sender: str = "") -> str:
    lower = text_body.strip().lower()
    if any(k in lower for k in ("hi", "hii", "hello", "hey", "hlo", "kaise ho")):
        pool = GREETING_REPLIES
    elif any(k in lower for k in ("kya kar", "kahan ho", "wyd", "free ho", "busy")):
        pool = ACTIVITY_REPLIES
    elif any(k in lower for k in ("mil", "meet", "coffee", "chai", "plan")):
        pool = MEET_REPLIES
    elif any(k in lower for k in ("khana", "dinner", "lunch", "khaya")):
        pool = FOOD_REPLIES
    else:
        pool = GENERAL_REPLIES

    prev = last_chatbot_reply.get(sender)
    choices = [r for r in pool if r != prev] or pool
    reply = random.choice(choices)
    if sender:
        last_chatbot_reply[sender] = reply
    return reply


def compute_typing_delay(reply_text: str) -> float:
    if not TYPING_DELAY_ENABLED:
        return 0.0
    # Simulate reading (~1.0-1.6s) + natural typing speed (~13 chars/sec), capped at 5.5s
    read_pause = random.uniform(1.0, 1.6)
    type_time = len(reply_text) / random.uniform(11.0, 15.0)
    return min(5.5, round(read_pause + type_time, 2))


async def mark_message_read(phone_id: str, message_id: str) -> None:
    if not message_id:
        return
    await meta_api_post(
        phone_id,
        "messages",
        {"status": "read", "message_id": message_id},
    )


async def generate_ai_reply(text_body: str, sender: str) -> str:
    history = chat_histories.setdefault(sender, [])
    history.append({"role": "user", "content": text_body})
    if len(history) > 12:
        history[:] = history[-12:]

    reply: str | None = None
    client = http_client

    async def _post(url: str, headers: dict, payload: dict) -> dict | None:
        try:
            if client is not None:
                resp = await client.post(url, headers=headers, json=payload)
            else:
                async with httpx.AsyncClient(timeout=15) as tmp:
                    resp = await tmp.post(url, headers=headers, json=payload)
            if 200 <= resp.status_code < 300:
                return resp.json()
            logger.warning("AI API error status=%s body=%s", resp.status_code, resp.text[:300])
        except Exception as exc:
            logger.warning("AI API request failed: %s", exc)
        return None

    if GEMINI_API_KEY:
        contents = [
            {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in history
        ]
        data = await _post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}",
            {"Content-Type": "application/json"},
            {
                "system_instruction": {"parts": [{"text": AI_SYSTEM_PROMPT}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.9, "maxOutputTokens": 120},
            },
        )
        if data:
            candidates = data.get("candidates") or []
            if candidates:
                parts = candidates[0].get("content", {}).get("parts") or []
                if parts and parts[0].get("text"):
                    reply = parts[0]["text"].strip()

    elif OPENAI_API_KEY:
        messages = [{"role": "system", "content": AI_SYSTEM_PROMPT}, *history]
        data = await _post(
            f"{OPENAI_BASE_URL}/chat/completions",
            {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
            {"model": AI_MODEL, "messages": messages, "temperature": 0.9, "max_tokens": 120},
        )
        if data:
            choices = data.get("choices") or []
            if choices:
                content = choices[0].get("message", {}).get("content")
                if content:
                    reply = content.strip()

    if not reply:
        reply = pick_girlfriend_reply(text_body, sender)

    history.append({"role": "assistant", "content": reply})
    if len(history) > 12:
        history[:] = history[-12:]
    return reply


async def send_human_reply(
    phone_id: str,
    to_number: str,
    user_text: str,
    message_id: str = "",
) -> None:
    try:
        if message_id:
            await mark_message_read(phone_id, message_id)
        reply_text = await generate_ai_reply(user_text, to_number)
        delay = compute_typing_delay(reply_text)
        if delay > 0:
            await asyncio.sleep(delay)
        await send_text_message(phone_id, to_number, reply_text)
    except Exception as exc:
        logger.exception("Error in send_human_reply to %s: %s", to_number, exc)
        stats["last_error"] = f"Reply error: {exc}"


async def send_text_message(phone_id: str, to_number: str, body_text: str) -> bool:
    ok, _ = await meta_api_post(
        phone_id,
        "messages",
        {
            "recipient_type": "individual",
            "to": to_number,
            "type": "text",
            "text": {"body": body_text},
        },
    )
    if ok:
        stats["messages_out"] += 1
        log_chat_message(to_number, "out", body_text)
    return ok


def apply_volume_command(text_body: str) -> int | None:
    """Parse chat volume commands and update global audio_volume (returns % or None)."""
    global audio_volume
    cleaned = text_body.strip().lower().rstrip("%")
    if cleaned == "mute":
        audio_volume = 0.0
        return 0
    if cleaned == "unmute":
        audio_volume = 1.0
        return 100
    if cleaned in ("vol up", "volume up", "sound up", "loud", "louder"):
        audio_volume = min(2.0, round(audio_volume + 0.2, 2))
        return round(audio_volume * 100)
    if cleaned in ("vol down", "volume down", "sound down", "low", "quieter"):
        audio_volume = max(0.0, round(audio_volume - 0.2, 2))
        return round(audio_volume * 100)

    for prefix in ("volume ", "vol ", "sound ", "awaz "):
        if cleaned.startswith(prefix):
            val_str = cleaned[len(prefix) :].strip()
            if val_str.isdigit():
                pct = max(0, min(200, int(val_str)))
                audio_volume = pct / 100.0
                return pct
    return None


async def send_call_permission_request(phone_id: str, to_number: str) -> bool:
    ok, _ = await meta_api_post(
        phone_id,
        "messages",
        {
            "recipient_type": "individual",
            "to": to_number,
            "type": "interactive",
            "interactive": {
                "type": "call_permission_request",
                "action": {"name": "call_permission_request"},
                "body": {"text": "Tap Allow so I can call you when you send your wake word."},
            },
        },
    )
    return ok


async def initiate_outbound_call(phone_id: str, to_number: str) -> None:
    pc = RTCPeerConnection(configuration=build_rtc_configuration())
    call_id: str | None = None

    @pc.on("connectionstatechange")
    async def on_state() -> None:
        logger.info("Outbound call %s WebRTC state=%s", call_id, pc.connectionState)
        if call_id and pc.connectionState in ("failed", "closed"):
            await cleanup_call(call_id)

    try:
        pc.addTrack(create_audio_track())
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        ok, data = await meta_api_post(
            phone_id,
            "calls",
            {
                "to": to_number,
                "action": "connect",
                "session": {"sdp_type": "offer", "sdp": pc.localDescription.sdp},
            },
        )
        if not ok:
            logger.warning("Outbound call to %s failed; requesting call permission", to_number)
            await pc.close()
            pending_outbound_calls[to_number] = phone_id
            await send_call_permission_request(phone_id, to_number)
            return

        calls = data.get("calls") or []
        extracted_id = None
        if calls and isinstance(calls[0], dict):
            extracted_id = calls[0].get("id")
        elif isinstance(data.get("id"), str):
            extracted_id = data["id"]

        if extracted_id:
            call_id = extracted_id
            active_calls[call_id] = pc
            outbound_call_meta[call_id] = (to_number, phone_id, time.time(), False)
            stats["calls_outbound"] += 1
            log_call_event(to_number, "outbound", "initiated", call_id)
            logger.info("Outbound call %s initiated to %s", call_id, to_number)
        else:
            logger.warning("Outbound call succeeded without call_id: %s", data)
            await pc.close()
    except Exception as exc:
        logger.exception("Error initiating outbound call to %s: %s", to_number, exc)
        if call_id:
            await cleanup_call(call_id)
        else:
            await pc.close()


async def retry_outbound_call(phone_id: str, to_number: str) -> None:
    await asyncio.sleep(CALL_RETRY_DELAY)
    if to_number not in outbound_loop_targets:
        return
    logger.info("Retrying outbound call to %s (attempt %s)", to_number, outbound_retry_counts.get(to_number, 1))
    await initiate_outbound_call(phone_id, to_number)


async def handle_outbound_answer(call_id: str, sdp_answer: str) -> None:
    # Note: Meta sends sdp_type=answer while the call is still ringing,
    # so do NOT mark the call as answered or stop the retry loop here.
    pc = active_calls.get(call_id)
    if pc is None:
        logger.warning("No active outbound peer connection for call %s", call_id)
        return
    try:
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp_answer, type="answer"))
        logger.info("Set remote SDP answer for outbound call %s", call_id)
    except Exception as exc:
        logger.exception("Failed to set remote SDP answer for %s: %s", call_id, exc)
        await cleanup_call(call_id)


async def cleanup_call(call_id: str) -> None:
    pc = active_calls.pop(call_id, None)
    if pc is not None:
        try:
            await pc.close()
        except Exception as exc:
            logger.warning("Error closing peer connection %s: %s", call_id, exc)


async def handle_accept(call_id: str, phone_id: str, sdp_offer: str) -> None:
    if not sdp_offer:
        logger.error("Missing SDP offer for call %s; rejecting", call_id)
        await meta_call_action(phone_id, {"call_id": call_id, "action": "reject"})
        return

    pc = RTCPeerConnection(configuration=build_rtc_configuration())
    active_calls[call_id] = pc

    @pc.on("connectionstatechange")
    async def on_state() -> None:
        logger.info("Call %s WebRTC state=%s", call_id, pc.connectionState)
        if pc.connectionState in ("failed", "closed"):
            await cleanup_call(call_id)

    try:
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp_offer, type="offer"))
        # Add audio track BEFORE generating the SDP answer
        pc.addTrack(create_audio_track())

        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        sdp_answer = pc.localDescription.sdp

        if active_calls.get(call_id) is not pc:
            logger.info("Call %s terminated before pre_accept; aborting", call_id)
            await pc.close()
            return

        # Meta requires the exact same SDP answer in both pre_accept and accept
        pre_ok = await meta_call_action(
            phone_id,
            {
                "call_id": call_id,
                "action": "pre_accept",
                "session": {"sdp_type": "answer", "sdp": sdp_answer},
            },
        )
        if not pre_ok:
            logger.error("pre_accept failed for call %s; cleaning up", call_id)
            await cleanup_call(call_id)
            return

        await asyncio.sleep(0.3)

        if active_calls.get(call_id) is not pc:
            logger.info("Call %s terminated before accept; aborting", call_id)
            await pc.close()
            return

        accept_ok = await meta_call_action(
            phone_id,
            {
                "call_id": call_id,
                "action": "accept",
                "session": {"sdp_type": "answer", "sdp": sdp_answer},
            },
        )
        if not accept_ok:
            logger.error("accept failed for call %s; cleaning up", call_id)
            await cleanup_call(call_id)
    except Exception as exc:
        logger.exception("Error handling call %s: %s", call_id, exc)
        await cleanup_call(call_id)


ADMIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>WhatsApp Operations Console</title>
  <style>
    :root {
      --bg: #f3f5f7;
      --card: #ffffff;
      --border: #d8dee4;
      --text: #1f2328;
      --muted: #656d76;
      --brand: #075e54;
      --brand-hover: #064e46;
      --danger: #cf222e;
      --danger-hover: #a40e26;
      --in-bubble: #ffffff;
      --out-bubble: #dcf8c6;
      --chat-bg: #efeae2;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.4;
    }
    header {
      background: var(--brand);
      color: #fff;
      padding: 14px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid #054740;
    }
    header h1 { margin: 0; font-size: 18px; font-weight: 600; }
    .badge {
      background: rgba(255,255,255,0.16);
      padding: 4px 10px;
      border-radius: 4px;
      font-size: 12px;
      font-weight: 600;
    }
    main { max-width: 1180px; margin: 18px auto; padding: 0 16px; }
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 14px;
    }
    .stat-label { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }
    .stat-val { font-size: 26px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }
    .layout {
      display: grid;
      grid-template-columns: 360px 1fr;
      gap: 16px;
      align-items: start;
    }
    @media (max-width: 860px) { .layout { grid-template-columns: 1fr; } }
    h2 { margin: 0 0 12px; font-size: 15px; font-weight: 600; border-bottom: 1px solid var(--border); padding-bottom: 8px; }
    label { display: block; font-size: 12px; color: var(--muted); margin-bottom: 4px; font-weight: 600; }
    input[type="text"] {
      width: 100%;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 14px;
      margin-bottom: 10px;
    }
    .btn-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
    button {
      border: 1px solid var(--border);
      background: #f6f8fa;
      color: var(--text);
      padding: 7px 12px;
      border-radius: 4px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { background: #eaeef2; }
    button.primary { background: var(--brand); color: #fff; border-color: var(--brand); }
    button.primary:hover { background: var(--brand-hover); }
    button.danger { background: var(--danger); color: #fff; border-color: var(--danger); }
    button.danger:hover { background: var(--danger-hover); }
    .contact-list { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
    .contact-pill {
      padding: 4px 9px;
      border: 1px solid var(--border);
      border-radius: 4px;
      font-size: 12px;
      cursor: pointer;
      background: #f6f8fa;
    }
    .contact-pill.active { background: var(--brand); color: #fff; border-color: var(--brand); }
    .chat-box {
      background: var(--chat-bg);
      border: 1px solid var(--border);
      border-radius: 6px;
      height: 360px;
      overflow-y: auto;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
      margin-bottom: 10px;
    }
    .msg {
      max-width: 78%;
      padding: 7px 10px;
      border-radius: 6px;
      font-size: 13px;
      box-shadow: 0 1px 1px rgba(0,0,0,0.08);
    }
    .msg.in { align-self: flex-start; background: var(--in-bubble); }
    .msg.out { align-self: flex-end; background: var(--out-bubble); }
    .msg-time { font-size: 10px; color: var(--muted); margin-top: 3px; text-align: right; }
    .send-row { display: flex; gap: 8px; }
    .send-row input { margin-bottom: 0; flex: 1; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-weight: 600; }
    .status-note { font-size: 12px; color: var(--muted); min-height: 18px; margin-top: 4px; }
  </style>
</head>
<body>
  <header>
    <h1>WhatsApp Operations Console</h1>
    <span class="badge" id="hdrStatus">Online</span>
  </header>
  <main>
    <div class="stats-grid">
      <div class="card"><div class="stat-label">Total Calls</div><div class="stat-val" id="statCalls">0</div></div>
      <div class="card"><div class="stat-label">Active Calls</div><div class="stat-val" id="statActive">0</div></div>
      <div class="card"><div class="stat-label">Msgs Received</div><div class="stat-val" id="statMsgIn">0</div></div>
      <div class="card"><div class="stat-label">Msgs Sent</div><div class="stat-val" id="statMsgOut">0</div></div>
      <div class="card"><div class="stat-label">Song Volume</div><div class="stat-val" id="statVol">10%</div></div>
    </div>

    <div class="layout">
      <div>
        <div class="card" style="margin-bottom: 16px;">
          <h2>Call &amp; Command Controls</h2>
          <label for="targetNumber">Target Phone Number (with country code)</label>
          <input type="text" id="targetNumber" placeholder="918905823990" />
          <div class="btn-row">
            <button class="primary" onclick="startCall(false)">Call Once</button>
            <button class="primary" onclick="startCall(true)">Call Loop</button>
            <button onclick="stopLoop()">Stop Loop</button>
            <button class="danger" onclick="hangupAll()">Hangup Active</button>
          </div>
          <label>Audio Volume</label>
          <div class="btn-row">
            <button onclick="setVolume(0)">Mute</button>
            <button onclick="setVolume(10)">10%</button>
            <button onclick="setVolume(50)">50%</button>
            <button onclick="setVolume(100)">100%</button>
            <button onclick="adjustVolume(-20)">-20%</button>
            <button onclick="adjustVolume(20)">+20%</button>
          </div>
          <label>Bot &amp; Automation Toggles</label>
          <div class="btn-row">
            <button id="btnBot" class="primary" onclick="toggleBot()">Bot: ON</button>
            <button id="btnChatbot" onclick="toggleChatbot()">Chatbot: ON</button>
            <button id="btnScheduler" onclick="toggleScheduler()">Auto Daily: ON</button>
          </div>
          <div class="status-note" id="dailyProgress"></div>
          <div class="status-note" id="cmdStatus"></div>
        </div>

        <div class="card">
          <h2>Recent Call Log</h2>
          <table>
            <thead><tr><th>Time</th><th>Number</th><th>Dir</th><th>Status</th></tr></thead>
            <tbody id="callTable"><tr><td colspan="4" style="color:var(--muted)">No calls yet</td></tr></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <h2>Live Chats</h2>
        <div class="contact-list" id="contactList"></div>
        <div class="chat-box" id="chatBox">
          <div style="color:var(--muted); font-size:13px;">Waiting for messages...</div>
        </div>
        <div class="send-row">
          <input type="text" id="msgInput" placeholder="Type a WhatsApp reply..." onkeydown="if(event.key==='Enter') sendMsg()" />
          <button class="primary" onclick="sendMsg()">Send</button>
        </div>
      </div>
    </div>
  </main>

  <script>
    let selectedContact = "";
    let currentVol = 100;

    function setNote(msg) {
      document.getElementById("cmdStatus").textContent = msg;
    }

    async function postJson(url, body) {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {})
      });
      return res.json();
    }

    async function startCall(loop) {
      const to = (document.getElementById("targetNumber").value || selectedContact).trim();
      if (!to) return setNote("Enter a target number first.");
      const res = await postJson("/api/call", { to, loop });
      setNote(res.ok ? (loop ? "Call loop started for " + to : "Calling " + to + " in " + (res.delay || 7) + "s...") : (res.error || "Failed"));
      refresh();
    }

    async function stopLoop() {
      const to = (document.getElementById("targetNumber").value || selectedContact).trim();
      const res = await postJson("/api/stop-loop", { to });
      setNote(res.ok ? "Loop stopped." : (res.error || "Failed"));
      refresh();
    }

    async function hangupAll() {
      const res = await postJson("/api/hangup", {});
      setNote("Closed " + (res.closed || 0) + " active call(s).");
      refresh();
    }

    async function setVolume(pct) {
      const res = await postJson("/api/volume", { percent: pct });
      if (res.ok) setNote("Volume set to " + res.volume + "%");
      refresh();
    }

    async function adjustVolume(delta) {
      return setVolume(Math.max(0, Math.min(200, currentVol + delta)));
    }

    async function toggleBot() {
      const res = await postJson("/api/toggle-bot", {});
      setNote("Bot is now " + (res.bot_enabled ? "ON" : "OFF"));
      refresh();
    }

    async function toggleChatbot() {
      const res = await postJson("/api/toggle-chatbot", {});
      setNote("Chatbot is now " + (res.chatbot_enabled ? "ON" : "OFF"));
      refresh();
    }

    async function toggleScheduler() {
      const res = await postJson("/api/toggle-scheduler", {});
      setNote("Auto Daily Calls/Msgs is now " + (res.auto_schedule_enabled ? "ON" : "OFF"));
      refresh();
    }

    async function sendMsg() {
      const to = (document.getElementById("targetNumber").value || selectedContact).trim();
      const input = document.getElementById("msgInput");
      const text = input.value.trim();
      if (!to || !text) return setNote("Select/enter a number and message.");
      input.value = "";
      const res = await postJson("/api/send-message", { to, text });
      setNote(res.ok ? "Sent to " + to : (res.error || "Send failed"));
      refresh();
    }

    function selectContact(num) {
      selectedContact = num;
      document.getElementById("targetNumber").value = num;
      refresh();
    }

    async function refresh() {
      try {
        const res = await fetch("/api/stats");
        const data = await res.json();
        const totalCalls = (data.stats.calls_inbound || 0) + (data.stats.calls_outbound || 0);
        document.getElementById("statCalls").textContent = totalCalls;
        document.getElementById("statActive").textContent = data.active_calls;
        document.getElementById("statMsgIn").textContent = data.stats.messages_in || 0;
        document.getElementById("statMsgOut").textContent = data.stats.messages_out || 0;
        currentVol = data.volume_percent;
        document.getElementById("statVol").textContent = currentVol + "%";
        document.getElementById("btnBot").textContent = "Bot: " + (data.bot_enabled ? "ON" : "OFF");
        document.getElementById("btnBot").className = data.bot_enabled ? "primary" : "danger";
        document.getElementById("btnChatbot").textContent = "Chatbot: " + (data.chatbot_enabled ? "ON" : "OFF");
        document.getElementById("btnScheduler").textContent = "Auto Daily: " + (data.auto_schedule_enabled ? "ON" : "OFF");
        if (data.daily_auto) {
          document.getElementById("dailyProgress").textContent =
            "Today Auto: " + (data.daily_auto.calls_done || 0) + "/" + data.daily_targets.calls +
            " calls, " + (data.daily_auto.msgs_done || 0) + "/" + data.daily_targets.msgs + " msgs";
        }
        document.getElementById("hdrStatus").textContent = "Audio: " + data.audio_source;
        if (data.stats && data.stats.last_error) {
          setNote("Last API error: " + data.stats.last_error);
        }

        const contacts = Object.keys(data.chats || {});
        if (!selectedContact && contacts.length) {
          selectedContact = contacts[0];
          if (!document.getElementById("targetNumber").value) {
            document.getElementById("targetNumber").value = selectedContact;
          }
        }
        const cl = document.getElementById("contactList");
        cl.innerHTML = "";
        contacts.forEach(num => {
          const b = document.createElement("span");
          b.className = "contact-pill" + (num === selectedContact ? " active" : "");
          b.textContent = num;
          b.onclick = () => selectContact(num);
          cl.appendChild(b);
        });

        const box = document.getElementById("chatBox");
        const msgs = (data.chats && data.chats[selectedContact]) || [];
        if (!msgs.length) {
          box.innerHTML = '<div style="color:var(--muted); font-size:13px;">No messages for this contact yet.</div>';
        } else {
          box.innerHTML = "";
          msgs.forEach(m => {
            const d = document.createElement("div");
            d.className = "msg " + (m.direction === "out" ? "out" : "in");
            const txt = document.createElement("div");
            txt.textContent = m.text;
            const tm = document.createElement("div");
            tm.className = "msg-time";
            tm.textContent = m.time || "";
            d.appendChild(txt);
            d.appendChild(tm);
            box.appendChild(d);
          });
          box.scrollTop = box.scrollHeight;
        }

        const tb = document.getElementById("callTable");
        const calls = data.recent_calls || [];
        if (!calls.length) {
          tb.innerHTML = '<tr><td colspan="4" style="color:var(--muted)">No calls yet</td></tr>';
        } else {
          tb.innerHTML = "";
          calls.forEach(c => {
            const tr = document.createElement("tr");
            [c.time, c.number, c.direction, c.status].forEach(val => {
              const td = document.createElement("td");
              td.textContent = val || "";
              tr.appendChild(td);
            });
            tb.appendChild(tr);
          });
        }
      } catch (e) {}
    }

    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def root():
    return HTMLResponse(content=ADMIN_HTML)


@app.get("/api/stats")
async def api_stats():
    audio_src = AUDIO_URL or (AUDIO_FILE if AUDIO_FILE and os.path.exists(AUDIO_FILE) else "Silence")
    return {
        "service": "whatsapp-auto-pickup",
        "active_calls": len(active_calls),
        "stats": stats,
        "volume_percent": round(audio_volume * 100),
        "bot_enabled": BOT_ENABLED,
        "chatbot_enabled": CHATBOT_ENABLED,
        "auto_schedule_enabled": AUTO_SCHEDULE_ENABLED,
        "daily_auto": daily_auto_state,
        "daily_targets": {"calls": AUTO_DAILY_CALLS, "msgs": AUTO_DAILY_MSGS},
        "audio_source": audio_src,
        "loop_targets": list(outbound_loop_targets.keys()),
        "chats": chat_logs,
        "recent_calls": recent_calls,
    }


async def delayed_outbound_call(phone_id: str, to_number: str, delay_seconds: float) -> None:
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)
    await initiate_outbound_call(phone_id, to_number)


@app.post("/api/call")
async def api_call(request: Request):
    body = await request.json()
    to_number = "".join(ch for ch in str(body.get("to", "")) if ch.isdigit())
    loop = bool(body.get("loop", False))
    delay = float(body.get("delay", 0.0 if loop else 7.0))
    phone_id = os.getenv("PHONE_NUMBER_ID", "1508251375704547")
    if not to_number:
        return {"ok": False, "error": "Missing target phone number"}
    if loop:
        outbound_loop_targets[to_number] = phone_id
        outbound_retry_counts[to_number] = 0
    else:
        outbound_loop_targets.pop(to_number, None)
    asyncio.create_task(delayed_outbound_call(phone_id, to_number, delay))
    return {"ok": True, "to": to_number, "loop": loop, "delay": delay}


@app.post("/api/stop-loop")
async def api_stop_loop(request: Request):
    body = await request.json()
    to_number = "".join(ch for ch in str(body.get("to", "")) if ch.isdigit())
    if to_number:
        outbound_loop_targets.pop(to_number, None)
        outbound_retry_counts.pop(to_number, None)
    else:
        outbound_loop_targets.clear()
        outbound_retry_counts.clear()
    return {"ok": True}


@app.post("/api/hangup")
async def api_hangup():
    closed = 0
    for cid in list(active_calls.keys()):
        await cleanup_call(cid)
        closed += 1
    return {"ok": True, "closed": closed}


@app.post("/api/volume")
async def api_volume(request: Request):
    global audio_volume
    body = await request.json()
    pct = max(0, min(200, int(body.get("percent", 100))))
    audio_volume = pct / 100.0
    return {"ok": True, "volume": pct}


@app.post("/api/toggle-bot")
async def api_toggle_bot():
    global BOT_ENABLED
    BOT_ENABLED = not BOT_ENABLED
    return {"ok": True, "bot_enabled": BOT_ENABLED}


@app.post("/api/toggle-chatbot")
async def api_toggle_chatbot():
    global CHATBOT_ENABLED
    CHATBOT_ENABLED = not CHATBOT_ENABLED
    return {"ok": True, "chatbot_enabled": CHATBOT_ENABLED}


@app.post("/api/toggle-scheduler")
async def api_toggle_scheduler():
    global AUTO_SCHEDULE_ENABLED
    AUTO_SCHEDULE_ENABLED = not AUTO_SCHEDULE_ENABLED
    return {"ok": True, "auto_schedule_enabled": AUTO_SCHEDULE_ENABLED}


def get_auto_targets() -> list[str]:
    raw = os.getenv("AUTO_TARGET_NUMBERS", "").strip()
    if raw:
        return ["".join(ch for ch in n if ch.isdigit()) for n in raw.split(",") if n.strip()]
    # Prefer full 11+ digit numbers from chat_logs, else ALLOWED_NUMBERS
    known = [n for n in chat_logs.keys() if len(n) >= 11]
    if known:
        return known
    return sorted(n for n in ALLOWED_NUMBERS if len(n) >= 11) or sorted(ALLOWED_NUMBERS)


async def run_daily_scheduler_tick(now_dt: datetime | None = None) -> None:
    if not BOT_ENABLED or not AUTO_SCHEDULE_ENABLED or not WHATSAPP_TOKEN:
        return
    now_dt = now_dt or datetime.now(IST)
    today_str = now_dt.strftime("%Y-%m-%d")
    now_ts = now_dt.timestamp()

    if daily_auto_state.get("date") != today_str:
        daily_auto_state["date"] = today_str
        daily_auto_state["calls_done"] = 0
        daily_auto_state["msgs_done"] = 0
        daily_auto_state["next_call_ts"] = now_ts + random.uniform(600, 3600)
        daily_auto_state["next_msg_ts"] = now_ts + random.uniform(300, 1800)
        save_memory()

    # Only send automatic calls/messages during daytime IST (09:00 - 22:30)
    if not (9 <= now_dt.hour < 23):
        return

    targets = get_auto_targets()
    if not targets:
        return

    phone_id = os.getenv("PHONE_NUMBER_ID", "1508251375704547")
    calls_done = int(daily_auto_state.get("calls_done", 0))
    msgs_done = int(daily_auto_state.get("msgs_done", 0))

    if msgs_done < AUTO_DAILY_MSGS and now_ts >= float(daily_auto_state.get("next_msg_ts", 0)):
        target = random.choice(targets)
        prompt_seed = "Send a short, natural Hinglish check-in message asking how their day is going."
        text = await generate_ai_reply(prompt_seed, target) if (GEMINI_API_KEY or OPENAI_API_KEY) else pick_girlfriend_reply("kaise ho", target)
        await send_text_message(phone_id, target, text)
        daily_auto_state["msgs_done"] = msgs_done + 1
        # Space 5-6 messages across ~13 daytime hours (~1.5 - 2.5 hrs apart)
        daily_auto_state["next_msg_ts"] = now_ts + random.uniform(5400, 9000)
        save_memory()

    if calls_done < AUTO_DAILY_CALLS and now_ts >= float(daily_auto_state.get("next_call_ts", 0)):
        target = random.choice(targets)
        await initiate_outbound_call(phone_id, target)
        daily_auto_state["calls_done"] = calls_done + 1
        # Space 2-3 calls across ~13 daytime hours (~3.5 - 4.5 hrs apart)
        daily_auto_state["next_call_ts"] = now_ts + random.uniform(12600, 16200)
        save_memory()


async def daily_scheduler_loop() -> None:
    while True:
        try:
            await run_daily_scheduler_tick()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Daily scheduler error: %s", exc)
        await asyncio.sleep(60)


@app.post("/api/send-message")
async def api_send_message(request: Request):
    body = await request.json()
    to_number = "".join(ch for ch in str(body.get("to", "")) if ch.isdigit())
    text = str(body.get("text", "")).strip()
    phone_id = os.getenv("PHONE_NUMBER_ID", "1508251375704547")
    if not to_number or not text:
        return {"ok": False, "error": "Missing number or text"}
    ok = await send_text_message(phone_id, to_number, text)
    return {"ok": ok}


@app.get("/health")
async def health():
    return {"ok": True, "active_calls": len(active_calls)}


@app.get("/webhook")
async def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == VERIFY_TOKEN:
        return Response(content=q.get("hub.challenge", ""), media_type="text/plain")
    return Response(status_code=403)


@app.post("/webhook")
async def webhook(request: Request):
    raw_body = await request.body()
    if not verify_signature(raw_body, request.headers.get("X-Hub-Signature-256")):
        logger.warning("Rejected webhook request with invalid signature")
        return Response(status_code=403)

    try:
        data = await request.json()
    except Exception:
        return Response(status_code=400)

    if not isinstance(data, dict):
        return Response(status_code=400)

    statuses: list[str] = []
    for entry in data.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue

            phone_id = value.get("metadata", {}).get("phone_number_id")

            for msg in value.get("messages") or []:
                if not isinstance(msg, dict) or not phone_id:
                    continue
                sender = "".join(ch for ch in str(msg.get("from", "")) if ch.isdigit())
                if not is_caller_allowed(sender):
                    continue

                msg_type = msg.get("type")
                if msg_type == "text":
                    raw_text = msg.get("text", {}).get("body", "").strip()
                    stats["messages_in"] += 1
                    log_chat_message(sender, "in", raw_text)
                    if not BOT_ENABLED:
                        statuses.append("bot_off")
                        continue
                    text_body = raw_text.lower()
                    new_vol = apply_volume_command(text_body)
                    if new_vol is not None:
                        logger.info("Volume adjusted to %s%% by %s", new_vol, sender)
                        asyncio.create_task(
                            send_text_message(phone_id, sender, f"Song volume set to {new_vol}%")
                        )
                        statuses.append(f"volume_{new_vol}")
                    elif any(w in text_body for w in STOP_WORDS):
                        logger.info("Stop word received from %s; stopping call loop", sender)
                        outbound_loop_targets.pop(sender, None)
                        outbound_retry_counts.pop(sender, None)
                        statuses.append("stopped_loop")
                    elif any(w in text_body for w in WAKE_WORDS):
                        logger.info("Wake word matched from %s; starting outbound call loop", sender)
                        outbound_loop_targets[sender] = phone_id
                        outbound_retry_counts[sender] = 0
                        asyncio.create_task(initiate_outbound_call(phone_id, sender))
                        statuses.append("calling_user")
                    elif CHATBOT_ENABLED and text_body:
                        msg_id = str(msg.get("id", ""))
                        logger.info("Generating girlfriend reply for %s", sender)
                        asyncio.create_task(send_human_reply(phone_id, sender, text_body, msg_id))
                        statuses.append("chatbot_replied")
                elif msg_type == "interactive":
                    interactive = msg.get("interactive", {})
                    if interactive.get("type") == "call_permission_reply":
                        reply = interactive.get("call_permission_reply", {})
                        if reply.get("response") == "accept" and pending_outbound_calls.pop(sender, None):
                            logger.info("Call permission granted by %s; initiating outbound call", sender)
                            outbound_loop_targets[sender] = phone_id
                            outbound_retry_counts[sender] = 0
                            asyncio.create_task(initiate_outbound_call(phone_id, sender))
                            statuses.append("calling_user")

            for call in value.get("calls") or []:
                if not isinstance(call, dict):
                    continue
                call_id = call.get("id")
                event = call.get("event")
                caller = "".join(ch for ch in str(call.get("from", "")) if ch.isdigit())
                logger.info("Webhook call id=%s event=%s status=%s", call_id, event, call.get("status"))

                if not call_id or not phone_id:
                    continue

                if event == "connect":
                    session = call.get("session") or {}
                    if session.get("sdp_type") == "answer":
                        asyncio.create_task(handle_outbound_answer(call_id, session.get("sdp", "")))
                        statuses.append("outbound_connected")
                    elif not BOT_ENABLED:
                        logger.info("Bot is OFF; ignoring incoming call %s", call_id)
                        statuses.append("bot_off")
                    elif not is_caller_allowed(caller):
                        stats["calls_rejected"] += 1
                        log_call_event(caller, "inbound", "rejected", call_id)
                        logger.info("Rejecting unauthorized caller: %s", caller)
                        asyncio.create_task(
                            meta_call_action(
                                phone_id,
                                {"call_id": call_id, "action": "reject"},
                            )
                        )
                        statuses.append("rejected")
                    else:
                        stats["calls_inbound"] += 1
                        log_call_event(caller, "inbound", "accepted", call_id)
                        logger.info("Accepting allowed caller: %s", caller)
                        sdp_offer = session.get("sdp", "")
                        asyncio.create_task(handle_accept(call_id, phone_id, sdp_offer))
                        statuses.append("accepting")
                elif event == "terminate":
                    logger.info("Terminating call %s", call_id)
                    await cleanup_call(call_id)
                    meta = outbound_call_meta.pop(call_id, None)
                    if meta:
                        to_number, out_phone_id, start_ts, was_answered = meta
                        duration = call.get("duration")
                        elapsed = time.time() - start_ts
                        answered = was_answered or (duration is not None and int(duration) > 0) or elapsed >= 15.0
                        if answered:
                            logger.info("Outbound call %s was answered (elapsed=%.1fs); stopping loop", call_id, elapsed)
                            outbound_loop_targets.pop(to_number, None)
                            outbound_retry_counts.pop(to_number, None)
                        elif to_number in outbound_loop_targets:
                            retries = outbound_retry_counts.get(to_number, 0)
                            if retries < MAX_CALL_RETRIES:
                                outbound_retry_counts[to_number] = retries + 1
                                asyncio.create_task(retry_outbound_call(out_phone_id, to_number))
                            else:
                                logger.info("Max call retries reached for %s; stopping loop", to_number)
                                outbound_loop_targets.pop(to_number, None)
                                outbound_retry_counts.pop(to_number, None)
                    statuses.append("terminated")
                elif str(call.get("status", "")).upper() == "ACCEPTED":
                    meta = outbound_call_meta.get(call_id)
                    if meta:
                        to_number, out_phone_id, start_ts, _ = meta
                        outbound_call_meta[call_id] = (to_number, out_phone_id, start_ts, True)
                        outbound_loop_targets.pop(to_number, None)
                        outbound_retry_counts.pop(to_number, None)

    if len(statuses) == 1:
        return {"status": statuses[0]}
    if statuses:
        return {"statuses": statuses}
    return {"ok": True}
