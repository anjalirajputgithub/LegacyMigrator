"""Pinned upstream evaluation slices. No checkout hooks or upstream scripts are run."""
import io
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from .cases import Case, Example

PUBLIC = {
    "public-humanize": {
        "language": "python", "url": "https://github.com/jmoiron/humanize.git",
        "commit": "a34c4e86fdc4804d1de287c34e7e007627fbe7c7", "license": "MIT",
        "paths": ["humanize/__init__.py", "humanize/compat.py", "humanize/filesize.py", "humanize/i18n.py",
                  "humanize/number.py", "humanize/time.py", "LICENCE"],
        "scope": "Runtime package and independent filesize consumer. Locale catalogs, upstream tests and build tools are excluded.",
    },
    "public-deep-equal": {
        "language": "javascript", "url": "https://github.com/inspect-js/node-deep-equal.git",
        "commit": "6261a56a70ca6d3a1cc03f6074e18405869312e8", "license": "MIT",
        "paths": ["index.js", "package.json", "README.markdown"],
        "scope": "Runtime module and independent consumer. Upstream tap/tape development dependencies are excluded.",
    },
}


def _git(directory, *args):
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), *args], capture_output=True, check=True, timeout=60,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Git could not {args[0]} the pinned upstream snapshot.") from error
    return result.stdout


def _read(metadata, upstream_directory):
    if upstream_directory:
        directory = upstream_directory
        commit = _git(directory, "rev-parse", "HEAD").decode().strip()
        if commit != metadata["commit"]:
            raise ValueError("Upstream checkout is not on the pinned commit.")
        payload = _git(directory, "archive", "--format=tar", commit, *metadata["paths"])
    else:
        with TemporaryDirectory(prefix="legacymigrator-benchmark-") as directory:
            _git(directory, "init", "-q")
            _git(directory, "fetch", "-q", "--depth=1", metadata["url"], metadata["commit"])
            commit = _git(directory, "rev-parse", "FETCH_HEAD").decode().strip()
            if commit != metadata["commit"]:
                raise ValueError("Upstream did not provide the pinned commit.")
            payload = _git(directory, "archive", "--format=tar", commit, *metadata["paths"])
    with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
        result = {}
        for name in metadata["paths"]:
            member = archive.getmember(name)
            if not member.isfile() or member.size > 130_000:
                raise ValueError("Pinned file exceeds the approved benchmark scope.")
            result[name] = archive.extractfile(member).read().decode("utf-8")
        return result


def public_case(identifier, upstream_directory: Path | None = None):
    metadata = PUBLIC[identifier]
    files = _read(metadata, upstream_directory)
    if identifier == "public-humanize":
        files["LICENSE"] = files.pop("LICENCE")
        files["consumer.py"] = (
            "from humanize.filesize import naturalsize\n\n"
            "def describe(value):\n"
            "    return naturalsize(value)\n"
        )
        return Case(identifier, "python", "consumer.py", files, "describe",
                    (Example((1,), "1 Byte"),),
                    (Example((1500,), "1.5 kB"), Example((999,), "999 Bytes")), provenance=metadata)
    files["README.md"] = files.pop("README.markdown")
    files["consumer.cjs"] = (
        "const deepEqual = require('./index.js');\n"
        "function equal(left, right, strict) { return deepEqual(left, right, {strict}); }\n"
        "module.exports = { equal };\n"
    )
    return Case(identifier, "javascript", "consumer.cjs", files, "equal",
                (Example(({"item": 1}, {"item": 1}, True), True),),
                (Example(("1", 1, False), True), Example(("1", 1, True), False)), provenance=metadata)
