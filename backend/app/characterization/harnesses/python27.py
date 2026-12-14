"""Python 2.7-compatible runner. Entry point is invoked only by Docker."""

import base64
import importlib
import json
import os
import sys

try:
    TEXT = unicode
    INTEGERS = (int, long)
except NameError:
    TEXT = str
    INTEGERS = (int,)

if sys.version_info[0] == 3:
    from collections.abc import Iterator
else:
    Iterator = ()

MARKER = "LM_CHARACTERIZATION_V1 "
LIMIT = 2048


class Unsupported(Exception):
    pass


class BoundedOutput(object):
    encoding = "utf-8"
    softspace = 0

    def __init__(self):
        self.data = bytearray()
        self.overflow = False

    def write(self, text):
        if isinstance(text, TEXT):
            text = text.encode("utf-8")
        remaining = LIMIT - len(self.data)
        self.overflow = self.overflow or len(text) > remaining
        self.data.extend(text[:remaining])

    def flush(self):
        pass

    def result(self):
        raw = bytes(self.data)
        try:
            return raw.decode("utf-8"), "utf-8"
        except UnicodeError:
            return base64.b64encode(raw).decode("ascii"), "base64"


def tagged(value, depth=0, describe_lazy=False):
    if depth > 8:
        raise Unsupported("Return value is too deeply nested or cyclic.")
    kind = type(value)
    if value is None:
        return {"type": "null", "value": None}
    if kind is bool:
        return {"type": "bool", "value": value}
    if kind in INTEGERS:
        if value.bit_length() > 4096:
            raise Unsupported("Integer return value exceeds the serialization limit.")
        return {"type": "int", "value": str(value)}
    if kind is float:
        return {"type": "float", "value": repr(value)}
    if kind is TEXT:
        if len(value) > LIMIT:
            raise Unsupported("Text return value exceeds the serialization limit.")
        value.encode("utf-8")
        return {"type": "string", "value": value}
    if kind is bytes:
        if len(value) > LIMIT:
            raise Unsupported("Byte return value exceeds the serialization limit.")
        return {"type": "bytes", "value": base64.b64encode(value).decode("ascii")}
    if describe_lazy and kind is range:
        return {"type": "range", "value": None}
    if describe_lazy and isinstance(value, Iterator):
        return {"type": "iterator", "value": None}
    if kind not in (list, tuple, dict, set, frozenset):
        raise Unsupported("Return type is outside the supported protocol.")
    if len(value) > 64:
        raise Unsupported("Return collection exceeds the serialization limit.")
    if kind is dict:
        members = [[tagged(key, depth + 1, describe_lazy), tagged(item, depth + 1, describe_lazy)] for key, item in value.items()]
        members.sort(key=lambda pair: json.dumps(pair[0], sort_keys=True))
    else:
        members = [tagged(item, depth + 1, describe_lazy) for item in value]
        if kind in (set, frozenset):
            members.sort(key=lambda item: json.dumps(item, sort_keys=True))
    return {"type": kind.__name__, "value": members}


def run(request, describe_lazy=False):
    stdout, stderr = BoundedOutput(), BoundedOutput()
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = stdout, stderr
    try:
        namespace = {"__name__": "__legacy_characterization__"}
        try:
            if "repository_entry" in request:
                root, name = request["repository_entry"]
                sys.path.insert(0, os.path.abspath(os.path.join("repo", root)))
                sys.path.insert(1, os.path.abspath("repo"))
                namespace = vars(importlib.import_module(name))
            else:
                with open("original.py", "rb") as source:
                    eval(compile(source.read(), "original.py", "exec"), namespace)
        except ImportError:
            return {"status": "missing_entrypoint" if request.get("target") else "unsupported",
                    "detail": "A Python repository dependency could not be loaded."}
        except Exception:
            return {"status": "error", "detail": "The Python module could not be loaded."}
        function = namespace.get(request["function"])
        if not callable(function):
            return {"status": "missing_entrypoint", "detail": "The function binding is absent or not callable."}
        try:
            value = function(*request["arguments"])
        except SystemExit as error:
            code = error.code
            if code is None:
                code = 0
            elif isinstance(code, INTEGERS):
                code = code % 256
            else:
                code = 1
            return {"status": "exited", "exit_code": code}
        except Exception as error:
            message = TEXT(error)
            category = type(error).__name__
            if len(message) > 1024 or len(category) > 100:
                raise Unsupported("Exception exceeds the serialization limit.")
            message.encode("utf-8")
            observation = {"kind": "raised", "exception": {"category": category, "message": message}}
        else:
            observation = {"kind": "returned", "result": tagged(value, describe_lazy=describe_lazy)}
        if stdout.overflow:
            raise Unsupported("Standard output exceeds the capture limit.")
        observation["stdout"], observation["stdout_encoding"] = stdout.result()
        return {"status": "observed", "observation": observation}
    except (Unsupported, UnicodeError) as error:
        return {"status": "unsupported", "detail": str(error)[:200]}
    finally:
        sys.stdout, sys.stderr = saved


if __name__ == "__main__":
    version = (3,) if sys.argv[1:] == ["3"] else (2, 7)
    if sys.version_info[:len(version)] != version:
        message = '{"status":"infrastructure_error","detail":"The configured Python image has the wrong runtime version."}'
    else:
        with open("request.json", "r") as request_file:
            request = json.load(request_file)
        message = json.dumps(run(request, describe_lazy=version == (3,)), ensure_ascii=True, separators=(",", ":"))
    if len(message) > 14000:
        message = '{"status":"unsupported","detail":"Serialized observation exceeds the capture limit."}'
    sys.stdout.write(MARKER + message + "\n")
