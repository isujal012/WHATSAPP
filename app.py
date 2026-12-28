import asyncio
import fractions
import hashlib
import hmac
import logging
import os
import random
import time
from contextlib import asynccontextmanager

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
audio_volume = max(0.0, min(2.0, float(os.getenv("AUDIO_VOLUME", "1.0"))))
WAKE_WORDS = [
    w.strip().lower()
    for w in os.getenv("WAKE_WORDS", "babu call karna").split(",")
    if w.strip()
]
STOP_WORDS = [
    w.strip().lower()
    for w in os.getenv("STOP_WORDS", "stop,ruk,band kar,cancel").split(",")
    if w.strip()
]
MAX_CALL_RETRIES = int(os.getenv("MAX_CALL_RETRIES", "10"))
CALL_RETRY_DELAY = float(os.getenv("CALL_RETRY_DELAY", "2.0"))
CHATBOT_ENABLED = os.getenv("CHATBOT_ENABLED", "true").strip().lower() in ("1", "true", "yes")
TYPING_DELAY_ENABLED = os.getenv("TYPING_DELAY_ENABLED", "true").strip().lower() in ("1", "true", "yes")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini").strip()
AI_SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT",
    (
        "You are a warm, caring, slightly playful Indian girlfriend texting your boyfriend on WhatsApp in natural Hinglish. "
        "Reply like a real human girlfriend: short, casual, affectionate 1-2 sentence texts, using natural emojis sparingly. "
        "Never sound robotic, never repeat the same line, and never sound transactional."
    ),
)

GREETING_REPLIES = [
    "Hii jaan 😊 kahan gayab the itni der se?",
    "Heyy, finally yaad aa gayi meri? 😌",
    "Hii ❤️ kaise ho? Din kaisa gaya aaj?",
]

ACTIVITY_REPLIES = [
    "Bas tumhara hi wait kar rahi thi, aur kuch khas nahi 🙈 tum free ho abhi?",
    "Kuch nahi, bore ho rahi thi tumhare bina… kya kar rahe ho?",
    "Abhi just chai pi rahi hu, aur tumhe yaad kar rahi thi ☕😊",
]

AFFECTION_REPLIES = [
    "Aww 🥺 main bhi tumhe bahut miss kar rahi hu, jaldi milte hain na",
    "Itna pyaar mat dikhao, aadat lag jayegi mujhe ❤️",
    "Sach me? Chalo phir kal ya weekend par milte hain pakka 😊",
]

GIRLFRIEND_REPLIES = [
    "Tum busy ho kya? Thoda time mere liye bhi nikal liya karo na 🥺",
    "Aaj bahut din ho gaye mile hue, kab mil rahe hain hum? ☕",
    "Waise ek baat bolu… tumhare saath time pata hi nahi chalta ❤️",
    "Chal shaam ko kahin ghumne ya coffee peene chalte hain, mann ho raha hai 😊",
    "Abhi call pe baat karne ka mann kar raha hai, free ho toh bolna 'babu call karna' 😉",
    "Khana khaya tumne ya phir se kaam me bhool gaye? 🤨",
    "Kabhi bina kaam ke bhi mil liya karo yaar, sirf texts se kaam nahi chalta 😌",
    "Accha suno, iss week free kab ho? Bahut saari baatein karni hain tumse ❤️",
]

last_chatbot_reply: dict[str, str] = {}
chat_histories: dict[str, list[dict[str, str]]] = {}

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
    http_client = httpx.AsyncClient(timeout=15)
    if not APP_SECRET:
        logger.warning("APP_SECRET is not set; POST /webhook signatures will not be verified")
    if not WHATSAPP_TOKEN:
        logger.warning("WHATSAPP_TOKEN is not set; Meta Call API requests will fail")
    try:
        yield
    finally:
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
        return 200 <= resp.status_code < 300, data
    except httpx.HTTPError as exc:
        logger.error("Meta %s request failed: %s", endpoint, exc)
        return False, {}


async def meta_call_action(phone_id: str, payload: dict) -> bool:
    ok, _ = await meta_api_post(phone_id, "calls", payload)
    return ok


def pick_girlfriend_reply(text_body: str, sender: str = "") -> str:
    lower = text_body.strip().lower()
    if any(k in lower for k in ("hi", "hii", "hello", "hey", "hlo")):
        pool = GREETING_REPLIES
    elif any(k in lower for k in ("kya kar", "kahan ho", "wyd", "free ho", "busy")):
        pool = ACTIVITY_REPLIES
    elif any(k in lower for k in ("miss", "love", "jaan", "baby", "babu", "pyaar")):
        pool = AFFECTION_REPLIES
    else:
        pool = GIRLFRIEND_REPLIES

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
    if message_id:
        await mark_message_read(phone_id, message_id)
    reply_text = await generate_ai_reply(user_text, to_number)
    delay = compute_typing_delay(reply_text)
    if delay > 0:
        await asyncio.sleep(delay)
    await send_text_message(phone_id, to_number, reply_text)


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


@app.get("/")
async def root():
    return {"service": "whatsapp-auto-pickup", "status": "running"}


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
                    text_body = msg.get("text", {}).get("body", "").strip().lower()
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
                    elif not is_caller_allowed(caller):
                        logger.info("Rejecting unauthorized caller: %s", caller)
                        asyncio.create_task(
                            meta_call_action(
                                phone_id,
                                {"call_id": call_id, "action": "reject"},
                            )
                        )
                        statuses.append("rejected")
                    else:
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
