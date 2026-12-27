#!/usr/bin/env python3
"""Self-adapting smali patcher for ReadEra.

Changes ReadEra's default screen orientation preference (`pref_screen_orientation`)
from `unspecified` (follows system rotation lock) to `full_sensor` (rotates by
physical sensor in all orientations regardless of system rotation lock).

Because `ra/d4` (the 48-hour inactivity reset) resets orientation to the
preference's default enum value (`l2.d`), this single semantic patch makes
`FULL_SENSOR` the default both on fresh opens and after inactivity resets,
while still allowing the user to manually lock or toggle orientation in the UI.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path


REQUIRED_STRINGS = (
    "pref_screen_orientation",
    "full_sensor",
    "unspecified",
)


def extract_string_resource_ids(base_apk: Path) -> dict[str, str]:
    """Resolve obfuscated string resource IDs from resources.arsc via aapt."""
    proc = subprocess.run(
        ["aapt", "dump", "--values", "resources", str(base_apk)],
        capture_output=True,
        encoding="utf-8", errors="replace",
        check=True,
    )
    found: dict[str, str] = {}
    current_res_id: str | None = None
    res_re = re.compile(r"resource\s+(0x[0-9a-fA-F]{8})\s+[^:]+:string/")
    val_re = re.compile(r'\(string(?:8|16)\)\s+"([^"]*)"')

    for line in proc.stdout.splitlines():
        m_res = res_re.search(line)
        if m_res:
            current_res_id = m_res.group(1).lower()
            continue
        if current_res_id:
            m_val = val_re.search(line)
            if m_val:
                val = m_val.group(1)
                if val in REQUIRED_STRINGS and val not in found:
                    found[val] = current_res_id
                current_res_id = None

    missing = [s for s in REQUIRED_STRINGS if s not in found]
    if missing:
        raise RuntimeError(
            f"Could not resolve required string resource IDs in {base_apk}: {missing}"
        )
    return found


def find_orientation_enum(smali_root: Path) -> tuple[Path, str]:
    """Locate the ScreenOrientation enum class (e.g. Lsa/m;)."""
    for smali_file in sorted(smali_root.glob("smali*/**/*.smali")):
        text = smali_file.read_text(encoding="utf-8", errors="ignore")
        if (
            '"FULL_SENSOR"' in text
            and '"UNSPECIFIED"' in text
            and '"REVERSE_PORTRAIT"' in text
            and "const/16" in text
            and ", 0xa" in text
        ):
            m_cls = re.search(r"^\.class\s+.*?(L[^;\s]+;)", text, re.MULTILINE)
            if m_cls:
                return smali_file, m_cls.group(1)
    raise RuntimeError("Could not locate ReadEra screen orientation enum class")


def patch_orientation_default(
    smali_root: Path,
    res_ids: dict[str, str],
    enum_desc: str,
) -> tuple[Path, str]:
    """Patch pref_screen_orientation default from unspecified -> full_sensor.

    Returns (patched_file_path, status) where status is 'patched' or 'already_patched'.
    """
    key_id = res_ids["pref_screen_orientation"]
    unspec_id = res_ids["unspecified"]
    sensor_id = res_ids["full_sensor"]

    key_pattern = re.compile(rf"^\s*const\s+(v\d+),\s*{re.escape(key_id)}\s*$")
    unspec_pattern = re.compile(rf"^(\s*const\s+v\d+,\s*){re.escape(unspec_id)}(\s*)$")
    sensor_pattern = re.compile(rf"^\s*const\s+v\d+,\s*{re.escape(sensor_id)}\s*$")
    enum_pattern = re.compile(rf"const-class\s+v\d+,\s*{re.escape(enum_desc)}(?=\s|$)")

    candidates: list[tuple[Path, int, list[str]]] = []
    for smali_file in sorted(smali_root.glob("smali*/**/*.smali")):
        text = smali_file.read_text(encoding="utf-8", errors="ignore")
        if key_id not in text or enum_desc not in text:
            continue
        lines = text.splitlines(keepends=True)
        for idx, line in enumerate(lines):
            if key_pattern.match(line):
                window = "".join(lines[idx : min(idx + 16, len(lines))])
                if enum_pattern.search(window):
                    candidates.append((smali_file, idx, lines))

    if len(candidates) != 1:
        raise RuntimeError(
            f"Expected exactly 1 pref_screen_orientation definition site using {enum_desc}, "
            f"found {len(candidates)}: {[str(c[0]) for c in candidates]}"
        )

    target_file, start_idx, lines = candidates[0]
    window_end = min(start_idx + 14, len(lines))

    for i in range(start_idx + 1, window_end):
        m_unspec = unspec_pattern.match(lines[i])
        if m_unspec:
            lines[i] = f"{m_unspec.group(1)}{sensor_id}{m_unspec.group(2)}\n"
            target_file.write_text("".join(lines), encoding="utf-8")
            return target_file, "patched"
        if sensor_pattern.match(lines[i]):
            return target_file, "already_patched"

    snippet = "".join(lines[start_idx:window_end])
    raise RuntimeError(
        f"Found pref_screen_orientation in {target_file} at line {start_idx + 1}, "
        f"but could not find default constant {unspec_id} or {sensor_id}:\n{snippet}"
    )


def verify_orientation_wiring(smali_root: Path, enum_desc: str) -> dict[str, str]:
    """Sanity-check that ReadActivity / orientation controller wiring is intact."""
    info: dict[str, str] = {}
    for smali_file in sorted(smali_root.glob("smali*/**/*.smali")):
        text = smali_file.read_text(encoding="utf-8", errors="ignore")
        if "Landroid/app/Activity;->setRequestedOrientation(I)V" in text and enum_desc in text:
            info["controller"] = str(smali_file.relative_to(smali_root))
        if "const-wide/16" in text and ", 0x30" in text and enum_desc in text:
            info["inactivity_reset"] = str(smali_file.relative_to(smali_root))
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch ReadEra smali for default full_sensor rotation")
    parser.add_argument("--base-apk", type=Path, required=True, help="Path to original base.apk")
    parser.add_argument("--smali-dir", type=Path, required=True, help="Path to apktool-decoded directory")
    args = parser.parse_args()

    res_ids = extract_string_resource_ids(args.base_apk)
    print("[patch] Resolved string resource IDs:")
    for k, v in res_ids.items():
        print(f"        {k} = {v}")

    enum_file, enum_desc = find_orientation_enum(args.smali_dir)
    print(f"[patch] Found orientation enum: {enum_desc} ({enum_file.relative_to(args.smali_dir)})")

    patched_file, status = patch_orientation_default(args.smali_dir, res_ids, enum_desc)
    rel_patched = patched_file.relative_to(args.smali_dir)
    if status == "patched":
        print(
            f"[patch] Patched {rel_patched}: default pref_screen_orientation "
            f"{res_ids['unspecified']} (unspecified) -> {res_ids['full_sensor']} (full_sensor)"
        )
    else:
        print(
            f"[patch] {rel_patched} already uses {res_ids['full_sensor']} (full_sensor) as default"
        )

    wiring = verify_orientation_wiring(args.smali_dir, enum_desc)
    print(f"[patch] Orientation wiring verified: {wiring}")
    if "controller" not in wiring:
        raise RuntimeError("Sanity check failed: could not find setRequestedOrientation controller")

    return 0


if __name__ == "__main__":
    sys.exit(main())
