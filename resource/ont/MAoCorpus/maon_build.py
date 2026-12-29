#!/usr/bin/env python3
"""
maon_build.py
=============
Generate MAon documentation HTML and/or SQL explorer widget from TTL files.

USAGE
-----
  # Default: one combined file — documentation + widget embedded inside it
  python maon_build.py --onto MAon.ttl --individuals MAon_individual.ttl

  # Custom output name:
  python maon_build.py --onto MAon.ttl --individuals MAon_individual.ttl \
      --out MAon_Documentation.html

  # Documentation only (no widget):
  python maon_build.py --onto MAon.ttl --doc-only

  # Also write a standalone widget file:
  python maon_build.py --onto MAon.ttl --individuals MAon_individual.ttl \
      --sql-out maon_sql_widget.html

  # Multiple individuals files:
  python maon_build.py --onto MAon.ttl \
      --individuals annotations_v1.ttl annotations_v2.ttl extra.ttl

OUTPUT
------
  MAon_Documentation.html  — documentation + SQL widget combined in one file
                             (widget is injected before </body> automatically)

TEMPLATE-BASED WORKFLOW (Option C — recommended)
-------------------------------------------------
  Keep maon_widget_template.html alongside maon_build.py.
  The template contains all the CSS/HTML/JS logic; the build script
  injects only the JSON data payload.  Edit widget styling/logic in
  the template — never touch the generated output file directly.

  The template is auto-detected (same directory as the script).
  To use a different path:
    python maon_build.py --onto MAon.ttl --individuals MAon_individual.ttl \
        --widget-template /path/to/maon_widget_template.html

REQUIREMENTS
------------
  No external dependencies. Pure Python 3.7+.
  Optional: pip install rdflib  (for more robust TTL parsing)
"""

import argparse
import json
import re
import sys
from pathlib import Path


# ════════════════════════════════════════════════════════════
#  PARSING
# ════════════════════════════════════════════════════════════

# Known relation properties — used as a base; any additional mao:prop mao:val
# patterns found in a block are captured automatically (see parse_individuals).
RELATION_PROPS = [
    "used_in", "belongs_to", "employs", "has_component",
    "similar_to", "type_of", "has_principle", "teaches", "practiced_in",
    "in_form",
]

# Properties whose values are IRIs (not literals) but should NOT be treated as
# relations — mainly owl/rdf/rdfs structural keywords.
_OWL_SKIP = frozenset([
    'type', 'subClassOf', 'subPropertyOf', 'inverseOf',
    'onProperty', 'someValuesFrom', 'domain', 'range',
])


def _ann(block, prop):
    """Extract first string literal for a property, handling triple-quoted and
    single-quoted TTL strings plus escaped characters and language tags."""
    p = re.escape(prop)
    # Triple-quoted strings (multi-line)
    m = re.search(rf'{p}\s+"""(.*?)"""', block, re.DOTALL)
    if m:
        return m.group(1).strip()
    # Single-quoted strings — allow escaped chars and newlines inside
    m = re.search(rf'{p}\s+"((?:[^"\\]|\\.|\n)*?)"', block)
    return m.group(1) if m else None

def _anns(block, prop):
    """Extract all string literals for a property."""
    p = re.escape(prop)
    results = [r.strip() for r in re.findall(rf'{p}\s+"""(.*?)"""', block, re.DOTALL)]
    results += re.findall(rf'{p}\s+"((?:[^"\\]|\\.|\n)*?)"', block)
    return results


def parse_onto(text):
    """Parse MAon.ttl → (classes, obj_props, ann_props, restr_map)"""
    blocks = re.split(r'###\s+https?://[^\n]+\n', text)
    classes, obj_props, ann_props, restr_map = [], [], [], {}

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        m = re.match(r'mao:(\w+)', block)
        if not m:
            continue
        ident = m.group(1)

        base = dict(
            id=ident,
            label=_ann(block, 'rdfs:label') or ident,
            comment=_ann(block, 'rdfs:comment'),
            name_en=_ann(block, 'mao:name_en'),
            name_zh=_ann(block, 'mao:name_zh'),
            name_romanCAN=_ann(block, 'mao:name_romanCAN'),
            name_romanMAN=_ann(block, 'mao:name_romanMAN'),
            other_name_en='; '.join(_anns(block, 'mao:otherName_en')) or None,
            other_name_zh='; '.join(_anns(block, 'mao:otherName_zh')) or None,
        )

        if re.search(r'rdf:type owl:Class', block):
            parents = re.findall(r'rdfs:subClassOf mao:(\w+)', block)
            restr = re.findall(
                r'owl:onProperty mao:(\w+).*?owl:someValuesFrom mao:(\w+)',
                block, re.DOTALL)
            if restr:
                restr_map[ident] = restr
            classes.append({**base, 'parent_class': parents[0] if parents else None})

        elif re.search(r'rdf:type owl:ObjectProperty', block):
            inv = re.search(r'owl:inverseOf mao:(\w+)', block)
            obj_props.append({
                **base,
                'domain':    re.findall(r'rdfs:domain mao:(\w+)', block),
                'range_cls': re.findall(r'rdfs:range mao:(\w+)', block),
                'inverseOf': inv.group(1) if inv else None,
                'symmetric': bool(re.search(r'owl:SymmetricProperty', block)),
                'transitive': bool(re.search(r'owl:TransitiveProperty', block)),
                'functional': bool(re.search(r'owl:FunctionalProperty', block)),
            })

        elif re.search(r'rdf:type owl:AnnotationProperty', block):
            parent = re.search(r'rdfs:subPropertyOf mao:(\w+)', block)
            ann_props.append({
                **base,
                'parent': parent.group(1) if parent else None,
                'range':  _ann(block, 'rdfs:range'),
            })

    return classes, obj_props, ann_props, restr_map


def parse_individuals(text):
    """Parse one individuals TTL → (individuals, relations)

    Captures ALL mao:prop mao:value object-property relations, not just those
    in RELATION_PROPS, so properties like in_form, has_variation, etc. are
    never silently dropped.
    """
    blocks = re.split(r'###\s+https?://[^\n]+\n', text)
    individuals, relations = [], []

    for block in blocks:
        block = block.strip()
        if not block:
            continue
        if not re.search(r'rdf:type owl:NamedIndividual', block):
            continue
        m = re.match(r'mao:(\w+)', block)
        if not m:
            continue
        ident = m.group(1)
        types = re.findall(r'rdf:type\s+(?:owl:\w+\s*,\s*)*(mao:\w+)', block)
        primary = types[0].replace('mao:', '') if types else None

        row = dict(
            id=ident,
            label=_ann(block, 'rdfs:label') or ident,
            comment=_ann(block, 'rdfs:comment'),
            name_en=_ann(block, 'mao:name_en'),
            name_zh=_ann(block, 'mao:name_zh'),
            name_romanCAN=_ann(block, 'mao:name_romanCAN'),
            name_romanMAN=_ann(block, 'mao:name_romanMAN'),
            other_name_en='; '.join(_anns(block, 'mao:otherName_en')) or None,
            other_name_zh='; '.join(_anns(block, 'mao:otherName_zh')) or None,
            primary_class=primary,
            description=_ann(block, 'mao:has_description'),
            archivist_note=_ann(block, 'mao:archivist_note'),
            origin_story=_ann(block, 'mao:origin_story'),
            characteristics=_ann(block, 'mao:characteristics'),
        )

        # ── Object-property relations ────────────────────────
        # First handle known props so they always appear as lists even if empty
        for prop in RELATION_PROPS:
            vals = re.findall(rf'\bmao:{re.escape(prop)}\s+mao:(\w+)', block)
            row[prop] = vals
            for v in vals:
                relations.append({'subject': ident, 'predicate': prop, 'object': v})

        # Auto-discover any additional mao:prop mao:val pairs not in RELATION_PROPS
        # (e.g. in_form if not listed, has_variation, applied_to, etc.)
        _known = set(RELATION_PROPS)
        for prop, val in re.findall(r'\bmao:(\w+)\s+mao:(\w+)', block):
            if prop in _OWL_SKIP or prop in _known:
                continue
            # Avoid confusing the subject IRI with a prop or val
            if prop == ident or val == ident:
                continue
            if prop not in row:
                row[prop] = []
            if val not in row[prop]:
                row[prop].append(val)
                relations.append({'subject': ident, 'predicate': prop, 'object': val})

        individuals.append(row)

    return individuals, relations


