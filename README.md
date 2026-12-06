# Road to Doomsday — Autopilot

Publishes the 200-part "Things you should know before watching Avengers Doomsday" series to
Instagram (@themarveltimeline) on its own: one reel roughly every 90 minutes, each 45–60 seconds.

## How it works

| Piece | Where | What it does |
|---|---|---|
| **Clock** | Cloudflare Worker (repo `road-to-doomsday-v74-production`) | Every 5 minutes checks whether a part is due or a failed run needs another try, and starts the workflow below. It never stops for "manual review". |
| **Autopilot** | `.github/workflows/autopilot.yml` → `pipeline/` | One run = publish the part whose slot is open **and** prepare the following part, so the next slot only has to upload. |
| **Journal** | `publication_state.json` | Which parts are live, and when the next slot opens (`schedule.next_due_at`). |
| **Scripts** | `episodes.json` | The 200 approved narrations and captions. |
| **Settings** | `config.json` | Pace, deadline, voice, hashtags. |

Each reel: 9-10 AI images (Cloudflare FLUX) → narration (Kokoro voice) → word-timed captions →
one 1080×1920 video with a title card → Instagram.

## Switches

- **Pause everything:** set the repository variable `AUTO_PUBLISH` to `false`
  (Settings → Secrets and variables → Actions → Variables). Set it back to `true` to resume —
  the clock picks up where it stopped and tightens the gap if needed to still finish on time.
- **Change the pace or deadline:** edit `config.json` (`target_interval_minutes`, `deadline_utc`).
  The gap is normally the target; it only shrinks (never below `min_interval_minutes`) when that is
  the only way to publish every remaining part before the deadline.
- **Run it by hand:** Actions → *Road to Doomsday - Autopilot* → Run workflow.
  `mode = prepare` builds the next reel without posting; tick *keep_video* to download it.

## What happens when something fails

| Problem | What the system does |
|---|---|
| Instagram rejects or stalls an upload | Re-sends the file to the same container, then tries again inside the same run, alternating two upload routes, up to five times. |
| A run fails anyway | The clock retries after 5, 10, 20, then every 30 minutes (hourly after eight failures in a row) — indefinitely. |
| Gemini (scene prompts) is down | Falls back to two other Gemini models, then to prompts built from the script. |
| An image is refused by the provider | Replaces that scene with a calmer establishing shot. |
| Cloudflare's free daily image allowance runs out | Within 3 hours of the 00:00 UTC reset it waits for the reset (`max_quota_pause_hours`); earlier in the day it uses Pollinations (slower, lower quality). The lost time is made up by a slightly shorter gap. |
| A part is already on Instagram | Detected from the feed before every run; the journal is corrected, nothing is posted twice. |

## Secrets used (Settings → Secrets and variables → Actions)

`GEMINI_API_KEY`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN`,
`INSTAGRAM_ACCOUNT_ID`. The Instagram token is a 60-day token — when it expires, runs fail with
"access token is no longer valid"; create a new one and update the secret.

## Tests

`python -m unittest discover -s tests -v` (needs only `requests` and `pillow`).
The previous V4–V8 scripts and workflows are kept for reference in `legacy/`; they are not active.
