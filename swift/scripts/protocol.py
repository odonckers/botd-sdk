"""Generates Sources/BotdClient/Wire.swift from botd's wire protocol schema in ../protocol/.

    python3 scripts/protocol.py            regenerate
    python3 scripts/protocol.py --check    fail when Wire.swift is out of date

Standard library only. To move the schema to another botd commit, run
`npm run protocol -- --sync <commit>` in ../typescript, then this.

A tagged union, a oneOf whose variants each set one property (`type`,
`kind`, ...) to their own constant, becomes an enum with a case per
variant and `other`, which holds a variant newer than this package as it
came. Any other union becomes one struct with every field of every
variant, as go/internal/protocolgen does, and a field two variants spell
with different types becomes a `JSONValue`. A string type is a struct over
its raw value, with a constant for each value the schema lists, so a value
a newer server adds still decodes. Every type sits in the `Wire`
namespace, so names such as `Thread`, `Sequence` and `Notification` never
shadow Foundation's or the standard library's, and generated code names
each type in full.
"""

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL = HERE.parent.parent / "protocol"
OUT = HERE.parent / "Sources" / "BotdClient" / "Wire.swift"

DOC_KEYS = {
    "description",
    "title",
    "default",
    "format",
    "minimum",
    "maximum",
    "pattern",
    "examples",
    "uniqueItems",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
    "not",
    "$schema",
}
KEYWORDS = {
    "associatedtype",
    "class",
    "deinit",
    "enum",
    "extension",
    "fileprivate",
    "func",
    "import",
    "init",
    "inout",
    "internal",
    "let",
    "open",
    "operator",
    "private",
    "precedencegroup",
    "protocol",
    "public",
    "rethrows",
    "static",
    "struct",
    "subscript",
    "typealias",
    "var",
    "break",
    "case",
    "catch",
    "continue",
    "default",
    "defer",
    "do",
    "else",
    "fallthrough",
    "for",
    "guard",
    "if",
    "in",
    "repeat",
    "return",
    "throw",
    "switch",
    "where",
    "while",
    "as",
    "await",
    "false",
    "is",
    "nil",
    "self",
    "Self",
    "super",
    "throws",
    "true",
    "try",
    "Any",
    "Type",
}
INITIALISMS = {
    "id": "ID",
    "ids": "IDs",
    "url": "URL",
    "uri": "URI",
    "json": "JSON",
    "sql": "SQL",
    "api": "API",
    "mcp": "MCP",
    "tcp": "TCP",
}

defs: dict = {}


def load() -> str:
    roots = {}
    for name, file in [("ServerFrame", "server-frame.json"), ("ClientFrame", "client-frame.json")]:
        schema = json.loads((PROTOCOL / file).read_text())
        for n, d in schema.pop("$defs", {}).items():
            if n in defs and defs[n] != d:
                sys.exit(f"protocol.py: {n} differs between the client and server schemas")
            defs[n] = d
        roots[name] = schema
    defs.update(roots)
    return (PROTOCOL / "SOURCE").read_text().strip()


def ref_name(ref: str) -> str:
    return ref.removeprefix("#/$defs/")


def without_docs(s: dict) -> dict:
    return {k: v for k, v in s.items() if k not in DOC_KEYS}


def variants(s: dict) -> list:
    return list(s.get("oneOf", [])) + list(s.get("anyOf", []))


def nullable(s: dict):
    """X for anyOf [X, null] and for type [X, "null"], else None."""
    t = s.get("type")
    if isinstance(t, list) and len(t) == 2 and "null" in t:
        inner = dict(s)
        inner["type"] = t[1 - t.index("null")]
        return inner
    vs = s.get("anyOf", [])
    if len(vs) == 2:
        for i, v in enumerate(vs):
            if isinstance(v, dict) and v.get("type") == "null":
                return vs[1 - i]
    return None


def is_stringish(s: dict) -> bool:
    if s.get("type") == "string":
        return True
    vs = variants(s)
    if not vs or "properties" in s:
        return False
    return all(isinstance(v, dict) and is_stringish(v) for v in vs)


def is_objectish(s: dict) -> bool:
    if s.get("type") == "object" or "properties" in s or "allOf" in s:
        return True
    if "$ref" in s and len(without_docs(s)) > 1:
        return True
    vs = variants(s)
    if not vs or nullable(s) is not None:
        return False
    return all(isinstance(v, dict) and is_objectish(v) for v in vs)