# ════════════════════════════════════════════════════════════
#  DOCUMENTATION GENERATOR
# ════════════════════════════════════════════════════════════

def build_documentation(classes, obj_props, ann_props, restr_map, base_url):
    cls_map = {c['id']: c for c in classes}

    def e(s):
        if s is None: return ''
        return str(s).replace('&','&amp;').replace('<','&lt;').replace('>','&gt;').replace('"','&quot;')

    def zh(s):
        return f'<span class="zh">{e(s)}</span>' if s else ''

    def cls_link(cid):
        c = cls_map.get(cid, {})
        return f'<a href="{base_url}#cls-{e(cid)}" class="term-link">{e(c.get("label") or cid)}</a>'

    def prop_link(pid):
        return f'<a href="{base_url}#prop-{e(pid)}" class="term-link">{e(pid)}</a>'

    # ── TOC ──────────────────────────────────────────────────
    def build_toc():
        def items(lst, prefix):
            return ''.join(
                f'<a href="{base_url}#{prefix}{e(x["id"])}">{e(x.get("label") or x["id"])}</a>'
                for x in sorted(lst, key=lambda x: (x.get("label") or x["id"]).lower())
            )
        return (
            '<div id="toc">'
            '<div id="toc-title">Table of Contents</div>'
            '<div class="toc-group">'
            f'<div class="toc-group-title">Classes</div>'
            f'<div class="toc-links">{items(classes, "cls-")}</div>'
            '</div>'
            '<div class="toc-group">'
            f'<div class="toc-group-title">Object Properties</div>'
            f'<div class="toc-links">{items(obj_props, "prop-")}</div>'
            '</div>'
            '<div class="toc-group">'
            f'<div class="toc-group-title">Annotation Properties</div>'
            f'<div class="toc-links">{items(ann_props, "annprop-")}</div>'
            '</div>'
            '</div>'
        )

    # ── HIERARCHY ────────────────────────────────────────────
    def build_hier():
        children = {}
        for c in classes:
            children.setdefault(c.get('parent_class'), []).append(c)
        def node(cid, depth):
            c    = cls_map.get(cid, {'id': cid, 'label': cid})
            kids = sorted(children.get(cid, []), key=lambda x: (x.get('label') or x['id']).lower())
            link = (f'<a href="{base_url}#cls-{e(cid)}">{e(c.get("label") or cid)}</a>'
                    + (f' {zh(c["name_zh"])}' if c.get('name_zh') else ''))
            if not kids:
                return f'<div class="hier-leaf" style="margin-left:{depth*18}px">{link}</div>'
            child_html = ''.join(node(k['id'], depth + 1) for k in kids)
            open_attr  = ' open' if depth < 2 else ''
            return (f'<details class="hier-details"{open_attr}>'
                    f'<summary role="button" class="hier-summary" style="padding-left:{depth*18}px">'
                    f'<span class="hier-toggle"></span>{link}</summary>'
                    f'<div class="hier-children">{child_html}</div>'
                    f'</details>')
        roots = sorted(children.get(None, []), key=lambda x: (x.get('label') or x['id']).lower())
        return ''.join(node(r['id'], 0) for r in roots)

    # ── CLASSES ──────────────────────────────────────────────
    def build_classes():
        h = ''
        for c in sorted(classes, key=lambda x: (x.get('label') or x['id']).lower()):
            cid = c['id']
            subclasses = [x for x in classes if x.get('parent_class') == cid]
            in_dom = [op for op in obj_props if cid in op.get('domain', [])]
            in_rng = [op for op in obj_props if cid in op.get('range_cls', [])]
            restr  = restr_map.get(cid, [])
            h += f'<div class="term" id="cls-{e(cid)}"><h3 class="term-heading">'
            h += f'<span class="term-label">{e(c.get("label") or cid)}</span>'
            if c.get('name_zh'): h += f' {zh(c["name_zh"])}'
            if c.get('name_en') and c.get('name_en') != (c.get('label') or cid):
                h += f' <span class="alt-name">{e(c["name_en"])}</span>'
            h += '</h3><table class="term-table"><tbody>'
            h += f'<tr><th>IRI</th><td><code>mao:{e(cid)}</code></td></tr>'
            if c.get('parent_class'):
                h += f'<tr><th>Subclass of</th><td>{cls_link(c["parent_class"])}</td></tr>'
            if subclasses:
                h += '<tr><th>Has subclasses</th><td>' + ', '.join(cls_link(s['id']) for s in sorted(subclasses, key=lambda x: x['id'])) + '</td></tr>'
            if c.get('comment'):
                h += f'<tr><th>Description</th><td>{e(c["comment"])}</td></tr>'
            if c.get('name_romanCAN'):
                h += f'<tr><th>Cantonese</th><td>{e(c["name_romanCAN"])}</td></tr>'
            if c.get('name_romanMAN'):
                h += f'<tr><th>Mandarin</th><td>{e(c["name_romanMAN"])}</td></tr>'
            if c.get('other_name_en'):
                h += f'<tr><th>Alt. names (EN)</th><td>{e(c["other_name_en"])}</td></tr>'
            if c.get('other_name_zh'):
                h += f'<tr><th>Alt. names (ZH)</th><td>{zh(c["other_name_zh"])}</td></tr>'
            if restr:
                h += '<tr><th>Restrictions</th><td>' + ', &nbsp;'.join(
                    f'{prop_link(p)} <em>some</em> {cls_link(r)}' for p, r in restr) + '</td></tr>'
            if in_dom:
                h += '<tr><th>In domain of</th><td>' + ', '.join(prop_link(op['id']) for op in sorted(in_dom, key=lambda x: x['id'])) + '</td></tr>'
            if in_rng:
                h += '<tr><th>In range of</th><td>' + ', '.join(prop_link(op['id']) for op in sorted(in_rng, key=lambda x: x['id'])) + '</td></tr>'
            h += '</tbody></table></div>'
        return h

    # ── OBJECT PROPERTIES ────────────────────────────────────
    def build_obj_props():
        h = ''
        for op in sorted(obj_props, key=lambda x: (x.get('label') or x['id']).lower()):
            pid = op['id']
            h += f'<div class="term" id="prop-{e(pid)}"><h3 class="term-heading">'
            h += f'<span class="term-label">{e(op.get("label") or pid)}</span>'
            if op.get('name_zh'): h += f' {zh(op["name_zh"])}'
            h += '</h3><table class="term-table"><tbody>'
            h += f'<tr><th>IRI</th><td><code>mao:{e(pid)}</code></td></tr>'
            if op.get('comment'): h += f'<tr><th>Description</th><td>{e(op["comment"])}</td></tr>'
            if op.get('domain'):    h += '<tr><th>Domain</th><td>' + ', '.join(cls_link(d) for d in op['domain']) + '</td></tr>'
            if op.get('range_cls'): h += '<tr><th>Range</th><td>'  + ', '.join(cls_link(r) for r in op['range_cls']) + '</td></tr>'
            if op.get('inverseOf'): h += f'<tr><th>Inverse of</th><td>{prop_link(op["inverseOf"])}</td></tr>'
            chars = [x for x in ['Symmetric','Transitive','Functional'] if op.get(x.lower())]
            if chars: h += f'<tr><th>Characteristics</th><td>{", ".join(chars)}</td></tr>'
            h += '</tbody></table></div>'
        return h

    # ── ANNOTATION PROPERTIES ────────────────────────────────
    def build_ann_props():
        h = ''
        for ap in sorted(ann_props, key=lambda x: (x.get('label') or x['id']).lower()):
            aid = ap['id']
            h += f'<div class="term" id="annprop-{e(aid)}"><h3 class="term-heading">'
            h += f'<span class="term-label">{e(ap.get("label") or aid)}</span>'
            if ap.get('name_zh'): h += f' {zh(ap["name_zh"])}'
            h += '</h3><table class="term-table"><tbody>'
            h += f'<tr><th>IRI</th><td><code>mao:{e(aid)}</code></td></tr>'
            if ap.get('comment'): h += f'<tr><th>Description</th><td>{e(ap["comment"])}</td></tr>'
            if ap.get('parent'):  h += f'<tr><th>Sub-property of</th><td><a href="{base_url}#annprop-{e(ap["parent"])}">{e(ap["parent"])}</a></td></tr>'
            if ap.get('range'):   h += f'<tr><th>Range</th><td><code>{e(ap["range"])}</code></td></tr>'
            h += '</tbody></table></div>'
        return h

    # ── ASSEMBLE ─────────────────────────────────────────────
    nc, nop, nap = len(classes), len(obj_props), len(ann_props)

    CSS = """
body{font-family:"Times New Roman",Times,serif;font-size:14px;line-height:1.6;color:#000;background:#fff;margin:0;padding:0}
#wrapper{max-width:1060px;margin:0 auto;padding:20px 30px 60px}
#header{border-bottom:1px solid #000;padding-bottom:10px;margin-bottom:16px}
#header h1{font-size:22px;font-weight:bold;margin:0 0 2px}
#header .ont-iri{font-family:monospace;font-size:12px;color:#444}
#header .ont-meta{font-size:12px;margin-top:6px;color:#333}
#header .ont-meta span{margin-right:20px}
#abstract{border:1px solid #aaa;background:#f9f9f9;padding:10px 14px;margin-bottom:20px;font-size:13px}
#abstract h4{margin:0 0 5px;font-size:13px;text-transform:uppercase;letter-spacing:.05em}
#toc{border:1px solid #aaa;background:#f9f9f9;padding:12px 16px;margin-bottom:28px}
#toc-title{font-size:13px;font-weight:bold;margin-bottom:10px}
.toc-group{margin-bottom:10px}
.toc-group:last-child{margin-bottom:0}
.toc-group-title{font-size:11px;font-weight:bold;text-transform:uppercase;letter-spacing:.08em;color:#444;border-bottom:1px solid #ccc;padding-bottom:3px;margin-bottom:6px}
.toc-links{display:flex;flex-wrap:wrap;gap:0}
.toc-links a{color:#0000cc;text-decoration:none;font-size:12.5px;white-space:nowrap;padding:1px 0 1px 0;margin-right:0}
.toc-links a:hover{text-decoration:underline}
.toc-links a::after{content:" ·";color:#bbb;margin:0 6px 0 0}
.toc-links a:last-child::after{content:""}
h2{font-size:17px;border-bottom:2px solid #000;padding-bottom:3px;margin:36px 0 14px}
h2 .count{font-size:12px;font-weight:normal;color:#555;margin-left:8px}
.back-top{font-size:12px;color:#666;float:right;text-decoration:none;margin-top:-28px}
.back-top:hover{text-decoration:underline}
#hier-section{border:1px solid #ccc;background:#fafafa;padding:10px 14px;margin-bottom:18px;font-family:monospace;font-size:13px;line-height:1.75}
#hier-section h3{font-size:13px;font-family:serif;margin:0 0 8px;font-weight:bold}
.hier-details{display:block}
.hier-details>div.hier-children{border-left:1px solid #ccc;margin-left:9px}
.hier-summary{display:block;cursor:pointer;list-style:none;padding-top:1px;padding-bottom:1px}
.hier-summary::-webkit-details-marker{display:none}
.hier-toggle{font-size:8px;color:#888;margin-right:5px;display:inline-block;user-select:none}
.hier-toggle::before{content:"▶"}
.hier-details[open]>.hier-summary>.hier-toggle::before{content:"▼"}
.hier-summary a{color:#0000cc;text-decoration:none}
.hier-summary a:hover{text-decoration:underline}
.hier-leaf{padding:1px 0}
.hier-leaf a{color:#0000cc;text-decoration:none}
.hier-leaf a:hover{text-decoration:underline}
.term{margin-bottom:18px;border:1px solid #ccc}
.term-heading{font-size:14px;font-weight:bold;background:#e8e8e8;border-bottom:1px solid #ccc;margin:0;padding:5px 10px;display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.term-label{font-size:15px}
.zh{font-family:"Noto Sans TC","Microsoft JhengHei","PingFang TC",sans-serif;font-size:14px;color:#333}
.alt-name{font-size:12px;font-weight:normal;color:#555;font-style:italic}
.term-table{width:100%;border-collapse:collapse;font-size:13px}
.term-table th{width:155px;text-align:left;padding:4px 10px;vertical-align:top;font-weight:bold;background:#f4f4f4;border-top:1px solid #e0e0e0;white-space:nowrap}
.term-table td{padding:4px 10px;vertical-align:top;border-top:1px solid #e0e0e0}
.term-table tr:first-child th,.term-table tr:first-child td{border-top:none}
code{font-family:monospace;font-size:12px;background:#f0f0f0;padding:1px 3px}
.term-link{color:#0000cc;text-decoration:none}
.term-link:hover{text-decoration:underline}
a{color:#0000cc}
"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MAon — Ontology Documentation</title>
<style>{CSS}</style>
</head>
<body>
<div id="wrapper">
<div id="header">
  <h1>MAon — Martial Arts Ontology</h1>
  <div class="ont-iri">https://purl.org/maont/ontology/</div>
  <div class="ont-meta">
    <span><strong>Version:</strong> 1.4</span>
    <span><strong>Classes:</strong> {nc}</span>
    <span><strong>Object Properties:</strong> {nop}</span>
    <span><strong>Annotation Properties:</strong> {nap}</span>
  </div>
</div>
<div id="abstract">
  <h4>Ontology Description</h4>
  <p>An extension of the MAon ontology (v1), incorporating generalisable entities descriptive of Northern and Southern Chinese martial arts. This version integrates traditional folk discursive habits with the structured, modernised theories synthesised from the <em>Dictionary of Chinese Martial Arts</em> (Zhongguo Wushu Dacidian, 1990) and the <em>Record of Chinese Martial Arts Fist and Weapon Forms</em> (Zhongguo Wushu Quanxie Lu, 1983). Individual instances are documented separately in <code>MAon_individual.ttl</code>.</p>
</div>
{build_toc()}
<h2 id="classes">Classes <span class="count">({nc})</span></h2>
<a href="#toc" class="back-top">&#8593; top</a>
<details id="hier-section"><summary style="cursor:pointer;font-family:serif;font-size:13px;font-weight:bold;padding:2px 0">Class Hierarchy</summary><div style="margin-top:8px">{build_hier()}</div></details>
{build_classes()}
<h2 id="objectprops">Object Properties <span class="count">({nop})</span></h2>
<a href="#toc" class="back-top">&#8593; top</a>
{build_obj_props()}
<h2 id="annotationprops">Annotation Properties <span class="count">({nap})</span></h2>
<a href="#toc" class="back-top">&#8593; top</a>
{build_ann_props()}
</div>
</body>
</html>"""


