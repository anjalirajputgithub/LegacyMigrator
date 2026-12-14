"use strict";

const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { formatWithOptions } = require("node:util");

const MARKER = "LM_CHARACTERIZATION_V1 ";
const LIMIT = 2048;
class Unsupported extends Error {}

function tagged(value, objectPrototype, depth = 0) {
  if (depth > 8) throw new Unsupported("Return value is too deeply nested or cyclic.");
  if (value === null) return { type: "null", value: null };
  if (value === undefined) return { type: "undefined", value: null };
  switch (typeof value) {
    case "boolean": return { type: "bool", value };
    case "number": return { type: "number", value: Object.is(value, -0) ? "-0" : String(value) };
    case "string":
      if (value.length > LIMIT) throw new Unsupported("Text return value exceeds the serialization limit.");
      return { type: "string", value };
    case "object": break;
    default: throw new Unsupported("Return type is outside the supported protocol.");
  }

  if (Array.isArray(value)) {
    if (value.length > 64) throw new Unsupported("Return array exceeds the serialization limit.");
    const members = [];
    for (let index = 0; index < value.length; index += 1) {
      const property = Object.getOwnPropertyDescriptor(value, index);
      if (property && !Object.hasOwn(property, "value")) throw new Unsupported("Array accessor is unsupported.");
      members.push(property ? tagged(property.value, objectPrototype, depth + 1) : { type: "missing", value: null });
    }
    return { type: "array", value: members };
  }
  const proto = Object.getPrototypeOf(value);
  if (proto !== objectPrototype && proto !== null) throw new Unsupported("Return object must be a plain object.");
  const fields = Object.keys(value).sort();
  if (fields.length > 64) throw new Unsupported("Return object exceeds the serialization limit.");
  const members = fields.map((key) => {
    const property = Object.getOwnPropertyDescriptor(value, key);
    if (!Object.hasOwn(property, "value")) throw new Unsupported("Object accessor is unsupported.");
    if (key.length > LIMIT) throw new Unsupported("Object key exceeds the serialization limit.");
    return [key, tagged(property.value, objectPrototype, depth + 1)];
  });
  return { type: "object", value: members };
}

function captureOutput() {
  let stdout = "";
  let overflow = false;
  const record = (...args) => {
    if (overflow) return;
    const line = formatWithOptions({ customInspect: false, getters: false }, ...args) + "\n";
    overflow = Buffer.byteLength(stdout) + Buffer.byteLength(line) > LIMIT;
    if (!overflow) stdout += line;
  };
  return { record, snapshot: () => ({ stdout, overflow }) };
}

function run(request, source) {
  const output = captureOutput();
  const context = vm.createContext({ console: { log: output.record, info: output.record, warn() {}, error() {} } });
  const objectPrototype = vm.runInContext("Object.prototype", context);
  const parseArgs = vm.runInContext("JSON.parse", context);
  // A modern const/let declaration is a lexical binding, not a context property.
  // Resolve only a validated identifier, never a caller-provided expression.
  const name = request.function;
  const lookup = () => {
    if (!/^[\p{ID_Start}$_][\p{ID_Continue}$\u200c\u200d]*$/u.test(name)) return undefined;
    try { return vm.runInContext(name, context); } catch (_) { return undefined; }
  };
  const initialBinding = lookup();
  let args;
  try {
    vm.runInContext(source, context, { filename: "original.js" });
    args = parseArgs(JSON.stringify(request.arguments));
  } catch (_) {
    return { status: "error", detail: "The JavaScript module or arguments could not be loaded." };
  }
  const fn = lookup();
  if (typeof fn !== "function" || fn === initialBinding) {
    return { status: "missing_entrypoint", detail: "The function binding is absent or not callable." };
  }

  return observe(fn, args, objectPrototype, output);
}

function observe(fn, args, objectPrototype, output) {
  try {
    let value, error, raised = false;
    try { value = Reflect.apply(fn, undefined, args); }
    catch (err) { error = err; raised = true; }
    const { stdout, overflow } = output.snapshot();
    if (overflow) throw new Unsupported("Standard output exceeds the capture limit.");
    const observation = { stdout, stdout_encoding: "utf-8" };
    if (raised) {
      const category = error && typeof error.name === "string" ? error.name : "ThrownValue";
      const message = error && typeof error.message === "string" ? error.message : (
        error === null || typeof error !== "object" ? String(error) : ""
      );
      if (category.length > 100 || message.length > 1024) throw new Unsupported("Exception exceeds the serialization limit.");
      Object.assign(observation, { kind: "raised", exception: { category, message } });
    } else {
      Object.assign(observation, { kind: "returned", result: tagged(value, objectPrototype) });
    }
    return { status: "observed", observation };
  } catch (error) {
    return { status: "unsupported", detail: error instanceof Unsupported ? error.message : "Return value could not be serialized." };
  }
}

async function runRepository(request) {
  const output = captureOutput();
  const old = global.console;
  global.console = { log: output.record, info: output.record, warn() {}, error() {} };
  try {
    const root = path.resolve("repo");
    const entry = path.resolve(root, request.repository_entry);
    if (!entry.startsWith(root + path.sep)) return { status: "error", detail: "Invalid repository entrypoint." };
    let loaded;
    try {
      loaded = await import(pathToFileURL(entry).href);
    } catch (error) {
      const missing = error && ["MODULE_NOT_FOUND", "ERR_MODULE_NOT_FOUND"].includes(error.code);
      return { status: missing ? (request.target ? "missing_entrypoint" : "unsupported") : "error",
        detail: missing ? "A repository module dependency was unavailable." : "The repository entry module could not be loaded." };
    }
    const name = request.function;
    const fn = Object.hasOwn(loaded, name) ? loaded[name] : (
      loaded.default && Object.hasOwn(loaded.default, name) ? loaded.default[name] : undefined
    );
    if (typeof fn !== "function") {
      return { status: "missing_entrypoint", detail: "The repository export is missing or not callable." };
    }
    return observe(fn, request.arguments, Object.prototype, output);
  } finally {
    global.console = old;
  }
}

async function main() {
  let message;
  if (Number(process.versions.node.split(".")[0]) < 20) {
    message = '{"status":"infrastructure_error","detail":"The configured image must run Node.js 20 or newer."}';
  } else {
    const request = JSON.parse(fs.readFileSync("request.json", "utf8"));
    const outcome = request.repository_entry
      ? await runRepository(request)
      : run(request, fs.readFileSync("original.js", "utf8"));
    message = JSON.stringify(outcome);
  }
  if (Buffer.byteLength(message) > 14000) {
    message = '{"status":"unsupported","detail":"Serialized observation exceeds the capture limit."}';
  }
  process.stdout.write(MARKER + message + "\n");
}

if (require.main === module) main();
module.exports = { tagged };
