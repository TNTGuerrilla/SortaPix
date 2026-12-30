"""python main_web.py --erase: forget the photos of removed and unticked
folders, and those whose files are gone. Only what SortaPix has stored about
them is deleted, never a photo. Only from a terminal on the host, because there
is no way back."""
import os
import shutil
from collections import Counter

import launcher
from database import db, folders, stack_store
from utils import face_sources, previews


MEANING = ("Erasing them deletes their tags, names, places in albums, previews and learned faces, for good. The photos "
           "themselves are not touched. If you add their folder again, they are analyzed like new ones.")


def find():
    """({number: fingerprint} of what would be erased, lines that describe it)."""
    conn = db._connect()
    try:
        rows = conn.execute("""
            SELECT ID, Path, Fingerprint, Excluded FROM Media WHERE (Excluded = 1 OR Missing_Since IS NOT NULL)
            AND ID NOT IN (SELECT Media_ID_FKey FROM Trash)
        """).fetchall()
        deleted = conn.execute("""
            SELECT ID, Path, Fingerprint FROM Media JOIN Trash ON Media_ID_FKey = ID WHERE Moving_To IS NULL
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
    chosen = {row[0]: row[2] for row in rows}
    # Nothing is erased after 30 days in a folder that is left out.
    places = Counter()
    for media_id, path, fingerprint in deleted:
        parts = folders.trash_parts(path)
        if parts is not None and not rules.included(os.path.join(parts[0], parts[2])):
            chosen[media_id] = fingerprint
            places[os.path.join(parts[0], folders.TRASH)] += 1
    lines += [f"{count} deleted {'one' if count == 1 else 'ones'}, whose files stay in {place}"
              for place, count in sorted(places.items())]
    return chosen, lines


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
    finally:
        conn.close()


def _has_faces(name):
    import utils.image

    return any(label == name for label, _path in utils.image.iter_identity_crops())


def erase(chosen):
    """Forget the photos in {number: fingerprint}, and what only they needed.
    Not while SortaPix runs. Returns how many faces went."""
    faces = forget(chosen)
    if not (launcher.ROOT / launcher.UPDATES / "journal.json").exists():
        shutil.rmtree(launcher.ROOT / launcher.UPDATES / "backup", ignore_errors=True)
    folders.forget_removed()
    conn = db._connect()
    try:
        # Deleted rows otherwise stay readable in the file.
        conn.execute("VACUUM")
    finally:
        conn.close()
    return faces


def _unlearn(gone):
    """The running app recognizes people from memory, so they have to go from
    there too. Returns what does that once the files are gone."""
    import utils.image

    names = {name for name, path in utils.image.iter_identity_crops()
             if not gone.isdisjoint(face_sources.read(path).values())}

    def finish():
        if not names:
            return
        from analyzer import faces, identities

        left = {}
        for name, path in utils.image.iter_identity_crops():
            embedding = utils.image.read_identity_embedding(path, faces.EMBEDDING_DIM) if name in names else None
            if embedding is not None:
                left.setdefault(name, []).append(embedding)
        for name in names:
            identities.registry.replace(name, left[name]) if name in left else identities.registry.remove(name)
    return finish


def forget(chosen):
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
    unlearn = _unlearn(gone)
    faces = face_sources.erase(gone)
    unlearn()
    for fingerprint in gone:
        for video in (False, True):
            previews.forget(fingerprint, video)
    previews.forget_covers(lambda _album_id, media_id: media_id in chosen, collages=True)
    stack_store.delete_media(chosen)
    _forget_leftovers(people)
    return faces


def outcome(chosen, faces):
    return (f"Done. What was stored about {len(chosen)} {'photo' if len(chosen) == 1 else 'photos'} is gone, "
            f"with {faces} saved {'face' if faces == 1 else 'faces'}.")


def run_from_terminal():
    if launcher.is_running():
        print("Stop SortaPix first, then run this again.")
        return
    db.init_db()
    chosen, lines = find()
    if not chosen:
        print("There is nothing to erase.")
        return
    print("SortaPix still knows these photos, so that they can come back:")
    for line in lines:
        print(f"  {line}")
    print(MEANING)
    try:
        word = input('Type "erase" to do this, or press Enter to stop: ')
    except (EOFError, KeyboardInterrupt):
        word = ""
        print()
    if word.strip().casefold() != "erase":
        print("Nothing was erased.")
        return
    print(outcome(chosen, erase(chosen)))
