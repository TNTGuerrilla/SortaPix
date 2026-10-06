"""Tests for the on-disk identity storage helpers in utils/image.py.

Kept separate from tests/test_identities.py, which is scoped to the
IdentityRegistry matching logic. These tests exercise save_identity_reference
itself, a plain filesystem operation with no registry involved.
"""
import os

import numpy as np
import pytest


@pytest.mark.slow
def test_a_failed_reference_write_leaves_no_placeholder(tmp_path, monkeypatch):
    """A failed write must not leave a zero-byte JPEG that warns on every start."""
    import utils.image as image_utils

    monkeypatch.setattr(image_utils, "PEOPLE_DIR", str(tmp_path))

    unwritable = np.zeros((10, 10, 2), dtype=np.uint8)   # 2 channels, cv2 cannot write it
    result = image_utils.save_identity_reference("Test Label", unwritable)

    refs = os.path.join(str(tmp_path), "Test Label", "refs")
    left = os.listdir(refs) if os.path.isdir(refs) else []
    assert result is None, "a failed write reported success"
    assert left == [], f"a placeholder survived: {left}"
