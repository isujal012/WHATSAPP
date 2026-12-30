import asyncio
import hashlib
import hmac
import json
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def _install_missing_stubs() -> None:
    """Provide lightweight stubs when optional runtime deps aren't installed locally."""
    if "httpx" not in sys.modules:
        try:
            import httpx  # noqa: F401
        except ImportError:
            httpx_mod = types.ModuleType("httpx")

            class HTTPError(Exception):
                pass

            class AsyncClient:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                async def post(self, *args, **kwargs):
                    raise NotImplementedError

                async def aclose(self):
                    pass

            httpx_mod.HTTPError = HTTPError
            httpx_mod.AsyncClient = AsyncClient
            sys.modules["httpx"] = httpx_mod

    if "av" not in sys.modules:
        try:
            import av  # noqa: F401
        except ImportError:
            av_mod = types.ModuleType("av")

            class AudioFrame:
                @staticmethod
                def from_ndarray(arr, format="s16", layout="mono"):
                    frame = AudioFrame()
                    frame.arr = arr
                    frame.format = format
                    frame.layout = layout
                    return frame

            av_mod.AudioFrame = AudioFrame
            sys.modules["av"] = av_mod

    if "aiortc" not in sys.modules:
        try:
            import aiortc  # noqa: F401
        except ImportError:
            aiortc_mod = types.ModuleType("aiortc")

            class MediaStreamTrack:
                kind = "audio"

            class RTCIceServer:
                def __init__(self, urls=None, username=None, credential=None):
                    self.urls = urls
                    self.username = username
                    self.credential = credential

            class RTCConfiguration:
                def __init__(self, iceServers=None):
                    self.iceServers = iceServers or []

            class RTCSessionDescription:
                def __init__(self, sdp="", type="offer"):
                    self.sdp = sdp
                    self.type = type

            class RTCPeerConnection:
                def __init__(self, configuration=None):
                    self.configuration = configuration
                    self.connectionState = "new"
                    self.localDescription = RTCSessionDescription(sdp="v=0\r\n", type="answer")
                    self._handlers = {}

                def on(self, event):
                    def decorator(fn):
                        self._handlers[event] = fn
                        return fn

                    return decorator

                async def setRemoteDescription(self, desc):
                    self.remoteDescription = desc

                def addTrack(self, track):
                    self.track = track

                async def createOffer(self):
                    return RTCSessionDescription(sdp="v=0\r\n", type="offer")

                async def createAnswer(self):
                    return RTCSessionDescription(sdp="v=0\r\n", type="answer")

                async def setLocalDescription(self, desc):
                    self.localDescription = desc

                async def close(self):
                    self.connectionState = "closed"

            aiortc_mod.MediaStreamTrack = MediaStreamTrack
            aiortc_mod.RTCIceServer = RTCIceServer
            aiortc_mod.RTCConfiguration = RTCConfiguration
            aiortc_mod.RTCSessionDescription = RTCSessionDescription
            aiortc_mod.RTCPeerConnection = RTCPeerConnection
            sys.modules["aiortc"] = aiortc_mod

    if "fastapi" not in sys.modules:
        try:
            import fastapi  # noqa: F401
        except ImportError:
            fastapi_mod = types.ModuleType("fastapi")

            class Response:
                def __init__(self, content="", media_type=None, status_code=200):
                    self.content = content
                    self.media_type = media_type
                    self.status_code = status_code

            class Request:
                def __init__(self, query_params=None, headers=None, body_bytes=b""):
                    self.query_params = query_params or {}
                    self.headers = headers or {}
                    self._body = body_bytes

                async def body(self):
                    return self._body

                async def json(self):
                    return json.loads(self._body.decode("utf-8"))

            class FastAPI:
                def __init__(self, *args, **kwargs):
                    pass

                def get(self, _path, **_kwargs):
                    return lambda fn: fn

                def post(self, _path, **_kwargs):
                    return lambda fn: fn

            fastapi_mod.FastAPI = FastAPI
            fastapi_mod.Request = Request
            fastapi_mod.Response = Response
            sys.modules["fastapi"] = fastapi_mod

            responses_mod = types.ModuleType("fastapi.responses")
            responses_mod.HTMLResponse = Response
            sys.modules["fastapi.responses"] = responses_mod


