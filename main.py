import typer
from analyzer import categorize
from analyzer.registry import models
from database import db
from utils.logger import log
from utils.image import get_media_paths, load_image
from analyzer.memory import can_process_image
import mimetypes

app = typer.Typer()

@app.command()
def scan(directory: str):
    """Scan a directory and analyze media for metadata."""
    log(f"Scanning {directory}...")
    db.init_db()

    # Load the models before walking any files. A detector that could not
    # encode its vocabulary detects nothing, so scanning anyway would mark
    # real photos as processed with no object tags, and they would never be
    # retried. models.get blocks until the loader is ready or has failed.
    models.start()
    try:
        models.get("yolo")
    except Exception:
        pass
    detector_failure = models.failure("yolo")
    if detector_failure is not None:
        log(f"Detector unavailable, not scanning: {detector_failure}")
        raise typer.Exit(code=1)

    for media_path in get_media_paths(directory):
        mime_type, _ = mimetypes.guess_type(media_path)
        if mime_type and mime_type.startswith("image"):
            img = load_image(media_path)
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
    app()
