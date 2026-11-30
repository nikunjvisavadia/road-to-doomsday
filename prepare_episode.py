
"""V7.2: Approved narration, detailed API diagnostics and local image recovery."""

import os
import json
import base64
import re
import hashlib
import time
import random
import io

from pathlib import Path
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from PIL import Image


# =========================
# CONFIGURATION
# =========================

SCENE_COUNT = 10
FLUX_STEPS = 4
MAX_ATTEMPTS = 5
MAX_RETRY_DELAY = 120

GEMINI_MODEL = "gemini-3.1-flash-lite"
CLOUDFLARE_MODEL = "@cf/black-forest-labs/flux-1-schnell"


# =========================
# APPROVED EPISODES
# =========================

def load_episode(part, path=Path("episodes.json")):

    records = json.loads(
        path.read_text(encoding="utf-8-sig")
    )

    if not isinstance(records, list):
        raise ValueError("Invalid episodes.json")

    if sorted(r["part"] for r in records) != list(range(1, 201)):
        raise ValueError(
            "Expected approved episodes 1-200 exactly once"
        )

    if not 1 <= part <= 200:
        raise ValueError("Part must be 1-200")

    return next(
        r for r in records if r["part"] == part
    )


# =========================
# NARRATION SPLITTING
# =========================

def split_narration(text, count=SCENE_COUNT):

    words = text.split()
    n = len(words)

    if n < count:
        raise ValueError("Narration too short")

    cuts = [0]

    for i in range(1, count):

        ideal = round(n * i / count)

        lo = max(cuts[-1] + 1, ideal - 2)

        hi = min(
            n - (count - i),
            ideal + 2
        )

        cuts.append(
            min(
                range(lo, hi + 1),
                key=lambda j: (
                    abs(j - ideal) + (
                        0 if re.search(
                            r"[.!?,;:]$",
                            words[j - 1]
                        ) else 2
                    ),
                    abs(j - ideal)
                )
            )
        )

    cuts.append(n)

    result = [
        " ".join(words[a:b])
        for a, b in zip(cuts, cuts[1:])
    ]

    assert " ".join(result) == " ".join(text.split())

    return result


# =========================
# SAFE ERROR LOGGING
# =========================

def redact(text):

    text = str(text)

    for name in (
        "GEMINI_API_KEY",
        "CF_TOKEN",
        "CF_ACCOUNT",
        "IG_TOKEN",
        "GH_TOKEN"
    ):

        value = os.environ.get(name)

        if value:
            text = text.replace(value, "[REDACTED]")

    return text


def get_error_codes(response):

    codes = set()

    try:

        payload = response.json()

        for error in payload.get("errors", []):

            if isinstance(error, dict):
                codes.add(str(error.get("code", "")))

    except (ValueError, AttributeError, TypeError):
        pass

    return codes


def log_api_error(response, provider):

    print(
        f"\n[{provider}] API request failed",
        flush=True
    )

    print(
        "HTTP status:",
        response.status_code,
        flush=True
    )

    print(
        "API error response:",
        redact(response.text[:2000]),
        flush=True
    )

    print(
        "Retry-After:",
        response.headers.get("Retry-After", "Not provided"),
        flush=True
    )

    print(
        "CF-Ray:",
        response.headers.get("CF-Ray", "Not provided"),
        flush=True
    )


# =========================
# RETRY HANDLING
# =========================

def retry_after_seconds(value):

    if not value:
        return 0

    try:
        return max(0, float(value))

    except ValueError:
        pass

    try:

        retry_time = parsedate_to_datetime(value)

        if retry_time.tzinfo is None:
            retry_time = retry_time.replace(
                tzinfo=timezone.utc
            )

        return max(
            0,
            (
                retry_time -
                datetime.now(timezone.utc)
            ).total_seconds()
        )

    except (ValueError, TypeError, OverflowError):
        return 0


