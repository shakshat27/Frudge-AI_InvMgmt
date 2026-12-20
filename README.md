# Frudge AI: Smart Fruit Basket

Point a camera at your fridge shelf or fruit basket. Frudge keeps a running inventory and shows:
- what's there,
- what goes off first,
- what you can cook with it, using the food that expires soonest first,
- what to buy.

```
photos ──► vision model ──► detections ──► reconciler ──► inventory (SQLite)
(1–3 per    (Gemini, JSON     "3 bananas,     merges noisy      │
 scan)       schema; or        ripe, 2 days"   scans over time   ├─► use soon
             offline fake)                                       ├─► recipes, ranked by what expires first
                                                                 └─► shopping list vs. your usual stock
```

## Why a reconciler

A vision model looking at a cluttered shelf gets things wrong in small ways. It:
- miscounts partly hidden fruit,
- misses the yogurt behind the milk,
- says "banana" in one scan and "Bananas (ripe)" in the next,
- now and then sees a lemon that isn't there.

If you trusted each scan as the truth, the inventory would flicker. Items would vanish and reappear, and recipes and shopping lists would jump around.

`reconcile.py` applies a few simple rules per location:

- **Names** are mapped to one canonical food: plurals, aliases (`curd` → yogurt, `capsicum` → bell pepper) and adjectives (`big red apples` → apple).
- **New items** are confirmed at once if the model is confident (≥ 0.75). Otherwise they wait for a second scan, and a one-off low-confidence sighting is dropped quietly.
- **Removal** only happens after an item is missing from **two** scans in a row.
- **Counts** follow the latest scan that saw the item.
- **Expiry** is set when an item is first seen:
  - It starts from the food's shelf life for that place (fridge or counter).
  - Ripeness shortens it, but only for fruit that keeps ripening after purchase, such as bananas, mangoes and avocados.
  - After that, expiry only ever moves earlier. Later scans can shorten it if the model's days-left estimate is sooner or the item looks riper.
- **Manual corrections** (quantity, days left, used up) override the scans.

## Eval

`frudge eval` runs offline, needs no API, and has two parts.

**Name normalisation:** 32/32 name variants map to the right food.

**Reconciliation vs. trusting the latest scan:** 900 simulated scans across 30 households. Food is eaten, runs out and is restocked between scans. Each scan is a noisy observation of the true inventory:
- an item is missed 12% of the time,
- a count of 2 or more is off by one 25% of the time,
- the name comes back as a variant 30% of the time,
- a low-confidence phantom item appears in 10% of scans, and a confident one in 2%.

| metric | latest scan | reconciled |
| --- | ---: | ---: |
| item F1 (is it there?) | 0.918 | **0.940** |
| items with the exact count | 71.2% | **76.4%** |
| count error (mean absolute) | 0.52 | **0.30** |
| real items missing, per scan | 0.37 | **0.08** |
| phantom items, per scan | **0.12** | 0.28 |
| presence flips (truth: 553) | 1215 | **615** |

There are two trade-offs:

- **More phantom items.** Waiting for a second missed scan before removing something means a finished item lingers one scan longer. The eval shows the other settings:
  - removing after **one** miss cuts phantoms to 0.02 but loses 0.37 real items per scan;
  - removing after **three** misses is worse on both.
- **No count smoothing.** I tried smoothing counts (the median of the last three scans) and it lost: food is eaten often enough that the lag cost more than the noise it removed. So counts simply follow the latest sighting.

The noise rates are my assumptions, not measurements of Gemini. This eval tests the bookkeeping, not recognition. No live model eval has been run.

## Run it

```bash
python -m venv .venv && .venv/Scripts/activate      # or source .venv/bin/activate
pip install -e ".[dev]"
frudge demo --fresh                                 # a scripted week of scans, offline
FRUDGE_DATA_DIR=data/demo frudge serve              # http://127.0.0.1:8000
```

