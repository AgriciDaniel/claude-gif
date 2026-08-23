#!/usr/bin/env python3
"""Generate a Veo video through Atlas Cloud without retrying submissions."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


ATLAS_BASE_URL = "https://api.atlascloud.ai/api/v1"
ATLAS_MODEL = "google/veo3.1-fast/text-to-video"


class AtlasVideoError(RuntimeError):
    """Raised when Atlas Cloud cannot produce a downloadable video."""


def _json_request(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    api_key: str,
    timeout: float = 60,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise AtlasVideoError(f"Atlas Cloud HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise AtlasVideoError(f"Atlas Cloud request failed: {error.reason}") from error
    except json.JSONDecodeError as error:
        raise AtlasVideoError("Atlas Cloud returned invalid JSON.") from error

    if not isinstance(result, dict):
        raise AtlasVideoError("Atlas Cloud returned an unexpected response.")
    code = result.get("code")
    if code is not None and code not in (0, 200):
        raise AtlasVideoError(
            f"Atlas Cloud request failed: {result.get('message') or code}"
        )
    return result


def _prediction_data(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data")
    return data if isinstance(data, dict) else response


class AtlasVideoClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = ATLAS_BASE_URL,
        poll_interval: float = 5,
        max_polls: int = 120,
    ) -> None:
        if not api_key:
            raise AtlasVideoError("Set ATLASCLOUD_API_KEY before generating video.")
        if poll_interval < 0:
            raise AtlasVideoError("Poll interval cannot be negative.")
        if max_polls < 1:
            raise AtlasVideoError("Max polls must be at least 1.")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.poll_interval = poll_interval
        self.max_polls = max_polls

    def generate(
        self,
        prompt: str,
        *,
        duration: int = 4,
        aspect_ratio: str = "16:9",
        resolution: str = "720p",
        generate_audio: bool = False,
        negative_prompt: str | None = None,
        seed: int | None = None,
    ) -> tuple[str, str]:
        if not prompt.strip():
            raise AtlasVideoError("Prompt cannot be empty.")
        if duration not in (4, 6, 8):
            raise AtlasVideoError("Duration must be 4, 6, or 8 seconds.")
        if aspect_ratio not in ("16:9", "9:16"):
            raise AtlasVideoError("Aspect ratio must be 16:9 or 9:16.")
        if resolution not in ("720p", "1080p", "4k"):
            raise AtlasVideoError("Resolution must be 720p, 1080p, or 4k.")
        if resolution in ("1080p", "4k") and duration != 8:
            raise AtlasVideoError("1080p and 4k generation require an 8-second duration.")

        payload: dict[str, Any] = {
            "model": ATLAS_MODEL,
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
            "duration": duration,
            "resolution": resolution,
            "generate_audio": generate_audio,
        }
        if negative_prompt:
            payload["negative_prompt"] = negative_prompt
        if seed is not None:
            payload["seed"] = seed

        # A generation request is intentionally submitted exactly once.
        prediction = _prediction_data(
            _json_request(
                f"{self.base_url}/model/generateVideo",
                method="POST",
                payload=payload,
                api_key=self.api_key,
            )
        )
        request_id = prediction.get("id")
        if not isinstance(request_id, str) or not request_id:
            raise AtlasVideoError("Atlas Cloud response did not include a request ID.")

        for poll_number in range(self.max_polls + 1):
            status = str(prediction.get("status", "")).lower()
            if status == "completed":
                outputs = prediction.get("outputs")
                if not isinstance(outputs, list) or not outputs or not isinstance(outputs[0], str):
                    raise AtlasVideoError("Atlas Cloud completed without a video output.")
                return outputs[0], request_id
            if status in ("failed", "timeout", "canceled", "cancelled"):
                detail = prediction.get("error") or prediction.get("message") or "unknown error"
                raise AtlasVideoError(f"Atlas Cloud generation {status}: {detail}")
            if poll_number == self.max_polls:
                raise AtlasVideoError("Atlas Cloud generation exceeded the polling limit.")

            if self.poll_interval:
                time.sleep(self.poll_interval)
            prediction = _prediction_data(
                _json_request(
                    f"{self.base_url}/model/result/{urllib.parse.quote(request_id, safe='')}",
                    api_key=self.api_key,
                )
            )

        raise AtlasVideoError("Atlas Cloud generation did not complete.")


def download_video(url: str, output: Path, *, overwrite: bool = False) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise AtlasVideoError("Atlas Cloud output URL must use HTTPS.")
    if output.exists() and not overwrite:
        raise AtlasVideoError(f"Output already exists: {output}")

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            if urllib.parse.urlparse(response.geturl()).scheme != "https":
                raise AtlasVideoError("Atlas Cloud output redirected to a non-HTTPS URL.")
            with tempfile.NamedTemporaryFile(
                prefix=f".{output.name}.", suffix=".tmp", dir=output.parent, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                shutil.copyfileobj(response, temporary)
        os.replace(temporary_path, output)
        temporary_path = None
    except urllib.error.HTTPError as error:
        raise AtlasVideoError(f"Video download failed with HTTP {error.code}.") from error
    except urllib.error.URLError as error:
        raise AtlasVideoError(f"Video download failed: {error.reason}") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--duration", type=int, choices=(4, 6, 8), default=4)
    parser.add_argument("--aspect-ratio", choices=("16:9", "9:16"), default="16:9")
    parser.add_argument("--resolution", choices=("720p", "1080p", "4k"), default="720p")
    parser.add_argument("--generate-audio", action="store_true")
    parser.add_argument("--negative-prompt")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--poll-interval", type=float, default=5)
    parser.add_argument("--max-polls", type=int, default=120)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        client = AtlasVideoClient(
            os.environ.get("ATLASCLOUD_API_KEY", ""),
            poll_interval=args.poll_interval,
            max_polls=args.max_polls,
        )
        output_url, request_id = client.generate(
            args.prompt,
            duration=args.duration,
            aspect_ratio=args.aspect_ratio,
            resolution=args.resolution,
            generate_audio=args.generate_audio,
            negative_prompt=args.negative_prompt,
            seed=args.seed,
        )
        download_video(output_url, args.output, overwrite=args.overwrite)
        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": "atlascloud",
                    "model": ATLAS_MODEL,
                    "request_id": request_id,
                    "output": str(args.output.resolve()),
                }
            )
        )
        return 0
    except AtlasVideoError as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