def post_with_retry(
    url,
    *,
    provider="API",
    attempts=MAX_ATTEMPTS,
    **kwargs
):

    for attempt in range(1, attempts + 1):

        try:

            response = requests.post(url, **kwargs)

            if response.ok:
                return response

            log_api_error(response, provider)

            codes = get_error_codes(response)

            # Confirmed Cloudflare daily free quota exhaustion.

            if provider == "Cloudflare" and "3036" in codes:

                raise RuntimeError(
                    "CLOUDFLARE_DAILY_QUOTA_EXHAUSTED: "
                    "Daily free neuron allocation exhausted. "
                    "Retry after the quota resets."
                )

            # Authentication and permanent request errors.

            if response.status_code not in (
                429, 500, 502, 503, 504
            ):

                response.raise_for_status()

            if attempt == attempts:

                response.raise_for_status()

            retry_after = retry_after_seconds(
                response.headers.get("Retry-After", "")
            )

            # Rate limiting gets a longer delay.

            base_delay = (
                15 if response.status_code == 429 else 5
            )

            delay = max(
                base_delay * 2 ** (attempt - 1),
                retry_after
            )

            reason = f"HTTP {response.status_code}"

        except (
            requests.ConnectionError,
            requests.Timeout
        ) as exc:

            print(
                f"[{provider}] {type(exc).__name__}",
                flush=True
            )

            if attempt == attempts:
                raise

            delay = 5 * 2 ** (attempt - 1)

            reason = type(exc).__name__

        if delay > MAX_RETRY_DELAY:

            raise RuntimeError(
                f"{provider}: Provider requires a long "
                "cooldown. Retry in a later workflow."
            )

        delay = min(
            MAX_RETRY_DELAY,
            delay + random.uniform(0, 2)
        )

        print(
            f"[{provider}] {reason}: "
            f"attempt {attempt}/{attempts}; "
            f"retry in {delay:.1f}s",
            flush=True
        )

        time.sleep(delay)

    raise RuntimeError(f"{provider}: All attempts failed")


# =========================
# IMAGE VALIDATION
# =========================

def valid_image(path):

    if not path.exists():
        return False

    try:

        with Image.open(path) as image:

            image.verify()

        return True

    except (OSError, ValueError):

        return False


def save_image(encoded_image, path):

    raw = base64.b64decode(encoded_image)

    temporary_path = path.with_suffix(".tmp")

    try:

        with Image.open(io.BytesIO(raw)) as image:

            image.convert("RGB").save(
                temporary_path,
                format="JPEG",
                quality=95
            )

        if not valid_image(temporary_path):

            raise RuntimeError(
                "Generated image failed validation"
            )

        temporary_path.replace(path)

    finally:

        temporary_path.unlink(missing_ok=True)


# =========================
# GEMINI VISUAL PROMPTS
# =========================

def generate_prompts(record, chunks):

    prompt = f"""
You are the visual director for an unofficial Marvel recap.

The narration is approved and immutable.

Return JSON with a single key image_prompts,
an array of exactly {SCENE_COUNT} nonempty strings,
one for each numbered narration segment in order.

Design original cinematic fan illustrations
that faithfully depict the specific events described.

Keep character appearance and costume consistent.
Vary shot size and camera angle.
Use vertical composition.
No text, logos, captions or watermarks.

Do not invent story events or depict
future speculation as fact.

Intro or teaser may use atmospheric imagery
of the relevant character.

Do not return narration.
"""

    prompt += json.dumps(
        {
            "title": record["title"],
            "source_titles": record["source_titles"],
            "segments": chunks
        },
        ensure_ascii=False
    )

    print(
        "Requesting visual prompts from Gemini...",
        flush=True
    )

    response = post_with_retry(
        "https://generativelanguage.googleapis.com/"
        f"v1beta/models/{GEMINI_MODEL}:generateContent",
        provider="Gemini",
        headers={
            "x-goog-api-key": os.environ["GEMINI_API_KEY"]
        },
        json={
            "contents": [
                {
                    "parts": [
                        {"text": prompt}
                    ]
                }
            ],
            "generationConfig": {
                "responseMimeType": "application/json"
            }
        },
        timeout=120
    )

    result = response.json()

    text = "".join(
        p.get("text", "")
        for p in result["candidates"][0]["content"]["parts"]
        if not p.get("thought", False)
    )

    prompts = json.loads(text)["image_prompts"]

    if (
        not isinstance(prompts, list)
        or len(prompts) != SCENE_COUNT
        or any(
            not isinstance(p, str) or not p.strip()
            for p in prompts
        )
    ):

        raise ValueError(
            f"Expected exactly {SCENE_COUNT} image prompts"
        )

    print("Gemini prompts ready.", flush=True)

    return prompts


# =========================
# LOCAL GENERATION CACHE
# =========================

