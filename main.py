import typer
from analyzer import categorize
from analyzer.registry import ANALYSIS_MODELS, models, scan_refusal_message
from backend.survey import survey
from database import db, folders
from launcher import use_utf8_output
from utils.logger import log

app = typer.Typer()

@app.command()
def scan(directory: str):
    """Add a folder to the library, and analyze the photos and videos in it."""
    log(f"Scanning {directory}...")
    db.init_db()

    # Load the models before walking any files. Without the models that tag
    # photos, scanning anyway would mark real photos as processed with few or
    # no tags, and they would never be retried. Without the face models every
    # file would fail. models.get blocks until the loader is ready or has failed.
    models.start()
    for name in ANALYSIS_MODELS:
        try:
            # The first start downloads more than a gigabyte.
            models.get(name, timeout=None)
        except Exception:
            pass
    failed = models.analysis_failure()
    if failed is not None:
        log(scan_refusal_message(*failed))
        raise typer.Exit(code=1)

    added = folders.add(directory)
    found = survey(folders.get(added["id"]), added["path"])
    if found.state != folders.READY:
        log(f"{added['path']} cannot be opened, or is suddenly empty. Nothing was changed.")
        raise typer.Exit(code=1)
    for media_path, metadata, error in categorize.process_files(found.new + found.changed):
        if error is not None:
            log(f"Could not process {media_path}: {error}")
        elif metadata:
            log(f"Processed {media_path}")

@app.command()
def tag():
    """List and rename detected entities (people/pets/etc)."""
    log("Tagging mode")
    # Placeholder for future tag renaming logic
    pass

@app.command()
def search(query: str):
    """Search for media based on tags."""
    log(f"Searching for: {query}")
    results = db.search_metadata(query)
    for result in results:
        print(result)

if __name__ == "__main__":
    use_utf8_output()
    app()
