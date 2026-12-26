import typer
from analyzer import categorize
from analyzer.registry import ANALYSIS_MODELS, models, scan_refusal_message
from database import db
from launcher import use_utf8_output
from utils.logger import log
from utils.image import get_media_paths, read_photo
from analyzer.memory import can_process_image
import mimetypes

app = typer.Typer()

@app.command()
def scan(directory: str):
    """Scan a directory and analyze media for metadata."""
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

    for media_path in get_media_paths(directory):
        mime_type, _ = mimetypes.guess_type(media_path)
        if mime_type and mime_type.startswith("image"):
            img = read_photo(media_path)
            if img is None:
                log(f"Failed to load image: {media_path}")
                continue

            if not can_process_image(img):
                log(f"Skipping {media_path}: not enough memory")
                continue

            labels = categorize.analyze_image(media_path)

        elif mime_type and mime_type.startswith("video"):
            labels = categorize.analyze_video(media_path)
        else:
            log(f"Unsupported media type: {media_path}")
            continue

        if not labels:
            log(f"Skipping {media_path}: no metadata produced")
            continue

        db.insert_metadata(media_path, labels)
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