The demo week is built to exercise each rule:
- a plural name,
- a low-confidence lemon that never comes back,
- bananas going overripe,
- milk that disappears from two fridge scans and lands on the shopping list.

**The offline provider can't see.** It only reads the item list that `frudge demo` embeds in its own images. It refuses real photos with an error, so a real photo can never be read as "nothing here" and wipe the inventory.

### Using Gemini on real photos

Frudge is **offline by default**. A key on its own never turns on paid calls; you have to opt in:

```bash
# .env
FRUDGE_PROVIDER=gemini
GOOGLE_API_KEY=...
FRUDGE_MODEL=gemini-3.5-flash-lite     # default
```

How a scan is sent:
- **Images.** Each scan sends 1–3 photos to `generateContent`. The photos are first re-encoded to JPEG at 1280 px or less, which strips EXIF and GPS data.
- **Response format.** The answer must match a JSON schema. A truncated, blocked or malformed answer fails the scan with the reason, and nothing is recorded.
- **Cost.** Every scan is one API call, and the page header shows which provider is active. There is no auto-capture loop.

| Variable | Default | |
| --- | --- | --- |
| `FRUDGE_PROVIDER` | `fake` | `fake` or `gemini` |
| `GOOGLE_API_KEY` | | required for `gemini` (`GEMINI_API_KEY` also works) |
| `FRUDGE_MODEL` | `gemini-3.5-flash-lite` | Gemini 3/4 models get `thinkingLevel: low`; 2.5 models get a thinking budget |
| `FRUDGE_DATA_DIR` | `data` | SQLite database and scanned images |
| `FRUDGE_GROCERY_URL` | Zepto search | shopping-list link template with `{query}`; empty for no links |
| `FRUDGE_HOST` / `FRUDGE_PORT` | `127.0.0.1` / `8000` | |

## What else is in it

- **Recipes.** There's a built-in list of 25 everyday dishes. A dish is suggested when you have its ingredients, or all but one. Dishes that use food expiring soonest rank first, and expired food is never suggested. This runs offline and costs nothing.
- **Shopping list.** Set your usual stock ("eggs 6, milk 1"). Anything below that, or expired, goes on the list with a grocery search link. Frudge never places orders.
- **Shelf life.** [`foods.json`](src/frudge/data/foods.json) covers 40 foods with rough household shelf-life defaults for the fridge and the counter. These are not food-safety guidance. Every item's days-left can be corrected in the app.
- **Safety.**
  - Uploaded file names are never used: images are stored under their SHA-256 hash.
  - Uploads are checked: JPEG, PNG or WebP only, 10 MB at most, with a pixel-count limit to block decompression bombs.
  - The server binds to `127.0.0.1`.
  - POST, PUT and PATCH requests from another origin are refused.
  - The UI never inserts model or server text as HTML.

## API

| | |
| --- | --- |
| `POST /api/scans` | multipart `files` (1–3) + `location` (`fridge` / `counter`) |
| `GET /api/inventory` | items with days left and freshness, plus the use-soon list |
| `PATCH /api/items/{id}` | `{quantity}`, `{days_left}` or `{status: "gone"}` |
| `POST /api/items` | add by hand: `{name, quantity, location}` |
| `GET /api/recipes` · `GET /api/shopping` | |
| `GET`, `PUT /api/par` | usual stock: `{levels: {"egg": 6}}` |
| `GET /api/scans` · `GET /api/events` | history |

## Tests

```bash
pytest       # 49 tests; Gemini runs against a mocked HTTP transport, never the network
frudge eval
```

## History

The 2024 version was a webcam page that posted a frame to a Flask server every 30 seconds. The server passed it to Gemini 1.5 Pro and pasted the answer into the page. That model has since been retired, so the old version no longer runs, and it also had security problems:
- uploads were saved under the client's own filename,
- Flask ran with `debug=True` on `0.0.0.0`,
- the model's text was inserted as HTML.

This version replaces it. The original is in the git history.

## Team

Akshat Sharma, [akioin11](https://github.com/akioin11)

## License

MIT
