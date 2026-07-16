#!/usr/bin/env python3
"""Make the reverse-engineered cannae_*.proto files protoc-compatible.

The .proto set was extracted for protobuf.js, which is lenient about the
C++ enum-value scoping rule that protoc enforces: an enum *value* name must
not collide with any sibling type or other enum value in the same scope.
A handful of combat-simulation enums in cannae_gamedata.proto break that
rule (None, Unit, Effect, Skill, SkillComp, Attack, Dead, ...).

Enum value *names* never appear on the wire (only field numbers and enum
*integers* do), so prefixing a colliding value with its enum name is a
zero-impact transform for serialization. This script drives protoc, reads
back the "X is already defined" diagnostics, prefixes exactly those enum
values, and repeats until protoc is happy.

Idempotent: re-running on already-fixed files is a no-op (prefixed names no
longer collide, so protoc reports nothing).
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROTO_DIR = ROOT / "proto"
PY = sys.executable

# Transitive closure of cannae_protocol.proto.
FILES = ["cannae_share.proto", "cannae_gamedata.proto", "cannae_protocol.proto"]

ALREADY_DEFINED = re.compile(r'"(\w+)" is already defined')
ENUM_OPEN = re.compile(r"^\s*enum\s+(\w+)\s*\{")
MSG_OPEN = re.compile(r"^\s*message\s+(\w+)\s*\{")
ONEOF_OPEN = re.compile(r"^\s*oneof\s+(\w+)\s*\{")
CLOSE = re.compile(r"^\s*\}")


def run_protoc():
    """Compile to a throwaway descriptor; return (ok, stderr)."""
    out = ROOT / "build" / "_probe.desc"
    out.parent.mkdir(exist_ok=True)
    proc = subprocess.run(
        [PY, "-m", "grpc_tools.protoc", f"-I{PROTO_DIR}",
         f"--descriptor_set_out={out}", "--include_imports",
         *FILES],
        cwd=ROOT, capture_output=True, text=True,
    )
    return proc.returncode == 0, proc.stderr


def rename_colliding(colliding: set[str]) -> int:
    """Prefix every enum-value occurrence of a colliding name with its enum
    name, across all files. Returns the number of substitutions made."""
    total = 0
    for fname in FILES:
        path = PROTO_DIR / fname
        lines = path.read_text(encoding="utf-8").splitlines(keepends=False)
        stack: list[tuple[str, str]] = []  # (kind, name)
        changed = False
        for i, line in enumerate(lines):
            m = ENUM_OPEN.match(line)
            if m:
                stack.append(("enum", m.group(1)))
                continue
            m = MSG_OPEN.match(line)
            if m:
                stack.append(("message", m.group(1)))
                continue
            m = ONEOF_OPEN.match(line)
            if m:
                stack.append(("oneof", m.group(1)))
                continue
            if CLOSE.match(line):
                if stack:
                    stack.pop()
                continue
            if stack and stack[-1][0] == "enum":
                vm = re.match(r"(\s*)(\w+)(\s*=\s*-?\d+\s*;.*)$", line)
                if vm and vm.group(2) in colliding:
                    enum_name = stack[-1][1]
                    new = f"{vm.group(1)}{enum_name}_{vm.group(2)}{vm.group(3)}"
                    lines[i] = new
                    changed = True
                    total += 1
        if changed:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return total


def main():
    for rnd in range(1, 12):
        ok, stderr = run_protoc()
        if ok:
            print(f"[fix_proto] protoc clean after {rnd - 1} fix round(s).")
            return 0
        names = set(ALREADY_DEFINED.findall(stderr))
        if not names:
            # Some other error we can't auto-fix (missing import, syntax).
            print("[fix_proto] protoc failed with non-collision errors:\n", stderr)
            return 1
        n = rename_colliding(names)
        print(f"[fix_proto] round {rnd}: renamed {n} enum value(s) for "
              f"collisions: {sorted(names)}")
        if n == 0:
            print("[fix_proto] no substitutions possible; unresolved:\n", stderr)
            return 1
    print("[fix_proto] gave up after too many rounds.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
