"""Command line: serve the app, load the demo, run the eval."""

from __future__ import annotations

import shutil
from pathlib import Path

import typer

from .config import Settings

app = typer.Typer(add_completion=False, help="Frudge: camera-based fridge and fruit-basket inventory.")


@app.command()
def serve(host: str = typer.Option(None), port: int = typer.Option(None)):
    """Run the web app (default http://127.0.0.1:8000)."""
    import uvicorn

    from .api import create_app

    s = Settings()
    uvicorn.run(create_app(s), host=host or s.host, port=port or s.port)


@app.command()
def demo(fresh: bool = typer.Option(False, help="Delete the demo data first")):
    """Load a scripted week of scans with the offline provider into data/demo."""
    from .demo import run_week
    from .service import now
    from .store import Store
    from .vision import FakeVision

    s = Settings(FRUDGE_DATA_DIR=Path("data/demo"), FRUDGE_PROVIDER="fake")
    if fresh and s.data_dir.exists():
        shutil.rmtree(s.data_dir)
    store = Store(s.db_path)
    results = run_week(store, FakeVision(), s, now())
    events = sum(len(r["events"]) for r in results)
    typer.echo(f"Loaded {len(results)} demo scans ({events} inventory events) into {s.data_dir}")
    typer.echo("Run:  FRUDGE_DATA_DIR=data/demo frudge serve")
    store.close()


@app.command("eval")
def run_eval():
    """Offline eval of scan reconciliation against a naive 'latest scan' inventory."""
    from .evaluate import main

    raise typer.Exit(main())


if __name__ == "__main__":
    app()
