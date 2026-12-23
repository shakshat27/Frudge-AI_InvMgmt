# Frudge AI: Smart Fruit Basket

Take a photo of your fridge shelf or fruit basket. Frudge keeps track of what you have and shows what goes off first, what you can cook with it, and what to buy.

Photos are read by an AI model on your own machine through [Ollama](https://ollama.com), so there is no API key.

## Start it

*Already installed? Go to [Start it again later](#start-it-again-later).*

You need Python 3.11 or later. Commands are for Windows PowerShell; on macOS or Linux use `.venv/bin/` instead of `.venv\Scripts\`.

**1. Install (once)**

```powershell
git clone https://github.com/shakshat27/Frudge-AI_InvMgmt.git
cd Frudge-AI_InvMgmt
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
```

**2. Try the demo.** It loads a made-up week of scans and needs no AI model.

```powershell
.venv\Scripts\frudge demo --fresh
$env:FRUDGE_PROVIDER = "fake"
$env:FRUDGE_DATA_DIR = "data/demo"
.venv\Scripts\frudge serve
```

Open <http://127.0.0.1:8000>. Press Ctrl+C in the terminal to stop.

Demo mode can't read real photos and will refuse them.

## Use it with real photos

**1. Install [Ollama](https://ollama.com/download)**, start it, and download the model (3.3 GB):

```powershell
ollama pull qwen3-vl:4b-instruct
```

**2. Leave demo mode**, if you ran the demo in this terminal:

```powershell
Remove-Item Env:FRUDGE_PROVIDER, Env:FRUDGE_DATA_DIR
```

**3. Start the app:**

```powershell
.venv\Scripts\frudge serve
```

The top of the page shows whether the model is ready, and what to do if it isn't.

**4. Use it:**

1. Choose fridge or counter and scan 1 to 3 photos.
2. Correct anything it got wrong: the quantity, the days left, or add an item by hand.
3. Press **used up** when something is finished, and **new one** when you buy it again. Without that, a new pack can keep the old one's date.
4. Set your usual stock ("eggs 6, milk 1") to get a shopping list.

An item leaves the list only after two scans in a row miss it, because models often overlook things.

## Try the kitchen robot

A simulated robot fetches food from memory while people keep moving things. It needs no AI model. With the app running, open <http://127.0.0.1:8000/robot>:

1. Pick an item and press **Hide it somewhere**, then click a place. The robot isn't told.
2. Press **Send the robot** and watch it search. Tick **Show where it really is** to follow along.
3. Press **Let 6 hours pass** and see it become less sure.

To compare it with simpler robots in 50 simulated kitchens (about 10 seconds):

```powershell
.venv\Scripts\frudge robot-eval
```

## Start it again later

Open a terminal in the project folder. Nothing needs installing again.

**Real photos** (start Ollama first):

```powershell
.venv\Scripts\frudge serve
```

**The demo:**

```powershell
$env:FRUDGE_PROVIDER = "fake"
$env:FRUDGE_DATA_DIR = "data/demo"
.venv\Scripts\frudge serve
```

Open <http://127.0.0.1:8000>. **To stop**, press Ctrl+C in the terminal.

## If it won't start, or something goes wrong

| Problem | Fix |
| --- | --- |
| `python` is not recognized | install Python from [python.org](https://www.python.org/downloads/) with "Add to PATH" ticked, then open a new terminal |
| "The system cannot find the path" or `.venv\Scripts\...` is not recognized | you are in the wrong folder, or step 1 (install) hasn't been done there |
| The page says Ollama isn't ready | start Ollama, or run the `ollama pull` command it shows |
| Real photos are refused as unreadable by the offline provider | you are in demo mode; see step 2 above |
| A scan times out | raise `FRUDGE_TIMEOUT` |
| Port 8000 is in use | `frudge serve --port 8010` |
| New food shows as expired | press **new one** |

## Commands

Put `.venv\Scripts\` in front of `frudge` commands, for example `.venv\Scripts\frudge serve`. The same goes for the fixes above.

| Command | What it does |
| --- | --- |
| `frudge serve` | start the app (`--port` to change the port) |
| `frudge demo --fresh` | rebuild the demo data |
| `frudge eval` | check the inventory logic on simulated scans, offline |
| `frudge robot-eval` | compare the kitchen robot's memory with simpler robots, offline |
| `.venv\Scripts\python -m pytest -q` | 202 tests, no model needed |

## Settings

Set these as environment variables, or as lines in a `.env` file (gitignored).

| Variable | Default | |
| --- | --- | --- |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | where Ollama runs |
| `FRUDGE_MODEL` | `qwen3-vl:4b-instruct` | any Ollama model that reads images; with more than 8 GB of graphics memory try `qwen3-vl:8b-instruct` (6.2 GB) |
| `FRUDGE_NUM_CTX` | `8192` | context size in tokens |
| `FRUDGE_TIMEOUT` | `600` | seconds allowed per photo |
| `FRUDGE_ALLOW_CLOUD` | `false` | allow Ollama's cloud models, which receive your photos |
| `FRUDGE_PROVIDER` | `ollama` | `fake` is the offline demo mode |
| `FRUDGE_DATA_DIR` | `data` | the database and scanned images |
| `FRUDGE_GROCERY_URL` | Zepto search | shopping link with `{query}` in it; empty for no links |
| `FRUDGE_HOST` / `FRUDGE_PORT` | `127.0.0.1` / `8000` | |

## Good to know

- **Not yet run with a real model**, so how well it recognises food is unknown.
- **The dates are not food-safety advice.** They are cautious defaults for 74 foods, and you can correct any of them.
- **The kitchen robot is a simulation.** It doesn't use your real inventory, and it hasn't run on a real robot.
- **Photos stay on this machine** unless you point `OLLAMA_HOST` elsewhere or allow cloud models. Location data is stripped before the model sees them.
- **Frudge never orders anything.** The shopping list only has search links.

What changed recently: [CHANGELOG.md](CHANGELOG.md). How scans are merged, the eval results and the API: [docs/details.md](docs/details.md).

## Team

Akshat Sharma, [akioin11](https://github.com/akioin11)

MIT licence.