# ════════════════════════════════════════════════════════════
#  SQL WIDGET GENERATOR
# ════════════════════════════════════════════════════════════

# Placeholder string used in maon_widget_template.html to mark where the
# JSON data payload is injected.
TEMPLATE_PLACEHOLDER = '/*MAON_DATA*/null'

# Default template path: same directory as this script.
DEFAULT_TEMPLATE = Path(__file__).parent / 'maon_widget_template.html'


def build_sql_widget(classes, obj_props, ann_props, individuals, relations,
                     template_path=None):
    """Return the full embeddable SQL widget HTML string.

    If a template file is found (maon_widget_template.html next to this script,
    or the path given via --widget-template), the JSON payload is injected into
    it.  Otherwise the widget is built inline (original behaviour).
    """

    # ── Build compact JSON payload ───────────────────────────
    def compact_ind(i):
        row = {k: v for k, v in i.items() if v is not None and v != '' and v != []}
        return row

    payload = json.dumps({
        'classes':               [{k: v for k, v in c.items() if v is not None and v != '' and v != []} for c in classes],
        'individuals':           [compact_ind(i) for i in individuals],
        'object_properties':     [{k: v for k, v in op.items()
                                   if v is not None and v != '' and v != [] and k not in ('symmetric','transitive','functional') or v}
                                  for op in obj_props],
        'relations':             relations,
    }, ensure_ascii=False, separators=(',', ':'))

    # ── Template-based path ──────────────────────────────────
    tpl = Path(template_path) if template_path else DEFAULT_TEMPLATE
    if tpl.exists():
        template_html = tpl.read_text(encoding='utf-8')
        if TEMPLATE_PLACEHOLDER not in template_html:
            print(f'WARNING: template {tpl} does not contain placeholder '
                  f'"{TEMPLATE_PLACEHOLDER}" — falling back to inline build.',
                  file=sys.stderr)
        else:
            return template_html.replace(TEMPLATE_PLACEHOLDER, payload, 1)
    elif template_path:
        print(f'WARNING: --widget-template "{template_path}" not found — '
              'falling back to inline build.', file=sys.stderr)

    TEMPLATES = """
  "By style": [
    ["Hung Kuen — all techniques",         "SELECT id, name_en, name_zh, primary_class, name_romanCAN\\nFROM individuals\\nWHERE used_in LIKE '%Hung_Kuen%'\\nORDER BY primary_class, name_en\\nLIMIT 60;"],
    ["Choy Li Fut — all techniques",       "SELECT id, name_en, name_zh, primary_class, name_romanCAN\\nFROM individuals\\nWHERE used_in LIKE '%Choy_Li_Fut%'\\nORDER BY primary_class, name_en\\nLIMIT 60;"],
    ["White Crane — all techniques",       "SELECT id, name_en, name_zh, primary_class, name_romanCAN\\nFROM individuals\\nWHERE used_in LIKE '%White_Crane_Kungfu%'\\nORDER BY primary_class, name_en\\nLIMIT 60;"],
    ["Shared: Hung Kuen + Choy Li Fut",    "SELECT id, name_en, name_zh, used_in\\nFROM individuals\\nWHERE used_in LIKE '%Hung_Kuen%'\\n  AND used_in LIKE '%Choy_Li_Fut%'\\nORDER BY name_en;"],
    ["Shared: all three styles",           "SELECT id, name_en, name_zh, used_in\\nFROM individuals\\nWHERE used_in LIKE '%Hung_Kuen%'\\n  AND used_in LIKE '%Choy_Li_Fut%'\\n  AND used_in LIKE '%White_Crane_Kungfu%'\\nORDER BY name_en;"]
  ],
  "By technique class": [
    ["Palm techniques",    "SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN, used_in\\nFROM individuals\\nWHERE primary_class = 'palm_tech'\\nORDER BY name_en;"],
    ["Fist techniques",    "SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN, used_in\\nFROM individuals\\nWHERE primary_class = 'fist_tech'\\nORDER BY name_en;"],
    ["Leg techniques",     "SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN, used_in\\nFROM individuals\\nWHERE primary_class = 'leg_tech'\\nORDER BY name_en;"],
    ["Stances",            "SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN, used_in\\nFROM individuals\\nWHERE primary_class = 'stance'\\nORDER BY name_en;"],
    ["Gestures",           "SELECT id, name_en, name_zh, name_romanCAN, employs\\nFROM individuals\\nWHERE primary_class = 'gesture'\\nORDER BY name_en;"],
    ["Bridge techniques",  "SELECT id, name_en, name_zh, name_romanCAN, used_in\\nFROM individuals\\nWHERE primary_class = 'bridge_tech'\\nORDER BY name_en;"],
    ["Combo techniques",   "SELECT id, name_en, name_zh, name_romanCAN, employs\\nFROM individuals\\nWHERE primary_class = 'combo_tech'\\nORDER BY name_en;"],
    ["Bodywork",           "SELECT id, name_en, name_zh, name_romanCAN, used_in\\nFROM individuals\\nWHERE primary_class = 'bodywork'\\nORDER BY name_en;"]
  ],
  "Systems & masters": [
    ["All styles and systems", "SELECT id, name_en, name_zh, primary_class, belongs_to\\nFROM individuals\\nWHERE primary_class = 'MA_style'\\n   OR primary_class = 'MA_system'\\nORDER BY primary_class, name_en;"],
    ["Masters",               "SELECT id, name_en, name_zh, teaches, has_principle\\nFROM individuals\\nWHERE primary_class = 'MA_Master'\\nORDER BY name_en;"],
    ["Principles",            "SELECT id, name_en, name_zh, belongs_to\\nFROM individuals\\nWHERE primary_class LIKE '%principle%'\\nORDER BY primary_class, name_en;"]
  ],
  "Name & language": [
    ["With Chinese name",           "SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN, primary_class\\nFROM individuals\\nWHERE name_zh IS NOT NULL\\nORDER BY primary_class, name_en\\nLIMIT 60;"],
    ["With Cantonese romanisation", "SELECT id, name_en, name_zh, name_romanCAN, primary_class\\nFROM individuals\\nWHERE name_romanCAN IS NOT NULL\\nORDER BY name_romanCAN\\nLIMIT 60;"],
    ["With alternate names",        "SELECT id, name_en, name_zh, other_name_en, other_name_zh\\nFROM individuals\\nWHERE other_name_en IS NOT NULL\\n   OR other_name_zh IS NOT NULL\\nORDER BY name_en\\nLIMIT 60;"]
  ],
  "Ontology schema": [
    ["All classes",              "SELECT id, label, parent_class, comment\\nFROM classes\\nORDER BY id;"],
    ["Top-level classes",        "SELECT id, label, comment\\nFROM classes\\nWHERE parent_class IS NULL\\nORDER BY id;"],
    ["All object properties",    "SELECT id, label, domain, range_cls, comment\\nFROM object_properties\\nORDER BY id;"]
  ],
  "Graph (relations)": [
    ["Relations FROM individual",    "SELECT subject, predicate, object\\nFROM relations\\nWHERE subject = 'Hung_Kuen'\\nORDER BY predicate;"],
    ["Relations TO individual",      "SELECT subject, predicate, object\\nFROM relations\\nWHERE object = 'Hung_Kuen'\\nORDER BY predicate, subject\\nLIMIT 40;"],
    ["Similar-to pairs",             "SELECT subject, object\\nFROM relations\\nWHERE predicate = 'similar_to'\\nORDER BY subject;"],
    ["Employs graph",                "SELECT subject, object\\nFROM relations\\nWHERE predicate = 'employs'\\nORDER BY subject\\nLIMIT 40;"]
  ],
  "Annotations": [
    ["With archivist notes", "SELECT id, name_en, name_zh, archivist_note\\nFROM individuals\\nWHERE archivist_note IS NOT NULL\\nORDER BY id;"],
    ["With origin stories",  "SELECT id, name_en, name_zh, origin_story\\nFROM individuals\\nWHERE origin_story IS NOT NULL\\nORDER BY id;"],
    ["With descriptions",    "SELECT id, name_en, name_zh, description\\nFROM individuals\\nWHERE description IS NOT NULL\\nORDER BY id;"]
  ]"""

    return f"""<!-- ============================================================
  MAon SQL Explorer — embeddable widget
  Paste this block into any HTML page body.
  Trigger with: MAonSQL.open()
  e.g. <button onclick="MAonSQL.open()">Browse annotation dataset</button>
============================================================ -->
<style id="maon-sql-style">
#maon-overlay{{display:none;position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:9000;align-items:center;justify-content:center}}
#maon-overlay.open{{display:flex}}
#maon-panel{{background:#fff;border:1px solid #999;width:min(92vw,1020px);height:min(88vh,700px);display:flex;flex-direction:column;font-family:inherit;font-size:13px;color:#000;box-shadow:0 4px 20px rgba(0,0,0,.25)}}
#maon-titlebar{{background:#eee;border-bottom:1px solid #999;padding:6px 12px;display:flex;align-items:center;gap:10px;flex-shrink:0}}
#maon-titlebar strong{{font-size:13px}}
#maon-titlebar .maon-iri{{font-family:monospace;font-size:11px;color:#555}}
#maon-close{{margin-left:auto;background:none;border:1px solid #aaa;cursor:pointer;font-size:13px;padding:2px 9px;color:#333;line-height:1.4}}
#maon-close:hover{{background:#ddd}}
#maon-tabs{{display:flex;border-bottom:1px solid #ccc;background:#f5f5f5;flex-shrink:0}}
.maon-tab{{padding:5px 14px;font-size:12px;cursor:pointer;border:none;border-right:1px solid #ccc;background:none;color:#444;font-family:inherit}}
.maon-tab:hover{{background:#eaeaea}}
.maon-tab.active{{background:#fff;border-bottom:2px solid #000;color:#000;font-weight:bold}}
.maon-view{{display:none;flex:1;overflow:hidden;flex-direction:column}}
.maon-view.active{{display:flex}}
#maon-editor-area{{border-bottom:1px solid #ccc;padding:8px 10px 7px;background:#fafafa;flex-shrink:0}}
#maon-sql-input{{width:100%;font-family:monospace;font-size:13px;border:1px solid #bbb;padding:5px 7px;resize:vertical;min-height:80px;background:#fff;color:#000;outline:none;line-height:1.5;box-sizing:border-box}}
#maon-sql-input:focus{{border-color:#555}}
#maon-editor-actions{{display:flex;align-items:center;gap:8px;margin-top:6px;flex-wrap:wrap}}
#maon-editor-actions button{{font-family:inherit;font-size:12px;padding:3px 12px;cursor:pointer;border:1px solid #999;background:#f0f0f0;color:#000}}
#maon-editor-actions button:hover{{background:#e0e0e0}}
.maon-hint{{font-size:11px;color:#777;margin-left:auto}}
.maon-hint kbd{{border:1px solid #bbb;padding:0 4px;font-size:10px;background:#f5f5f5}}
#maon-results{{flex:1;overflow:auto;padding:8px 10px}}
.maon-results-meta{{font-size:11px;color:#555;margin-bottom:6px}}
.maon-error{{font-family:monospace;font-size:12px;color:#900;background:#fff5f5;border:1px solid #f00;padding:7px 10px}}
.maon-table-wrap{{overflow-x:auto}}
.maon-table{{border-collapse:collapse;font-size:12px;min-width:100%}}
.maon-table th{{border:1px solid #ccc;padding:4px 9px;text-align:left;background:#f0f0f0;white-space:nowrap;font-size:11px;text-transform:uppercase;letter-spacing:.04em}}
.maon-table td{{border:1px solid #ddd;padding:3px 9px;vertical-align:top;max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.maon-table tr:nth-child(even) td{{background:#fafafa}}
.maon-table tr:hover td{{background:#f0f0f0}}
.maon-null{{color:#aaa;font-style:italic}}
.maon-tag{{display:inline-block;border:1px solid #aaa;padding:0 5px;font-size:10px;margin:1px;cursor:pointer;background:#f5f5f5}}
.maon-tag:hover{{background:#ddd}}
.maon-zh{{font-family:"Noto Sans TC","MS JhengHei","PingFang TC",sans-serif}}
#maon-templates-inner{{padding:10px;overflow-y:auto;flex:1}}
#maon-templates-inner h4{{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#555;margin:14px 0 6px;border-bottom:1px solid #ddd;padding-bottom:3px}}
#maon-templates-inner h4:first-child{{margin-top:0}}
.maon-tpl-btn{{display:block;width:100%;text-align:left;padding:4px 8px;font-family:inherit;font-size:12px;background:none;border:none;cursor:pointer;color:#000;border-bottom:1px solid #eee}}
.maon-tpl-btn:hover{{background:#f0f0f0}}
.maon-tpl-btn::before{{content:"▶  ";font-size:9px;color:#888}}
#maon-schema-inner{{padding:10px;overflow-y:auto;flex:1;font-size:12px}}
#maon-schema-inner h3{{font-size:13px;margin:16px 0 6px;border-bottom:1px solid #ccc;padding-bottom:3px}}
#maon-schema-inner h3:first-child{{margin-top:0}}
.maon-schema-table{{width:100%;border-collapse:collapse;font-size:12px;margin-bottom:6px}}
.maon-schema-table th{{background:#f0f0f0;border:1px solid #ddd;padding:3px 8px;text-align:left;white-space:nowrap;font-weight:bold}}
.maon-schema-table td{{border:1px solid #ddd;padding:3px 8px;vertical-align:top}}
.maon-schema-table td:first-child{{font-family:monospace;white-space:nowrap}}
.maon-schema-table td:nth-child(2){{font-family:monospace;color:#555;white-space:nowrap}}
#maon-help-inner{{padding:14px 16px;overflow-y:auto;flex:1;font-size:13px;line-height:1.6}}
#maon-help-inner h3{{font-size:13px;font-weight:bold;margin:18px 0 6px;border-bottom:1px solid #ddd;padding-bottom:3px}}
#maon-help-inner h3:first-child{{margin-top:0}}
#maon-help-inner p{{margin:0 0 8px}}
#maon-help-inner code{{font-family:monospace;font-size:12px;background:#f0f0f0;padding:1px 4px}}
#maon-help-inner pre{{font-family:monospace;font-size:12px;background:#f5f5f5;border:1px solid #ddd;padding:8px 10px;margin:6px 0 10px;overflow-x:auto;line-height:1.5}}
#maon-help-inner table{{border-collapse:collapse;font-size:12px;margin-bottom:10px;width:100%}}
#maon-help-inner table th{{background:#f0f0f0;border:1px solid #ddd;padding:3px 8px;text-align:left}}
#maon-help-inner table td{{border:1px solid #ddd;padding:3px 8px;vertical-align:top}}
#maon-help-inner table td:first-child{{font-family:monospace;white-space:nowrap}}
#maon-statusbar{{border-top:1px solid #ccc;background:#f5f5f5;padding:3px 10px;font-size:11px;color:#666;flex-shrink:0;display:flex;gap:16px}}
</style>

<div id="maon-overlay" role="dialog" aria-modal="true" aria-label="MAon SQL Explorer">
  <div id="maon-panel">
    <div id="maon-titlebar">
      <strong>MAon SQL Explorer</strong>
      <span class="maon-iri">mao: https://purl.org/maont/ontology/</span>
      <button id="maon-close" onclick="MAonSQL.close()" title="Close (Esc)">&#x2715; Close</button>
    </div>
    <div id="maon-tabs">
      <button class="maon-tab active" onclick="MAonSQL.tab('query')">SQL Query</button>
      <button class="maon-tab" onclick="MAonSQL.tab('templates')">Templates</button>
      <button class="maon-tab" onclick="MAonSQL.tab('schema')">Schema</button>
      <button class="maon-tab" onclick="MAonSQL.tab('help')">Help</button>
    </div>
    <div class="maon-view active" id="maon-view-query">
      <div id="maon-editor-area">
        <textarea id="maon-sql-input" spellcheck="false">SELECT id, name_en, name_zh, primary_class, name_romanCAN
FROM individuals
WHERE used_in LIKE '%Hung_Kuen%'
ORDER BY primary_class, name_en
LIMIT 30;</textarea>
        <div id="maon-editor-actions">
          <button onclick="MAonSQL.run()">&#9654; Run</button>
          <button onclick="document.getElementById('maon-sql-input').value=''">Clear</button>
          <span class="maon-hint"><kbd>Ctrl</kbd>+<kbd>Enter</kbd> to run</span>
        </div>
      </div>
      <div id="maon-results">
        <div style="color:#888;font-size:12px;padding:10px 0">
          Run a query above. Tables: <code>individuals</code> &middot; <code>classes</code> &middot; <code>object_properties</code> &middot; <code>relations</code>
        </div>
      </div>
    </div>
    <div class="maon-view" id="maon-view-templates">
      <div id="maon-templates-inner"></div>
    </div>
    <div class="maon-view" id="maon-schema-inner-view">
      <div id="maon-schema-inner"></div>
    </div>
    <div class="maon-view" id="maon-view-help">
      <div id="maon-help-inner"></div>
    </div>
    <div id="maon-statusbar">
      <span id="maon-stat-ind">individuals: &#8212;</span>
      <span id="maon-stat-cls">classes: &#8212;</span>
      <span id="maon-stat-prop">properties: &#8212;</span>
      <span id="maon-stat-rel">relations: &#8212;</span>
    </div>
  </div>
</div>

<script id="maon-sql-script">
(function(){{
const _RAW={payload};
const TABLES={{individuals:_RAW.individuals,classes:_RAW.classes,object_properties:_RAW.object_properties,annotation_properties:[],relations:_RAW.relations}};
function init(){{
  document.getElementById('maon-stat-ind').textContent='individuals: '+TABLES.individuals.length;
  document.getElementById('maon-stat-cls').textContent='classes: '+TABLES.classes.length;
  document.getElementById('maon-stat-prop').textContent='properties: '+TABLES.object_properties.length;
  document.getElementById('maon-stat-rel').textContent='relations: '+TABLES.relations.length;
  buildTemplates();buildSchema();buildHelp();
}}
const TEMPLATES={{{TEMPLATES}}};
function buildTemplates(){{
  const c=document.getElementById('maon-templates-inner');
  let h='';
  for(const[group,items]of Object.entries(TEMPLATES)){{
    h+=`<h4>${{group}}</h4>`;
    items.forEach(([label,sql])=>{{h+=`<button class="maon-tpl-btn" onclick="MAonSQL.applyTpl(${{JSON.stringify(sql)}})">${{label}}</button>`;}});
  }}
  c.innerHTML=h;
}}
const SCHEMA={{individuals:{{desc:"Named OWL individuals.",cols:[["id","TEXT PK","Local URI name"],["label","TEXT","rdfs:label"],["comment","TEXT","rdfs:comment"],["name_en","TEXT","English name"],["name_zh","TEXT","Chinese name"],["name_romanCAN","TEXT","Cantonese (Jyutping)"],["name_romanMAN","TEXT","Mandarin (Pinyin)"],["other_name_en","TEXT","Alternate English names"],["other_name_zh","TEXT","Alternate Chinese names"],["primary_class","TEXT","OWL class"],["used_in","JSON[]","mao:used_in"],["belongs_to","JSON[]","mao:belongs_to"],["employs","JSON[]","mao:employs"],["has_component","JSON[]","mao:has_component"],["similar_to","JSON[]","mao:similar_to"],["type_of","JSON[]","mao:type_of"],["has_principle","JSON[]","mao:has_principle"],["teaches","JSON[]","mao:teaches"],["practiced_in","JSON[]","mao:practiced_in"],["description","TEXT","mao:has_description"],["archivist_note","TEXT","mao:archivist_note"],["origin_story","TEXT","mao:origin_story"],["characteristics","TEXT","mao:characteristics"]]}},classes:{{desc:"OWL classes.",cols:[["id","TEXT PK","Class name"],["label","TEXT","rdfs:label"],["comment","TEXT","Class definition"],["name_en","TEXT","English name"],["name_zh","TEXT","Chinese name"],["name_romanCAN","TEXT","Cantonese"],["name_romanMAN","TEXT","Mandarin"],["parent_class","TEXT","rdfs:subClassOf"]]}},object_properties:{{desc:"OWL ObjectProperties.",cols:[["id","TEXT PK","Property name"],["label","TEXT","rdfs:label"],["comment","TEXT","Definition"],["domain","JSON[]","rdfs:domain"],["range_cls","JSON[]","rdfs:range"],["name_zh","TEXT","Chinese name"]]}},relations:{{desc:"Flattened triple table.",cols:[["subject","TEXT","Source individual"],["predicate","TEXT","Property name"],["object","TEXT","Target"]]}}  }};
function buildSchema(){{
  const c=document.getElementById('maon-schema-inner');
  let h='<p style="font-size:11px;color:#666;margin-bottom:12px">JSON array columns (used_in, belongs_to, employs…) are stored as arrays. Filter with <code>LIKE \'%value%\'</code>.</p>';
  for(const[tname,tdef]of Object.entries(SCHEMA)){{
    const cnt=TABLES[tname]?TABLES[tname].length:'?';
    h+=`<h3>${{tname}} <span style="font-weight:normal;font-size:11px;color:#666">(${{cnt}} rows) — ${{tdef.desc}}</span></h3>`;
    h+='<table class="maon-schema-table"><thead><tr><th>Column</th><th>Type</th><th>Description</th></tr></thead><tbody>';
    tdef.cols.forEach(([col,type,desc])=>{{h+=`<tr><td>${{col}}</td><td>${{type}}</td><td>${{desc}}</td></tr>`;}});
    h+='</tbody></table>';
  }}
  c.innerHTML=h;
}}
function buildHelp(){{
  document.getElementById('maon-help-inner').innerHTML=`
<h3>Overview</h3>
<p>SQL access to MAon annotation data. Five tables: <code>individuals</code>, <code>classes</code>, <code>object_properties</code>, <code>annotation_properties</code>, <code>relations</code>. All data runs in-browser — no server needed.</p>
<h3>Embedding in your page</h3>
<pre>&lt;button onclick="MAonSQL.open()"&gt;Browse annotation dataset&lt;/button&gt;
&lt;a href="#" onclick="MAonSQL.open();return false"&gt;Open SQL explorer&lt;/a&gt;</pre>
<p>Close with <code>Esc</code> or click outside. Run with <code>Ctrl+Enter</code> / <code>&#8984;+Enter</code>.</p>
<h3>SQL syntax</h3>
<pre>SELECT col1, col2 FROM table
WHERE condition
ORDER BY col [ASC|DESC]
LIMIT n  OFFSET n</pre>
<p>Supported: <code>=</code> <code>!=</code> <code>&lt;</code> <code>&gt;</code> <code>LIKE '%…%'</code> <code>NOT LIKE</code> <code>IN(…)</code> <code>IS NULL</code> <code>IS NOT NULL</code> <code>AND</code> chains. Functions: <code>UPPER()</code> <code>LOWER()</code> <code>COALESCE()</code>.</p>
<h3>JSON array columns</h3>
<p><code>used_in</code>, <code>belongs_to</code>, <code>employs</code>, <code>has_component</code>, <code>similar_to</code>, <code>type_of</code>, <code>has_principle</code>, <code>teaches</code>, <code>practiced_in</code> store multiple values as arrays. Filter with LIKE:</p>
<pre>WHERE used_in LIKE '%Hung_Kuen%'</pre>
<h3>Hosting</h3>
<p><strong>Static:</strong> upload the HTML file anywhere — GitHub Pages, Netlify, or alongside your ontology page. No server needed.</p>
<p><strong>Dynamic (real SQLite):</strong> run <code>datasette maon.db</code> for full SQL with GROUP BY, JOIN, and aggregates.</p>
`;}}
function executeSql(sql){{
  let s=sql.trim().replace(/[ 	
]+/g,' ');
  const m=s.match(/^SELECT\s+(.*?)\s+FROM\s+(\w+)(?:\s+WHERE\s+(.*?))?(?:\s+ORDER\s+BY\s+(.*?))?(?:\s+LIMIT\s+(\d+))?(?:\s+OFFSET\s+(\d+))?;?$/i);
  if(!m)throw new Error('Only SELECT … FROM table [WHERE …] [ORDER BY …] [LIMIT n] supported.');
  let[,cols,table,where,order,lim,off]=m;
  table=table.toLowerCase();
  if(!TABLES[table])throw new Error(`Unknown table "${{table}}". Available: ${{Object.keys(TABLES).join(', ')}}`);
  let rows=[...TABLES[table]];
  if(where)rows=applyWhere(rows,where.trim());
  if(order)rows=applyOrder(rows,order.trim());
  const offset=off?+off:0;if(offset)rows=rows.slice(offset);
  rows=rows.slice(0,lim?+lim:200);
  const colList=cols.trim()==='*'
    ?(()=>{{const ks=new Set();TABLES[table].forEach(r=>Object.keys(r).forEach(k=>ks.add(k)));return[...ks].map(k=>{{return{{expr:k,alias:null}}}});}})()
    :cols.split(',').map(c=>{{c=c.trim();const am=c.match(/^(.*?)\s+AS\s+(\w+)$/i);return am?{{expr:am[1].trim(),alias:am[2]}}:{{expr:c,alias:null}};}});
  return{{columns:colList.map(c=>c.alias||c.expr),rows:rows.map(r=>colList.map(c=>evalExpr(c.expr,r)))}};
}}
function evalExpr(expr,row){{
  expr=expr.trim();
  if(/^'[^']*'$/.test(expr))return expr.slice(1,-1);
  const um=expr.match(/^UPPER\((\w+)\)$/i);if(um)return row[um[1]]?String(row[um[1]]).toUpperCase():null;
  const lm=expr.match(/^LOWER\((\w+)\)$/i);if(lm)return row[lm[1]]?String(row[lm[1]]).toLowerCase():null;
  const cm=expr.match(/^COALESCE\((.+)\)$/i);if(cm)return cm[1].split(',').map(e=>evalExpr(e.trim(),row)).find(v=>v!=null)??null;
  return row.hasOwnProperty(expr)?(row[expr]!==undefined?row[expr]:null):null;
}}
function splitAnd(clause){{
  const parts=[];let depth=0,start=0;const up=clause.toUpperCase();
  for(let i=0;i<clause.length-3;i++){{
    if(clause[i]==='(')depth++;else if(clause[i]===')')depth--;
    else if(depth===0&&up.slice(i,i+5)===' AND '){{parts.push(clause.slice(start,i));start=i+5;i+=4;}}
  }}
  parts.push(clause.slice(start));return parts;
}}
function evalCond(cond,row){{
  let m;
  m=cond.match(/^(\w+)\s+IS\s+NOT\s+NULL$/i);if(m)return row[m[1]]!=null&&row[m[1]]!==undefined;
  m=cond.match(/^(\w+)\s+IS\s+NULL$/i);if(m)return row[m[1]]==null||row[m[1]]===undefined;
  m=cond.match(/^(\w+)\s+(NOT\s+)?LIKE\s+'([^']+)'$/i);
  if(m){{const v=String(row[m[1]]||'').toLowerCase(),neg=!!m[2],pat=m[3].toLowerCase().replace(/%/g,'.*').replace(/_/g,'.'),ok=new RegExp('^'+pat+'$').test(v);return neg?!ok:ok;}}
  m=cond.match(/^(\w+)\s+(NOT\s+)?IN\s+\(([^)]+)\)$/i);
  if(m){{const neg=!!m[2],vals=m[3].split(',').map(v=>v.trim().replace(/^'|'$/g,'')),ok=vals.includes(String(row[m[1]]||''));return neg?!ok:ok;}}
  m=cond.match(/^(\w+)\s*(=|!=|<>|>=|<=|>|<)\s*'([^']*)'$/);
  if(m){{const rv=String(row[m[1]]||'').toLowerCase(),v=m[3].toLowerCase();switch(m[2]){{case'=':return rv===v;case'!=':case'<>':return rv!==v;case'>':return rv>v;case'<':return rv<v;case'>=':return rv>=v;case'<=':return rv<=v;}}}}
  m=cond.match(/^(\w+)\s*(=|!=|<>|>=|<=|>|<)\s*(-?\d+(\.\d+)?)$/);
  if(m){{const rv=parseFloat(row[m[1]]),v=parseFloat(m[3]);if(!isNaN(rv)){{switch(m[2]){{case'=':return rv===v;case'!=':case'<>':return rv!==v;case'>':return rv>v;case'<':return rv<v;case'>=':return rv>=v;case'<=':return rv<=v;}}}}}}
  return true;
}}
function applyWhere(rows,clause){{return rows.filter(r=>splitAnd(clause).every(c=>evalCond(c.trim(),r)));}}
function applyOrder(rows,clause){{
  const parts=clause.split(',').map(p=>{{const m=p.trim().match(/^(\w+)\s*(ASC|DESC)?$/i);return m?{{col:m[1],dir:(m[2]||'ASC').toUpperCase()}}:null;}}).filter(Boolean);
  return[...rows].sort((a,b)=>{{for(const{{col,dir}}of parts){{const av=a[col],bv=b[col];if(av==null)return 1;if(bv==null)return-1;const c=String(av).localeCompare(String(bv),undefined,{{numeric:true}});if(c!==0)return dir==='DESC'?-c:c;}}return 0;}});
}}
function isZh(s){{return/[\u4e00-\u9fff]/.test(s);}}
function esc(s){{return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}}
function renderResults(result,elapsed){{
  const{{columns,rows}}=result;
  const el=document.getElementById('maon-results');
  let h=`<div class="maon-results-meta">${{rows.length}} row${{rows.length!==1?'s':''}} &nbsp;&middot;&nbsp; ${{elapsed}}ms &nbsp;&middot;&nbsp; ${{columns.length}} column${{columns.length!==1?'s':''}}</div>`;
  if(!rows.length){{el.innerHTML=h+'<div style="color:#888;font-size:12px">No results.</div>';return;}}
  h+='<div class="maon-table-wrap"><table class="maon-table"><thead><tr>';
  columns.forEach(c=>h+=`<th>${{esc(c)}}</th>`);
  h+='</tr></thead><tbody>';
  rows.forEach(row=>{{
    h+='<tr>';
    row.forEach((cell,i)=>{{
      const col=columns[i];
      if(cell===null||cell===undefined){{h+='<td class="maon-null">&#8212;</td>';}}
      else if(Array.isArray(cell)){{h+=`<td>${{cell.map(v=>`<span class="maon-tag" onclick="MAonSQL.inject('${{esc(v)}}')">${{esc(v)}}</span>`).join('')}}</td>`;}}
      else if(typeof cell==='string'&&cell.startsWith('[')){{
        try{{const arr=JSON.parse(cell);h+=`<td>${{arr.length?arr.map(v=>`<span class="maon-tag" onclick="MAonSQL.inject('${{esc(v)}}')">${{esc(v)}}</span>`).join(''):'<span class="maon-null">[]</span>'}}</td>`;}}
        catch{{h+=`<td class="${{isZh(cell)?'maon-zh':''}}">${{esc(cell)}}</td>`;}}
      }}else if(col==='primary_class'||col==='parent_class'){{h+=`<td><span class="maon-tag" onclick="MAonSQL.queryClass('${{esc(cell)}}')">${{esc(cell)}}</span></td>`;}}
      else if(col==='id'||col==='subject'||col==='object'){{h+=`<td><a href="#" style="color:#00c" onclick="MAonSQL.queryId('${{esc(cell)}}');return false">${{esc(cell)}}</a></td>`;}}
      else{{h+=`<td class="${{isZh(String(cell))?'maon-zh':''}}">${{esc(String(cell))}}</td>`;}}
    }});
    h+='</tr>';
  }});
  h+='</tbody></table></div>';
  el.innerHTML=h;
}}
window.MAonSQL={{
  open(){{document.getElementById('maon-overlay').classList.add('open');}},
  close(){{document.getElementById('maon-overlay').classList.remove('open');}},
  tab(name){{
    document.querySelectorAll('.maon-tab').forEach(t=>t.classList.remove('active'));
    document.querySelectorAll('.maon-view').forEach(v=>v.classList.remove('active'));
    const idx=['query','templates','schema','help'].indexOf(name);
    document.querySelectorAll('.maon-tab')[idx].classList.add('active');
    ['maon-view-query','maon-view-templates','maon-schema-inner-view','maon-view-help'].forEach((id,i)=>{{if(i===idx)document.getElementById(id).classList.add('active');}});
  }},
  run(){{
    const sql=document.getElementById('maon-sql-input').value.trim();
    const el=document.getElementById('maon-results');
    if(!sql)return;
    const t0=performance.now();
    try{{const result=executeSql(sql);renderResults(result,(performance.now()-t0).toFixed(1));}}
    catch(err){{el.innerHTML=`<div class="maon-error">Error: ${{esc(err.message)}}</div>`;}}
  }},
  applyTpl(sql){{document.getElementById('maon-sql-input').value=sql;this.tab('query');this.run();}},
  inject(val){{
    document.getElementById('maon-sql-input').value=`SELECT id, name_en, name_zh, primary_class\\nFROM individuals\\nWHERE id = '${{val}}'\\n   OR used_in LIKE '%${{val}}%'\\n   OR belongs_to LIKE '%${{val}}%'\\nLIMIT 50;`;
    this.tab('query');this.run();
  }},
  queryClass(cls){{
    document.getElementById('maon-sql-input').value=`SELECT id, name_en, name_zh, name_romanCAN, name_romanMAN\\nFROM individuals\\nWHERE primary_class = '${{cls}}'\\nORDER BY name_en\\nLIMIT 100;`;
    this.tab('query');this.run();
  }},
  queryId(id){{
    document.getElementById('maon-sql-input').value=`SELECT *\\nFROM individuals\\nWHERE id = '${{id}}';`;
    this.tab('query');this.run();
  }},
}};
document.addEventListener('keydown',e=>{{
  if(e.key==='Escape')MAonSQL.close();
  if((e.ctrlKey||e.metaKey)&&e.key==='Enter')MAonSQL.run();
}});
document.getElementById('maon-overlay').addEventListener('click',function(e){{if(e.target===this)MAonSQL.close();}});
init();
}})();
</script>"""


