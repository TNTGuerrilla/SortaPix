"""SigLIP 2 image and text embeddings for description search.

The image tower loads through the model registry with the other analysis
models. The text tower is three times larger (282M against 93M parameters for
the base model) and is only needed to embed a search query, so it loads on a
background thread: in the web app once the image tower is ready, otherwise
when the first search asks for it. Both are built from the same open_clip
checkpoint, and each keeps only its own tower.
"""
import os
import shutil
import threading

import numpy as np

from analyzer import graphics_card
from analyzer.registry import models as model_registry
from config import settings
from utils import download

# huggingface_hub warns on every download on Windows without Developer Mode.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# Setting value -> (open_clip model name, pretrained tag, stored model name).
MODEL_SPECS = {
    "light": ("ViT-B-16-SigLIP2", "webli", "siglip2-b16-224"),
    "standard": ("ViT-B-16-SigLIP2-384", "webli", "siglip2-b16-384"),
    "large": ("ViT-SO400M-16-SigLIP2-384", "webli", "siglip2-so400m16-384"),
}
DEFAULT_SETTING = "standard"
REGISTRY_NAME = "embed_image"


def current_setting():
    """The configured size, or "off". An unknown value means off, loudly."""
    value = str(settings.get("EMBEDDING_SEARCH", DEFAULT_SETTING)).strip().lower()
    if value == "off":
        return "off"
    if value not in MODEL_SPECS:
        print(f"[EMBED WARN] Unknown EMBEDDING_SEARCH value {value!r}; description search is off.")
        return "off"
    return value


def current_model_name():
    """Stored model name for the configured size, or None when off."""
    value = current_setting()
    return None if value == "off" else MODEL_SPECS[value][2]


# The setting value this run's image tower was loaded with ("off" included),
# set when _load_image_model starts. A live Settings change updates `settings`
# in place, but the loaded model does not change until a restart, so indexing
# and search must key off this, not off current_setting().
_active_value = None


def active_setting():
    """The size the loaded image tower was built with, or the configured size.

    Falls back to current_setting() before the image load starts, which
    matches what will load. Once it has started, a later Settings change must
    not change this until a restart.
    """
    return _active_value if _active_value is not None else current_setting()


def active_model_name():
    """Stored model name for active_setting(), or None when off."""
    value = active_setting()
    return None if value == "off" else MODEL_SPECS[value][2]


def _download(cfg):
    """Fetch a checkpoint before open_clip does, which cannot say how far it is.
    When this fails, open_clip tries by itself, and its error is the one shown."""
    import huggingface_hub
    from huggingface_hub.utils import tqdm
    from open_clip.constants import HF_SAFE_WEIGHTS_NAME

    repo = cfg["hf_hub"].rstrip("/")

    class Bar(tqdm):
        def __init__(self, *args, **options):
            super().__init__(*args, **options)
            self.here, self.all = options.get("initial") or 0, options.get("total") or 0
            download.report(repo, self.here, self.all)

        def update(self, n=1):
            self.here += n or 0
            download.report(repo, self.here, self.all)
            return super().update(n)

    try:
        if huggingface_hub.try_to_load_from_cache(repo, HF_SAFE_WEIGHTS_NAME) is None:
            huggingface_hub.hf_hub_download(repo, HF_SAFE_WEIGHTS_NAME, tqdm_class=Bar)
            download.ended(repo)
    except Exception as e:
        download.ended(repo, failed=True)
        print(f"[EMBED WARN] The first attempt to download {repo} failed: {e}")


def repair_cache_links(repo, root=None):
    """Turn the links to the files of a repo in the Hugging Face cache into plain
    files. Returns how many. Only one repo, as other programs may use the cache.

    The Hub library stores each file once, in blobs/, and makes the snapshot
    file a symbolic link to it. Windows can refuse to follow such a link ("The
    path cannot be traversed because it contains an untrusted mount point"),
    which Python reports as [Errno 22] Invalid argument, although the download
    is whole. A hard link to the blob costs no space; where that is not
    possible the file is copied. The blob stays, so the library still finds
    everything where it expects it. A link whose blob is missing is left alone.
    """
    if root is None:
        from huggingface_hub import constants
        root = constants.HF_HUB_CACHE
    repaired = 0
    for folder, _, names in os.walk(os.path.join(os.fspath(root), "models--" + repo.replace("/", "--"), "snapshots")):
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                continue
            blob = os.path.normpath(os.path.join(folder, os.readlink(path)))
            if not os.path.isfile(blob):
                continue
            temporary = path + ".plain"
            try:
                try:
                    os.link(blob, temporary)
                except OSError:
                    shutil.copyfile(blob, temporary)
                os.replace(temporary, path)
                repaired += 1
            except OSError as e:
                print(f"[EMBED WARN] Could not replace the link {path}: {e}")
                if os.path.exists(temporary):
                    os.remove(temporary)
    return repaired


