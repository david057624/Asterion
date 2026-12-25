#!/usr/bin/env python3
"""Check actual pinned QEMU compile commands; configure summaries reorder flags."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex

SOURCES = ("hw/arm/t8015-idevice.c", "hw/arm/apple-aic.c", "hw/arm/xnu.c",
           "target/arm/helper.c", "tcg/tcg.c", "accel/tcg/cpu-exec.c")
OPT = re.compile(r"-O(?:[0-9sgz]|fast)?$")

def args(entry):
    return entry["arguments"] if "arguments" in entry else shlex.split(entry["command"])

def check(db, profile_root, opt, binary):
    rows = json.loads(db.read_text())
    findings = {}
    for name in SOURCES:
        chosen = [r for r in rows if str(r.get("file", "")).endswith("/" + name)
                  or r.get("file") == name]
        if not chosen:
            raise ValueError(f"Missing compile command for {name}")
        commands = []
        for row in chosen:
            tokens = args(row)
            options = [a for a in tokens if OPT.fullmatch(a)]
            if not options or options[-1] != "-O" + str(opt):
                raise ValueError(f"{name}: effective optimization not -O{opt}: {options}")
            if "-Werror=implicit-function-declaration" not in tokens:
                raise ValueError(f"{name}: missing prototype error enforcement")
            if "-g" not in tokens or "-g0" in tokens:
                raise ValueError(f"{name}: missing diagnostic symbols")
            norm = [a.replace(str(profile_root), "<PROFILE_ROOT>")
                    for a in tokens if not OPT.fullmatch(a)]
            commands.append({"optimization_flags_in_order": options,
                             "non_optimization_args": norm})
        findings[name] = sorted(commands, key=lambda item: json.dumps(item["non_optimization_args"]))
    return {"effective_optimization": opt, "binary_sha256":
            hashlib.file_digest(binary.open("rb"), "sha256").hexdigest() if hasattr(hashlib,"file_digest")
            else hashlib.sha256(binary.read_bytes()).hexdigest(),
            "commands": findings}

def compare(a, b):
    if (a["effective_optimization"], b["effective_optimization"]) != (0, 2):
        raise ValueError("Expected independently verified O0 and O2")
    if a["binary_sha256"] == b["binary_sha256"]:
        raise ValueError("O0 and O2 binaries unexpectedly identical")
    for name in SOURCES:
        x = [r["non_optimization_args"] for r in a["commands"][name]]
        y = [r["non_optimization_args"] for r in b["commands"][name]]
        if x != y:
            raise ValueError(f"Uncontrolled compiler argument difference for {name}")
    return {"same_non_optimization_flags_for_representative_sources": True,
            "sources": list(SOURCES), "O0": a["binary_sha256"], "O2": b["binary_sha256"]}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="mode",required=True)
    c=sub.add_parser("check")
    c.add_argument("db",type=Path); c.add_argument("profile_root",type=Path)
    c.add_argument("opt",type=int,choices=(0,2)); c.add_argument("binary",type=Path)
    c.add_argument("report",type=Path)
    x=sub.add_parser("compare")
    x.add_argument("O0",type=Path); x.add_argument("O2",type=Path); x.add_argument("report",type=Path)
    a=p.parse_args()
    if a.mode=="check":
        result=check(a.db,a.profile_root,a.opt,a.binary)
    else:
        result=compare(json.loads(a.O0.read_text()),json.loads(a.O2.read_text()))
    a.report.write_text(json.dumps(result,indent=2)+"\n")
    print(a.report)
if __name__=="__main__": main()