_install_missing_stubs()

import app as app_module  # noqa: E402


class FakeRequest:
    def __init__(self, query_params=None, headers=None, body_bytes=b""):
        self.query_params = query_params or {}
        self.headers = headers or {}
        self._body = body_bytes

    async def body(self):
        return self._body

    async def json(self):
        return json.loads(self._body.decode("utf-8"))


class WhatsAppAutoPickupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app_module.active_calls.clear()
        app_module.pending_outbound_calls.clear()
        app_module.outbound_loop_targets.clear()
        app_module.outbound_retry_counts.clear()
        app_module.outbound_call_meta.clear()
        app_module.CALL_RETRY_DELAY = 0.0
        app_module.TYPING_DELAY_ENABLED = False
        app_module.BOT_ENABLED = True
        app_module.CHATBOT_ENABLED = True
        app_module.AUTO_SCHEDULE_ENABLED = True
        app_module.MEMORY_FILE = ""
        app_module.GEMINI_API_KEY = ""
        app_module.OPENAI_API_KEY = ""
        app_module.last_chatbot_reply.clear()
        app_module.chat_histories.clear()
        app_module.chat_logs.clear()
        app_module.recent_calls.clear()
        app_module.daily_auto_state.update(
            {"date": "", "calls_done": 0, "msgs_done": 0, "next_call_ts": 0.0, "next_msg_ts": 0.0}
        )
        app_module.audio_volume = 1.0
        app_module.VERIFY_TOKEN = "test-verify-token"
        app_module.WHATSAPP_TOKEN = "test-wa-token"
        app_module.APP_SECRET = ""
        app_module.ALLOW_ALL_NUMBERS = False
        app_module.ALLOW_WILDCARD = False
        app_module.ALLOWED_NUMBERS = {"919811111111", "8239900206"}

    async def test_root_and_health(self):
        root_resp = await app_module.root()
        self.assertEqual(root_resp.status_code, 200)
        self.assertIn("WhatsApp Operations Console", root_resp.content)
        self.assertEqual(await app_module.health(), {"ok": True, "active_calls": 0})
        stats_resp = await app_module.api_stats()
        self.assertEqual(stats_resp["service"], "whatsapp-auto-pickup")

    async def test_admin_api_controls(self):
        vol_resp = await app_module.api_volume(FakeRequest(body_bytes=json.dumps({"percent": 65}).encode()))
        self.assertEqual(vol_resp, {"ok": True, "volume": 65})
        self.assertAlmostEqual(app_module.audio_volume, 0.65)

        prev_chatbot = app_module.CHATBOT_ENABLED
        tog_resp = await app_module.api_toggle_chatbot()
        self.assertEqual(tog_resp, {"ok": True, "chatbot_enabled": not prev_chatbot})
        app_module.CHATBOT_ENABLED = prev_chatbot

        with patch.object(app_module, "initiate_outbound_call", new=AsyncMock()) as mock_call:
            call_resp = await app_module.api_call(
                FakeRequest(body_bytes=json.dumps({"to": "918905823990", "loop": True}).encode())
            )
            self.assertEqual(call_resp, {"ok": True, "to": "918905823990", "loop": True, "delay": 0.0})
            await asyncio.sleep(0)
            mock_call.assert_awaited_once()
            self.assertIn("918905823990", app_module.outbound_loop_targets)

        with patch.object(app_module, "delayed_outbound_call", new=AsyncMock()) as mock_delayed:
            once_resp = await app_module.api_call(
                FakeRequest(body_bytes=json.dumps({"to": "918905823990", "loop": False}).encode())
            )
            self.assertEqual(once_resp, {"ok": True, "to": "918905823990", "loop": False, "delay": 7.0})
            await asyncio.sleep(0)
            mock_delayed.assert_awaited_once_with("1508251375704547", "918905823990", 7.0)

        await app_module.api_stop_loop(FakeRequest(body_bytes=json.dumps({"to": "918905823990"}).encode()))
        self.assertNotIn("918905823990", app_module.outbound_loop_targets)

        bot_tog = await app_module.api_toggle_bot()
        self.assertEqual(bot_tog, {"ok": True, "bot_enabled": False})
        sched_tog = await app_module.api_toggle_scheduler()
        self.assertEqual(sched_tog, {"ok": True, "auto_schedule_enabled": False})

    async def test_memory_persistence_and_daily_scheduler(self):
        import os
        import tempfile
        from datetime import datetime

        with tempfile.NamedTemporaryFile(delete=False, suffix=".json") as tmp:
            mem_path = tmp.name
        try:
            app_module.MEMORY_FILE = mem_path
            app_module.log_chat_message("918905823990", "in", "last chat msg")
            app_module.chat_histories["918905823990"] = [{"role": "user", "content": "last chat msg"}]
            app_module.save_memory()

            app_module.chat_logs.clear()
            app_module.chat_histories.clear()
            app_module.load_memory()
            self.assertEqual(app_module.chat_logs["918905823990"][0]["text"], "last chat msg")
            self.assertEqual(app_module.chat_histories["918905823990"][0]["content"], "last chat msg")
        finally:
            app_module.MEMORY_FILE = ""
            if os.path.exists(mem_path):
                os.remove(mem_path)

        # Daily scheduler fires 1 auto message and 1 auto call during daytime IST
        fake_now = datetime(2026, 12, 30, 14, 0, tzinfo=app_module.IST)
        app_module.daily_auto_state.update(
            {
                "date": fake_now.strftime("%Y-%m-%d"),
                "calls_done": 0,
                "msgs_done": 0,
                "next_call_ts": 0.0,
                "next_msg_ts": 0.0,
            }
        )
        app_module.chat_logs["918905823990"] = [{"direction": "in", "text": "hi", "time": "10:00:00"}]
        with (
            patch.object(app_module, "send_text_message", new=AsyncMock(return_value=True)) as mock_msg,
            patch.object(app_module, "initiate_outbound_call", new=AsyncMock()) as mock_call,
        ):
            await app_module.run_daily_scheduler_tick(fake_now)
            mock_msg.assert_awaited_once()
            mock_call.assert_awaited_once()
            self.assertEqual(app_module.daily_auto_state["msgs_done"], 1)
            self.assertEqual(app_module.daily_auto_state["calls_done"], 1)

    async def test_webhook_verify_success_and_failure(self):
        ok_req = FakeRequest(
            query_params={
                "hub.mode": "subscribe",
                "hub.verify_token": "test-verify-token",
                "hub.challenge": "12345",
            }
        )
        ok_resp = await app_module.verify(ok_req)
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.content, "12345")

        bad_req = FakeRequest(
            query_params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong-token",
                "hub.challenge": "12345",
            }
        )
        bad_resp = await app_module.verify(bad_req)
        self.assertEqual(bad_resp.status_code, 403)

    async def test_signature_verification(self):
        app_module.APP_SECRET = "my-app-secret"
        payload = b'{"entry":[]}'
        sig = "sha256=" + hmac.new(b"my-app-secret", payload, hashlib.sha256).hexdigest()

        bad_req = FakeRequest(headers={"X-Hub-Signature-256": "sha256=deadbeef"}, body_bytes=payload)
        bad_resp = await app_module.webhook(bad_req)
        self.assertEqual(bad_resp.status_code, 403)

        ok_req = FakeRequest(headers={"X-Hub-Signature-256": sig}, body_bytes=payload)
        ok_resp = await app_module.webhook(ok_req)
        self.assertEqual(ok_resp, {"ok": True})

    async def test_empty_entry_and_invalid_json(self):
        bad_json_req = FakeRequest(body_bytes=b"not-json")
        bad_json_resp = await app_module.webhook(bad_json_req)
        self.assertEqual(bad_json_resp.status_code, 400)

        empty_lists_req = FakeRequest(body_bytes=json.dumps({"entry": []}).encode())
        self.assertEqual(await app_module.webhook(empty_lists_req), {"ok": True})

    async def test_webhook_rejects_unauthorized_and_accepts_allowed(self):
        unauth_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [
                                    {"id": "call-1", "event": "connect", "from": "+91 99999 00000"}
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "meta_call_action", new=AsyncMock(return_value=True)) as mock_meta:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(unauth_payload).encode()))
            self.assertEqual(resp, {"status": "rejected"})
            await asyncio.sleep(0)
            mock_meta.assert_awaited_once_with("123456", {"call_id": "call-1", "action": "reject"})

        allowed_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [
                                    {
                                        "id": "call-2",
                                        "event": "connect",
                                        "from": "+91-98111-11111",
                                        "session": {"sdp": "v=0\r\n"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "handle_accept", new=AsyncMock()) as mock_accept:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(allowed_payload).encode()))
            self.assertEqual(resp, {"status": "accepting"})
            await asyncio.sleep(0)
            mock_accept.assert_awaited_once_with("call-2", "123456", "v=0\r\n")

    async def test_handle_accept_and_terminate_race(self):
        actions = []

        async def fake_meta_action(phone_id, payload):
            actions.append(payload["action"])
            if payload["action"] == "pre_accept":
                # Simulate terminate arriving while sleeping between pre_accept and accept
                await app_module.cleanup_call("call-race")
            return True

        with patch.object(app_module, "meta_call_action", side_effect=fake_meta_action):
            await app_module.handle_accept("call-race", "123456", "v=0\r\n")

        self.assertEqual(actions, ["pre_accept"])
        self.assertNotIn("call-race", app_module.active_calls)

    async def test_handle_accept_full_flow(self):
        actions = []

        async def fake_meta_action(phone_id, payload):
            actions.append((payload["action"], payload["session"]["sdp"]))
            return True

        with patch.object(app_module, "meta_call_action", side_effect=fake_meta_action):
            await app_module.handle_accept("call-ok", "123456", "v=0\r\n")

        self.assertEqual(len(actions), 2)
        self.assertEqual(actions[0][0], "pre_accept")
        self.assertEqual(actions[1][0], "accept")
        self.assertEqual(actions[0][1], actions[1][1])
        self.assertIn("call-ok", app_module.active_calls)

        # Terminate cleans up active_calls and closes peer connection
        pc = app_module.active_calls["call-ok"]
        pc.close = AsyncMock()
        term_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [{"id": "call-ok", "event": "terminate"}],
                            }
                        }
                    ]
                }
            ]
        }
        resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(term_payload).encode()))
        self.assertEqual(resp, {"status": "terminated"})
        pc.close.assert_awaited_once()
        self.assertNotIn("call-ok", app_module.active_calls)

    async def test_is_caller_allowed_suffix_and_all(self):
        self.assertTrue(app_module.is_caller_allowed("918239900206"))
        self.assertFalse(app_module.is_caller_allowed("919999900000"))

        app_module.ALLOW_WILDCARD = True
        self.assertTrue(app_module.is_caller_allowed("919999900000"))

    async def test_create_audio_track_fallback_to_silence(self):
        app_module.AUDIO_URL = ""
        app_module.AUDIO_FILE = "nonexistent_song.mp3"
        track = app_module.create_audio_track()
        self.assertIsInstance(track, app_module.SilenceTrack)

    async def test_wake_word_triggers_outbound_call_and_answer(self):
        wake_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "messages": [
                                    {
                                        "from": "918239900206",
                                        "type": "text",
                                        "text": {"body": "Call karna"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "initiate_outbound_call", new=AsyncMock()) as mock_out:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(wake_payload).encode()))
            self.assertEqual(resp, {"status": "calling_user"})
            await asyncio.sleep(0)
            mock_out.assert_awaited_once_with("123456", "918239900206")

        with patch.object(
            app_module,
            "meta_api_post",
            new=AsyncMock(return_value=(True, {"calls": [{"id": "out-call-1"}]})),
        ):
            await app_module.initiate_outbound_call("123456", "918239900206")
        self.assertIn("out-call-1", app_module.active_calls)

        answer_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [
                                    {
                                        "id": "out-call-1",
                                        "event": "connect",
                                        "session": {"sdp_type": "answer", "sdp": "v=0\r\n"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "handle_outbound_answer", new=AsyncMock()) as mock_ans:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(answer_payload).encode()))
            self.assertEqual(resp, {"status": "outbound_connected"})
            await asyncio.sleep(0)
            mock_ans.assert_awaited_once_with("out-call-1", "v=0\r\n")

    async def test_outbound_call_retries_until_accepted(self):
        import time

        app_module.outbound_loop_targets["918239900206"] = "123456"
        app_module.outbound_retry_counts["918239900206"] = 0
        app_module.outbound_call_meta["out-miss-1"] = ("918239900206", "123456", time.time(), False)

        # SDP answer during ringing must NOT stop the loop
        app_module.active_calls["out-miss-1"] = MagicMock(setRemoteDescription=AsyncMock())
        await app_module.handle_outbound_answer("out-miss-1", "v=0\r\n")
        self.assertIn("918239900206", app_module.outbound_loop_targets)

        term_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [{"id": "out-miss-1", "event": "terminate"}],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "initiate_outbound_call", new=AsyncMock()) as mock_retry:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(term_payload).encode()))
            self.assertEqual(resp, {"status": "terminated"})
            await asyncio.sleep(0.01)
            mock_retry.assert_awaited_once_with("123456", "918239900206")
            self.assertEqual(app_module.outbound_retry_counts["918239900206"], 1)

        # Once ACCEPTED (or duration > 0), loop stops
        app_module.outbound_call_meta["out-hit-2"] = ("918239900206", "123456", time.time(), False)
        term_answered_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "calls": [{"id": "out-hit-2", "event": "terminate", "duration": 20}],
                            }
                        }
                    ]
                }
            ]
        }
        await app_module.webhook(FakeRequest(body_bytes=json.dumps(term_answered_payload).encode()))
        self.assertNotIn("918239900206", app_module.outbound_loop_targets)

    async def test_volume_adjustment_via_chat(self):
        vol_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "messages": [
                                    {
                                        "from": "918239900206",
                                        "type": "text",
                                        "text": {"body": "volume 40%"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "send_text_message", new=AsyncMock(return_value=True)) as mock_msg:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(vol_payload).encode()))
            self.assertEqual(resp, {"status": "volume_40"})
            self.assertAlmostEqual(app_module.audio_volume, 0.4)
            await asyncio.sleep(0)
            mock_msg.assert_awaited_once_with("123456", "918239900206", "Song volume set to 40%")

        self.assertEqual(app_module.apply_volume_command("mute"), 0)
        self.assertEqual(app_module.apply_volume_command("unmute"), 100)
        self.assertEqual(app_module.apply_volume_command("vol up"), 120)
        self.assertEqual(app_module.apply_volume_command("vol down"), 100)

    async def test_girlfriend_chatbot_reply_and_typing_delay(self):
        app_module.TYPING_DELAY_ENABLED = True
        delay = app_module.compute_typing_delay("Hii jaan kaise ho?")
        self.assertGreaterEqual(delay, 1.8)
        self.assertLessEqual(delay, 5.5)
        app_module.TYPING_DELAY_ENABLED = False

        chat_payload = {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "metadata": {"phone_number_id": "123456"},
                                "messages": [
                                    {
                                        "id": "wamid.123",
                                        "from": "918239900206",
                                        "type": "text",
                                        "text": {"body": "hi kya kar rahe ho"},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ]
        }
        with patch.object(app_module, "send_human_reply", new=AsyncMock()) as mock_human:
            resp = await app_module.webhook(FakeRequest(body_bytes=json.dumps(chat_payload).encode()))
            self.assertEqual(resp, {"status": "chatbot_replied"})
            await asyncio.sleep(0)
            mock_human.assert_awaited_once_with("123456", "918239900206", "hi kya kar rahe ho", "wamid.123")

        # Fallback reply when no AI key is configured
        fallback = await app_module.generate_ai_reply("hi kya kar rahe ho", "918239900206")
        all_pools = (
            app_module.GREETING_REPLIES
            + app_module.ACTIVITY_REPLIES
            + app_module.MEET_REPLIES
            + app_module.FOOD_REPLIES
            + app_module.GENERAL_REPLIES
        )
        self.assertIn(fallback, all_pools)
        self.assertNotIn("jaan", fallback.lower())
        self.assertNotIn("babu", fallback.lower())


if __name__ == "__main__":
    unittest.main()