def _build(value, keep):
    """Build one tower ("image" or "text") with only that tower's weights.

    Building the full checkpoint and then dropping a tower peaked at about four
    times the tower's steady memory (Standard image tower: +2.9 GB peak for
    +0.4 GB kept). Instead the model is created on the meta device, which
    allocates nothing, the unneeded tower is dropped, and only the kept tower's
    tensors are read from the cached safetensors file and assigned in place, so
    the peak is the tower itself. Other checkpoint formats fall back to the
    full build.
    """
    import open_clip  # imported here: it pulls in timm, and search may be off
    import torch

    name, pretrained, _ = MODEL_SPECS[value]
    cfg = open_clip.get_pretrained_cfg(name, pretrained)
    _download(cfg)
    path = open_clip.download_pretrained(cfg)
    repair_cache_links(cfg["hf_hub"].rstrip("/"))
    if not str(path).endswith(".safetensors"):
        model, _, preprocess = open_clip.create_model_and_transforms(name, pretrained=pretrained)
        _drop_other_tower(model, keep)
        return model.eval(), preprocess

    # load_weights=False still resolves the tag's preprocessing (mean, std,
    # resize mode). open_clip then logs that the model was "initialized
    # randomly", which is expected here: the weights are assigned below. The
    # device context also covers construction, which open_clip otherwise does
    # on the CPU, with random initialization, before moving to `device`.
    with torch.device("meta"):
        model, _, preprocess = open_clip.create_model_and_transforms(
            name, pretrained=pretrained, load_weights=False, device="meta")
    _drop_other_tower(model, keep)
    wanted = model.state_dict()
    state = {key: tensor.reshape(wanted[key].shape)
             for key, tensor in _read_safetensors(path, set(wanted)).items()}
    # strict: every kept tensor must come from the checkpoint, so nothing is
    # left on the meta device.
    model.load_state_dict(state, strict=True, assign=True)
    return model.eval(), preprocess


def _drop_other_tower(model, keep):
    if keep == "image":
        model.text = None
    else:
        model.visual = None


def _read_safetensors(path, keys):
    """The named tensors from a .safetensors file, in memory this process owns.

    Read with plain file reads rather than safetensors' memory map: mapped
    tensors stay backed by the file, and every page read through the map also
    counts toward the process's working set, which is what this is avoiding.
    The format is an 8-byte little-endian header length, a JSON header of
    {name: {dtype, shape, data_offsets}}, then the raw little-endian data.
    """
    import json

    import torch

    dtypes = {"F32": torch.float32, "F16": torch.float16, "BF16": torch.bfloat16}
    tensors = {}
    with open(path, "rb") as handle:
        header_size = int.from_bytes(handle.read(8), "little")
        header = json.loads(handle.read(header_size))
        data_start = 8 + header_size
        for key, info in header.items():
            if key not in keys:
                continue
            begin, end = info["data_offsets"]
            raw = torch.empty(end - begin, dtype=torch.uint8)
            handle.seek(data_start + begin)
            if handle.readinto(raw.numpy()) != end - begin:
                raise ValueError(f"{path} is truncated at {key}")
            tensors[key] = raw.view(dtypes[info["dtype"]]).reshape(info["shape"])
    return tensors


def _load_image_model():
    global _active_value
    value = current_setting()
    # Fixed before the "off" return and before the build, so neither a
    # Settings change during the load nor a switch away from "off" changes
    # which size search uses until a restart.
    _active_value = value
    return None if value == "off" else load_image_tower(value)


def load_image_tower(value):
    model, preprocess = _build(value, keep="image")
    return {"model": graphics_card.place(model), "preprocess": preprocess, "name": MODEL_SPECS[value][2]}


model_registry.register(REGISTRY_NAME, _load_image_model)


def image_model_if_ready():
    """The loaded image tower, or None if off, still loading, or failed.

    Never blocks. This answers for description search; analysis gets its
    tower from semantic_tags, which has one even while search is off.
    """
    try:
        if not model_registry.is_ready(REGISTRY_NAME):
            return None
        return model_registry.get(REGISTRY_NAME, timeout=0)
    except (KeyError, RuntimeError, TimeoutError):
        return None


def image_model_failure():
    try:
        return model_registry.failure(REGISTRY_NAME)
    except KeyError:
        return None


def _to_vector(features):
    vector = features[0].detach().float().cpu().numpy()
    norm = float(np.linalg.norm(vector))
    return (vector / norm if norm else vector).astype(np.float32)


def embed_image(image_bgr, loaded=None):
    """L2-normalized float32 embedding of a BGR image, or None if unavailable."""
    import cv2
    import torch
    from PIL import Image

    loaded = loaded or image_model_if_ready()
    if loaded is None:
        return None
    rgb = Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB))
    batch = loaded["preprocess"](rgb).unsqueeze(0)
    with torch.no_grad():
        features = loaded["model"].encode_image(batch, normalize=True)
    return _to_vector(features)


# The lock guards only the start of a load and its result, never the load
# itself, so a search never waits on it for long.
_text_lock = threading.Lock()
_text = None
_text_error = None
_text_thread = None


def _cached_tokenizer_file(repo, filename):
    """Path of `filename` in the local Hugging Face cache of `repo`, or None."""
    from huggingface_hub import try_to_load_from_cache

    path = try_to_load_from_cache(repo, filename)
    return path if isinstance(path, str) else None