def string_values(s: dict) -> list:
    out = []
    if isinstance(s.get("const"), str):
        out.append(s["const"])
    out += [e for e in s.get("enum", []) if isinstance(e, str)]
    for v in variants(s):
        if isinstance(v, dict):
            out += string_values(v)
    return out


def words(s: str) -> list:
    return [w for w in re.split(r"[_\-. /*]+", s) if w]


def type_name(s: str) -> str:
    out = ""
    for w in words(s):
        out += INITIALISMS.get(w, w[0].upper() + w[1:]) if w == w.lower() else w[0].upper() + w[1:]
    out = out or "X"
    return "N" + out if out[0].isdigit() else out


def member_name(s: str) -> str:
    ws = words(s)
    if not ws:
        return "x"
    out = ws[0] if ws[0] != ws[0].upper() else ws[0].lower()
    out = out[0].lower() + out[1:]
    for w in ws[1:]:
        out += INITIALISMS.get(w, w[0].upper() + w[1:])
    return "n" + out if out[0].isdigit() else out


def ident(name: str) -> str:
    return f"`{name}`" if name in KEYWORDS else name


def doc(text, indent: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return "".join(f"{indent}///{(' ' + line) if line else ''}\n" for line in text.split("\n"))


class Field:
    def __init__(self, json_name, typ, required, docs=""):
        self.json = json_name
        self.typ = typ
        self.required = required
        self.doc = docs
        self.conflict = False
        self.tag = False


def union_tag(s: dict):
    """The property every variant of a oneOf sets to its own constant, if any."""
    vs = s.get("oneOf", [])
    if not vs or not all(isinstance(v, dict) and is_objectish(v) for v in vs):
        return None
    consts = [
        {k for k, p in v.get("properties", {}).items() if isinstance(p, dict) and isinstance(p.get("const"), str)}
        for v in vs
    ]
    common = set.intersection(*consts)
    for key in sorted(common):
        values = [v["properties"][key]["const"] for v in vs]
        if len(set(values)) == len(values):
            return key
    return None


class Gen:
    def __init__(self):
        self.named: dict = {}  # Swift name -> declaration
        self.strings: set = {"String"}  # the Swift types that are strings on the wire

    def define(self, name: str, s: dict) -> None:
        swift = type_name(name)
        if swift in self.named:
            return
        self.named[swift] = ""  # a placeholder against recursion
        d = doc(s.get("description"), "    ")
        if is_stringish(s):
            self.strings.add(f"Wire.{swift}")
            self.named[swift] = d + string_struct(swift, string_values(s))
        elif is_objectish(s):
            self.named[swift] = d + self.object_decl(swift, s, "    ", f"Wire.{swift}")
        else:
            self.named[swift] = d + f"    public typealias {swift} = {self.swift_type(s, swift)}\n"

    def swift_type(self, s, hint: str) -> str:
        """The Swift type of a schema used as a field or element. `hint` names an inline object that needs a type."""
        if not isinstance(s, dict) or not without_docs(s):
            return "JSONValue"
        if "$ref" in s and len(without_docs(s)) == 1:
            name = ref_name(s["$ref"])
            self.define(name, defs[name])
            return f"Wire.{type_name(name)}"
        inner = nullable(s)
        if inner is not None:
            return self.swift_type(inner, hint)
        if is_stringish(s):
            return "String"
        if is_objectish(s):
            extra = s.get("additionalProperties")
            if isinstance(extra, dict) and "properties" not in s:
                return f"[String: {self.swift_type(extra, hint + 'Value')}]"
            if self.named.get(hint):
                sys.exit(f"protocol.py: two types would be named {hint}")
            self.named[hint] = ""
            self.named[hint] = self.object_decl(hint, s, "    ", f"Wire.{hint}")
            return f"Wire.{hint}"
        t = s.get("type")
        if t == "integer":
            return "Int64"
        if t == "number":
            return "Double"
        if t == "boolean":
            return "Bool"
        if t == "array":
            return f"[{self.swift_type(s.get('items'), hint + 'Item')}]"
        return "JSONValue"

    def fields(self, s: dict, hint: str) -> list:
        out: list = []

        def add(f: Field) -> None:
            for o in out:
                if o.json == f.json:
                    if o.typ != f.typ:
                        if o.typ in self.strings and f.typ in self.strings:
                            o.typ = "String"
                        else:
                            o.conflict = True
                    o.required = o.required and f.required
                    o.tag = o.tag and f.tag
                    return
            out.append(f)

        required = set(s.get("required", []))
        if "$ref" in s:
            name = ref_name(s["$ref"])
            self.define(name, defs[name])
            for f in self.fields(defs[name], type_name(name)):
                add(f)
        for sub in s.get("allOf", []):
            for f in self.fields(sub, hint):
                add(f)
        props = s.get("properties", {})
        for k in sorted(props):
            p = props[k] if isinstance(props[k], dict) else {}
            f = Field(
                k,
                self.swift_type(p, hint + type_name(k)),
                k in required and nullable(p) is None,
                p.get("description", ""),
            )
            f.tag = isinstance(p.get("const"), str)
            add(f)
        for key in ("oneOf", "anyOf"):
            vs = s.get(key, [])
            if not vs:
                continue
            # A field is required in the union only when every variant requires it.
            counts: dict = {}
            tags: dict = {}
            collected = []
            for v in vs:
                if not isinstance(v, dict) or not is_objectish(v):
                    continue
                for f in self.fields(v, hint):
                    if f.required:
                        counts[f.json] = counts.get(f.json, 0) + 1
                    if f.tag:
                        tags[f.json] = tags.get(f.json, 0) + 1
                    f.doc = ""
                    collected.append(f)
            for f in collected:
                f.required = counts.get(f.json, 0) == len(vs)
                f.tag = tags.get(f.json, 0) == len(vs)
                add(f)
        return out

    def object_decl(self, name: str, s: dict, indent: str, path: str) -> str:
        """A tagged union as an enum, anything else that holds fields as a struct."""
        tag = union_tag(s)
        if tag is not None:
            return self.enum_decl(name, s, tag, indent, path)
        return self.struct_decl(name, self.fields(s, name), indent)

    def enum_decl(self, name: str, s: dict, tag: str, indent: str, path: str) -> str:
        i2, i3, i4 = indent + "    ", indent + "        ", indent + "            "
        cases = []  # (case name, tag value, payload type or None, doc, nested decl)
        for v in s["oneOf"]:
            value = v["properties"][tag]["const"]
            case = member_name(value)
            rest = dict(v)
            rest["properties"] = {k: p for k, p in v["properties"].items() if k != tag}
            rest["required"] = [r for r in v.get("required", []) if r != tag]
            nested = ""
            only_ref = "$ref" in rest and not rest["properties"] and not variants(rest) and "allOf" not in rest
            if only_ref:
                ref = ref_name(rest["$ref"])
                self.define(ref, defs[ref])
                payload = f"Wire.{type_name(ref)}"
            else:
                fields = [f for f in self.fields(rest, type_name(name) + type_name(value)) if f.json != tag]
                if fields:
                    nested_name = type_name(value)
                    payload = f"{path}.{nested_name}"
                    nested = self.struct_decl(nested_name, fields, i2)
                else:
                    payload = None
            cases.append((case, value, payload, v.get("description", ""), nested))
        names = [c[0] for c in cases]
        if "other" in names or len(set(names)) != len(names):
            sys.exit(f"protocol.py: the cases of {name} collide")
        b = f"{indent}public enum {name}: Codable, Hashable, Sendable {{\n"
        for case, _, payload, d, _ in cases:
            b += doc(d, i2)
            b += f"{i2}case {ident(case)}" + (f"({payload})" if payload else "") + "\n"
        b += f"{i2}/// A variant this package does not know, as it came.\n"
        b += f"{i2}case other(JSONValue)\n\n"
        b += f'{i2}private enum Tag: String, CodingKey {{ case tag = "{tag}" }}\n\n'
        b += f"{i2}/// The value of `{tag}` that names the variant.\n"
        b += f"{i2}public var {ident(member_name(tag))}: String {{\n"
        b += f"{i3}switch self {{\n"
        for case, value, payload, _, _ in cases:
            b += f'{i3}case .{ident(case)}: return "{value}"\n'
        b += f'{i3}case .other(let value): return value["{tag}"]?.string ?? ""\n'
        b += f"{i3}}}\n{i2}}}\n\n"
        b += f"{i2}public init(from decoder: Decoder) throws {{\n"
        b += f"{i3}switch try decoder.container(keyedBy: Tag.self).decode(String.self, forKey: .tag) {{\n"
        for case, value, payload, _, _ in cases:
            body = f".{ident(case)}(try {payload}(from: decoder))" if payload else f".{ident(case)}"
            b += f'{i3}case "{value}": self = {body}\n'
        b += f"{i3}default: self = .other(try JSONValue(from: decoder))\n"
        b += f"{i3}}}\n{i2}}}\n\n"
        b += f"{i2}public func encode(to encoder: Encoder) throws {{\n"
        b += f"{i3}switch self {{\n"
        for case, value, payload, _, _ in cases:
            if payload:
                b += f"{i3}case .{ident(case)}(let payload):\n{i4}try payload.encode(to: encoder)\n"
            else:
                b += f"{i3}case .{ident(case)}:\n"
            b += f"{i4}var container = encoder.container(keyedBy: Tag.self)\n"
            b += f'{i4}try container.encode("{value}", forKey: .tag)\n'
        b += f"{i3}case .other(let value):\n{i4}try value.encode(to: encoder)\n"
        b += f"{i3}}}\n{i2}}}\n"
        for _, _, _, _, nested in cases:
            if nested:
                b += "\n" + nested
        b += f"{indent}}}\n"
        return b

    def struct_decl(self, name: str, fields: list, indent: str) -> str:
        i2, i3 = indent + "    ", indent + "        "
        for f in fields:
            if f.conflict:
                f.typ = "JSONValue"
        # The tag first, then what is required, then the rest: the order
        # the initializer takes them in.
        fields.sort(key=lambda f: (not f.tag, not f.required, f.json))
        seen = set()
        for f in fields:
            m = member_name(f.json)
            if m in seen:
                sys.exit(f"protocol.py: two fields of {name} would be named {m}")
            seen.add(m)
        b = f"{indent}public struct {name}: Codable, Hashable, Sendable {{\n"
        for f in fields:
            b += doc(f.doc, i2)
            b += f"{i2}public var {ident(member_name(f.json))}: {f.typ}{'' if f.required else '?'}\n"
        params = ", ".join(f"{ident(member_name(f.json))}: {f.typ}{'' if f.required else '? = nil'}" for f in fields)
        b += f"\n{i2}public init({params}) {{\n"
        for f in fields:
            m = ident(member_name(f.json))
            b += f"{i3}self.{m} = {m}\n"
        b += f"{i2}}}\n"
        if fields:
            b += f"\n{i2}enum CodingKeys: String, CodingKey {{\n"
            for f in fields:
                m = member_name(f.json)
                b += f"{i3}case {ident(m)}" + ("" if m == f.json else f' = "{f.json}"') + "\n"
            b += f"{i2}}}\n"
        b += f"{indent}}}\n"
        return b


def string_struct(name: str, values: list) -> str:
    b = f"    public struct {name}: WireString {{\n"
    b += "        public var rawValue: String\n"
    b += "        public init(rawValue: String) { self.rawValue = rawValue }\n"
    seen = set()
    for v in values:
        m = member_name(v)
        if m in seen:
            continue
        seen.add(m)
        b += f'        public static let {ident(m)} = {name}(rawValue: "{v}")\n'
    b += "    }\n"
    return b


def main() -> None:
    source = load()
    g = Gen()
    for n in sorted(defs):
        g.define(n, defs[n])
    text = (
        "// Generated by swift/scripts/protocol.py from botd's wire protocol schema at\n"
        f"// odonckers/botd@{source}. Do not edit: run `python3 swift/scripts/protocol.py`.\n\n"
        "// swiftlint:disable all\n\n"
        "/// The types of botd's wire protocol, generated from its JSON Schema.\n"
        "public enum Wire {}\n\n"
        "extension Wire {\n" + "\n".join(g.named[n] for n in sorted(g.named)) + "}\n"
    )
    if "--check" in sys.argv[1:]:
        current = OUT.read_text() if OUT.exists() else ""
        if current != text:
            sys.exit(f"{OUT.name} is out of date. Run python3 swift/scripts/protocol.py.")
        return
    OUT.write_text(text)


if __name__ == "__main__":
    main()
