"""Signs a release, so that installed copies accept it as an update.

    python tools/sign_release.py --new-key      once, makes the key
    python tools/sign_release.py FILE.zip       for each release

The second one writes FILE.zip.sig. Attach both to the release on GitHub. The
key is protected by a password, and stays outside of the project, by default in
.sortapix in your home folder. Keep a copy of that file in a safe place: without
it, installed copies can never update themselves again. Its public part goes to
backend/update_keys.txt, which has to be committed before the release is built.
"""
import argparse
import getpass
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from backend import signatures  # noqa: E402

KEY = Path.home() / ".sortapix" / "signing-key.pem"
SHORTEST = 12

ask = getpass.getpass


def new_key(path):
    path = Path(path).resolve()
    if path.is_relative_to(REPO):
        sys.exit("The key has to be outside of the project, so that it is never published.")
    if path.exists():
        sys.exit(f"There is a key already: {path}")
    print("Choose a password for the key. What you type is not shown.")
    password = ask("Password: ")
    if len(password) < SHORTEST:
        sys.exit(f"The password needs at least {SHORTEST} characters.")
    if ask("Once more: ") != password:
        sys.exit("These were not the same. Please start again.")
    key = Ed25519PrivateKey.generate()
    data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.BestAvailableEncryption(password.encode("utf-8")))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "xb") as file:
        file.write(data)
    path.chmod(0o600)
    with open(signatures.KEYS, "a", encoding="utf-8") as file:
        file.write(signatures.written(key.public_key()) + "\n")
    print(f"\nYour key is in {path}\nCopy this file to a safe place, such as a USB stick, and never publish it.\n"
          f"Its public part was added to {signatures.KEYS}")


def sign(file, path):
    file, path = Path(file), Path(path)
    if not path.is_file():
        sys.exit(f"There is no key in {path}. To make one, run: python tools/sign_release.py --new-key")
    data = file.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        version = json.loads(archive.read("SortaPix/release.json"))["version"]
        shipped = archive.read("SortaPix/backend/update_keys.txt").decode("utf-8").split()
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), ask("Password of the key: ").encode("utf-8"))
    except ValueError:
        sys.exit("The password is wrong.")
    if signatures.written(key.public_key()) not in shipped:
        sys.exit("This release does not have the public part of this key in backend/update_keys.txt, so copies of it "
                 "would refuse the next update. Commit that file, and build the release again.")
    target = file.with_name(file.name + ".sig")
    target.write_text(signatures.sign(key, version, hashlib.sha256(data).hexdigest()), encoding="ascii")
    print(f"Signed version {version}: {target}")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", nargs="?")
    parser.add_argument("--new-key", action="store_true")
    parser.add_argument("--key", default=KEY, help="another place for the key")
    options = parser.parse_args()
    if options.new_key:
        new_key(options.key)
    elif options.file:
        sign(options.file, options.key)
    else:
        parser.error("Which file?")
