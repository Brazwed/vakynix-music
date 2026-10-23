import json
import unittest

from filhas.music.lavalink_client import LavalinkClient, LavalinkError, LavalinkTrack


class _Response:
    def __init__(self, status=204, payload=None):
        self.status = status
        self._payload = payload or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        return self._payload

    async def text(self):
        return ""


class _Message:
    def __init__(self, data):
        self.data = data


class _WebSocket:
    def __init__(self, messages):
        self.messages = messages

    def __aiter__(self):
        async def iterate():
            for message in self.messages:
                yield message
        return iterate()


class _Session:
    def __init__(self):
        self.patch_call = None
        self.ws_call = None
        self.websocket = _WebSocket([])

    def patch(self, url, **kwargs):
        self.patch_call = (url, kwargs)
        return _Response(status=204)

    async def ws_connect(self, url, **kwargs):
        self.ws_call = (url, kwargs)
        return self.websocket


class LavalinkTrackTests(unittest.TestCase):
    def test_parses_v4_track_payload(self):
        track = LavalinkTrack.from_payload({
            "encoded": "encoded-track",
            "info": {"title": "Test"},
            "pluginInfo": {"sourceName": "youtube"},
            "userData": {"requester": "123"},
        })

        self.assertEqual(track.encoded, "encoded-track")
        self.assertEqual(track.info["title"], "Test")
        self.assertEqual(track.plugin_info["sourceName"], "youtube")
        self.assertEqual(track.user_data["requester"], "123")

    def test_rejects_missing_encoded_track(self):
        with self.assertRaises(LavalinkError):
            LavalinkTrack.from_payload({"info": {"title": "Missing encoded"}})


class LavalinkSessionTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, session):
        return LavalinkClient(
            session,
            host="127.0.0.1",
            port=2333,
            password="test-password",
            bot_user_id=123,
        )

    async def test_websocket_resume_passes_previous_session_id(self):
        session = _Session()
        client = self.make_client(session)

        websocket = await client.connect_websocket(resume_session_id="previous-session")

        self.assertIs(websocket, session.websocket)
        url, kwargs = session.ws_call
        self.assertEqual(url, "ws://127.0.0.1:2333/v4/websocket")
        self.assertEqual(kwargs["headers"]["Session-Id"], "previous-session")
        self.assertEqual(kwargs["headers"]["Authorization"], "test-password")
        self.assertEqual(kwargs["heartbeat"], 30)

    async def test_ready_event_updates_session_id(self):
        session = _Session()
        session.websocket = _WebSocket([
            _Message(json.dumps({"op": "ready", "sessionId": "new-session", "resumed": False})),
            _Message(json.dumps({"op": "event", "type": "TrackStartEvent"})),
        ])
        client = self.make_client(session)

        events = [event async for event in client.events(session.websocket)]

        self.assertEqual(client.session_id, "new-session")
        self.assertEqual(events[0]["op"], "ready")
        self.assertEqual(events[1]["type"], "TrackStartEvent")


class LavalinkVoicePayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_payload_includes_channel_id_for_lavalink_v4(self):
        session = _Session()
        client = LavalinkClient(
            session,
            host="127.0.0.1",
            port=2333,
            password="test-password",
            bot_user_id=123,
        )
        client.session_id = "session-1"

        await client.update_voice(
            456,
            channel_id=789,
            token="voice-token",
            endpoint="voice.example.test",
            session_id="discord-session",
        )

        self.assertIsNotNone(session.patch_call)
        url, kwargs = session.patch_call
        self.assertEqual(
            url,
            "http://127.0.0.1:2333/v4/sessions/session-1/players/456",
        )
        self.assertEqual(kwargs["json"]["voice"]["channelId"], "789")
        self.assertEqual(kwargs["json"]["voice"]["token"], "voice-token")
        self.assertEqual(kwargs["json"]["voice"]["endpoint"], "voice.example.test")
        self.assertEqual(kwargs["json"]["voice"]["sessionId"], "discord-session")


if __name__ == "__main__":
    unittest.main()
