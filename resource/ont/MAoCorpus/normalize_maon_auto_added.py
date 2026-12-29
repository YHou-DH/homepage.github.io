#!/usr/bin/env python3
"""
normalize_maon_auto_added.py
============================
Normalize MAon auto-added TTL individuals so maon_build.py and
maon_builder_ui.html can parse them cleanly.

What it fixes
-------------
1. Converts headings like:
       ### Ye Fu Ceot Lam — auto-added by resolve_entities.py
   into URL-style headings like:
       ### https://purl.org/maont/ontology/Ye_Fu_Ceot_Lam

2. Normalizes mao:local identifiers from labels when needed.

3. Adds mao:name_en from rdfs:label "..."@en when mao:name_en is missing.

4. Optionally canonicalizes known class casing, e.g. MA_master -> MA_Master.

Usage
-----
  python normalize_maon_auto_added.py input.ttl -o output.normalized.ttl

  # In-place with .bak backup:
  python normalize_maon_auto_added.py input.ttl --in-place

  # Dry run / report only:
  python normalize_maon_auto_added.py input.ttl --check
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import unicodedata
from pathlib import Path

BASE_IRI = "https://purl.org/maont/ontology/"

# Adjust these if your ontology uses different canonical class names.
CLASS_CANONICAL = {
    "MA_master": "MA_Master",
    "ma_master": "MA_Master",
    "MA_Master": "MA_Master",
    "Form-set": "Form_set",
    "FormSet": "Form_set",
    "form_set": "Form_set",
    "Form_set": "Form_set",
}

HEADER_RE = re.compile(r"(?m)^###\s*(.*?)\s*$")
SUBJECT_RE = re.compile(r"(?m)^(mao:)([^\s;,.]+)(\s+rdf:type\s+owl:NamedIndividual\s*,?)")
LABEL_EN_RE = re.compile(r'rdfs:label\s+"((?:[^"\\]|\\.)*)"@en')
NAME_EN_RE = re.compile(r'mao:name_en\s+"')
TYPE_RE = re.compile(r'(?<![\w-])mao:([A-Za-z][\w-]*)')


def ttl_unescape(s: str) -> str:
    """Unescape common TTL string escapes enough for name_en copying."""
    try:
        return bytes(s, "utf-8").decode("unicode_escape")
    except Exception:
        return s


def ttl_escape(s: str) -> str:
    return s.replace('\\', '\\\\').replace('"', '\\"')


def local_name_from_label(label: str) -> str:
    """Make a conservative Turtle local name from an English label."""
    s = ttl_unescape(label).strip()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    if not s:
        s = "Unnamed"
    if re.match(r"^[0-9]", s):
        s = "N_" + s
    return s


def split_ttl_by_headers(text: str):
    """Yield (header_text_or_None, body) chunks preserving preamble."""
    matches = list(HEADER_RE.finditer(text))
    if not matches:
        yield None, text
        return

    if matches[0].start() > 0:
        preamble = text[:matches[0].start()]
        if preamble:
            yield None, preamble

    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        yield m.group(1).strip(), text[start:end]


def infer_subject_local(body: str, header: str | None) -> str | None:
    m = SUBJECT_RE.search(body)
    if m:
        return m.group(2)

    lm = LABEL_EN_RE.search(body)
    if lm:
        return local_name_from_label(lm.group(1))

    if header and not header.startswith("http"):
        # Strip resolver note after em/en dash or double hyphen.
        clean = re.split(r"\s+[—–-]{1,2}\s+", header, maxsplit=1)[0].strip()
        if clean:
            return local_name_from_label(clean)

    return None


def add_or_fix_subject(body: str, local: str, stats: dict) -> str:
    """Ensure the individual body starts with mao:<local> rdf:type..."""
    def repl(m: re.Match) -> str:
        old = m.group(2)
        if old != local:
            stats["subjects_normalized"] += 1
        return f"{m.group(1)}{local}{m.group(3)}"

    if SUBJECT_RE.search(body):
        return SUBJECT_RE.sub(repl, body, count=1)

    # If it has NamedIndividual but no mao:subject line, prepend one.
    if "owl:NamedIndividual" in body:
        stats["subjects_added"] += 1
        stripped = body.lstrip("\n")
        return f"mao:{local} rdf:type owl:NamedIndividual ,\n" + stripped

    return body


def canonicalize_classes(body: str, stats: dict) -> str:
    def repl(m: re.Match) -> str:
        cls = m.group(1)
        canon = CLASS_CANONICAL.get(cls)
        if canon and canon != cls:
            stats["classes_canonicalized"] += 1
            return "mao:" + canon
        return m.group(0)

    return TYPE_RE.sub(repl, body)


def add_name_en_from_label(body: str, stats: dict) -> str:
    if NAME_EN_RE.search(body):
        return body

    lm = LABEL_EN_RE.search(body)
    if not lm:
        return body

    label = ttl_unescape(lm.group(1)).strip()
    if not label:
        return body

    name_line = f'             mao:name_en "{ttl_escape(label)}"@en ;\n'

    # Prefer inserting immediately after the rdfs:label line.
    line_re = re.compile(r'(?m)^(\s*rdfs:label\s+"(?:[^"\\]|\\.)*"@en\s*)([;.])')

    def repl(m: re.Match) -> str:
        punct = m.group(2)
        stats["name_en_added"] += 1
        if punct == ".":
            return m.group(1) + ";\n" + name_line.rstrip(" ;\n") + "."
        return m.group(0) + "\n" + name_line.rstrip("\n")

    new_body, n = line_re.subn(repl, body, count=1)
    if n:
        return new_body

    # Fallback: append before final period.
    stats["name_en_added"] += 1
    idx = body.rfind(".")
    if idx != -1:
        before = body[:idx].rstrip()
        after = body[idx:]
        if before.endswith(";"):
            return before + "\n" + name_line.rstrip(" ;\n") + after
        return before + " ;\n" + name_line.rstrip(" ;\n") + after
    return body.rstrip() + " ;\n" + name_line.rstrip(" ;\n") + ".\n"


def normalize_text(text: str, base_iri: str = BASE_IRI):
    out = []
    stats = {
        "headers_normalized": 0,
        "subjects_normalized": 0,
        "subjects_added": 0,
        "name_en_added": 0,
        "classes_canonicalized": 0,
        "individual_blocks": 0,
    }

    for header, body in split_ttl_by_headers(text):
        is_individual = "owl:NamedIndividual" in body
        if not is_individual:
            if header is None:
                out.append(body)
            else:
                out.append(f"### {header}\n{body}")
            continue

        stats["individual_blocks"] += 1
        local = infer_subject_local(body, header)
        if not local:
            # Preserve unmodified if we cannot safely infer an identifier.
            if header is None:
                out.append(body)
            else:
                out.append(f"### {header}\n{body}")
            continue

        body = add_or_fix_subject(body, local, stats)
        body = canonicalize_classes(body, stats)
        body = add_name_en_from_label(body, stats)

        wanted_header = base_iri.rstrip("/") + "/" + local
        if header != wanted_header:
            stats["headers_normalized"] += 1
        out.append(f"### {wanted_header}\n{body.lstrip()}")

    text2 = "".join(out)
    # Keep a final newline for clean TTL diffs.
    if not text2.endswith("\n"):
        text2 += "\n"
    return text2, stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Normalize MAon auto-added TTL individuals.")
    ap.add_argument("input", type=Path, help="Input TTL file")
    ap.add_argument("-o", "--output", type=Path, help="Output TTL file")
    ap.add_argument("--in-place", action="store_true", help="Rewrite input file and keep .bak backup")
    ap.add_argument("--check", action="store_true", help="Print report only; do not write")
    ap.add_argument("--base-iri", default=BASE_IRI, help="Base IRI for ### headers")
    args = ap.parse_args(argv)

    if not args.input.exists():
        print(f"ERROR: input not found: {args.input}", file=sys.stderr)
        return 2

    original = args.input.read_text(encoding="utf-8")
    normalized, stats = normalize_text(original, args.base_iri)

    changed = normalized != original
    print("MAon TTL normalization report")
    print(f"  input: {args.input}")
    print(f"  individual blocks seen: {stats['individual_blocks']}")
    print(f"  headers normalized:     {stats['headers_normalized']}")
    print(f"  subjects normalized:    {stats['subjects_normalized']}")
    print(f"  subjects added:         {stats['subjects_added']}")
    print(f"  name_en added:          {stats['name_en_added']}")
    print(f"  classes canonicalized:  {stats['classes_canonicalized']}")
    print(f"  changed:                {changed}")

    if args.check:
        return 1 if changed else 0

    if args.in_place:
        backup = args.input.with_suffix(args.input.suffix + ".bak")
        shutil.copy2(args.input, backup)
        args.input.write_text(normalized, encoding="utf-8")
        print(f"  wrote:                  {args.input}")
        print(f"  backup:                 {backup}")
        return 0

    output = args.output or args.input.with_name(args.input.stem + ".normalized" + args.input.suffix)
    output.write_text(normalized, encoding="utf-8")
    print(f"  wrote:                  {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
