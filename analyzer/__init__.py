import os

# Intel OpenMP, which torch uses, keeps idle threads spinning for 200 ms in case
# more work comes. With several photos analyzed at once that kept 5 more
# processor threads busy and was no faster. Read once, when torch is loaded.
os.environ.setdefault("KMP_BLOCKTIME", "0")
