import os
import json
import sqlite3
import numpy as np
from analyzer.media_frames import is_video_path
from config import DB_PATH, PEOPLE_DIR
from database import viewer
from utils import tag_policy, text_words
from utils.fingerprint import describe

# Windows takes A.jpg and a.jpg for the same file, so paths compare that way.
PATH_COLLATION = "COLLATE NOCASE" if os.name == "nt" else ""


def full_path(path):
    """A path as Media and Folder store it."""
    path = os.path.abspath(path)
    return path[0].upper() + path[1:] if path[1:2] == ":" else path


def _set_older_library_aside():
    """A library from before it could cover several folders has photos that
    these tables cannot hold. It is renamed, and a new one started."""
    if not os.path.exists(DB_PATH):
        return
    conn = sqlite3.connect(DB_PATH)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(Media)")}
    finally:
        conn.close()
    if not columns or "Fingerprint" in columns:
        return
    base = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "metadata-before-folders")
    aside, number = f"{base}.db", 2
    while os.path.exists(aside):
        aside, number = f"{base}-{number}.db", number + 1
    os.rename(DB_PATH, aside)
    print(f"[DB] The library is from an older version. It was kept as {aside}, and a new one was started.")


def _add_column_if_missing(cursor, table, column, declaration):
    """ALTER TABLE for a column an older library does not have yet.

    Adding a column with a constant default does not rewrite the table in
    SQLite, so this is fast even on a large library.
    """
    cursor.execute(f"PRAGMA table_info({table})")
    if column not in {row[1] for row in cursor.fetchall()}:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")