def _tokenizer(name):
    """The open_clip tokenizer for model `name`, from the cache when it is there.

    open_clip hands the Hub repo name to transformers' AutoTokenizer, which
    first looks for the repo's config.json. SigLIP 2 repos have none; online
    that is a 404 and it carries on, but with HF_HUB_OFFLINE=1 the cache's
    "does not exist" marker is not consulted and the lookup fails, so the text
    tower could not load offline. Loading from the cached snapshot folder
    instead gives the same token ids and makes no network request. The first
    run, with nothing cached yet, goes through open_clip, which downloads.
    """
    import open_clip

    text_cfg = open_clip.get_model_config(name).get("text_cfg", {})
    repo = text_cfg.get("hf_tokenizer_name")
    if repo:
        repair_cache_links(repo)
    cached = [_cached_tokenizer_file(repo, f) for f in ("tokenizer.json", "tokenizer_config.json")] if repo else [None]
    if all(cached):
        import open_clip.tokenizer

        return open_clip.tokenizer.HFTokenizer(
            os.path.dirname(cached[0]),
            context_length=text_cfg.get("context_length"),
            tokenizer_mode=text_cfg.get("tokenizer_mode"),
            **text_cfg.get("tokenizer_kwargs", {}),
        )
    try:
        return open_clip.get_tokenizer(name)
    except Exception:
        # A first run downloads the tokenizer files here, as links.
        if not repo or not repair_cache_links(repo):
            raise
        return open_clip.get_tokenizer(name)


def _load_text_model(value):
    """Build the text tower for `value`. Seconds on a fast PC, minutes on a slow one."""
    model, _ = _build(value, keep="text")
    return {
        "model": model,
        "tokenizer": _tokenizer(MODEL_SPECS[value][0]),
        "scale": float(model.logit_scale.detach().exp()),
        "bias": float(model.logit_bias.detach()),
        "name": MODEL_SPECS[value][2],
    }


def _run_text_load(value):
    global _text, _text_error
    try:
        loaded = _load_text_model(value)
    except Exception as exc:
        print(f"[EMBED ERROR] Text tower failed to load: {exc}")
        with _text_lock:
            _text_error = exc
    else:
        with _text_lock:
            _text = loaded
        print("[EMBED] Text tower ready.")


def start_text_model():
    """Start loading the text tower on a background thread, once. Never blocks.

    A failure is remembered for the rest of the run, so a missing download is
    reported once rather than retried on every search; a restart retries.
    """
    global _text_thread
    with _text_lock:
        if _text is not None or _text_error is not None or _text_thread is not None:
            return
        value = active_setting()
        if value == "off":
            return
        _text_thread = threading.Thread(target=_run_text_load, args=(value,),
                                        name="load-embed_text", daemon=True)
        _text_thread.start()


PRELOAD_POLL_SEC = 0.5


def preload_text_model(stop):
    """Start the text tower once the image tower is ready, so a search almost
    never finds it loading. For the web app's startup thread.

    Polls the registry rather than waiting on the image load, so it holds no
    lock and delays nothing; the text load itself runs on its own thread. Does
    nothing if search is off, the image tower failed, or `stop` (a
    threading.Event, set at shutdown) is set first.
    """
    while not stop.is_set():
        if image_model_failure() is not None:
            return
        try:
            ready = model_registry.is_ready(REGISTRY_NAME)
        except KeyError:
            return
        if ready:
            # Ready with no model means the loader found search off.
            if image_model_if_ready() is not None:
                start_text_model()
            return
        stop.wait(PRELOAD_POLL_SEC)


def text_model(wait=False):
    """The text tower, or None when off, still loading, or failed.

    Starts the load if nobody has. Waits for it only when `wait` is set, which
    is for scripts and tests: a search request must not sit on a load of
    seconds to minutes, so it gets no description results until it is ready.
    """
    start_text_model()
    thread = _text_thread
    if wait and thread is not None:
        thread.join()
    return _text


def text_model_loading():
    """True while the text tower is loading in the background."""
    thread = _text_thread
    return (_text is None and _text_error is None
            and thread is not None and thread.is_alive())


def text_model_error():
    return _text_error


def embed_text(text, loaded=None):
    """L2-normalized float32 embedding of a query, or None if unavailable.

    Never waits for the text tower to load; see text_model().
    """
    loaded = loaded or text_model()
    if loaded is None:
        return None
    import torch  # takes seconds the first time, so not before it is needed

    with torch.no_grad():
        features = loaded["model"].encode_text(loaded["tokenizer"]([text]), normalize=True)
    return _to_vector(features)


def probabilities(cosines, loaded=None):
    """SigLIP's match probability for each cosine similarity.

    Absolute values are not comparable across queries (correct top matches
    scored from 0.0008 to 0.79 in testing), so callers compare them only
    within one query. `loaded` is the text tower the query was embedded with.
    """
    loaded = loaded or text_model()
    logits = loaded["scale"] * np.asarray(cosines, dtype=np.float32) + loaded["bias"]
    return 1.0 / (1.0 + np.exp(-logits))