def get_prompts(record, chunks, part, fingerprint):

    cache_path = Path("work/generation_cache.json")

    if cache_path.exists():

        try:

            cache = json.loads(
                cache_path.read_text(encoding="utf-8")
            )

            prompts = cache["prompts"]

            if (
                cache["part"] == part
                and cache["fingerprint"] == fingerprint
                and isinstance(prompts, list)
                and len(prompts) == SCENE_COUNT
                and all(
                    isinstance(p, str) and p.strip()
                    for p in prompts
                )
            ):

                print(
                    "Reusing cached Gemini prompts.",
                    flush=True
                )

                return prompts

        except (ValueError, KeyError, TypeError):
            pass

    # Remove images belonging to a different generation.

    for path in Path("work").glob("scene_*.jpg"):

        path.unlink(missing_ok=True)

    prompts = generate_prompts(record, chunks)

    cache_path.write_text(
        json.dumps(
            {
                "part": part,
                "fingerprint": fingerprint,
                "prompts": prompts
            },
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    return prompts


# =========================
# MAIN GENERATION
# =========================

def main():

    part = int(os.environ["PART"])

    record = load_episode(part)

    narration = record["narration"]

    chunks = split_narration(narration)

    Path("output").mkdir(exist_ok=True)
    Path("work").mkdir(exist_ok=True)

    print("\n================================")
    print("ROAD TO DOOMSDAY V7.2")
    print(f"Episode: Part {part:03d}")
    print(f"Title: {record['title']}")
    print(f"Scenes: {SCENE_COUNT}")
    print(f"Model: {CLOUDFLARE_MODEL}")
    print("================================\n", flush=True)

    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "record": record,
                "scene_count": SCENE_COUNT,
                "steps": FLUX_STEPS,
                "gemini": GEMINI_MODEL,
                "image_model": CLOUDFLARE_MODEL,
                "version": "7.2"
            },
            sort_keys=True,
            ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()

    prompts = get_prompts(
        record,
        chunks,
        part,
        fingerprint
    )

    caption = (
        f"Part {part:03d} — {record['title']}"
        f"\n\n{record['body']}"
    )

    if part < 200:

        caption += (
            f"\n\n{record['teaser']}"
            f" Follow for Part {part + 1}."
        )

    caption += (
        "\n\n#AvengersDoomsday #MCU "
        "#MarvelRecap #RoadToDoomsday"
        "\n\nUnofficial fan series. "
        "AI-generated illustrations."
    )

    scenes = [
        {
            "narration": segment,
            "image_prompt": prompt
        }
        for segment, prompt in zip(chunks, prompts)
    ]

    assert (
        " ".join(s["narration"] for s in scenes)
        == " ".join(narration.split())
    )

    data = {
        "part": part,
        "title": record["title"],
        "caption": caption,
        "hashtags": [
            "#AvengersDoomsday",
            "#MCU",
            "#MarvelRecap",
            "#RoadToDoomsday"
        ],
        "scenes": scenes,
        "source_titles": record["source_titles"],
        "source_urls": record.get("source_urls", []),
        "narration_sha256": hashlib.sha256(
            narration.encode()
        ).hexdigest()
    }

    Path("output/episode.json").write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    Path("output/script.txt").write_text(
        narration,
        encoding="utf-8"
    )

    Path("output/caption.txt").write_text(
        caption,
        encoding="utf-8"
    )

    generated = 0
    reused = 0

    for i, scene in enumerate(scenes):

        path = Path(f"work/scene_{i}.jpg")

        if valid_image(path):

            reused += 1

            print(
                f"Scene {i + 1}/{SCENE_COUNT}: "
                "reusing existing image",
                flush=True
            )

            continue

        print(
            f"Scene {i + 1}/{SCENE_COUNT}: "
            "requesting Cloudflare image",
            flush=True
        )

        response = post_with_retry(
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{os.environ['CF_ACCOUNT']}/ai/run/"
            f"{CLOUDFLARE_MODEL}",
            provider="Cloudflare",
            headers={
                "Authorization":
                f"Bearer {os.environ['CF_TOKEN']}"
            },
            json={
                "prompt": scene["image_prompt"],
                "steps": FLUX_STEPS
            },
            timeout=120
        )

        result = response.json()

        save_image(
            result["result"]["image"],
            path
        )

        generated += 1

        print(
            f"Scene {i + 1}/{SCENE_COUNT}: "
            "image generated successfully",
            flush=True
        )

        # Small delay to avoid rapid consecutive requests.

        if i < SCENE_COUNT - 1:

            time.sleep(3)

    print("\n================================")
    print(f"Part {part:03d} preparation completed")
    print(f"New images generated: {generated}")
    print(f"Existing images reused: {reused}")
    print(f"Narration words: {len(narration.split())}")
    print("Approved narration preserved.")
    print("================================", flush=True)


if __name__ == "__main__":

    main()
