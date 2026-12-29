#!/usr/bin/env python3
"""
maon_ttl_to_sqlite.py
=====================
ETL script: converts MAon TTL ontology + annotation files → SQLite database.

USAGE
-----
  # With rdflib installed (recommended for full fidelity):
  pip install rdflib
  python maon_ttl_to_sqlite.py --onto MAon.ttl --individuals MAon_individual.ttl --out maon.db

  # Fallback: regex-based parser (no dependencies):
  python maon_ttl_to_sqlite.py --onto MAon.ttl --individuals MAon_individual.ttl --out maon.db --parser regex

OUTPUTS (tables)
----------------
  individuals          — named individuals with all annotations
  classes              — OWL classes with hierarchy
  object_properties    — object properties with domain/range
  annotation_properties— annotation properties
  relations            — flattened edge table (subject, predicate, object)

NOTES
-----
  JSON array columns (used_in, belongs_to, employs, etc.) store values as JSON text.
  Use json_each() in SQLite ≥3.38, or LIKE '%value%' for simple filtering.
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path


# ─────────────────────────────────────────
#  RDFLIB PARSER
# ─────────────────────────────────────────
def parse_with_rdflib(onto_path, individuals_path):
    from rdflib import Graph, Namespace, RDF, RDFS, OWL, Literal, URIRef
    from rdflib.namespace import XSD

    MAO = Namespace("https://purl.org/maont/ontology/")

    g = Graph()
    g.parse(onto_path, format="turtle")
    if individuals_path:
        g.parse(individuals_path, format="turtle")

    def local(uri):
        s = str(uri)
        return s.split("#")[-1].split("/")[-1]

    def lit(node):
        return str(node) if isinstance(node, Literal) else None

    def refs(subject, predicate):
        return [local(o) for o in g.objects(subject, predicate) if isinstance(o, URIRef)]

    classes_data, individuals_data, obj_props_data, ann_props_data, relations = [], [], [], [], []

    # Classes
    seen_classes = set()
    for s in g.subjects(RDF.type, OWL.Class):
        cid = local(s)
        if cid in seen_classes:
            continue
        seen_classes.add(cid)
        parents = refs(s, RDFS.subClassOf)
        parent = parents[0] if parents else None
        classes_data.append(dict(
            id=cid,
            label=lit(next(g.objects(s, RDFS.label), None)) or cid,
            comment=lit(next(g.objects(s, RDFS.comment), None)),
            name_en=lit(next(g.objects(s, MAO.name_en), None)),
            name_zh=lit(next(g.objects(s, MAO.name_zh), None)),
            name_romanCAN=lit(next(g.objects(s, MAO.name_romanCAN), None)),
            name_romanMAN=lit(next(g.objects(s, MAO.name_romanMAN), None)),
            other_name_en="; ".join(lit(o) for o in g.objects(s, MAO.otherName_en) if lit(o)) or None,
            other_name_zh="; ".join(lit(o) for o in g.objects(s, MAO.otherName_zh) if lit(o)) or None,
            parent_class=parent,
        ))

    # Object properties
    for s in g.subjects(RDF.type, OWL.ObjectProperty):
        obj_props_data.append(dict(
            id=local(s),
            label=lit(next(g.objects(s, RDFS.label), None)) or local(s),
            comment=lit(next(g.objects(s, RDFS.comment), None)),
            domain=json.dumps(refs(s, RDFS.domain)),
            range_cls=json.dumps(refs(s, RDFS.range)),
            name_zh=lit(next(g.objects(s, MAO.name_zh), None)),
        ))

    # Annotation properties
    for s in g.subjects(RDF.type, OWL.AnnotationProperty):
        ann_props_data.append(dict(
            id=local(s),
            label=lit(next(g.objects(s, RDFS.label), None)) or local(s),
            comment=lit(next(g.objects(s, RDFS.comment), None)),
        ))

    # Individuals
    RELATION_PROPS = [
        "used_in", "belongs_to", "employs", "has_component",
        "similar_to", "type_of", "has_principle", "teaches", "practiced_in",
    ]
    for s in g.subjects(RDF.type, OWL.NamedIndividual):
        iid = local(s)
        types = [local(o) for o in g.objects(s, RDF.type)
                 if str(o) != str(OWL.NamedIndividual)]
        primary_class = types[0] if types else None

        row = dict(
            id=iid,
            label=lit(next(g.objects(s, RDFS.label), None)) or iid,
            comment=lit(next(g.objects(s, RDFS.comment), None)),
            name_en=lit(next(g.objects(s, MAO.name_en), None)),
            name_zh=lit(next(g.objects(s, MAO.name_zh), None)),
            name_romanCAN=lit(next(g.objects(s, MAO.name_romanCAN), None)),
            name_romanMAN=lit(next(g.objects(s, MAO.name_romanMAN), None)),
            other_name_en="; ".join(lit(o) for o in g.objects(s, MAO.otherName_en) if lit(o)) or None,
            other_name_zh="; ".join(lit(o) for o in g.objects(s, MAO.otherName_zh) if lit(o)) or None,
            primary_class=primary_class,
            description=lit(next(g.objects(s, MAO.has_description), None)),
            archivist_note=lit(next(g.objects(s, MAO.archivist_note), None)),
            origin_story=lit(next(g.objects(s, MAO.origin_story), None)),
            characteristics=lit(next(g.objects(s, MAO.characteristics), None)),
        )
        for prop in RELATION_PROPS:
            vals = refs(s, MAO[prop])
            row[prop] = json.dumps(vals)
            for v in vals:
                relations.append({"subject": iid, "predicate": prop, "object": v})

        individuals_data.append(row)

    return classes_data, individuals_data, obj_props_data, ann_props_data, relations


# ─────────────────────────────────────────
#  REGEX PARSER (fallback, no deps)
# ─────────────────────────────────────────
def parse_with_regex(onto_path, individuals_path):
    def read(p):
        return Path(p).read_text(encoding="utf-8") if p else ""

    combined = read(onto_path) + "\n" + read(individuals_path)
    blocks = re.split(r"###\s+https?://[^\n]+\n", combined)

    def ann(block, prop):
        m = re.search(rf'{re.escape(prop)}\s+"([^"]+)"', block)
        return m.group(1) if m else None

    def anns(block, prop):
        return re.findall(rf'{re.escape(prop)}\s+"([^"]+)"', block)

    classes_data, individuals_data, obj_props_data, ann_props_data, relations = [], [], [], [], []

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        m = re.match(r"mao:(\w+)", block)
        if not m:
            continue
        ident = m.group(1)

        is_class     = bool(re.search(r"rdf:type owl:Class", block))
        is_individual= bool(re.search(r"rdf:type owl:NamedIndividual", block))
        is_obj_prop  = bool(re.search(r"rdf:type owl:ObjectProperty", block))
        is_ann_prop  = bool(re.search(r"rdf:type owl:AnnotationProperty", block))

        label        = ann(block, "rdfs:label") or ident
        comment      = ann(block, "rdfs:comment")
        name_en      = ann(block, "mao:name_en")
        name_zh      = ann(block, "mao:name_zh")
        name_rCAN    = ann(block, "mao:name_romanCAN")
        name_rMAN    = ann(block, "mao:name_romanMAN")
        other_en     = "; ".join(anns(block, "mao:otherName_en")) or None
        other_zh     = "; ".join(anns(block, "mao:otherName_zh")) or None

        if is_class:
            parents = re.findall(r"rdfs:subClassOf mao:(\w+)", block)
            classes_data.append(dict(
                id=ident, label=label, comment=comment,
                name_en=name_en, name_zh=name_zh,
                name_romanCAN=name_rCAN, name_romanMAN=name_rMAN,
                other_name_en=other_en, other_name_zh=other_zh,
                parent_class=parents[0] if parents else None,
            ))

        elif is_individual:
            # Detect primary class from rdf:type line
            types = re.findall(r"rdf:type\s+(?:owl:\w+\s*,\s*)*(mao:\w+)", block)
            primary_class = types[0].replace("mao:", "") if types else None

            RELATION_PROPS = [
                "used_in", "belongs_to", "employs", "has_component",
                "similar_to", "type_of", "has_principle", "teaches", "practiced_in",
            ]
            row = dict(
                id=ident, label=label, comment=comment,
                name_en=name_en, name_zh=name_zh,
                name_romanCAN=name_rCAN, name_romanMAN=name_rMAN,
                other_name_en=other_en, other_name_zh=other_zh,
                primary_class=primary_class,
                description=ann(block, "mao:has_description"),
                archivist_note=ann(block, "mao:archivist_note"),
                origin_story=ann(block, "mao:origin_story"),
                characteristics=ann(block, "mao:characteristics"),
            )
            for prop in RELATION_PROPS:
                vals = re.findall(rf"mao:{re.escape(prop)} mao:(\w+)", block)
                row[prop] = json.dumps(vals)
                for v in vals:
                    relations.append({"subject": ident, "predicate": prop, "object": v})
            individuals_data.append(row)

        elif is_obj_prop:
            obj_props_data.append(dict(
                id=ident, label=label, comment=comment,
                domain=json.dumps(re.findall(r"rdfs:domain mao:(\w+)", block)),
                range_cls=json.dumps(re.findall(r"rdfs:range mao:(\w+)", block)),
                name_zh=ann(block, "mao:name_zh"),
            ))

        elif is_ann_prop:
            ann_props_data.append(dict(id=ident, label=label, comment=comment))

    return classes_data, individuals_data, obj_props_data, ann_props_data, relations


# ─────────────────────────────────────────
#  SQLITE WRITER
# ─────────────────────────────────────────
def write_sqlite(db_path, classes_data, individuals_data, obj_props_data, ann_props_data, relations):
    conn = sqlite3.connect(db_path)
    c = conn.cursor()

    c.executescript("""
    DROP TABLE IF EXISTS classes;
    DROP TABLE IF EXISTS individuals;
    DROP TABLE IF EXISTS object_properties;
    DROP TABLE IF EXISTS annotation_properties;
    DROP TABLE IF EXISTS relations;

    CREATE TABLE classes (
        id TEXT PRIMARY KEY,
        label TEXT,
        comment TEXT,
        name_en TEXT,
        name_zh TEXT,
        name_romanCAN TEXT,
        name_romanMAN TEXT,
        other_name_en TEXT,
        other_name_zh TEXT,
        parent_class TEXT
    );

    CREATE TABLE individuals (
        id TEXT PRIMARY KEY,
        label TEXT,
        comment TEXT,
        name_en TEXT,
        name_zh TEXT,
        name_romanCAN TEXT,
        name_romanMAN TEXT,
        other_name_en TEXT,
        other_name_zh TEXT,
        primary_class TEXT,
        used_in TEXT,          -- JSON array
        belongs_to TEXT,       -- JSON array
        employs TEXT,          -- JSON array
        has_component TEXT,    -- JSON array
        similar_to TEXT,       -- JSON array
        type_of TEXT,          -- JSON array
        has_principle TEXT,    -- JSON array
        teaches TEXT,          -- JSON array
        practiced_in TEXT,     -- JSON array
        description TEXT,
        archivist_note TEXT,
        origin_story TEXT,
        characteristics TEXT
    );

    CREATE TABLE object_properties (
        id TEXT PRIMARY KEY,
        label TEXT,
        comment TEXT,
        domain TEXT,           -- JSON array
        range_cls TEXT,        -- JSON array
        name_zh TEXT
    );

    CREATE TABLE annotation_properties (
        id TEXT PRIMARY KEY,
        label TEXT,
        comment TEXT
    );

    -- Flattened edge table for graph queries
    CREATE TABLE relations (
        subject TEXT,
        predicate TEXT,
        object TEXT
    );

    CREATE INDEX idx_ind_class    ON individuals(primary_class);
    CREATE INDEX idx_rel_subject  ON relations(subject);
    CREATE INDEX idx_rel_object   ON relations(object);
    CREATE INDEX idx_rel_pred     ON relations(predicate);
    """)

    c.executemany(
        "INSERT OR REPLACE INTO classes VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(r["id"], r["label"], r["comment"], r["name_en"], r["name_zh"],
          r["name_romanCAN"], r["name_romanMAN"], r["other_name_en"],
          r["other_name_zh"], r["parent_class"]) for r in classes_data]
    )

    c.executemany(
        "INSERT OR REPLACE INTO individuals VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(r["id"], r["label"], r["comment"], r["name_en"], r["name_zh"],
          r["name_romanCAN"], r["name_romanMAN"], r["other_name_en"],
          r["other_name_zh"], r["primary_class"], r["used_in"], r["belongs_to"],
          r["employs"], r["has_component"], r["similar_to"], r["type_of"],
          r["has_principle"], r["teaches"], r["practiced_in"], r["description"],
          r["archivist_note"], r["origin_story"], r["characteristics"]) for r in individuals_data]
    )

    c.executemany(
        "INSERT OR REPLACE INTO object_properties VALUES (?,?,?,?,?,?)",
        [(r["id"], r["label"], r["comment"], r["domain"], r["range_cls"], r["name_zh"])
         for r in obj_props_data]
    )

    c.executemany(
        "INSERT OR REPLACE INTO annotation_properties VALUES (?,?,?)",
        [(r["id"], r["label"], r["comment"]) for r in ann_props_data]
    )

    c.executemany(
        "INSERT INTO relations VALUES (?,?,?)",
        [(r["subject"], r["predicate"], r["object"]) for r in relations]
    )

    conn.commit()

    # Summary
    print(f"\n✓ SQLite written: {db_path}")
    for table in ["classes", "individuals", "object_properties", "annotation_properties", "relations"]:
        n = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"  {table:<24} {n} rows")

    conn.close()


# ─────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="MAon TTL → SQLite ETL")
    parser.add_argument("--onto",        required=True, help="MAon.ttl path")
    parser.add_argument("--individuals", default=None,  help="MAon_individual.ttl path (optional)")
    parser.add_argument("--out",         default="maon.db", help="Output SQLite path")
    parser.add_argument("--parser",      choices=["auto", "rdflib", "regex"], default="auto",
                        help="Parser backend (auto tries rdflib first)")
    args = parser.parse_args()

    if args.parser == "auto":
        try:
            import rdflib  # noqa
            backend = "rdflib"
        except ImportError:
            print("rdflib not found — falling back to regex parser.", file=sys.stderr)
            backend = "regex"
    else:
        backend = args.parser

    print(f"Parser: {backend}")
    print(f"Ontology: {args.onto}")
    if args.individuals:
        print(f"Individuals: {args.individuals}")

    if backend == "rdflib":
        classes, inds, ops, aps, rels = parse_with_rdflib(args.onto, args.individuals)
    else:
        classes, inds, ops, aps, rels = parse_with_regex(args.onto, args.individuals)

    write_sqlite(args.out, classes, inds, ops, aps, rels)


if __name__ == "__main__":
    main()
