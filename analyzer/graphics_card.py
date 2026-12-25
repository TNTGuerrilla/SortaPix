"""Run the models on an NVIDIA graphics card when the PC has one that works.

The same program runs everywhere. A card is used only with the GPU version of
torch (requirements-gpu.txt), and only for the detector, the SigLIP 2 image
tower and Places365: OpenCV's face models and Tesseract have no GPU version.

Every model also keeps a copy in ordinary memory. If the card fails, for example
because a game has filled its memory, the photo is redone on the processor and
everything stays there until a restart.
"""
import copy
import threading
import weakref

from config import settings

CARD = "cuda:0"

# Decided once, by the first model that loads. Afterwards one of the two is set.
_name = None     # the card's name
_problem = None  # why it is not used
_deciding = threading.Lock()
# One model at a time. Each needs only milliseconds, and running several at once
# would take several times the memory.
_card = threading.Lock()
_placed = weakref.WeakSet()


def _try_out():
    """Raises when the card cannot run this version of torch. A card can be
    reported as available and still be too new or too old for it."""
    import torch
    square = torch.ones(32, 32, device=CARD)
    if float((square @ square).sum()) != 32 ** 3:
        raise RuntimeError("it gave a wrong result")


def _first_line(error):
    return (str(error).strip() or type(error).__name__).splitlines()[0]


def _decide():
    global _name, _problem
    import torch

    if settings.get("USE_GPU", True) is False:
        _problem = "it is turned off in Settings."
    elif torch.version.cuda is None:
        _problem = "SortaPix was installed without graphics card support."
    elif not torch.cuda.is_available():
        _problem = "no NVIDIA card was found. If this PC has one, update its driver."
    else:
        name = torch.cuda.get_device_name(0)
        try:
            _try_out()
        except Exception as e:
            _problem = f"the {name} does not work with this version of SortaPix ({_first_line(e)})."
        else:
            _name = name
    print(f"[GPU] {status()}")


def in_use():
    """Whether models run on the card. Decides it on the first call."""
    with _deciding:
        if _name is None and _problem is None:
            _decide()
        return _problem is None


def status():
    """One sentence for the Settings page. Never waits and never decides."""
    if _problem is not None:
        return f"Not in use: {_problem}"
    if _name is not None:
        return f"In use: {_name}."
    return "Shown here once the models have loaded."


def _explain(error):
    import torch
    if isinstance(error, torch.cuda.OutOfMemoryError):
        return "its memory was full"
    return f"it stopped working ({_first_line(error)})"


def _stop_using(problem):
    global _problem
    with _deciding:
        if _problem is not None:
            return
        _problem = f"{problem}. SortaPix tries it again after a restart."
    print(f"[GPU] {status()}")
    try:
        # Something else, such as a game, may need the memory.
        with _card:
            for model in list(_placed):
                model._on_card = None
            import torch
            torch.cuda.empty_cache()
    except Exception:
        pass  # a card that is gone cannot be tidied up


def run(on_card, on_processor):
    """on_card() while the card works, otherwise on_processor()."""
    if in_use():
        problem = None
        try:
            with _card:
                if _problem is None:  # it may have failed while this waited
                    return on_card()
        except RuntimeError as e:  # what torch raises for a full or lost card
            problem = _explain(e)
        # Outside the except block, since the error holds on to the model and
        # with it the card's memory. The processor goes first, because a photo
        # that fails there too is not the card's fault.
        result = on_processor()
        if problem is not None:
            _stop_using(problem)
        return result
    return on_processor()


class _Placed:
    """A model on the card that takes and returns ordinary tensors."""

    def __init__(self, model):
        self._on_processor = model
        self._on_card = copy.deepcopy(model).to(CARD)
        _placed.add(self)

    def __call__(self, batch):
        return run(lambda: self._on_card(batch.to(CARD)).cpu(),
                   lambda: self._on_processor(batch))

    def encode_image(self, batch, **options):
        return run(lambda: self._on_card.encode_image(batch.to(CARD), **options).cpu(),
                   lambda: self._on_processor.encode_image(batch, **options))


def place(model):
    """The model, on the card if one is in use."""
    if not in_use():
        return model
    try:
        return _Placed(model)
    except RuntimeError as e:
        problem = _explain(e)
    _stop_using(problem)
    return model
