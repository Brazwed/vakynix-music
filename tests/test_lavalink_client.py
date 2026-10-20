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


class _Session:
    def __init__(self):
        self.patch_call = None

    def patch(self, url, **kwargs):
        self.patch_call = (url, kwargs)
        return _Response(status=204)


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
