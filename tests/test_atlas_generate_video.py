import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "skills/claude-gif/scripts/atlas_generate_video.py"
SPEC = importlib.util.spec_from_file_location("atlas_generate_video", SCRIPT)
assert SPEC and SPEC.loader
atlas = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = atlas
SPEC.loader.exec_module(atlas)


class AtlasVideoClientTests(unittest.TestCase):
    def test_submits_once_then_polls_locally_constructed_result_url(self):
        responses = [
            {"id": "request/1", "status": "created", "outputs": []},
            {"id": "request/1", "status": "processing", "outputs": []},
            {
                "id": "request/1",
                "status": "completed",
                "outputs": ["https://cdn.example/video.mp4"],
            },
        ]

        with patch.object(atlas, "_json_request", side_effect=responses) as request:
            client = atlas.AtlasVideoClient(
                "test-key",
                base_url="https://api.example/api/v1/",
                poll_interval=0,
                max_polls=3,
            )
            output, request_id = client.generate(
                "a candle flame looping",
                duration=4,
                aspect_ratio="9:16",
                resolution="720p",
                seed=42,
            )

        self.assertEqual(output, "https://cdn.example/video.mp4")
        self.assertEqual(request_id, "request/1")
        post_calls = [
            call
            for call in request.call_args_list
            if call.kwargs.get("method") == "POST"
        ]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(
            request.call_args_list[1].args[0],
            "https://api.example/api/v1/model/result/request%2F1",
        )
        self.assertEqual(
            request.call_args_list[0].kwargs["payload"],
            {
                "model": "google/veo3.1-fast/text-to-video",
                "prompt": "a candle flame looping",
                "aspect_ratio": "9:16",
                "duration": 4,
                "resolution": "720p",
                "generate_audio": False,
                "seed": 42,
            },
        )

    def test_terminal_failure_does_not_resubmit(self):
        with patch.object(
            atlas,
            "_json_request",
            return_value={"id": "request-1", "status": "failed", "error": "unsafe prompt"},
        ) as request:
            client = atlas.AtlasVideoClient("test-key", poll_interval=0)
            with self.assertRaisesRegex(atlas.AtlasVideoError, "unsafe prompt"):
                client.generate("prompt")

        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.kwargs["method"], "POST")

    def test_high_resolution_requires_eight_seconds_before_submit(self):
        with patch.object(atlas, "_json_request") as request:
            client = atlas.AtlasVideoClient("test-key", poll_interval=0)
            with self.assertRaisesRegex(atlas.AtlasVideoError, "require an 8-second"):
                client.generate("prompt", resolution="1080p", duration=4)

        request.assert_not_called()

    def test_missing_api_key_is_rejected(self):
        with self.assertRaisesRegex(atlas.AtlasVideoError, "ATLASCLOUD_API_KEY"):
            atlas.AtlasVideoClient("")


if __name__ == "__main__":
    unittest.main()