def init_db():
    print("[DB DEBUG]: Database Initialized.")
    ensure_data_folder_exists()
    _set_older_library_aside()
    conn = _connect()
    cursor = conn.cursor()
    # All or nothing, and much faster than writing each table to disk by itself.
    cursor.execute("BEGIN IMMEDIATE")

    # 1. Media. Modified is when the photo was taken, if that is known, and
    # File_Date the date of its file, in nanoseconds. Shown_Name is a name
    # given in SortaPix. Excluded follows from the folders (see
    # database/folders.py), and Changed means that the file has other content
    # than when it was analyzed.
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS Media (
            ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Path TEXT NOT NULL {PATH_COLLATION} UNIQUE,
            Modified REAL NOT NULL,
            Size INTEGER NOT NULL,
            File_Date INTEGER,
            Fingerprint BLOB,
            Shown_Name TEXT,
            Excluded INTEGER NOT NULL DEFAULT 0,
            Missing_Since REAL,
            Changed INTEGER NOT NULL DEFAULT 0,
            Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_media_size ON Media(Size)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_media_fingerprint ON Media(Fingerprint)")

    # The folders of the library, and their checkboxes.
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS Folder (
            ID INTEGER PRIMARY KEY AUTOINCREMENT,
            Path TEXT NOT NULL {PATH_COLLATION} UNIQUE,
            Listed INTEGER NOT NULL DEFAULT 1,
            Uploads TEXT,
            State TEXT NOT NULL DEFAULT 'ready',
            Last_Scan REAL,
            Only_Online INTEGER NOT NULL DEFAULT 0
        )
    """)
    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS FolderChoice (
            Path TEXT NOT NULL {PATH_COLLATION} PRIMARY KEY,
            Included INTEGER NOT NULL
        )
    """)

    # What was taken out of view by hand, for one user, or with 0 for everyone.
    for hidden, kept_in in (("HiddenMedia", "Media"), ("HiddenPerson", "Person")):
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS {hidden} (
                {kept_in}_ID_FKey INTEGER NOT NULL,
                Hidden_For INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY ({kept_in}_ID_FKey, Hidden_For),
                FOREIGN KEY ({kept_in}_ID_FKey) REFERENCES {kept_in}(ID) ON DELETE CASCADE
            )
        """)

    # Photos whose file was deleted, see backend/trash.py. Moving_To is where
    # the file is about to go, while it is on its way there or back. Days is how
    # many it has been there, and Counted when that was last raised.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS Trash (
            Media_ID_FKey INTEGER PRIMARY KEY,
            Since REAL NOT NULL,
            Days INTEGER NOT NULL DEFAULT 0,
            Counted REAL NOT NULL,
            Moving_To TEXT,
            FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
        )
    """)

    # 2. GPS (1:1 with Media)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS GPS (
        Media_ID_FKey INTEGER PRIMARY KEY,
        Latitude REAL,
        Longitude REAL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')

    # 3. Person (user-friendly labels)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Person (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Description TEXT UNIQUE NOT NULL,
        Profile_Media_ID_FKey INTEGER,
        Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (Profile_Media_ID_FKey) REFERENCES Media(ID) ON DELETE SET NULL
    )
    ''')

    # 4. Cross-reference: Media <-> Person (with face boxes)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaXREFPerson (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Person_ID_FKey INTEGER NOT NULL,
        Box_X1 INTEGER,
        Box_Y1 INTEGER,
        Box_X2 INTEGER,
        Box_Y2 INTEGER,
        Confidence REAL,
        Is_Confirmed BOOLEAN DEFAULT 0,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Person_ID_FKey) REFERENCES Person(ID) ON DELETE CASCADE
    )
    ''')

    # Boxes the user marked as not a face, so analyzing the photo again does
    # not bring them back.
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS RejectedFace (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Box_X1 INTEGER NOT NULL,
        Box_Y1 INTEGER NOT NULL,
        Box_X2 INTEGER NOT NULL,
        Box_Y2 INTEGER NOT NULL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_rejectedface_media ON RejectedFace(Media_ID_FKey)")

    # 5. Object
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Object (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Description TEXT UNIQUE NOT NULL
    )
    ''')

    # 6. Cross-reference: Media <-> Object
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaXREFObject (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Object_ID_FKey INTEGER NOT NULL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Object_ID_FKey) REFERENCES Object(ID) ON DELETE CASCADE,
        UNIQUE (Media_ID_FKey, Object_ID_FKey)
    )
    ''')

    # 7. Scene
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Scene (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Description TEXT UNIQUE NOT NULL
    )
    ''')

    # 8. Cross-reference: Media <-> Scene
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaXREFScene (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Scene_ID_FKey INTEGER NOT NULL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Scene_ID_FKey) REFERENCES Scene(ID) ON DELETE CASCADE,
        UNIQUE (Media_ID_FKey, Scene_ID_FKey)
    )
    ''')

    # 9. Color
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Color (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Description TEXT NOT NULL,
        Hex_Code TEXT
    )
    ''')

    # 10. Cross-reference: Media <-> Color
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaXREFColor (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Color_ID_FKey INTEGER NOT NULL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Color_ID_FKey) REFERENCES Color(ID) ON DELETE CASCADE,
        UNIQUE (Media_ID_FKey, Color_ID_FKey)
    )
    ''')

    # 11. Text (OCR)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Text (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Description TEXT UNIQUE NOT NULL
    )
    ''')

    # 12. Cross-reference: Media <-> Text
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaXREFText (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Media_ID_FKey INTEGER NOT NULL,
        Text_ID_FKey INTEGER NOT NULL,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Text_ID_FKey) REFERENCES Text(ID) ON DELETE CASCADE,
        UNIQUE (Media_ID_FKey, Text_ID_FKey)
    )
    ''')

    # 13. Album
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS Album (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Name TEXT UNIQUE NOT NULL,
        Cover_Media_ID_FKey INTEGER,
        Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (Cover_Media_ID_FKey) REFERENCES Media(ID) ON DELETE SET NULL
    )
    ''')

    # 14. Cross-reference: Album <-> Media
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS AlbumXREFMedia (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Album_ID_FKey INTEGER NOT NULL,
        Media_ID_FKey INTEGER NOT NULL,
        FOREIGN KEY (Album_ID_FKey) REFERENCES Album(ID) ON DELETE CASCADE,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')

    # 15. Description-search embeddings: one row per photo, or per sampled
    # frame of a video, per model.
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS MediaEmbedding (
        Media_ID_FKey INTEGER NOT NULL,
        Model TEXT NOT NULL,
        Frame_Sec REAL NOT NULL DEFAULT 0,
        Vector BLOB NOT NULL,
        PRIMARY KEY (Media_ID_FKey, Model, Frame_Sec),
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')

    # 16. Custom tags and their boxed examples.
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS CustomTag (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Name TEXT UNIQUE NOT NULL,
        Phrase TEXT NOT NULL,
        Model TEXT,
        Phrase_Vector BLOB,
        Threshold REAL,
        Text_Mean REAL,
        Text_Std REAL,
        Example_Mean REAL,
        Example_Std REAL,
        Stats_Media_Count INTEGER,
        Line_Media_ID INTEGER,
        Stats_Model TEXT,
        Applied_Key TEXT,
        Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    ''')
    _add_column_if_missing(cursor, "CustomTag", "Line_Media_ID", "INTEGER")
    # The embedding model the statistics were fitted under, and a summary of
    # what the tag's rows were last applied with (see custom_tags.applied_key).
    _add_column_if_missing(cursor, "CustomTag", "Stats_Model", "TEXT")
    _add_column_if_missing(cursor, "CustomTag", "Applied_Key", "TEXT")
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS CustomTagExample (
        ID INTEGER PRIMARY KEY AUTOINCREMENT,
        Tag_ID_FKey INTEGER NOT NULL,
        Media_ID_FKey INTEGER NOT NULL,
        Box_X1 INTEGER NOT NULL,
        Box_Y1 INTEGER NOT NULL,
        Box_X2 INTEGER NOT NULL,
        Box_Y2 INTEGER NOT NULL,
        Model TEXT,
        Vector BLOB,
        FOREIGN KEY (Tag_ID_FKey) REFERENCES CustomTag(ID) ON DELETE CASCADE,
        FOREIGN KEY (Media_ID_FKey) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')

    # 17. Stack links: two media that are the same shot, or a user
    # decision about them. Media_A < Media_B.
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS StackLink (
        Media_A INTEGER NOT NULL,
        Media_B INTEGER NOT NULL,
        Kind TEXT NOT NULL,
        Score REAL,
        Model TEXT,
        Created_At TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (Media_A, Media_B, Kind),
        FOREIGN KEY (Media_A) REFERENCES Media(ID) ON DELETE CASCADE,
        FOREIGN KEY (Media_B) REFERENCES Media(ID) ON DELETE CASCADE
    )
    ''')

    # Scored tags. Rows written before these columns existed keep NULL
    # confidence and count as AI rows.
    for table in ("MediaXREFObject", "MediaXREFScene"):
        _add_column_if_missing(cursor, table, "Confidence", "REAL")
        _add_column_if_missing(cursor, table, "Source", "TEXT NOT NULL DEFAULT 'ai'")
        _add_column_if_missing(cursor, table, "Model", "TEXT")

    # The detector's own score, kept even when a custom tag's score overrides
    # Confidence, so withdrawing the custom score can restore it.
    _add_column_if_missing(cursor, "MediaXREFObject", "Detector_Confidence", "REAL")
    _add_column_if_missing(cursor, "MediaXREFObject", "Detector_Model", "TEXT")
    # Detector rows written before those columns existed carry their score only
    # in Confidence. Copy it over, or withdrawing a custom score that overrode
    # such a row would delete it instead of restoring it. A row a custom tag
    # wrote alone has a custom: model and is never copied, so running this on
    # every start is safe: after the first run it matches nothing new.
    cursor.execute("""
        UPDATE MediaXREFObject SET Detector_Confidence = Confidence, Detector_Model = Model
        WHERE Source = 'ai' AND Detector_Confidence IS NULL AND Confidence IS NOT NULL
          AND (Model IS NULL OR Model NOT LIKE ?)
    """, (CUSTOM_MODEL_PREFIX + "%",))

    # Ranked search joins from the tag table to the xref table on these
    # columns; without an index each search scans the whole xref table.
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mediaxrefobject_object ON MediaXREFObject(Object_ID_FKey)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mediaxrefscene_scene ON MediaXREFScene(Scene_ID_FKey)")

    # Stacks: a perceptual hash for copy detection, the stack a
    # media belongs to, and what it was last auto-linked under.
    _add_column_if_missing(cursor, "Media", "Perceptual_Hash", "INTEGER")
    _add_column_if_missing(cursor, "Media", "Stack_ID", "INTEGER")
    _add_column_if_missing(cursor, "Media", "Stack_Linked", "TEXT")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_stacklink_b ON StackLink(Media_B)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_media_modified ON Media(Modified)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_media_stack ON Media(Stack_ID)")

    # What pages show. Everything that lists or counts photos for someone reads
    # this instead of Media. Made again at each start, so that it has every
    # column of Media. It only works through _connect, which says who is looking.
    cursor.execute("DROP VIEW IF EXISTS ShownMedia")
    cursor.execute(f"""
        CREATE VIEW ShownMedia AS SELECT Media.* FROM Media
        WHERE Excluded = 0 AND Missing_Since IS NULL AND ID NOT IN (SELECT Media_ID_FKey FROM Trash)
          AND NOT EXISTS (SELECT 1 FROM HiddenMedia WHERE Media_ID_FKey = Media.ID AND {viewer.HIDDEN})
    """)

    # Tables from an earlier schema. Person plus MediaXREFPerson.Is_Confirmed
    # replaced AIPerson, and attribute tags are stored as Objects now. Dropped
    # only when empty, so a populated table is never destroyed silently.
    for table in ("PersonXREFAIPerson", "AIPerson", "MediaXREFAttribute", "Attribute"):
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name = ?", (table,))
        if not cursor.fetchone():
            continue
        cursor.execute(f"SELECT COUNT(*) FROM {table}")
        rows = cursor.fetchone()[0]
        if rows:
            print(f"[DB] Keeping legacy table {table}: it still holds {rows} row(s).")
            continue
        cursor.execute(f"DROP TABLE {table}")
        print(f"[DB] Dropped unused legacy table {table}.")

    cursor.execute("""
        DELETE FROM GPS
        WHERE (Latitude = 0 AND Longitude = 0)
           OR Latitude IS NULL
           OR Longitude IS NULL
           OR Latitude NOT BETWEEN -90 AND 90
           OR Longitude NOT BETWEEN -180 AND 180
    """)
    if cursor.rowcount:
        print(f"[DB] Removed {cursor.rowcount} unusable GPS fix(es).")

    conn.commit()
    conn.close()

def boxes_overlap(a, b, threshold=0.5):
    """Intersection over union of two [x1, y1, x2, y2] boxes."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return False
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return union > 0 and inter / union >= threshold


def get_or_create_id(cursor, table, description):
    """
    Returns the ID for the given description in the given table.
    If the description doesn't exist, it inserts and returns the new ID.

    INSERT OR IGNORE first, then SELECT: two concurrent calls for the same new
    description would otherwise both miss the SELECT and one INSERT would
    raise IntegrityError on the Description UNIQUE constraint.
    """
    cursor.execute(f"INSERT OR IGNORE INTO {table} (Description) VALUES (?)", (description,))
    cursor.execute(f"SELECT ID FROM {table} WHERE Description = ?", (description,))
    return cursor.fetchone()[0]

def _as_scores(tags):
    """{label: confidence} from either the scored map the analyzer returns or a
    plain list of labels, whose confidence is unknown."""
    if isinstance(tags, dict):
        return {label: (None if score is None else float(score))
                for label, score in tags.items() if label}
    return {label: None for label in (tags or []) if label}


def insert_metadata(file_path, metadata):
    """Store what is known about a photo or video. Returns its number, or None
    for a file outside the folders of the library, or one that was deleted
    during its analysis, which is not stored."""
    from database import folders

    path = full_path(file_path)
    file = metadata.get("file") or describe(path)
    conn = _connect()
    try:
        # Locked before the rules are read, so that they cannot change until
        # the photo is stored.
        conn.execute("BEGIN IMMEDIATE")
        rules = folders.rules(conn)
        if rules.owner(path) is None:
            print(f"[DB] Not in a folder of the library, so not stored: {path}")
            return None
        if folders.was_deleted(conn, path):
            print(f"[DB] Deleted meanwhile, so not stored: {path}")
            return None
        media_id = _store(conn.cursor(), path, file, not rules.included(path), metadata)
        conn.commit()
    finally:
        conn.close()
    # Also when there is none, as a changed photo loses its old one.
    _bump_embedding_generation()
    return media_id


def _store(cursor, path, file, excluded, metadata):
    # The date in the photo, or else the date of the file.
    modified = metadata.get("timestamp") or file["date"] / 1e9

    # Avoid inserting duplicates, but allow updates
    cursor.execute("SELECT ID, Changed FROM Media WHERE Path = ?", (path,))
    row = cursor.fetchone()
    other_content = row is None or row[1] == 1

    if row:
        media_id = row[0]
        if other_content:
            # Measured on the old content. What users corrected is kept.
            cursor.execute("DELETE FROM MediaEmbedding WHERE Media_ID_FKey = ?", (media_id,))
            cursor.execute("UPDATE Media SET Perceptual_Hash = NULL WHERE ID = ?", (media_id,))
        cursor.execute("""
            UPDATE Media SET Modified = ?, Size = ?, File_Date = ?, Fingerprint = ?, Excluded = ?,
                             Changed = 0, Missing_Since = NULL
            WHERE ID = ?
        """, (modified, file["size"], file["date"], file["fingerprint"], excluded, media_id))

        # Identities the user corrected by hand outlive a re-analysis.
        cursor.execute("""
            SELECT Person_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2
            FROM MediaXREFPerson
            WHERE Media_ID_FKey = ? AND Is_Confirmed = 1
        """, (media_id,))
        confirmed_rows = cursor.fetchall()
        confirmed_person_ids = {r[0] for r in confirmed_rows}
        confirmed_boxes = [r[1:] for r in confirmed_rows if None not in r[1:]]

        # Custom tag scores are not the detector's to clear. They are written
        # back over the new detector rows below; when description search is
        # on, scoring this photo again right after replaces them anyway.
        custom_rows = cursor.execute("""
            SELECT Object_ID_FKey, Confidence, Model FROM MediaXREFObject
            WHERE Media_ID_FKey = ? AND Source = 'ai' AND Model LIKE ?
        """, (media_id, CUSTOM_MODEL_PREFIX + "%")).fetchall()

        # CLEAR OLD TAGS to ensure fresh state
        cursor.execute("DELETE FROM MediaXREFPerson WHERE Media_ID_FKey = ? AND Is_Confirmed = 0", (media_id,))
        # Tags the user added, confirmed, or rejected outlive a re-analysis,
        # the same way confirmed faces do above.
        cursor.execute("DELETE FROM MediaXREFObject WHERE Media_ID_FKey = ? AND Source = 'ai'", (media_id,))
        cursor.execute("DELETE FROM MediaXREFScene WHERE Media_ID_FKey = ? AND Source = 'ai'", (media_id,))
        cursor.execute("DELETE FROM MediaXREFColor WHERE Media_ID_FKey = ?", (media_id,))
        cursor.execute("DELETE FROM MediaXREFText WHERE Media_ID_FKey = ?", (media_id,))
        # GPS is 1:1, so we can use INSERT OR REPLACE or just update. 
        # But for consistency, let's delete it too if we are re-inserting it below.
        cursor.execute("DELETE FROM GPS WHERE Media_ID_FKey = ?", (media_id,))
        
        print(f"[DB] Updating metadata for existing file: {path}")
    else:
        cursor.execute("""
            INSERT INTO Media (Path, Modified, Size, File_Date, Fingerprint, Excluded)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (path, modified, file["size"], file["date"], file["fingerprint"], excluded))
        media_id = cursor.lastrowid
        confirmed_person_ids = set()
        confirmed_boxes = []
        custom_rows = []

    # 1. Insert Faces with Bounding Boxes
    # Expects metadata["faces"] to be a list of dictionaries/tuples: 
    # {"label": "Person 1", "box": [x1,y1,x2,y2], "confidence": 0.9}
    faces = metadata.get("faces", [])
    for face in faces:
        # Handle backward compatibility if it's just a string list
        if isinstance(face, str):
            label = face
            box = [None, None, None, None]
            conf = None
        else:
            label = face.get("label")
            box = face.get("box", [None, None, None, None])
            conf = face.get("confidence")

        if not label: continue

        if None not in box and any(boxes_overlap(box, c) for c in confirmed_boxes):
            continue

        cursor.execute("INSERT OR IGNORE INTO Person (Description) VALUES (?)", (label,))
        cursor.execute("SELECT ID FROM Person WHERE Description = ?", (label,))
        person_id = cursor.fetchone()[0]

        if person_id in confirmed_person_ids:
            continue

        cursor.execute("""
            INSERT INTO MediaXREFPerson (Media_ID_FKey, Person_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2, Confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (media_id, person_id, box[0], box[1], box[2], box[3], conf))

    # 2. Insert other simple tags
    def insert_tags(table, xref, tags):
        for tag in tags:
            if not tag:
                continue
            cursor.execute(f"INSERT OR IGNORE INTO {table} (Description) VALUES (?)", (tag,))
            cursor.execute(f"SELECT ID FROM {table} WHERE Description = ?", (tag,))
            tag_id = cursor.fetchone()[0]
            cursor.execute(f"""
                INSERT OR IGNORE INTO {xref} (Media_ID_FKey, {table}_ID_FKey)
                VALUES (?, ?)
            """, (media_id, tag_id))

    def insert_scored_tags(table, xref, tags, model, detector_columns=False):
        # The AI rows for this photo were already cleared above, so any row
        # still occupying the UNIQUE(Media_ID_FKey, {table}_ID_FKey) slot is a
        # surviving user or rejected decision. INSERT OR IGNORE cannot replace
        # it, so no separate check is needed here.
        for tag, confidence in _as_scores(tags).items():
            if confidence is not None and confidence < tag_policy.STORE_FLOOR:
                continue
            tag_id = get_or_create_id(cursor, table, tag)
            if detector_columns:
                cursor.execute(f"""
                    INSERT OR IGNORE INTO {xref}
                        (Media_ID_FKey, {table}_ID_FKey, Confidence, Source, Model,
                         Detector_Confidence, Detector_Model)
                    VALUES (?, ?, ?, 'ai', ?, ?, ?)
                """, (media_id, tag_id, confidence, model, confidence, model))
            else:
                cursor.execute(f"""
                    INSERT OR IGNORE INTO {xref} (Media_ID_FKey, {table}_ID_FKey, Confidence, Source, Model)
                    VALUES (?, ?, ?, 'ai', ?)
                """, (media_id, tag_id, confidence, model))

    insert_scored_tags("Object", "MediaXREFObject", metadata.get("objects", []),
                       metadata.get("object_model"), detector_columns=True)
    cursor.executemany(_CUSTOM_UPSERT, [(media_id, object_id, confidence, model, media_id)
                                        for object_id, confidence, model in custom_rows])
    insert_scored_tags("Scene", "MediaXREFScene", metadata.get("scenes", []), metadata.get("scene_model"))
    insert_tags("Text", "MediaXREFText", metadata.get("text", []))
    insert_tags("Color", "MediaXREFColor", metadata.get("colors", []))
    
    # 3. Insert GPS
    gps = metadata.get("gps")
    if gps and "latitude" in gps and "longitude" in gps:
        if is_valid_coordinate(gps["latitude"], gps["longitude"]):
            cursor.execute("""
                INSERT OR IGNORE INTO GPS (Media_ID_FKey, Latitude, Longitude)
                VALUES (?, ?, ?)
            """, (media_id, gps["latitude"], gps["longitude"]))

    # 4. Description-search embeddings. Absent when the embedding model was
    # not ready; existing rows are then kept, and the indexer fills any gap.
    stored = metadata.get("embeddings")
    if stored and stored.get("frames"):
        _write_embeddings(cursor, media_id, stored["model"], stored["frames"])

    # 5. Perceptual hash for stacking copies. Optional, like the
    # embedding above.
    if metadata.get("perceptual_hash") is not None:
        cursor.execute("UPDATE Media SET Perceptual_Hash = ? WHERE ID = ?",
                       (int(metadata["perceptual_hash"]), media_id))

    if other_content:
        # A photo that was hidden does not come back as a copy, for whom it was.
        cursor.execute("""
            INSERT OR IGNORE INTO HiddenMedia (Media_ID_FKey, Hidden_For)
            SELECT ?, H.Hidden_For FROM HiddenMedia H JOIN Media M ON M.ID = H.Media_ID_FKey
            WHERE M.Fingerprint = ?
        """, (media_id, file["fingerprint"]))
    return media_id


def _ranked_matches(tags):
    """SQL defining `ranked(Media_ID, Path, Score, Modified)`: every photo
    matching any of `tags`, with its score, and the values it binds.

    Each photo scores the sum, over the tags it matches, of its best row for
    that tag. People, text, and colors count 1.0; object and scene rows use the
    tag policy (user edits outrank AI, rejected rows never match). Capitals do
    not matter. Text is stored word by word, so a phrase matches a photo that
    has all of its words. Shared by the ranked page, its count, and the ids-only
    list, so they always agree.
    """
    placeholders = ",".join("?" * len(tags))
    phrases = [(tag, word, len(words)) for tag in tags for words in [text_words.words(tag)] for word in words]
    # The first row matches nothing, and keeps the list valid without phrases.
    phrase_rows = ",".join(["(NULL, NULL, 0)"] + ["(?, ?, ?)"] * len(phrases))
    scored = f"""
        CASE X.Source WHEN 'user' THEN ? WHEN 'rejected' THEN NULL
                      ELSE COALESCE(X.Confidence, ?) END
    """
    sql = f"""
        WITH phrases(Tag, Word, Words) AS (VALUES {phrase_rows}),
        matches(Media_ID, Tag, Score) AS (
            SELECT X.Media_ID_FKey, T.Description, 1.0
            FROM MediaXREFPerson X JOIN Person T ON X.Person_ID_FKey = T.ID
            WHERE T.Description COLLATE NOCASE IN ({placeholders})
          UNION ALL
            SELECT X.Media_ID_FKey, T.Description, {scored}
            FROM MediaXREFObject X JOIN Object T ON X.Object_ID_FKey = T.ID
            WHERE T.Description COLLATE NOCASE IN ({placeholders})
          UNION ALL
            SELECT X.Media_ID_FKey, T.Description, {scored}
            FROM MediaXREFScene X JOIN Scene T ON X.Scene_ID_FKey = T.ID
            WHERE T.Description COLLATE NOCASE IN ({placeholders})
          UNION ALL
            SELECT X.Media_ID_FKey, T.Description, 1.0
            FROM MediaXREFText X JOIN Text T ON X.Text_ID_FKey = T.ID
            WHERE T.Description COLLATE NOCASE IN ({placeholders})
          UNION ALL
            SELECT X.Media_ID_FKey, T.Description, 1.0
            FROM MediaXREFColor X JOIN Color T ON X.Color_ID_FKey = T.ID
            WHERE T.Description COLLATE NOCASE IN ({placeholders})
          UNION ALL
            SELECT X.Media_ID_FKey, P.Tag, 1.0
            FROM phrases P JOIN Text T ON T.Description = P.Word
            JOIN MediaXREFText X ON X.Text_ID_FKey = T.ID
            GROUP BY X.Media_ID_FKey, P.Tag
            HAVING COUNT(DISTINCT P.Word) = MAX(P.Words)
        ),
        best AS (
            SELECT Media_ID, Tag, MAX(Score) AS Score
            FROM matches
            WHERE Score IS NOT NULL
            GROUP BY Media_ID, Tag COLLATE NOCASE
        ),
        ranked AS (
            SELECT Media.ID AS Media_ID, Media.Path AS Path,
                   SUM(best.Score) AS Score, Media.Modified AS Modified
            FROM best JOIN ShownMedia AS Media ON Media.ID = best.Media_ID
            GROUP BY Media.ID
        )
    """
    user, legacy = tag_policy.USER_SCORE, tag_policy.LEGACY_SCORE
    values = ([value for phrase in phrases for value in phrase]
              + list(tags)
              + [user, legacy] + list(tags)
              + [user, legacy] + list(tags)
              + list(tags) + list(tags))
    return sql, values


def ranked_matches_sql(tags):
    """Public name for the ranked tag CTE, used by stack folding."""
    return _ranked_matches(_clean_tags(tags))


def _query_ranked(tags, select, extra_values=()):
    sql, values = _ranked_matches(tags)
    conn = _connect()
    try:
        return conn.execute(sql + select, values + list(extra_values)).fetchall()
    finally:
        conn.close()


def _ranked_search(tags, limit, offset):
    """Paths matching any of `tags`, strongest first. Ties go to the newest
    photo, then the highest ID, so pages never overlap or skip."""
    rows = _query_ranked(
        tags, "SELECT Path FROM ranked ORDER BY Score DESC, Modified DESC, Media_ID DESC LIMIT ? OFFSET ?",
        (limit, offset))
    return [row[0] for row in rows]


def _clean_tags(tags):
    if isinstance(tags, str):
        tags = tags.split(",")
    return [t.strip() for t in tags if isinstance(t, str) and t.strip()]


def count_tag_matches(tags):
    """How many photos search_metadata_any(tags) can return in all."""
    tags = _clean_tags(tags)
    if not tags:
        return 0
    return _query_ranked(tags, "SELECT COUNT(*) FROM ranked")[0][0]


def tag_match_ids(tags):
    """Media IDs of every photo matching any of `tags`, unordered."""
    tags = _clean_tags(tags)
    if not tags:
        return set()
    return {row[0] for row in _query_ranked(tags, "SELECT Media_ID FROM ranked")}

def search_metadata(query, limit=100, offset=0):
    query = query.strip()
    if not query:
        return []
    return _ranked_search([query], limit, offset)

def ensure_data_folder_exists():
    # Use the configured DB_PATH to determine where to create folders
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(db_dir, exist_ok=True)

def has_been_processed(image_path):
    """Whether this file is in the library as it is now."""
    conn = _connect()
    try:
        return conn.execute("SELECT 1 FROM Media WHERE Path = ? AND Changed = 0",
                            (full_path(image_path),)).fetchone() is not None
    finally:
        conn.close()

def rename_tag(old_name, new_name):
    """Rename a person or object tag, merging into `new_name` if it exists.

    Returns True when a custom tag named `old_name` could not follow because
    another custom tag is already named `new_name`; the object tag is then
    left as it was, so the caller can warn the user. False otherwise.
    """
    custom_skipped = False
    conn = _connect()
    cursor = conn.cursor()

    # Try renaming in Person table
    cursor.execute("SELECT ID FROM Person WHERE Description = ?", (old_name,))
    person = cursor.fetchone()
    if person:
        cursor.execute("INSERT OR IGNORE INTO Person (Description) VALUES (?)", (new_name,))
        is_new = cursor.rowcount > 0
        cursor.execute("SELECT ID FROM Person WHERE Description = ?", (new_name,))
        new_id = cursor.fetchone()[0]
        if is_new:
            # Someone who is merged into another person is as hidden as that one.
            cursor.execute("""
                INSERT INTO HiddenPerson (Person_ID_FKey, Hidden_For)
                SELECT ?, Hidden_For FROM HiddenPerson WHERE Person_ID_FKey = ?
            """, (new_id, person[0]))

        # Re-map all media links
        cursor.execute("""
            UPDATE MediaXREFPerson
            SET Person_ID_FKey = ?
            WHERE Person_ID_FKey = ?
        """, (new_id, person[0]))

        # Clean up old tag if no longer referenced
        cursor.execute("DELETE FROM Person WHERE ID = ?", (person[0],))

    # Try renaming in Object table
    cursor.execute("SELECT ID FROM Object WHERE Description = ?", (old_name,))
    obj = cursor.fetchone()
    # A custom tag names its Object rows, so it is renamed with them; its
    # rows would otherwise be orphaned under the new name. If a custom tag
    # already has the new name, the two cannot be merged here, so the Object
    # is left alone and both tags keep their rows.
    cursor.execute("SELECT ID FROM CustomTag WHERE Name = ?", (old_name,))
    custom = cursor.fetchone()
    if obj and custom:
        cursor.execute("SELECT 1 FROM CustomTag WHERE Name = ?", (new_name,))
        if cursor.fetchone():
            print(f"[DB] Not renaming tag {old_name!r}: a custom tag named {new_name!r} already exists.")
            obj = None
            custom_skipped = True
        else:
            cursor.execute("UPDATE CustomTag SET Name = ? WHERE ID = ?", (new_name, custom[0]))
    if obj:
        old_id = obj[0]
        cursor.execute("INSERT OR IGNORE INTO Object (Description) VALUES (?)", (new_name,))
        cursor.execute("SELECT ID FROM Object WHERE Description = ?", (new_name,))
        new_id = cursor.fetchone()[0]

        # A photo that already has a row for new_name would otherwise have its
        # old_name row silently dropped by OR IGNORE, taking a user decision
        # (add, remove, or confirm) with it. Resolve the conflict explicitly:
        # a decided row (user or rejected) beats an ai row; between two decided
        # rows, or two ai rows, keep the target row (the surviving label on this photo).
        cursor.execute("""
            SELECT old_x.ID, old_x.Media_ID_FKey, old_x.Source, new_x.ID, new_x.Source
            FROM MediaXREFObject old_x
            JOIN MediaXREFObject new_x
              ON new_x.Media_ID_FKey = old_x.Media_ID_FKey AND new_x.Object_ID_FKey = ?
            WHERE old_x.Object_ID_FKey = ?
        """, (new_id, old_id))
        for old_row_id, media_id, old_source, new_row_id, new_source in cursor.fetchall():
            old_is_decided = old_source in ("user", "rejected")
            new_is_decided = new_source in ("user", "rejected")
            # Keep the target (new) row unless old is decided and new is ai.
            if old_is_decided and not new_is_decided:
                cursor.execute("DELETE FROM MediaXREFObject WHERE ID = ?", (new_row_id,))
            else:
                cursor.execute("DELETE FROM MediaXREFObject WHERE ID = ?", (old_row_id,))

        cursor.execute("""
            UPDATE OR IGNORE MediaXREFObject
            SET Object_ID_FKey = ?
            WHERE Object_ID_FKey = ?
        """, (new_id, old_id))

        cursor.execute("DELETE FROM Object WHERE ID = ?", (old_id,))

    conn.commit()
    conn.close()
    return custom_skipped


def person_media(name):
    """The numbers of all photos and videos of a person that are in view."""
    conn = _connect()
    try:
        return [row[0] for row in conn.execute("""
            SELECT ID FROM ShownMedia WHERE ID IN (
                SELECT Media_ID_FKey FROM MediaXREFPerson X JOIN Person ON Person.ID = X.Person_ID_FKey
                WHERE Person.Description = ?)
            ORDER BY ID
        """, (name.strip(),))]
    finally:
        conn.close()

def _media_exists(cursor, media_id):
    return cursor.execute("SELECT 1 FROM Media WHERE ID = ?", (media_id,)).fetchone() is not None


def get_metadata(media_id):
    """The tags and faces of one photo or video, or None when it is not in
    the library."""
    conn = _connect()
    cursor = conn.cursor()

    if not _media_exists(cursor, media_id):
        conn.close()
        return None

    # Specific fetch for faces with boxes
    cursor.execute("""
        SELECT P.Description, X.Box_X1, X.Box_Y1, X.Box_X2, X.Box_Y2, X.Confidence
        FROM MediaXREFPerson X
        JOIN Person P ON X.Person_ID_FKey = P.ID
        WHERE X.Media_ID_FKey = ?
    """, (media_id,))

    faces_data = []
    for row in cursor.fetchall():
        faces_data.append({
            "label": row[0],
            "box": [row[1], row[2], row[3], row[4]],
            "confidence": row[5]
        })

    def get_scored_tags(table_name, xref_table):
        cursor.execute(f"""
            SELECT T.Description, X.Confidence, X.Source
            FROM {xref_table} X
            JOIN {table_name} T ON X.{table_name}_ID_FKey = T.ID
            WHERE X.Media_ID_FKey = ?
        """, (media_id,))
        return cursor.fetchall()

    def displayed(rows, kind):
        shown = [(tag, confidence, source) for tag, confidence, source in rows
                 if tag_policy.is_displayed(tag, confidence, source, kind)]
        shown.sort(key=lambda row: (-tag_policy.search_score(row[1], row[2]), row[0]))
        return [tag for tag, _, _ in shown]

    object_rows = get_scored_tags("Object", "MediaXREFObject")
    objects = displayed(object_rows, "object")
    scenes = displayed(get_scored_tags("Scene", "MediaXREFScene"), "scene")

    # Weaker AI guesses stay searchable and are offered for confirmation,
    # rather than being shown as fact.
    suggestions = sorted(
        ({"tag": tag, "confidence": confidence} for tag, confidence, source in object_rows
         if source == "ai" and not tag_policy.is_displayed(tag, confidence, source, "object")),
        key=lambda s: (-s["confidence"], s["tag"]),
    )

    # For backwards compatibility, get non-scored tags (colors, text)
    def get_tags(table_name, xref_table):
        cursor.execute(f"""
            SELECT T.Description
            FROM {xref_table} X
            JOIN {table_name} T ON X.{table_name}_ID_FKey = T.ID
            WHERE X.Media_ID_FKey = ?
        """, (media_id,))
        return [r[0] for r in cursor.fetchall()]

    colors = get_tags("Color", "MediaXREFColor")
    text = get_tags("Text", "MediaXREFText")

    conn.close()

    return {
        "faces": faces_data,
        "objects": objects,
        "scenes": scenes,
        "suggestions": suggestions,
        "colors": colors,
        "text": text
    }

def delete_metadata(path):
    media_id = media_id_for_path(path)
    if media_id is None:
        print(f"[DEBUG] No media found to delete: {path}")
        return

    from database import stack_store
    # One transaction: the cascade removes its XREF rows, links, and
    # embeddings, and what is left of its stack is rebuilt (it may split).
    stack_store.delete_media([media_id])
    # The cascade removed its embeddings; the search index must reload.
    _bump_embedding_generation()


def search_metadata_any(tags, limit=100, offset=0):
    tags = _clean_tags(tags)
    if not tags:
        return []
    return _ranked_search(tags, limit, offset)

def create_album(name):
    conn = _connect()
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO Album (Name) VALUES (?)", (name,))
    conn.commit()
    conn.close()

def add_media_to_album(album, *media_ids):
    conn = _connect()
    try:
        conn.executemany("""
            INSERT INTO AlbumXREFMedia (Album_ID_FKey, Media_ID_FKey)
            SELECT Album.ID, Media.ID FROM Album, Media
            WHERE Album.Name = ? AND Media.ID = ? AND NOT EXISTS (
                SELECT 1 FROM AlbumXREFMedia X WHERE X.Album_ID_FKey = Album.ID AND X.Media_ID_FKey = Media.ID)
        """, [(album, media_id) for media_id in media_ids])
        conn.commit()
    finally:
        conn.close()

def get_albums():
    conn = _connect()
    try:
        return [{"id": album_id, "name": name} for album_id, name in conn.execute("SELECT ID, Name FROM Album")]
    finally:
        conn.close()

def album_picture_ids(album_id):
    """The numbers of the photos that stand for an album: its cover, or else
    its first four. Only shown ones. None when there is no such album."""
    conn = _connect()
    try:
        album = conn.execute("SELECT Cover_Media_ID_FKey FROM Album WHERE ID = ?", (album_id,)).fetchone()
        if album is None:
            return None
        cover = conn.execute("SELECT ID FROM ShownMedia WHERE ID = ?", album).fetchone()
        if cover is not None:
            return [cover[0]]
        return [row[0] for row in conn.execute("""
            SELECT X.Media_ID_FKey FROM AlbumXREFMedia X JOIN ShownMedia S ON S.ID = X.Media_ID_FKey
            WHERE X.Album_ID_FKey = ? ORDER BY X.ID LIMIT 4
        """, (album_id,))]
    finally:
        conn.close()

_RESTORE_PERSON = """
    DELETE FROM HiddenPerson WHERE Hidden_For = ? AND Person_ID_FKey IN (SELECT ID FROM Person WHERE Description = ?)
"""

def hide_person(name, may_add=False, for_everyone=False):
    """Take a person off the People page, for the viewer or for everyone. With
    may_add, one who has no photo in the library is noted too. Returns whether
    they are known."""
    hidden_for = viewer.hiding_for(for_everyone)
    conn = _connect()
    try:
        if may_add:
            conn.execute("INSERT OR IGNORE INTO Person (Description) VALUES (?)", (name,))
        conn.execute("""
            INSERT OR IGNORE INTO HiddenPerson (Person_ID_FKey, Hidden_For) SELECT ID, ? FROM Person WHERE Description = ?
        """, (hidden_for, name))
        if hidden_for == viewer.EVERYONE:
            # Or they would stay hidden for the viewer once restored.
            conn.execute(_RESTORE_PERSON, (viewer.now(), name))
        conn.commit()
        return conn.execute("SELECT 1 FROM Person WHERE Description = ?", (name,)).fetchone() is not None
    finally:
        conn.close()

def restore_person(name, for_everyone=False):
    """Undo hide_person, of the same kind."""
    conn = _connect()
    try:
        conn.execute(_RESTORE_PERSON, (viewer.hiding_for(for_everyone), name))
        conn.commit()
    finally:
        conn.close()

def shown_people():
    """Names of the people with a photo in view, who are not hidden."""
    conn = _connect()
    try:
        return [row[0] for row in conn.execute(f"""
            SELECT Description FROM Person
            WHERE ID NOT IN (SELECT Person_ID_FKey FROM HiddenPerson WHERE {viewer.HIDDEN})
              AND EXISTS (SELECT 1 FROM MediaXREFPerson X JOIN ShownMedia S ON S.ID = X.Media_ID_FKey
                          WHERE X.Person_ID_FKey = Person.ID)
        """)]
    finally:
        conn.close()

def clearest_faces(name, limit=20):
    """[(photo number, box)] of a person in photos in view, the clearest first."""
    conn = _connect()
    try:
        return [(row[0], row[1:]) for row in conn.execute("""
            SELECT S.ID, X.Box_X1, X.Box_Y1, X.Box_X2, X.Box_Y2
            FROM MediaXREFPerson X JOIN Person ON Person.ID = X.Person_ID_FKey JOIN ShownMedia S ON S.ID = X.Media_ID_FKey
            WHERE Person.Description = ? AND X.Box_X1 IS NOT NULL
            ORDER BY X.Confidence DESC, (X.Box_X2 - X.Box_X1) * (X.Box_Y2 - X.Box_Y1) DESC, S.ID LIMIT ?
        """, (name, limit))]
    finally:
        conn.close()

def hidden_people(for_everyone=False):
    """Names of the people the viewer hid only for themselves, or of those
    hidden for everyone. Without a viewer, none that someone hid for themselves."""
    conn = _connect()
    try:
        return [row[0] for row in conn.execute("""
            SELECT Description FROM Person WHERE ID IN (SELECT Person_ID_FKey FROM HiddenPerson WHERE Hidden_For = ?)
            AND (viewer() IS NOT NULL OR ID NOT IN (SELECT Person_ID_FKey FROM HiddenPerson WHERE Hidden_For != 0))
            ORDER BY Description COLLATE NOCASE
        """, (viewer.hiding_for(for_everyone),))]
    finally:
        conn.close()

def people_not_shown():
    """Names of people who were hidden, or whose photos are all out of view."""
    conn = _connect()
    try:
        return {row[0] for row in conn.execute(f"""
            SELECT Description FROM Person
            WHERE ID IN (SELECT Person_ID_FKey FROM HiddenPerson WHERE {viewer.HIDDEN})
               OR (EXISTS (SELECT 1 FROM MediaXREFPerson X WHERE X.Person_ID_FKey = Person.ID)
                   AND NOT EXISTS (SELECT 1 FROM MediaXREFPerson X JOIN ShownMedia S ON S.ID = X.Media_ID_FKey
                                   WHERE X.Person_ID_FKey = Person.ID))
        """)}
    finally:
        conn.close()

def get_album_name(album_id):
    """The album's name, or None when there is no such album."""
    conn = _connect()
    try:
        row = conn.execute("SELECT Name FROM Album WHERE ID = ?", (album_id,)).fetchone()
    finally:
        conn.close()
    return row[0] if row else None

def set_album_cover(album_name, media_id):
    conn = _connect()
    try:
        conn.execute("UPDATE Album SET Cover_Media_ID_FKey = ? WHERE Name = ?", (media_id, album_name))
        conn.commit()
    finally:
        conn.close()

def set_person_profile_picture(person_name, media_id):
    conn = _connect()
    try:
        conn.execute("UPDATE Person SET Profile_Media_ID_FKey = ? WHERE Description = ?", (media_id, person_name))
        conn.commit()
    finally:
        conn.close()

def get_all_gps_locations():
    conn = _connect()
    cursor = conn.cursor()

    cursor.execute("""
        SELECT Media.ID, Media.Path, GPS.Latitude, GPS.Longitude, Media.Modified
        FROM ShownMedia AS Media
        JOIN GPS ON Media.ID = GPS.Media_ID_FKey
        WHERE GPS.Latitude IS NOT NULL AND GPS.Longitude IS NOT NULL
    """
    )

    results = cursor.fetchall()
    conn.close()

    return sorted([
        {
            "id": row[0],
            "video": is_video_path(row[1]),
            "lat": row[2],
            "lng": row[3],
            "modified": row[4]
        } for row in results
    ], key=lambda x: x["modified"], reverse=True)
def convert_to_degrees(value):
    """
    Helper function to convert the GPS coordinates stored in the EXIF to degrees in float format.
    Handles both (float, float, float) and ((num, div), (num, div), (num, div)) formats.
    """
    def to_float(v):
        # 1. Handle simple numbers (float, int)
        if isinstance(v, (int, float)):
            return float(v)
        
        # 2. Handle IFDRational (numerator/denominator attributes)
        if hasattr(v, 'numerator') and hasattr(v, 'denominator'):
            if v.denominator == 0: return 0.0
            return float(v.numerator) / float(v.denominator)

        # 3. Handle tuples/lists (e.g. (num, den))
        try:
            if hasattr(v, '__getitem__'):
                return float(v[0]) / float(v[1])
        except (IndexError, TypeError, ZeroDivisionError):
            pass
            
        return 0.0

    d = to_float(value[0])
    m = to_float(value[1])
    s = to_float(value[2])

    return d + (m / 60.0) + (s / 3600.0)

def is_valid_coordinate(lat, lon):
    """
    A zeroed pair means the camera wrote GPS tags without ever getting a fix,
    so it is treated as "no location" rather than a point off West Africa.
    """
    if lat == 0 and lon == 0:
        return False
    return -90 <= lat <= 90 and -180 <= lon <= 180


def extract_gps(gps_info):
    """
    Extracts latitude and longitude from GPSInfo dictionary.
    Supports both standard EXIF tag names and raw numeric keys.
    """
    if not gps_info:
        return None

    try:
        # GPSInfo keys: 1: RefLat (N/S), 2: Lat, 3: RefLong (E/W), 4: Long
        # Also handles cases where keys might be strings like 'GPSLatitude'
        lat_ref = gps_info.get(1) or gps_info.get('GPSLatitudeRef')
        lat = gps_info.get(2) or gps_info.get('GPSLatitude')
        lon_ref = gps_info.get(3) or gps_info.get('GPSLongitudeRef')
        lon = gps_info.get(4) or gps_info.get('GPSLongitude')

        if not lat or not lon or not lat_ref or not lon_ref:
            return None

        lat_val = convert_to_degrees(lat)
        if lat_ref in ['S', b'S']:
            lat_val = -lat_val

        lon_val = convert_to_degrees(lon)
        if lon_ref in ['W', b'W']:
            lon_val = -lon_val

        if not is_valid_coordinate(lat_val, lon_val):
            print(f"[GPS] Discarding unusable fix: {lat_val}, {lon_val}")
            return None

        return {"latitude": lat_val, "longitude": lon_val}
    except Exception as e:
        print(f"[GPS] Extraction error: {e}")
        return None
    
def gps_of(media_id):
    """(latitude, longitude) of one photo or video, or None."""
    conn = _connect()
    try:
        return conn.execute("SELECT Latitude, Longitude FROM GPS WHERE Media_ID_FKey = ?", (media_id,)).fetchone()
    finally:
        conn.close()


def search_by_location(lat, lng, radius_km=5.0):
    conn = _connect()
    cursor = conn.cursor()

    delta_deg = radius_km / 111.0
    min_lat = lat - delta_deg
    max_lat = lat + delta_deg
    min_lng = lng - delta_deg
    max_lng = lng + delta_deg

    cursor.execute("""
        SELECT Media.ID, GPS.Latitude, GPS.Longitude
        FROM ShownMedia AS Media
        JOIN GPS ON Media.ID = GPS.Media_ID_FKey
        WHERE GPS.Latitude BETWEEN ? AND ? AND GPS.Longitude BETWEEN ? AND ?
    """, (min_lat, max_lat, min_lng, max_lng))

    rows = cursor.fetchall()
    conn.close()

    def haversine(lat1, lon1, lat2, lon2):
        import math
        R = 6371
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    return [
        row[0] for row in rows
        if haversine(lat, lng, row[1], row[2]) <= radius_km
    ]

def get_common_objects_for_face(face_name, top_n=5):
    import collections
    conn = _connect()
    cursor = conn.cursor()

    # Get Person.ID
    cursor.execute("SELECT ID FROM Person WHERE Description = ?", (face_name,))
    person_row = cursor.fetchone()
    if not person_row:
        conn.close()
        return []

    person_id = person_row[0]

    cursor.execute("""
        SELECT Object.Description, MediaXREFObject.Confidence, MediaXREFObject.Source
        FROM MediaXREFPerson
        JOIN MediaXREFObject ON MediaXREFPerson.Media_ID_FKey = MediaXREFObject.Media_ID_FKey
        JOIN Object ON MediaXREFObject.Object_ID_FKey = Object.ID
        WHERE MediaXREFPerson.Person_ID_FKey = ?
          AND MediaXREFPerson.Media_ID_FKey IN (SELECT ID FROM ShownMedia)
    """, (person_id,))

    rows = cursor.fetchall()
    conn.close()

    # Only tags the sidebar would show; hidden guesses would make a person's
    # summary as noisy as the raw detector output.
    counter = collections.Counter(
        tag for tag, confidence, source in rows
        if tag_policy.is_displayed(tag, confidence, source, "object")
    )
    return [desc for desc, _ in counter.most_common(top_n)]

def rename_album(album_id, new_name):
    conn = _connect()
    cursor = conn.cursor()
    cursor.execute("UPDATE Album SET Name = ? WHERE ID = ?", (new_name, album_id))
    conn.commit()
    conn.close()

def merge_albums(source_name, target_name):
    conn = _connect()
    cursor = conn.cursor()
    
    # Get IDs
    cursor.execute("SELECT ID FROM Album WHERE Name = ?", (source_name,))
    src = cursor.fetchone()
    cursor.execute("SELECT ID FROM Album WHERE Name = ?", (target_name,))
    dst = cursor.fetchone()
    
    if src and dst:
        src_id, dst_id = src[0], dst[0]
        # Move all media to target, ignoring duplicates
        cursor.execute("""
            UPDATE OR IGNORE AlbumXREFMedia 
            SET Album_ID_FKey = ? 
            WHERE Album_ID_FKey = ?
        """, (dst_id, src_id))
        
        # Delete media from source that were duplicates in target (handled by IGNORE above roughly, but cleanup needed)
        cursor.execute("DELETE FROM AlbumXREFMedia WHERE Album_ID_FKey = ?", (src_id,))
        
        # Delete source album
        cursor.execute("DELETE FROM Album WHERE ID = ?", (src_id,))
        
    conn.commit()
    conn.close()

def combine_albums(album1_name, album2_name, new_album_name):
    conn = _connect()
    cursor = conn.cursor()
    
    # Create new album
    cursor.execute("INSERT OR IGNORE INTO Album (Name) VALUES (?)", (new_album_name,))
    cursor.execute("SELECT ID FROM Album WHERE Name = ?", (new_album_name,))
    new_id = cursor.fetchone()[0]
    
    # Get source IDs
    cursor.execute("SELECT ID FROM Album WHERE Name IN (?, ?)", (album1_name, album2_name))
    ids = [row[0] for row in cursor.fetchall()]
    
    for old_id in ids:
        # Copy media references to new album
        cursor.execute("""
            INSERT OR IGNORE INTO AlbumXREFMedia (Album_ID_FKey, Media_ID_FKey)
            SELECT ?, Media_ID_FKey FROM AlbumXREFMedia WHERE Album_ID_FKey = ?
        """, (new_id, old_id))
        
    conn.commit()
    conn.close()

def correct_face_tag(media_id, old_name, new_name, box):
    """
    Updates the person assignment for a specific face in a media file.
    Creates the new person if they don't exist.
    """
    conn = _connect()
    cursor = conn.cursor()

    if not _media_exists(cursor, media_id):
        conn.close()
        raise ValueError(f"Media not found: {media_id}")

    # 1. Get/Create New Person ID
    cursor.execute("INSERT OR IGNORE INTO Person (Description) VALUES (?)", (new_name,))
    cursor.execute("SELECT ID FROM Person WHERE Description = ?", (new_name,))
    new_person_id = cursor.fetchone()[0]

    # 2. Find the specific row in MediaXREFPerson
    # If old_name is provided, use it to narrow down.
    # If box is provided, use it to be precise.
    
    # Check if we have a box match
    if box and len(box) == 4:
        x1, y1, x2, y2 = box
        # Allow small tolerance for box matching? 
        # For now, assume exact match as it comes from the same DB read.
        cursor.execute("""
            UPDATE MediaXREFPerson
            SET Person_ID_FKey = ?, Is_Confirmed = 1
            WHERE Media_ID_FKey = ? 
            AND Box_X1 = ? AND Box_Y1 = ? AND Box_X2 = ? AND Box_Y2 = ?
        """, (new_person_id, media_id, x1, y1, x2, y2))
    
    # If no rows affected (or no box provided), try falling back to old_name
    if cursor.rowcount == 0 and old_name:
        cursor.execute("SELECT ID FROM Person WHERE Description = ?", (old_name,))
        old_person_row = cursor.fetchone()
        if old_person_row:
            old_person_id = old_person_row[0]
            cursor.execute("""
                UPDATE MediaXREFPerson
                SET Person_ID_FKey = ?, Is_Confirmed = 1
                WHERE Media_ID_FKey = ? AND Person_ID_FKey = ?
            """, (new_person_id, media_id, old_person_id))

    conn.commit()
    conn.close()

def add_manual_face(media_id, name, box):
    """
    Manually inserts a face record for a media file.
    Useful for pets or missed detections.
    """
    conn = _connect()
    cursor = conn.cursor()

    if not _media_exists(cursor, media_id):
        conn.close()
        raise ValueError(f"Media not found: {media_id}")

    # 1. Get/Create Person ID
    cursor.execute("INSERT OR IGNORE INTO Person (Description) VALUES (?)", (name,))
    cursor.execute("SELECT ID FROM Person WHERE Description = ?", (name,))
    person_id = cursor.fetchone()[0]

    # 2. Insert Face Record
    # We set Confidence to 1.0 because a human manually added it
    x1, y1, x2, y2 = [int(c) for c in box]
    cursor.execute("""
        INSERT INTO MediaXREFPerson (Media_ID_FKey, Person_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2, Confidence, Is_Confirmed)
        VALUES (?, ?, ?, ?, ?, ?, 1.0, 1)
    """, (media_id, person_id, x1, y1, x2, y2))

    # The user says there is a face here after all.
    rejected = cursor.execute("""
        SELECT ID, Box_X1, Box_Y1, Box_X2, Box_Y2 FROM RejectedFace WHERE Media_ID_FKey = ?
    """, (media_id,)).fetchall()
    cursor.executemany("DELETE FROM RejectedFace WHERE ID = ?",
                       [(row[0],) for row in rejected if boxes_overlap(row[1:], (x1, y1, x2, y2))])

    conn.commit()
    conn.close()


def rejected_face_boxes(media_path):
    """The (x1, y1, x2, y2) boxes the user marked as not a face in one photo."""
    conn = _connect()
    try:
        return conn.execute("""
            SELECT R.Box_X1, R.Box_Y1, R.Box_X2, R.Box_Y2
            FROM RejectedFace R JOIN Media M ON M.ID = R.Media_ID_FKey
            WHERE M.Path = ? ORDER BY R.ID
        """, (full_path(media_path),)).fetchall()
    finally:
        conn.close()


def reject_face(media_id, box):
    """Remove the face saved at exactly this box in one photo, and remember
    the box so that analyzing the photo again does not bring it back.

    Returns the names of the people it was saved as who have no face left in
    any photo, or None when the photo has no face at this box.
    """
    conn = _connect()
    cursor = conn.cursor()
    try:
        faces = cursor.execute("""
            SELECT X.ID, X.Media_ID_FKey, P.ID, P.Description
            FROM MediaXREFPerson X
            JOIN Person P ON P.ID = X.Person_ID_FKey
            WHERE X.Media_ID_FKey = ? AND X.Box_X1 = ? AND X.Box_Y1 = ? AND X.Box_X2 = ? AND X.Box_Y2 = ?
        """, (media_id, *box)).fetchall()
        if not faces:
            return None

        cursor.executemany("DELETE FROM MediaXREFPerson WHERE ID = ?", [(face[0],) for face in faces])
        cursor.execute("""
            INSERT INTO RejectedFace (Media_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2)
            VALUES (?, ?, ?, ?, ?)
        """, (faces[0][1], *box))
        unseen = [name for person_id, name in {face[2:] for face in faces} if not cursor.execute(
            "SELECT 1 FROM MediaXREFPerson WHERE Person_ID_FKey = ? LIMIT 1", (person_id,)).fetchone()]
        conn.commit()
        return unseen
    finally:
        conn.close()


def reject_person(name):
    """Remove every face saved as this person, and remember each box as not a
    face. Other faces in the same photos are not touched. The person stays,
    with no face left, for the caller to delete.

    Returns how many faces were removed, or None when there is no such person.
    """
    conn = _connect()
    try:
        person = conn.execute("SELECT ID FROM Person WHERE Description = ?", (name,)).fetchone()
        if person is None:
            return None
        conn.execute("""
            INSERT INTO RejectedFace (Media_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2)
            SELECT Media_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2 FROM MediaXREFPerson
            WHERE Person_ID_FKey = ? AND Box_X1 IS NOT NULL AND Box_Y1 IS NOT NULL
            AND Box_X2 IS NOT NULL AND Box_Y2 IS NOT NULL
        """, person)
        removed = conn.execute("DELETE FROM MediaXREFPerson WHERE Person_ID_FKey = ?", person).rowcount
        conn.commit()
        return removed
    finally:
        conn.close()


def delete_unseen_person(name):
    """Delete a person, unless a face in some photo is still saved as them.
    Returns whether they are gone."""
    conn = _connect()
    try:
        deleted = conn.execute("""
            DELETE FROM Person WHERE Description = ?
            AND NOT EXISTS (SELECT 1 FROM MediaXREFPerson WHERE Person_ID_FKey = Person.ID)
        """, (name,)).rowcount
        conn.commit()
        return deleted > 0
    finally:
        conn.close()


TAG_ACTIONS = ("add", "remove", "confirm")


def _upsert_user_object_tag(cursor, media_id, tag):
    """The user's own "add" of object tag `tag` on one photo: Source 'user',
    Confidence 1.0, Model NULL, whether or not a row already existed."""
    tag_id = get_or_create_id(cursor, "Object", tag)
    cursor.execute("""
        INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey, Confidence, Source, Model)
        VALUES (?, ?, 1.0, 'user', NULL)
        ON CONFLICT(Media_ID_FKey, Object_ID_FKey)
        DO UPDATE SET Confidence = 1.0, Source = 'user', Model = NULL
    """, (media_id, tag_id))


def set_object_tag(media_id, tag, action):
    """Apply one user edit to one object tag on one photo.

    add: the tag is set to Source 'user', Confidence 1.0, Model NULL, whether
    or not a row already existed. confirm: the user accepts a suggestion, so
    the model's Confidence and Model are kept and only Source becomes 'user';
    when no row exists yet, confirm behaves exactly like add. remove: Source
    becomes 'rejected' and Confidence/Model are kept, even when the model never
    produced the tag, so the next re-analysis cannot add it back.

    Each action is one INSERT ... ON CONFLICT DO UPDATE statement, so a second
    concurrent edit cannot raise IntegrityError or land between a read and a
    write and lose a decision.

    Returns False when the photo is not in the library.
    """
    if action not in TAG_ACTIONS:
        raise ValueError(f"unknown tag action: {action!r}")

    conn = _connect()
    cursor = conn.cursor()
    try:
        if not _media_exists(cursor, media_id):
            return False

        if action == "add":
            _upsert_user_object_tag(cursor, media_id, tag)
            conn.commit()
            return True

        tag_id = get_or_create_id(cursor, "Object", tag)

        if action == "confirm":
            cursor.execute("""
                INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey, Confidence, Source, Model)
                VALUES (?, ?, 1.0, 'user', NULL)
                ON CONFLICT(Media_ID_FKey, Object_ID_FKey)
                DO UPDATE SET Source = 'user'
            """, (media_id, tag_id))
        else:  # remove
            cursor.execute("""
                INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey, Confidence, Source, Model)
                VALUES (?, ?, NULL, 'rejected', NULL)
                ON CONFLICT(Media_ID_FKey, Object_ID_FKey)
                DO UPDATE SET Source = 'rejected'
            """, (media_id, tag_id))

        conn.commit()
        return True
    finally:
        conn.close()


# Bumped on every embedding write so the in-memory search index knows when to
# reload. Per process, which is enough: the web server is the only writer that
# the index lives in.
_embedding_generation = 0


def embedding_generation():
    return _embedding_generation


def _bump_embedding_generation():
    global _embedding_generation
    _embedding_generation += 1


def pack_vector(vector):
    """L2-normalized float16 bytes. Half precision halves memory and disk with
    no measurable effect on ranking."""
    vector = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    if norm:
        vector = vector / norm
    return vector.astype(np.float16).tobytes()


def unpack_vector(blob):
    return np.frombuffer(blob, dtype=np.float16)


def _write_embeddings(cursor, media_id, model, frames):
    cursor.execute("DELETE FROM MediaEmbedding WHERE Media_ID_FKey = ? AND Model = ?", (media_id, model))
    cursor.executemany(
        "INSERT INTO MediaEmbedding (Media_ID_FKey, Model, Frame_Sec, Vector) VALUES (?, ?, ?, ?)",
        [(media_id, model, float(sec), pack_vector(vector)) for sec, vector in frames],
    )


def store_embeddings_by_id(media_id, model, frames):
    """Replace one media item's embeddings for one model.

    Raises sqlite3.IntegrityError if the media was deleted meanwhile, rather
    than leaving orphan rows.
    """
    conn = _connect()
    try:
        _write_embeddings(conn.cursor(), media_id, model, frames)
        conn.commit()
    finally:
        conn.close()
    _bump_embedding_generation()


def delete_embeddings_except(model):
    """Drop rows from any other model; None (search off) drops everything."""
    conn = _connect()
    try:
        if model is None:
            cursor = conn.execute("DELETE FROM MediaEmbedding")
        else:
            cursor = conn.execute("DELETE FROM MediaEmbedding WHERE Model != ?", (model,))
        removed = cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    _bump_embedding_generation()
    return removed


def media_missing_embeddings(model, limit):
    """(number, path) of photos and videos whose files can be opened now."""
    from database import folders

    reachable, values = folders.reachable()
    conn = _connect()
    try:
        return conn.execute(f"""
            SELECT Media.ID, Media.Path FROM Media
            WHERE {reachable} AND NOT EXISTS (
                SELECT 1 FROM MediaEmbedding E
                WHERE E.Media_ID_FKey = Media.ID AND E.Model = ?
            )
            ORDER BY Media.ID
            LIMIT ?
        """, (*values, model, limit)).fetchall()
    finally:
        conn.close()


def embedding_counts(model):
    """(media with an embedding for model, those and all that can still get
    one). Rows left by media that no longer exists are not counted."""
    from database import folders

    reachable, values = folders.reachable()
    conn = _connect()
    try:
        indexed = conn.execute("""
            SELECT COUNT(DISTINCT E.Media_ID_FKey) FROM MediaEmbedding E
            JOIN Media ON Media.ID = E.Media_ID_FKey
            WHERE E.Model = ?
        """, (model,)).fetchone()[0]
        total = conn.execute(f"""
            SELECT COUNT(*) FROM Media WHERE {reachable} OR EXISTS (
                SELECT 1 FROM MediaEmbedding E WHERE E.Media_ID_FKey = Media.ID AND E.Model = ?)
        """, (*values, model)).fetchone()[0]
        return indexed, total
    finally:
        conn.close()


def load_embedding_matrix(model):
    """All of one model's vectors, as (media ids, frame seconds, matrix)."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT Media_ID_FKey, Frame_Sec, Vector FROM MediaEmbedding
            WHERE Model = ? ORDER BY Media_ID_FKey, Frame_Sec
        """, (model,)).fetchall()
    finally:
        conn.close()
    if not rows:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32), None
    ids = np.array([r[0] for r in rows], dtype=np.int64)
    secs = np.array([r[1] for r in rows], dtype=np.float32)
    matrix = np.stack([unpack_vector(r[2]) for r in rows])
    return ids, secs, matrix


# Well under SQLite's limit on bound variables per statement (999 before
# 3.32, 32,766 since), so a long id list is queried in chunks.
ID_CHUNK = 900


def media_paths_by_id(ids):
    ids = [int(i) for i in ids]
    if not ids:
        return {}
    conn = _connect()
    try:
        paths = {}
        for start in range(0, len(ids), ID_CHUNK):
            chunk = ids[start:start + ID_CHUNK]
            placeholders = ",".join("?" * len(chunk))
            paths.update(conn.execute(f"SELECT ID, Path FROM Media WHERE ID IN ({placeholders})", chunk).fetchall())
        return paths
    finally:
        conn.close()


CUSTOM_MODEL_PREFIX = "custom:"
_CUSTOM_TAG_COLUMNS = ("ID, Name, Phrase, Model, Phrase_Vector, Threshold, Text_Mean, Text_Std, "
                       "Example_Mean, Example_Std, Stats_Media_Count, Line_Media_ID, Stats_Model, Applied_Key")
_CUSTOM_TAG_FIELDS = {
    "phrase": "Phrase", "model": "Model", "phrase_vector": "Phrase_Vector", "threshold": "Threshold",
    "text_mean": "Text_Mean", "text_std": "Text_Std", "example_mean": "Example_Mean",
    "example_std": "Example_Std", "stats_media_count": "Stats_Media_Count",
    "line_media_id": "Line_Media_ID", "stats_model": "Stats_Model", "applied_key": "Applied_Key",
}


def _connect():
    """The one way to open the library. What is in view on this connection is
    what is in view for whoever is looking now."""
    conn = sqlite3.connect(DB_PATH)
    user = viewer.now()
    conn.create_function("viewer", 0, lambda: user, deterministic=True)
    conn.execute("PRAGMA foreign_keys = ON;")
    # What is deleted must not stay readable in the file.
    conn.execute("PRAGMA secure_delete = ON;")
    return conn


def _custom_tag_from_row(row):
    if row is None:
        return None
    return {
        "id": row[0], "name": row[1], "phrase": row[2], "model": row[3],
        "phrase_vector": unpack_vector(row[4]) if row[4] is not None else None,
        "threshold": row[5], "text_mean": row[6], "text_std": row[7],
        "example_mean": row[8], "example_std": row[9], "stats_media_count": row[10],
        "line_media_id": row[11], "stats_model": row[12], "applied_key": row[13],
    }


class DuplicateTagError(ValueError):
    """A custom tag with that name already exists."""


def create_custom_tag(name, phrase):
    conn = _connect()
    try:
        cursor = conn.execute("INSERT INTO CustomTag (Name, Phrase) VALUES (?, ?)", (name, phrase))
        conn.commit()
        return cursor.lastrowid
    except sqlite3.IntegrityError:
        raise DuplicateTagError(f"a custom tag named {name!r} already exists")
    finally:
        conn.close()


def get_custom_tag(tag_id):
    conn = _connect()
    try:
        return _custom_tag_from_row(conn.execute(
            f"SELECT {_CUSTOM_TAG_COLUMNS} FROM CustomTag WHERE ID = ?", (tag_id,)).fetchone())
    finally:
        conn.close()


def get_custom_tag_by_name(name):
    """The custom tag with this name, ignoring case; an exact match first."""
    conn = _connect()
    try:
        return _custom_tag_from_row(conn.execute(
            f"SELECT {_CUSTOM_TAG_COLUMNS} FROM CustomTag WHERE Name = ? COLLATE NOCASE "
            "ORDER BY Name = ? DESC LIMIT 1", (name, name)).fetchone())
    finally:
        conn.close()


def object_name_ignoring_case(name):
    """The exact spelling of an object tag named `name` in any case, or None.
    An exact match wins over a case variant."""
    conn = _connect()
    try:
        row = conn.execute("""
            SELECT Description FROM Object WHERE Description = ? COLLATE NOCASE
            ORDER BY Description = ? DESC LIMIT 1
        """, (name, name)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def list_custom_tags():
    conn = _connect()
    try:
        return [_custom_tag_from_row(r) for r in conn.execute(
            f"SELECT {_CUSTOM_TAG_COLUMNS} FROM CustomTag ORDER BY Name COLLATE NOCASE").fetchall()]
    finally:
        conn.close()


def update_custom_tag(tag_id, **fields):
    unknown = set(fields) - set(_CUSTOM_TAG_FIELDS)
    if unknown:
        raise ValueError(f"unknown custom tag fields: {sorted(unknown)}")
    if not fields:
        return
    values = []
    for key, value in fields.items():
        if key == "phrase_vector" and value is not None:
            value = pack_vector(value)
        values.append(value)
    assignments = ", ".join(f"{_CUSTOM_TAG_FIELDS[key]} = ?" for key in fields)
    conn = _connect()
    try:
        conn.execute(f"UPDATE CustomTag SET {assignments} WHERE ID = ?", (*values, tag_id))
        conn.commit()
    finally:
        conn.close()


# Two boxes on the same photo whose corners are all within this many pixels
# are the same object boxed again (a retry, say), not a second example.
SAME_BOX_PX = 2


def _add_example(cursor, tag_id, media_id, box, model, vector):
    """Store one example unless this tag already has one for the same photo,
    box and model. Returns the example's id, new or existing."""
    x1, y1, x2, y2 = [int(c) for c in box]
    found = cursor.execute("""
        SELECT ID FROM CustomTagExample
        WHERE Tag_ID_FKey = ? AND Media_ID_FKey = ? AND Model IS ?
          AND ABS(Box_X1 - ?) <= ? AND ABS(Box_Y1 - ?) <= ? AND ABS(Box_X2 - ?) <= ? AND ABS(Box_Y2 - ?) <= ?
        ORDER BY ID LIMIT 1
    """, (tag_id, media_id, model, x1, SAME_BOX_PX, y1, SAME_BOX_PX, x2, SAME_BOX_PX, y2,
          SAME_BOX_PX)).fetchone()
    if found:
        return found[0]
    cursor.execute("""
        INSERT INTO CustomTagExample (Tag_ID_FKey, Media_ID_FKey, Box_X1, Box_Y1, Box_X2, Box_Y2, Model, Vector)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (tag_id, media_id, x1, y1, x2, y2, model, pack_vector(vector)))
    return cursor.lastrowid


_CUSTOM_TAG_STATS_FIELDS = ("text_mean", "text_std", "example_mean", "example_std", "stats_media_count",
                             "stats_model", "threshold")


def save_custom_tag_refit(tag_id, fields, phrase_vector, model, line_media_id):
    """Store refitted statistics (and the line's recomputed threshold), unless
    the tag changed since they were computed: its phrase vector, its phrase
    model, or the photo the line is on. The check and the write are one
    transaction. True if they were stored."""
    unknown = set(fields) - set(_CUSTOM_TAG_STATS_FIELDS)
    if unknown:
        raise ValueError(f"not refit fields: {sorted(unknown)}")
    expected_vector = None if phrase_vector is None else np.asarray(phrase_vector, dtype=np.float16).tobytes()
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT Phrase_Vector, Model, Line_Media_ID FROM CustomTag WHERE ID = ?",
                           (tag_id,)).fetchone()
        if row is None or (row[0], row[1], row[2]) != (expected_vector, model, line_media_id):
            return False
        if fields:
            assignments = ", ".join(f"{_CUSTOM_TAG_FIELDS[key]} = ?" for key in fields)
            conn.execute(f"UPDATE CustomTag SET {assignments} WHERE ID = ?", (*fields.values(), tag_id))
        conn.commit()
        return True
    finally:
        conn.close()


def add_custom_tag_example(tag_id, media_id, box, model, vector):
    """Store one example; the same box again returns the existing one."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        example_id = _add_example(conn.cursor(), tag_id, media_id, box, model, vector)
        conn.commit()
        return example_id
    finally:
        conn.close()


def add_boxed_examples(tag_ids, media_id, box, model, vector):
    """One boxed object under several custom tags, all in one transaction:
    for each tag id, the example (unless that tag already has the same box)
    and the user's own tag on the photo, under that tag's name as read
    inside this transaction (not whatever the caller resolved earlier, in
    case a rename landed in between). Returns [(tag id, name), ...] in the
    given order. Raises LookupError, rolling back everything written so far,
    if a tag was deleted before this ran."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        resolved = []
        for tag_id in tag_ids:
            row = cursor.execute("SELECT Name FROM CustomTag WHERE ID = ?", (tag_id,)).fetchone()
            if row is None:
                conn.rollback()
                raise LookupError(f"custom tag {tag_id} was deleted meanwhile")
            name = row[0]
            _add_example(cursor, tag_id, media_id, box, model, vector)
            _upsert_user_object_tag(cursor, media_id, name)
            resolved.append((tag_id, name))
        conn.commit()
        return resolved
    finally:
        conn.close()


def list_custom_tag_examples(tag_id):
    conn = _connect()
    try:
        found = conn.execute("""
            SELECT E.ID, E.Tag_ID_FKey, E.Media_ID_FKey, M.Path, E.Box_X1, E.Box_Y1, E.Box_X2, E.Box_Y2,
                   E.Model, E.Vector
            FROM CustomTagExample E JOIN Media M ON E.Media_ID_FKey = M.ID
            WHERE E.Tag_ID_FKey = ? ORDER BY E.ID
        """, (tag_id,)).fetchall()
    finally:
        conn.close()
    return [{"id": r[0], "tag_id": r[1], "media_id": r[2], "path": r[3], "box": [r[4], r[5], r[6], r[7]],
             "model": r[8], "vector": unpack_vector(r[9]) if r[9] is not None else None} for r in found]


def update_custom_tag_example_vector(example_id, model, vector):
    conn = _connect()
    try:
        conn.execute("UPDATE CustomTagExample SET Model = ?, Vector = ? WHERE ID = ?",
                     (model, pack_vector(vector), example_id))
        conn.commit()
    finally:
        conn.close()


def delete_custom_tag_example(example_id):
    """Delete one example; returns its tag's id, or None if it did not exist."""
    conn = _connect()
    try:
        row = conn.execute("SELECT Tag_ID_FKey FROM CustomTagExample WHERE ID = ?", (example_id,)).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM CustomTagExample WHERE ID = ?", (example_id,))
        conn.commit()
        return row[0]
    finally:
        conn.close()


def media_id_for_path(path):
    """The number of the photo or video in this file, or None."""
    conn = _connect()
    try:
        row = conn.execute("SELECT ID FROM Media WHERE Path = ?", (full_path(path),)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def load_media_embeddings(media_id, model):
    """One media item's vectors, in load_embedding_matrix's format."""
    conn = _connect()
    try:
        found = conn.execute("""
            SELECT Media_ID_FKey, Frame_Sec, Vector FROM MediaEmbedding
            WHERE Media_ID_FKey = ? AND Model = ? ORDER BY Frame_Sec
        """, (media_id, model)).fetchall()
    finally:
        conn.close()
    if not found:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float32), None
    return (np.array([r[0] for r in found], dtype=np.int64),
            np.array([r[1] for r in found], dtype=np.float32),
            np.stack([unpack_vector(r[2]) for r in found]))


def object_tag_rows(name):
    """(media id, confidence, source) for every row of one object tag."""
    conn = _connect()
    try:
        return conn.execute("""
            SELECT X.Media_ID_FKey, X.Confidence, X.Source
            FROM MediaXREFObject X JOIN Object O ON X.Object_ID_FKey = O.ID
            WHERE O.Description = ? ORDER BY X.Media_ID_FKey
        """, (name,)).fetchall()
    finally:
        conn.close()


def apply_custom_tag(name, label, confidences, media_ids=None, tag_id=None, applied_key=None):
    """Replace one custom tag's AI contribution to the object tag `name`.

    First withdraws any previous custom contribution: rows it created alone
    are deleted, and rows where it overrode the detector get the detector's
    score and model back. Then writes `confidences` ({media id: confidence},
    only those at or above the storage floor), keeping whichever of the
    detector's and the custom confidence is higher. `user` and `rejected` rows
    are never modified. `media_ids` limits the withdrawal to those media, for
    scoring newly analyzed photos; None means the whole library.

    With `tag_id`, nothing at all is written unless that custom tag still
    exists under `name`. The check runs inside this write transaction, so a
    tag deleted by delete_custom_tag cannot get rows back from a scoring pass
    that read the tag list just before the deletion, and a tag renamed by
    rename_tag gets no rows under its old name. `applied_key` is stored on the
    tag in the same transaction, so the rows and the key that describes them
    always change together.

    Returns False if the tag check failed and nothing was written.
    """
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.cursor()
        if tag_id is not None and cursor.execute(
                "SELECT 1 FROM CustomTag WHERE ID = ? AND Name = ?", (tag_id, name)).fetchone() is None:
            return False
        if media_ids is not None:
            media_ids = [int(m) for m in media_ids]
            if not media_ids:
                return True
        object_id = get_or_create_id(cursor, "Object", name)
        _withdraw_custom(cursor, object_id, media_ids)
        # The EXISTS check skips media deleted since they were scored, one
        # row at a time, rather than loading every media id in the library.
        writes = [(int(m), object_id, float(c), label, int(m)) for m, c in confidences.items()
                  if c >= tag_policy.STORE_FLOOR]
        cursor.executemany(_CUSTOM_UPSERT, writes)
        if tag_id is not None and applied_key is not None:
            cursor.execute("UPDATE CustomTag SET Applied_Key = ? WHERE ID = ?", (applied_key, tag_id))
        conn.commit()
        return True
    finally:
        conn.close()


# Writes one custom score, keeping whichever of the detector's and the custom
# confidence is higher. Parameters: media id, object id, confidence, model,
# media id again.
_CUSTOM_UPSERT = """
    INSERT INTO MediaXREFObject (Media_ID_FKey, Object_ID_FKey, Confidence, Source, Model)
    SELECT ?, ?, ?, 'ai', ? WHERE EXISTS (SELECT 1 FROM Media WHERE ID = ?)
    ON CONFLICT(Media_ID_FKey, Object_ID_FKey) DO UPDATE
    SET Confidence = excluded.Confidence, Model = excluded.Model
    WHERE MediaXREFObject.Source = 'ai'
      AND MediaXREFObject.Confidence IS NOT NULL
      AND MediaXREFObject.Confidence < excluded.Confidence
"""


def _withdraw_custom(cursor, object_id, media_ids=None):
    """Remove every custom contribution to one object tag: rows a custom tag
    created alone are deleted, and overridden detector rows get the detector's
    score and model back. `media_ids` limits it to those media."""
    scope, scope_values = "", []
    if media_ids is not None:
        scope = f" AND Media_ID_FKey IN ({','.join('?' * len(media_ids))})"
        scope_values = list(media_ids)
    custom = f"{CUSTOM_MODEL_PREFIX}%"
    cursor.execute(f"""
        DELETE FROM MediaXREFObject
        WHERE Object_ID_FKey = ? AND Source = 'ai' AND Model LIKE ? AND Detector_Confidence IS NULL{scope}
    """, (object_id, custom, *scope_values))
    cursor.execute(f"""
        UPDATE MediaXREFObject SET Confidence = Detector_Confidence, Model = Detector_Model
        WHERE Object_ID_FKey = ? AND Source = 'ai' AND Model LIKE ?{scope}
    """, (object_id, custom, *scope_values))


def delete_custom_tag(tag_id):
    """Delete a custom tag and withdraw its rows in one transaction. User and
    rejected rows stay. False if there was no such tag."""
    conn = _connect()
    try:
        cursor = conn.cursor()
        row = cursor.execute("SELECT Name FROM CustomTag WHERE ID = ?", (tag_id,)).fetchone()
        if row is None:
            return False
        cursor.execute("DELETE FROM CustomTag WHERE ID = ?", (tag_id,))
        found = cursor.execute("SELECT ID FROM Object WHERE Description = ?", (row[0],)).fetchone()
        if found:
            _withdraw_custom(cursor, found[0])
        conn.commit()
        return True
    finally:
        conn.close()


def tag_names(prefix, limit=20):
    """Object tag and custom tag names starting with `prefix` (any case)."""
    pattern = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    conn = _connect()
    try:
        found = conn.execute("""
            SELECT Description FROM Object WHERE Description LIKE ? ESCAPE '\\'
            UNION SELECT Name FROM CustomTag WHERE Name LIKE ? ESCAPE '\\'
        """, (pattern, pattern)).fetchall()
    finally:
        conn.close()
    return sorted({row[0] for row in found}, key=str.lower)[:limit]
