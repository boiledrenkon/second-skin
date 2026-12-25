"""Summary packing and voice reply files; no model or TTS calls."""
import tempfile
import unittest
from unittest import mock

import elevenlabs

from src.experimental import studio


def node(n, content="mountains rivers castles discussion "):
    return {"name": f"user{n}x", "content": content * 4}


class StudioTest(unittest.TestCase):
    def test_every_message_reaches_the_prompts(self):
        loads = studio.chop([node(n) for n in range(200)])
        self.assertGreater(len(loads), 1)
        self.assertLessEqual(max(map(len, loads)), studio.ROBO_LIMIT)
        for n in range(200):
            self.assertEqual(sum(f"user{n}x@" in load for load in loads), 1)

    def test_nothing_usable_makes_no_model_call(self):
        with mock.patch.object(studio, "complete") as complete, \
             mock.patch.object(studio, "writer") as writer:
            studio.summaries([{"name": "u", "content": "short"}])
        complete.assert_not_called()
        writer.assert_not_called()

    def test_voice_replies_do_not_overwrite_each_other(self):
        with tempfile.TemporaryDirectory() as scratch, \
             mock.patch.object(studio, "AUDIO_DIR", scratch), \
             mock.patch.object(studio, "complete", return_value="hi"), \
             mock.patch.object(elevenlabs, "get_api_key", return_value="key"), \
             mock.patch.object(elevenlabs, "generate", return_value=b"mp3"), \
             mock.patch.object(elevenlabs, "save"):
            self.assertNotEqual(studio.go("u", "m"), studio.go("u", "m"))


if __name__ == "__main__":
    unittest.main()
