import os
from random import random

from src.core.stone import form
from src.util import BASE_DIR, gend, resolve_key

# kind -> (filename suffix, extension); each kind gets its own scrolls/ folder.
MODES = {
    "summaries": ("", "json"),
    "logs": ("-{form_id}", "json"),
    "publish": ("-full", "txt"),
}


def editor(whisp_cache, form_key) -> list[str]:
    """Write whisp_cache once per format in form_key; return the paths."""
    eggs = form(form_key, whisp_cache)
    paths = [writer(egg, spec) for spec, egg in zip(resolve_key(form_key), eggs)]
    print("Write complete.")
    return paths


def writer(tons, form_id, kind="logs") -> str:
    suffix, extension = MODES[kind]
    nj = os.path.join(BASE_DIR, "scrolls", kind)
    os.makedirs(nj, exist_ok=True)
    name = f"{gend()}{suffix.format(form_id=form_id)}-{random()}.{extension}"
    path = os.path.join(nj, name)
    with open(path, "a") as f:
        f.write(tons)
    return path
