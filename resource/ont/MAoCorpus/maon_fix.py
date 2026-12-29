#!/usr/bin/env python3
"""
maon_fix.py
===========
Applies mechanical annotation fixes to MAon TTL files.

USAGE
-----
  python maon_fix.py MAon.ttl MAon_individual.ttl

  # Or fix a single file:
  python maon_fix.py MAon.ttl

  # Preview changes without writing (dry run):
  python maon_fix.py MAon.ttl --dry-run

OUTPUTS
-------
  Writes fixed files alongside originals with suffix _fixed:
    MAon_fixed.ttl
    MAon_individual_fixed.ttl

  Also prints a summary of how many substitutions were made per fix.
"""

import re
import sys
from pathlib import Path


# ─────────────────────────────────────────────────────────────
#  FIXES
# ─────────────────────────────────────────────────────────────

def fix_rdfs_label_missing_en(text):
    """Fix 1: rdfs:label "..." with no language tag → add @en.
    Only applied to values that contain no Chinese characters.
    Skips values already tagged with any @lang."""
    count = 0
    def replacer(m):
        nonlocal count
        val = m.group(1)
        # Skip if value contains Chinese — those need @zh, handled separately
        if re.search(r'[\u4e00-\u9fff]', val):
            return m.group(0)
        count += 1
        return m.group(0) + '@en'
    result = re.sub(
        r'(rdfs:label\s+"[^"]+")(?!\s*@)',
        replacer,
        text
    )
    return result, count


def fix_rdfs_label_chinese_no_tag(text):
    """Fix 1b: rdfs:label "中文..." with no language tag → add @zh.
    (Catches the few cases where a Chinese label has no tag at all.)"""
    count = 0
    def replacer(m):
        nonlocal count
        count += 1
        return m.group(0) + '@zh'
    result = re.sub(
        r'(rdfs:label\s+"[^"\u4e00-\u9fff]*[\u4e00-\u9fff][^"]*")(?!\s*@)',
        replacer,
        text
    )
    return result, count


def fix_name_zh_bare_zh_to_zhhk(text):
    """Fix 2: mao:name_zh "..."@zh → @zh-hk  (and same for otherName_zh).
    Only changes bare @zh, not @zh-cn or @zh-hk (those are left alone).
    Applied to both mao:name_zh and mao:otherName_zh."""
    count = 0
    # Match @zh followed by whitespace or punctuation (not @zh-hk or @zh-cn)
    for suffix in [' ;', ' ,', ' .', '\n', '\r']:
        before = f'"@zh{suffix}'
        after  = f'"@zh-hk{suffix}'
        n = text.count(before)
        text = text.replace(before, after)
        count += n
    return text, count


def fix_rdfs_comment_chinese_no_tag(text):
    """Fix 3: rdfs:comment "中文..." with no language tag → add @zh."""
    count = 0
    def replacer(m):
        nonlocal count
        count += 1
        return m.group(0) + '@zh'
    result = re.sub(
        r'(rdfs:comment\s+"[^"]*[\u4e00-\u9fff][^"]*")(?!\s*@)',
        replacer,
        text
    )
    return result, count


def fix_name_en_missing_tag(text):
    """Fix 4: mao:name_en "..." with no language tag → add @en.
    Skips values containing Chinese characters."""
    count = 0
    def replacer(m):
        nonlocal count
        val = m.group(1)
        if re.search(r'[\u4e00-\u9fff]', val):
            return m.group(0)
        count += 1
        return m.group(0) + '@en'
    result = re.sub(
        r'(mao:name_en\s+"[^"]+")(?!\s*@)',
        replacer,
        text
    )
    return result, count


def fix_othername_en_missing_tag(text):
    """Fix 5: mao:otherName_en "..." with no language tag → add @en."""
    count = 0
    def replacer(m):
        nonlocal count
        val = m.group(1)
        if re.search(r'[\u4e00-\u9fff]', val):
            return m.group(0)
        count += 1
        return m.group(0) + '@en'
    result = re.sub(
        r'(mao:otherName_en\s+"[^"]+")(?!\s*@)',
        replacer,
        text
    )
    return result, count


def fix_othername_zh_missing_tag(text):
    """Fix 6: mao:otherName_zh "..." with no language tag → add @zh-hk."""
    count = 0
    def replacer(m):
        nonlocal count
        count += 1
        return m.group(0) + '@zh-hk'
    result = re.sub(
        r'(mao:otherName_zh\s+"[^"]+")(?!\s*@)',
        replacer,
        text
    )
    return result, count


FIXES = [
    ("rdfs:label — missing @en (English values)",        fix_rdfs_label_missing_en),
    ("rdfs:label — missing @zh (Chinese values)",        fix_rdfs_label_chinese_no_tag),
    ("mao:name_zh — @zh → @zh-hk",                       fix_name_zh_bare_zh_to_zhhk),
    ("rdfs:comment — missing @zh (Chinese text)",        fix_rdfs_comment_chinese_no_tag),
    ("mao:name_en — missing @en",                        fix_name_en_missing_tag),
    ("mao:otherName_en — missing @en",                   fix_othername_en_missing_tag),
    ("mao:otherName_zh — missing @zh-hk",                fix_othername_zh_missing_tag),
]


# ─────────────────────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────────────────────

def process_file(path: Path, dry_run: bool):
    text = path.read_text(encoding='utf-8')
    original = text

    print(f"\n{'='*60}")
    print(f"File: {path.name}")
    print(f"{'='*60}")

    total = 0
    for label, fn in FIXES:
        text, count = fn(text)
        if count:
            print(f"  [{count:4d}]  {label}")
            total += count

    print(f"  ──────────────────────────────")
    print(f"  [{total:4d}]  TOTAL substitutions")

    if text == original:
        print("  No changes needed.")
        return

    if dry_run:
        print("  (dry run — file not written)")
        return

    out_path = path.with_stem(path.stem + '_fixed')
    out_path.write_text(text, encoding='utf-8')
    print(f"  Written: {out_path}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    dry_run = '--dry-run' in sys.argv

    if not args:
        print("Usage: python maon_fix.py file1.ttl [file2.ttl ...] [--dry-run]")
        sys.exit(1)

    for arg in args:
        p = Path(arg)
        if not p.exists():
            print(f"ERROR: file not found: {p}")
            sys.exit(1)
        process_file(p, dry_run)

    print()
    if not dry_run:
        print("Done. Review the _fixed files before replacing your originals.")
    else:
        print("Dry run complete. Run without --dry-run to write files.")


if __name__ == '__main__':
    main()
