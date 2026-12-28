#!/usr/bin/env python3
"""The Go modules built into krevon-away (Away from home, away/main.go) and
their licences, for THIRD_PARTY_NOTICES.md and away/THIRD_PARTY_LICENSES.txt.

    away/build.sh && python3 tools/away-licenses.py [away/bin/krevon-away]

Reads the module list out of the built program (`go version -m`: what is
really in it, not everything go.sum names), finds each module's licence file
in Go's module cache, names the licence by its text, writes every licence
text into away/THIRD_PARTY_LICENSES.txt (the notices these licences ask to be
kept with a copy of the program) and prints the table rows for
THIRD_PARTY_NOTICES.md. Run it again after changing a version in go.mod.
"""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cache_dir(module: str, version: str) -> str:
    cache = subprocess.check_output(["go", "env", "GOMODCACHE"], text=True).strip()
    # Capital letters in a module path are written "!x" in the cache.
    escaped = re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), module)
    return os.path.join(cache, f"{escaped}@{version}")


def licence_files(folder: str):
    if not os.path.isdir(folder):
        return []
    names = sorted(n for n in os.listdir(folder)
                   if re.match(r"(?i)^(licen[sc]e|copying|notice|patents)(\.|-|$)", n) or n.upper() in ("LICENSE", "COPYING"))
    return [os.path.join(folder, n) for n in names if os.path.isfile(os.path.join(folder, n))]


def name_of(text: str) -> str:
    t = " ".join(text.split())
    if "Apache License" in t and "Version 2.0" in t:
        return "Apache-2.0"
    if "Mozilla Public License" in t and "2.0" in t:
        return "MPL-2.0"
    if "Permission is hereby granted, free of charge" in t:
        return "MIT"
    if "Permission to use, copy, modify, and/or distribute this software" in t or "Permission to use, copy, modify, and distribute this software" in t:
        return "ISC"
    if "Redistribution and use in source and binary forms" in t:
        if "Neither the name" in t or "nor the names of" in t:
            return "BSD-3-Clause"
        return "BSD-2-Clause"
    if "The Unlicense" in t or "This is free and unencumbered software" in t:
        return "Unlicense"
    if "Creative Commons" in t and "CC0" in t:
        return "CC0-1.0"
    return "see its licence file"


def main() -> int:
    binary = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "away", "bin", "krevon-away")
    listing = subprocess.check_output(["go", "version", "-m", binary], text=True)
    mods = []
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "dep":
            mods.append((parts[1], parts[2]))
        elif len(parts) >= 4 and parts[0] == "=>":          # a replaced module: what was built
            mods[-1] = (parts[1], parts[2])
    mods.sort(key=lambda m: m[0].lower())
    out, rows, missing = [], [], []
    out.append("Licences of the Go modules built into krevon-away (Away from home).\n"
               "Made by tools/away-licenses.py from the built program; one module after another.\n")
    for module, version in mods:
        files = licence_files(cache_dir(module, version))
        main_text = ""
        for f in files:
            if re.match(r"(?i)^(licen[sc]e|copying)", os.path.basename(f)):
                main_text = open(f, encoding="utf-8", errors="replace").read()
                break
        if not files:
            missing.append(module)
        rows.append(f"| {module} | {version} | {name_of(main_text) if main_text else 'see its repository'} |")
        out.append("=" * 78 + f"\n{module} {version}\n" + "=" * 78 + "\n")
        for f in files:
            out.append(f"--- {os.path.basename(f)} ---\n" + open(f, encoding="utf-8", errors="replace").read().rstrip() + "\n")
    with open(os.path.join(HERE, "away", "THIRD_PARTY_LICENSES.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
    print("\n".join(rows))
    print(f"\n{len(mods)} modules; licence texts in away/THIRD_PARTY_LICENSES.txt", file=sys.stderr)
    if missing:
        print("NO LICENCE FILE FOUND FOR: " + ", ".join(missing), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
