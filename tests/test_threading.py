"""Inference thread budget."""
import pytest

from config import resolve_analysis_threads


@pytest.mark.parametrize("cores,expected", [
    (1, 1),    # degenerate, never go below one
    (2, 1),    # leave one of two free
    (4, 3),    # a typical 4-core mini PC
    (6, 4),    # clamped at the measured peak
    (24, 4),   # large desktop, also clamped
])
def test_auto_leaves_a_core_free_and_clamps_at_four(cores, expected):
    assert resolve_analysis_threads(None, cpu_count=cores) == expected


def test_zero_means_auto():
    assert resolve_analysis_threads(0, cpu_count=4) == 3


def test_explicit_value_overrides_auto():
    assert resolve_analysis_threads(2, cpu_count=24) == 2


def test_negative_value_falls_back_to_auto():
    assert resolve_analysis_threads(-5, cpu_count=24) == 4


@pytest.mark.slow
def test_face_sessions_use_the_thread_cap(categorize):
    """InsightFace 0.7.3 discards a sess_options kwarg, so the sessions have to
    be rebuilt after prepare(). This asserts that actually happened."""
    from config import ANALYSIS_THREADS

    assert categorize.get_face_app().models, "no face models loaded"
    for name, model in categorize.get_face_app().models.items():
        options = model.session.get_session_options()
        assert options.intra_op_num_threads == ANALYSIS_THREADS, (
            f"{name}: intra_op is {options.intra_op_num_threads}, expected {ANALYSIS_THREADS}"
        )


@pytest.mark.slow
def test_face_sessions_do_not_spin_idle_threads(categorize):
    """Idle ONNX Runtime workers busy-wait by default. Alongside torch's and
    OpenBLAS's pools that pegged every E-core and froze the desktop, so
    spinning is off. Thread counts are unchanged."""
    for name, model in categorize.get_face_app().models.items():
        options = model.session.get_session_options()
        for key in ("session.intra_op.allow_spinning", "session.inter_op.allow_spinning"):
            assert options.get_session_config_entry(key) == "0", f"{name}: {key} is not off"


@pytest.mark.slow
def test_saving_settings_preserves_keys_the_form_does_not_post(tmp_path, monkeypatch):
    """The Settings form posts five fields. Rebuilding the dict from only those
    would drop ANALYSIS_THREADS every time a user pressed Save."""
    import json

    import config
    import backend.api as api

    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({
        "UPLOAD_DIR": "./data/uploads_temp",
        "PERMANENT_MEDIA_DIR": "./media",
        "THUMBNAIL_DIR": "./static/thumbs",
        "NETWORK_SCAN_DIR": "./media",
        "TESSERACT_PATH": None,
        "ANALYSIS_THREADS": 2,
    }))
    monkeypatch.setattr(config, "CONFIG_FILE", str(config_file))
    fresh = config.load_settings()
    monkeypatch.setattr(config, "settings", fresh)
    monkeypatch.setattr(api, "settings", fresh)

    api.update_settings(
        request=None,
        upload_dir="./data/uploads_temp",
        media_dir="./media",
        thumb_dir="./static/thumbs",
        scan_dir="./somewhere_else",
        tesseract_path=None,
    )

    saved = json.loads(config_file.read_text())
    assert saved["ANALYSIS_THREADS"] == 2, "the form erased a key it does not post"
    assert saved["NETWORK_SCAN_DIR"] == "./somewhere_else", "the posted change was lost"


@pytest.mark.perf
@pytest.mark.slow
def test_process_stays_within_its_cpu_budget(categorize, sample_images):
    """Effective cores is CPU seconds divided by wall seconds. This is the
    'machine stays usable' requirement, measured rather than assumed."""
    import time
    import os
    import psutil
    from config import ANALYSIS_THREADS

    first = next(iter(sample_images.values()))
    categorize.get_face_app().get(first)

    proc = psutil.Process()
    before = proc.cpu_times()
    start = time.perf_counter()
    for image in sample_images.values():
        categorize.get_face_app().get(image)
    wall = time.perf_counter() - start
    after = proc.cpu_times()

    cpu = (after.user - before.user) + (after.system - before.system)
    effective = cpu / wall
    cpu_count = os.cpu_count() or 1
    print(f"\nwall={wall:.2f}s cpu={cpu:.2f}s effective_cores={effective:.2f} "
          f"cap={ANALYSIS_THREADS} cores={cpu_count}")
    # Two bounds, because one alone is meaningless on one machine or the other.
    # The first tracks the cap and has headroom for the pool threads ONNX keeps
    # outside intra_op.
    # The second is the citizenship requirement itself, and is the bound that
    # actually bites on a 4-core box where cap + slack would exceed the machine.
    assert effective <= ANALYSIS_THREADS * 2, (
        f"used {effective:.2f} cores against a cap of {ANALYSIS_THREADS}"
    )
    assert effective < cpu_count, (
        f"used {effective:.2f} of {cpu_count} cores, leaving nothing for the UI"
    )