# ════════════════════════════════════════════════════════════
#  MAIN
# ════════════════════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser(
        description='Generate MAon documentation HTML and/or SQL widget from TTL files.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument('--onto',            required=True,          help='Path to ontology TTL (MAon.ttl)')
    ap.add_argument('--individuals',     nargs='*', default=[],  help='One or more annotation TTL files')
    ap.add_argument('--out',             default='MAon_Documentation.html',
                                         help='Combined documentation + widget output (default)')
    ap.add_argument('--doc-out',         default=None,           help='Documentation-only output (no widget)')
    ap.add_argument('--sql-out',         default=None,           help='Standalone SQL widget output')
    ap.add_argument('--base-url',        default='',             help='Base URL for documentation anchor links')
    ap.add_argument('--widget-template', default=None,           help='Path to maon_widget_template.html (default: auto-detect next to this script)')
    ap.add_argument('--doc-only',        action='store_true',    help='Write documentation only to --out (no widget embedded)')
    ap.add_argument('--sql-only',        action='store_true',    help='Write standalone SQL widget only to --sql-out')
    ap.add_argument('--data-only',       action='store_true',    help='Write only maon_data.js (for split-file setup with maon_widget.js)')
    ap.add_argument('--data-out',        default='maon_data.js', help='Output path for maon_data.js (used with --data-only)')
    args = ap.parse_args()

    # ── Read ontology ────────────────────────────────────────
    onto_path = Path(args.onto)
    if not onto_path.exists():
        print(f'ERROR: ontology file not found: {onto_path}', file=sys.stderr)
        sys.exit(1)
    onto_text = onto_path.read_text(encoding='utf-8')
    print(f'Parsing ontology: {onto_path}')
    classes, obj_props, ann_props, restr_map = parse_onto(onto_text)
    print(f'  classes={len(classes)}  obj_props={len(obj_props)}  ann_props={len(ann_props)}')

    # ── Read individuals ─────────────────────────────────────
    all_individuals, all_relations = [], []
    for path_str in (args.individuals or []):
        p = Path(path_str)
        if not p.exists():
            print(f'WARNING: individuals file not found: {p}', file=sys.stderr)
            continue
        print(f'Parsing individuals: {p}')
        inds, rels = parse_individuals(p.read_text(encoding='utf-8'))
        existing_ids = {i['id'] for i in all_individuals}
        new_inds = [i for i in inds if i['id'] not in existing_ids]
        all_individuals.extend(new_inds)
        all_relations.extend(rels)
        print(f'  +{len(new_inds)} individuals  +{len(rels)} relations')

    print(f'Total: {len(all_individuals)} individuals, {len(all_relations)} relations')

    # ── Build documentation HTML ─────────────────────────────
    doc_html = build_documentation(classes, obj_props, ann_props, restr_map, args.base_url)

    # ── Build widget HTML (unless doc-only with no individuals) ─
    widget_html = None
    if not args.doc_only and all_individuals:
        widget_html = build_sql_widget(classes, obj_props, ann_props, all_individuals, all_relations,
                                       template_path=args.widget_template)
    elif not args.doc_only and not all_individuals:
        print('\nNOTE: No individuals loaded — widget will not be embedded. '
              'Pass --individuals to include it.')

    # ── Combined output (default): doc + widget in one file ──
    if not args.sql_only:
        out_path = Path(args.doc_out or args.out)
        if widget_html and not args.doc_only:
            # Inject widget just before </body>
            combined = doc_html.replace('</body>', widget_html + '\n</body>', 1)
        else:
            combined = doc_html
        print(f'\nWriting → {out_path}')
        out_path.write_text(combined, encoding='utf-8')
        print(f'  {out_path.stat().st_size // 1024} KB'
              + (' (docs + widget)' if widget_html and not args.doc_only else ' (docs only)'))

    # ── Standalone widget output (optional) ──────────────────
    if args.sql_out:
        if not widget_html:
            widget_html = build_sql_widget(classes, obj_props, ann_props, all_individuals, all_relations,
                                           template_path=args.widget_template)
        sql_path = Path(args.sql_out)
        print(f'\nWriting standalone widget → {sql_path}')
        sql_path.write_text(widget_html, encoding='utf-8')
        print(f'  {sql_path.stat().st_size // 1024} KB')

    # ── Data-only output (split-file setup) ──────────────────
    if args.data_only:
        def compact(x):
            return {k: v for k, v in x.items() if v is not None and v != '' and v != []}
        data = json.dumps({
            'classes':           [compact(c) for c in classes],
            'individuals':       [compact(i) for i in all_individuals],
            'object_properties': [compact(op) for op in obj_props],
            'relations':         all_relations,
        }, ensure_ascii=False, separators=(',', ':'))
        data_path = Path(args.data_out)
        data_path.write_text(
            '/* MAon data — auto-generated by maon_build.py. Do not edit. */\n'
            f'window.MAON_DATA={data};\n',
            encoding='utf-8'
        )
        print(f'\nWriting data → {data_path}  ({data_path.stat().st_size // 1024} KB)')
        print('  Load in your HTML with:')
        print('    <script src="maon_data.js"></script>')
        print('    <script src="maon_widget.js"></script>')

    print('\nDone.')


if __name__ == '__main__':
    main()
