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
| **Settings** | `config.json` | Pace, deadline, voice, core hashtags. |

Each reel: 9-10 AI images (Cloudflare FLUX) → narration (Kokoro voice) → word-timed captions →
one 1080×1920 video with a title card → Instagram.

## Captions (the reel description)

Written by `pipeline/captions.py` so that people watch the reel instead of reading it:

1. `Part NNN — Title` (always the first line; the duplicate check relies on it)
2. a short teaser hook that sets up the episode without giving away how it ends
3. a question to comment on
4. what comes next and a follow line
5. search keywords, then at most five hashtags (`core_hashtags` from `config.json` plus the film/series and main character)

Gemini writes the hook, question, keywords and the two episode hashtags; a hook that repeats the
script is rejected. If Gemini is unavailable a plain template is used, so a caption never holds up
a reel. The narration and on-screen subtitles are not affected. Preview without posting:
Actions → *Diagnostics* → tests `captions`, variants `38 39 40`.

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
| Cloudflare's free daily image allowance runs out | Uses Pollinations for the remaining pictures (slower, lower quality) and tries Cloudflare again on the next reel. The allowance (10,000 units a day, about 58 per picture) is shared with every other project on the same Cloudflare account, and in practice it comes back about 24 hours after it was spent, not at midnight. `max_quota_pause_hours` (0 = off) can make a reel wait for the midnight reset instead. |
| A part is already on Instagram | Detected from the feed before every run; the journal is corrected, nothing is posted twice. |

## Secrets used (Settings → Secrets and variables → Actions)

`GEMINI_API_KEY`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN`,
`INSTAGRAM_ACCOUNT_ID`. The Instagram token is a 60-day token — when it expires, runs fail with
"access token is no longer valid"; create a new one and update the secret.

## Tests

`python -m unittest discover -s tests -v` (needs only `requests` and `pillow`).
The previous V4–V8 scripts and workflows are kept for reference in `legacy/`; they are not active.
