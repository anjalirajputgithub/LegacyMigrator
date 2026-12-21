"""
Splits a source file into chunks for embedding.

Why not just cut every N characters? A function sliced in half embeds
badly and retrieves badly. tree-sitter lets us cut on real boundaries:
one top-level function/class/statement = one chunk. Anything bigger than
MAX_CHARS is split further into its children (e.g. a class -> its methods).
"""

from dataclasses import dataclass
from pathlib import PurePath

import tree_sitter_python as tspython
import tree_sitter_javascript as tsjavascript
from tree_sitter import Language, Parser

MAX_CHARS = 1500
MIN_CHARS = 20  # drops junk like a lone identifier left over after splitting

_LANGS = {
    "python": Language(tspython.language()),
    "javascript": Language(tsjavascript.language()),
}
_EXT = {".py": "python", ".js": "javascript", ".cjs": "javascript", ".mjs": "javascript"}
_SKIP_TYPES = {"comment", "import_statement", "import_from_statement"}


@dataclass
class Chunk:
    file_path: str
    language: str
    start_line: int  # 1-based
    end_line: int
    text: str


def detect_language(path: str) -> str | None:
    return _EXT.get(PurePath(path).suffix.lower())


def _split(node):
    pending = [node]
    while pending:
        node = pending.pop()
        size = node.end_byte - node.start_byte
        if size <= MAX_CHARS or node.named_child_count == 0 or node.type in _SKIP_TYPES:
            yield node
        else:
            pending.extend(reversed(node.named_children))


def chunk_file(path: str, content: str) -> list[Chunk]:
    language = detect_language(path)
    if language is None:
        return []

    source = content.encode()
    tree = Parser(_LANGS[language]).parse(source)

    chunks = []
    for top in tree.root_node.named_children:
        if top.type in _SKIP_TYPES:
            continue
        for node in _split(top):
            text = source[node.start_byte:min(node.end_byte, node.start_byte + MAX_CHARS)].decode(errors="ignore")
            if len(text.strip()) < MIN_CHARS or node.type in _SKIP_TYPES:
                continue
            chunks.append(Chunk(
                file_path=path,
                language=language,
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                text=text,
            ))
    return chunks