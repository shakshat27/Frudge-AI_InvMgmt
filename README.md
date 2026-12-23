# Frudge AI: Smart Fruit Basket

Point a camera at your fridge shelf or fruit basket. Frudge keeps a running inventory and shows:
- what's there,
- what goes off first,
- what you can cook with it, using the food that expires soonest first,
- what to buy.

```
photos ──► vision model ──► detections ──► reconciler ──► inventory (SQLite)
(1–3 per    (Ollama, on       "3 bananas,     merges noisy      │
 scan)       your machine;     ripe, 2 days"   scans over time   ├─► use soon
             or offline fake)                                    ├─► recipes, ranked by what expires first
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

- **Names** are mapped to one canonical food: plurals, aliases (`curd` → yogurt, `capsicum` → bell pepper) and harmless adjectives (`big red apples` → apple). Words that change how long food keeps are not dropped: `boiled eggs` are not eggs and `peanut butter` is not butter.
- **Photos of one scan may overlap.** Counts add up within a photo; across photos each food gets its highest count from any one photo. The same food split over two shelves in two photos is therefore undercounted.
- **New items** are confirmed at once, unless the model itself is unsure (confidence below 0.75). Then they wait for a second scan, and a one-off sighting is dropped quietly. High confidence is not treated as evidence, because vision models are often sure of things that aren't there.
- **Removal** only happens after an item is missing from **two** scans in a row. After the first miss the app marks it "not seen in the last scan". Items added by hand that no scan has ever seen stay until you remove them.
- **A scan that finds no food at all** changes nothing: a bad photo is far more likely than everything being eaten at once.
- **Counts** follow the latest scan that saw the item.
- **Expiry** errs on the early side:
  - It starts from the food's shelf life for that place (fridge or counter) when the item is first seen. Fridge food found on the counter, like milk or chicken, gets two hours. Food that isn't in the table gets 3 days in the fridge and 2 on the counter, because it could be leftovers.
  - Ripeness can shorten it, but never lengthen it. "Ripe" only counts against fruit that keeps ripening after purchase, such as bananas, mangoes and avocados.
  - Scans only ever move the date earlier. This includes an item that disappears and comes back: it may have been hidden all along, so it keeps its old date.
  - Food that is new in one place takes the date of the same food in the other place if that is earlier, in case it was moved.
  - The price of this caution: food you really did buy again can show an old date, even *expired*, until you press *new one*. Pressing *used up* when something is finished avoids that.
- **Your corrections:** you can set the quantity or the days left, or mark an item *used up* or *new one* (a fresh purchase, which restarts the date). Only you can move a date later. Later scans can still update the count or shorten the date. An edit made while a scan is running wins over that scan.

## Eval

`frudge eval` runs offline with no model, and has two parts.

**Name normalisation:** 32/32 name variants map to the right food.

**Reconciliation vs. trusting the latest scan:** 900 simulated scans across 30 households, for each of three guesses at how wrong a model might be. Food is eaten, runs out and is restocked between scans.

| assumed mistakes | careful | overconfident | sloppy |
| --- | ---: | ---: | ---: |
| an item is missed | 12% | 12% | 25% |
| a count of 2 or more is off by one | 25% | 25% | 40% |
| a phantom item appears, with low confidence (per scan) | 10% | 0% | 0% |
| a phantom item appears, with high confidence (per scan) | 2% | 12% | 30% |

Results, latest scan → reconciled:

| metric | careful | overconfident | sloppy |
| --- | ---: | ---: | ---: |
| item F1 (is it there?) | 0.918 → **0.940** | 0.913 → **0.921** | 0.777 → **0.822** |
| items with the exact count | 71.2% → **76.4%** | 71.4% → **77.7%** | 52.5% → **61.8%** |
| count error (mean absolute) | 0.52 → **0.30** | 0.55 → **0.29** | 1.03 → **0.64** |
| real items missing, per scan | 0.37 → **0.08** | 0.45 → **0.09** | 0.85 → **0.31** |
| phantom items, per scan | **0.12** → 0.28 | **0.12** → 0.46 | **0.30** → 0.76 |
| presence flips | 1215 → **615** (truth: 553) | 1342 → **760** (truth: 555) | 1867 → **1168** (truth: 563) |

**The cost is phantom items.** A finished item lingers one scan longer, and so does anything the model confidently made up. I compared alternatives on separate random seeds, not the ones reported above:
- Removing after **one** miss cuts phantoms (0.27 → 0.02 per scan in the careful case) but loses about five times as many real items (0.09 → 0.42).
- Removing after **three** misses leaves more phantoms and is worse on F1 in all three cases.
- Removing items seen only once after one miss gives fewer phantoms (0.75 → 0.47 in the sloppy case) but loses more real food in every case, and F1 drops slightly in the careful one.

Losing track of real food is the worse mistake for something that warns about expiry, so the two-miss rule stays and the app shows which items the last scan didn't see.

Smoothing counts (the median of the last three scans) was tried earlier and lost: food is eaten often enough that the lag cost more than the noise it removed.

The mistake rates are my assumptions, not measurements of any model. This eval tests the bookkeeping, not recognition. **No live model has been run with this version**, so how well the default model recognises food is unknown.

## Run it

```bash
python -m venv .venv && .venv/Scripts/activate      # or source .venv/bin/activate
pip install -e ".[dev]"
frudge demo --fresh                                 # a scripted week of scans, offline
FRUDGE_PROVIDER=fake FRUDGE_DATA_DIR=data/demo frudge serve    # http://127.0.0.1:8000
```

In PowerShell, set the variables first: `$env:FRUDGE_PROVIDER="fake"; $env:FRUDGE_DATA_DIR="data/demo"; frudge serve`.

The demo week is built to exercise each rule:
- a plural name,
- a low-confidence lemon that never comes back,
- bananas going overripe,
- milk that disappears from two fridge scans and lands on the shopping list.

**The offline provider can't see.** It only reads the item list that `frudge demo` embeds in its own images. It refuses real photos with an error, so a real photo can never be read as "nothing here" and wipe the inventory.

### Real photos, with Ollama

Photos are read by a vision model on your own [Ollama](https://ollama.com) server. There is no API key.

```bash
ollama pull qwen3-vl:4b-instruct
frudge serve
```

The page header shows the provider, the model and whether Ollama is ready. If not, it says what to do: start the server, pull the model, or pick one that can read images.

The default, [`qwen3-vl:4b-instruct`](https://ollama.com/library/qwen3-vl/tags), is a 3.3 GB download chosen to leave room on an 8 GB laptop GPU. With more memory, try `qwen3-vl:8b-instruct` (6.2 GB). Prefer the `-instruct` tags: the thinking variants spend time and context on reasoning.

How a scan is sent:
- **Images.** 1–3 photos, one request each. They are first re-encoded to JPEG at 1280 px or less, which strips EXIF and GPS data.
- **Response format.** The answer must match a JSON schema, and is checked again on arrival. If any photo's answer is cut off, malformed or too long for the context window, the whole scan fails with the reason and nothing is recorded.
- **Context window.** Ollama can cut input that doesn't fit without saying so. Frudge asks it not to, and checks the token counts as well.
- **Privacy.** Ollama also offers cloud models, which would send your photos to its servers. Frudge refuses them unless you set `FRUDGE_ALLOW_CLOUD=true`. If `OLLAMA_HOST` points at another computer, the photos go there.
- **One scan at a time.** A second one is refused until the first finishes.

Settings come from environment variables or a local `.env`:

| Variable | Default | |
| --- | --- | --- |
| `FRUDGE_PROVIDER` | `ollama` | `ollama`, or `fake` for the offline demo |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Same forms as Ollama itself, such as `127.0.0.1:11434`; `0.0.0.0` is read as this machine |
| `FRUDGE_MODEL` | `qwen3-vl:4b-instruct` | any Ollama model with the vision capability |
| `FRUDGE_NUM_CTX` | `8192` | context window in tokens: one photo, the prompt and the answer |
| `FRUDGE_TIMEOUT` | `600` | seconds allowed per photo, including loading the model |
| `FRUDGE_ALLOW_CLOUD` | `false` | allow Ollama's cloud models, which receive your photos |
| `FRUDGE_DATA_DIR` | `data` | SQLite database and scanned images |
| `FRUDGE_GROCERY_URL` | Zepto search | shopping-list link template with `{query}`; empty for no links |
| `FRUDGE_HOST` / `FRUDGE_PORT` | `127.0.0.1` / `8000` | |

## What else is in it

- **Recipes.** There's a built-in list of 25 everyday dishes. A dish is suggested when you have its ingredients, or all but one. Dishes that use food expiring soonest rank first, and expired food is never suggested. This runs offline and costs nothing.
- **Shopping list.** Set your usual stock ("eggs 6, milk 1"). Anything below that, or expired, goes on the list with a grocery search link. Frudge never places orders.
- **Shelf life.** [`foods.json`](src/frudge/data/foods.json) covers 74 foods with shelf-life defaults for the fridge and the counter. Condiments, spreads and other packaged foods use the shortest after-opening time from the USDA/FMI Food Keeper (sources are in the file); the rest are rough household figures. None of it is food-safety guidance. Foods not in the table are marked `?`. Every item's days-left can be corrected in the app.
- **Safety.**
  - Uploaded file names are never used: images are stored under their SHA-256 hash.
  - Uploads are checked: JPEG, PNG or WebP only, 10 MB at most, with a pixel-count limit to block decompression bombs.
  - The server binds to `127.0.0.1`.
  - POST, PUT and PATCH requests from another origin are refused, and so are unknown host names (DNS rebinding).
  - The UI never inserts model or server text as HTML.

## API

| | |
| --- | --- |
| `POST /api/scans` | multipart `files` (1–3) + `location` (`fridge` / `counter`) |
| `GET /api/status` | provider, model, and whether it is ready |
| `GET /api/inventory` | items with days left and freshness, plus the use-soon list |
| `PATCH /api/items/{id}` | `{quantity}`, `{days_left}`, `{new_pack: true}` or `{status: "gone"}` |
| `POST /api/items` | add by hand: `{name, quantity, location, days_left?}` |
| `GET /api/recipes` · `GET /api/shopping` | |
| `GET`, `PUT /api/par` | usual stock: `{levels: {"egg": 6}}` |
| `GET /api/scans` · `GET /api/events` | history |

## Tests

```bash
pytest       # 195 tests; Ollama is a mocked HTTP transport, never a real server
frudge eval
```

## History

The 2024 version was a webcam page that posted a frame to a Flask server every 30 seconds. The server passed it to a hosted AI model and pasted the answer into the page. That model has since been retired, so the old version no longer runs, and it also had security problems:
- uploads were saved under the client's own filename,
- Flask ran with `debug=True` on `0.0.0.0`,
- the model's text was inserted as HTML.

This version replaces it. The original is in the git history.

## Team

Akshat Sharma, [akioin11](https://github.com/akioin11)

## License

MIT
