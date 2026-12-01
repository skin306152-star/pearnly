"""LINE rich-menu cell wording: one declaration per product, read by the tile renderers and the drift check.

Each product declares its cells once in its rich-menu module (`FUNCTIONS` = order, `TEXT` = title / subtitle
msgids per cell): ERP `integrations/line_menu.py`, Cowork `line/menu.py`. The chat menu card reads the same
`TEXT` at run time; the tile renderers read it here (without importing Frappe) and record what they drew in
`tiles/text.json`, so `tests/test_line_menu_card.py` turns red when the wording changes and the tiles were not
re-rendered, or when the card and the rich menu stop listing the same cells (user 2026-12-01: the rich menu
and the card menu always change together).
"""
import ast
import csv
import hashlib
import json
from pathlib import Path

LANGS = ("th", "zh", "en", "ja")
MANIFEST = "text.json"


def declared(module: Path):
    """(cells, `TEXT`) of a rich-menu module: cells = `FUNCTIONS` (the permission cells, in order) plus `MANUAL`
    (the user-manual cell everyone has, user 2026-12-01) when the module declares one."""
    values = {}
    for node in ast.parse(module.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ("FUNCTIONS", "TEXT", "MANUAL"):
                    values[target.id] = ast.literal_eval(node.value)
    return tuple(values["FUNCTIONS"]) + ((values["MANUAL"],) if "MANUAL" in values else ()), dict(values["TEXT"])


def literal(module: Path, name: str):
    """A top-level literal of a module (read without importing it)."""
    for node in ast.parse(module.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(f"{module} declares no {name}")


def colors(module: Path) -> dict:
    """`COLORS` literal of a rich-menu module: cell -> (accent, card border), shared by the tiles and the chat menu card."""
    for node in ast.parse(module.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "COLORS" for t in node.targets):
            return dict(ast.literal_eval(node.value))
    raise KeyError(f"{module} declares no COLORS")


def glossary(tsv: Path) -> dict:
    """msgid -> {lang: text}, first row of a msgid wins (as `_()` sees the generated translations)."""
    rows = {}
    with open(tsv, encoding="utf-8") as handle:
        for row in csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE):
            if len(row) >= 4 and row[0] not in rows:
                rows[row[0]] = dict(zip(("en", "zh", "th", "ja"), row[:4]))
    return rows


def wording(text: dict, words: dict) -> dict:
    """cell -> lang -> [title, subtitle] as drawn on the tiles."""
    return {name: {lang: [words[title][lang], words[subtitle][lang]] for lang in LANGS}
            for name, (title, subtitle) in text.items()}


def tile_hashes(out: Path, names) -> dict:
    """cell -> lang -> sha256 (first 16) of the tile image: replacing or reverting a tile alone shows up in the check."""
    return {name: {lang: hashlib.sha256((out / f"{name}-{lang}.png").read_bytes()).hexdigest()[:16] for lang in LANGS}
            for name in names}


def write_manifest(out: Path, drawn: dict) -> None:
    manifest = {"wording": drawn, "tiles": tile_hashes(out, drawn)}
    (out / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
