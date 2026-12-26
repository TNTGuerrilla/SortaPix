"""python main_web.py --erase: forget the photos of removed and unticked
folders, and those whose files are gone. Only what SortaPix has stored about
them is deleted, never a photo. Only from a terminal on the host, because there
is no way back."""
import os
import shutil
import socket
from collections import Counter

import config
import launcher
from database import db, folders, stack_store
from utils import face_sources, previews


def _is_running():
    try:
        socket.create_connection(("127.0.0.1", launcher.PORT), timeout=2).close()
        return True
    except OSError:
        return False


def _find():
    """({number: fingerprint} of what would be erased, lines that describe it)."""
    conn = db._connect()
    try:
        rows = conn.execute("""
            SELECT ID, Path, Fingerprint, Excluded FROM Media WHERE Excluded = 1 OR Missing_Since IS NOT NULL
        """).fetchall()
        addresses = {folders.key(path): path for (path,) in
                     conn.execute("SELECT Path FROM Folder UNION SELECT Path FROM FolderChoice")}
        rules = folders.rules(conn)
    finally:
        conn.close()
    counts, reasons, missing = Counter(), {}, 0
    for _id, path, _fingerprint, excluded in rows:
        if not excluded:
            missing += 1
            continue
        folder = os.path.dirname(path)
        if folder not in reasons:
            place, reason = rules.left_out_by(folder)
            reasons[folder] = f"in {addresses.get(place, folder)} ({reason})"
        counts[reasons[folder]] += 1
    lines = [f"{count} {reason}" for reason, count in sorted(counts.items(), key=lambda item: item[0].casefold())]
    if missing:
        lines.append(f"{missing} whose files are missing")
    return {row[0]: row[2] for row in rows}, lines


def _forget_leftovers(people):
    """What no photo needs any more: words that were read in one, and people
    who were only in those that are gone."""
    conn = db._connect()
    try:
        conn.execute("DELETE FROM Text WHERE ID NOT IN (SELECT Text_ID_FKey FROM MediaXREFText)")
        for person_id, name in people:
            conn.execute("""
                DELETE FROM Person WHERE ID = ? AND NOT ?
                AND NOT EXISTS (SELECT 1 FROM MediaXREFPerson WHERE Person_ID_FKey = Person.ID)
            """, (person_id, _has_faces(name)))
        conn.commit()
        # Deleted rows otherwise stay readable in the file.
        conn.execute("VACUUM")
    finally:
        conn.close()


def _has_faces(name):
    import utils.image

    return any(label == name for label, _path in utils.image.iter_identity_crops())


def _erase_album_pictures(ids):
    folder = os.path.join(config.THUMBNAIL_DIR, "albums")
    if not os.path.isdir(folder):
        return
    for name in os.listdir(folder):
        _album, dash, media_id = os.path.splitext(name)[0].partition("-")
        # Without a dash it shows several photos, and is made again when needed.
        if not dash or int(media_id) in ids:
            os.remove(os.path.join(folder, name))


def erase(chosen):
    """Forget the photos in {number: fingerprint}. Returns how many faces went."""
    conn = db._connect()
    try:
        people = {person for media_id in chosen for person in conn.execute("""
            SELECT Person.ID, Person.Description FROM MediaXREFPerson X JOIN Person ON Person.ID = X.Person_ID_FKey
            WHERE X.Media_ID_FKey = ?
        """, (media_id,))}
        # A copy of the photo that stays still needs its preview and faces.
        gone = {fingerprint for fingerprint in chosen.values() if fingerprint is not None}
        for media_id, fingerprint in conn.execute("SELECT ID, Fingerprint FROM Media"):
            if media_id not in chosen:
                gone.discard(fingerprint)
    finally:
        conn.close()

    # The files first: if this is interrupted, the rows are still there, and
    # the same can be erased again.
    faces = face_sources.erase(gone)
    for fingerprint in gone:
        for video in (False, True):
            previews.forget(fingerprint, video)
    _erase_album_pictures(chosen)
    if not (launcher.ROOT / launcher.UPDATES / "journal.json").exists():
        shutil.rmtree(launcher.ROOT / launcher.UPDATES / "backup", ignore_errors=True)
    stack_store.delete_media(chosen)
    folders.forget_removed()
    _forget_leftovers(people)
    return faces


def run_from_terminal():
    if _is_running():
        print("Stop SortaPix first, then run this again.")
        return
    db.init_db()
    chosen, lines = _find()
    if not chosen:
        print("There is nothing to erase.")
        return
    print("SortaPix still knows these photos, so that they can come back:")
    for line in lines:
        print(f"  {line}")
    print("Erasing them deletes their tags, names, places in albums, previews and learned faces, for good.")
    print("The photos themselves are not touched. If you add their folder again, they are analyzed like new ones.")
    try:
        word = input('Type "erase" to do this, or press Enter to stop: ')
    except (EOFError, KeyboardInterrupt):
        word = ""
        print()
    if word.strip().casefold() != "erase":
        print("Nothing was erased.")
        return
    faces = erase(chosen)
    print(f"Done. What was stored about {len(chosen)} {'photo' if len(chosen) == 1 else 'photos'} is gone, "
          f"with {faces} saved {'face' if faces == 1 else 'faces'}.")
