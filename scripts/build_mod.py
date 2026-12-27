#!/usr/bin/env python3
"""End-to-end build, patch, zipalign, sign, and repack pipeline for ReadEra Mod.

Supports .apks, .xapk, and standalone .apk inputs from orig/.
Outputs `<AppName>-<versionName>.apks` (or `.apk` for standalone input).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    print(f"[cmd] {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=cwd, check=True, text=True)


def discover_input(orig_dir: Path) -> Path:
    candidates = sorted(
        p for p in orig_dir.iterdir()
        if p.is_file() and p.suffix.lower() in {".apks", ".xapk", ".apk"}
    )
    if not candidates:
        raise FileNotFoundError(f"No .apks/.xapk/.apk file found in {orig_dir}")
    if len(candidates) > 1:
        raise RuntimeError(
            f"Multiple input archives found in {orig_dir}: {[p.name for p in candidates]}. "
            "Keep only the target version in orig/ or pass --input."
        )
    return candidates[0]


def parse_apk_metadata(base_apk: Path) -> dict[str, str]:
    proc = subprocess.run(
        ["aapt", "dump", "badging", str(base_apk)],
        capture_output=True,
        encoding="utf-8", errors="replace",
        check=True,
    )
    out = proc.stdout
    m_pkg = re.search(
        r"package:\s+name='([^']+)'\s+versionCode='([^']+)'\s+versionName='([^']+)'",
        out,
    )
    if not m_pkg:
        raise RuntimeError(f"Failed to parse package metadata from {base_apk}")

    m_label = re.search(r"application-label:'([^']+)'", out)
    app_name = m_label.group(1) if m_label else "ReadEra"
    # Sanitize app name for filename safety while keeping readability
    safe_app_name = re.sub(r"[^\w.\-+]+", "_", app_name).strip("_") or "ReadEra"

    return {
        "package_name": m_pkg.group(1),
        "version_code": m_pkg.group(2),
        "version_name": m_pkg.group(3),
        "app_name": safe_app_name,
    }


def ensure_keystore(keystore_path: Path, ks_pass: str, key_alias: str) -> None:
    if keystore_path.exists():
        print(f"[sign] Using existing keystore: {keystore_path}")
        return
    keystore_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[sign] Generating new signing keystore at {keystore_path}")
    run([
        "keytool", "-genkeypair", "-v",
        "-keystore", str(keystore_path),
        "-storepass", ks_pass,
        "-keypass", ks_pass,
        "-alias", key_alias,
        "-keyalg", "RSA",
        "-keysize", "2048",
        "-validity", "10000",
        "-dname", "CN=ReadEra Mod, OU=Mod, O=Mod, L=Unknown, ST=Unknown, C=RU",
    ])


def align_and_sign_apk(
    src_apk: Path,
    dst_apk: Path,
    keystore_path: Path,
    ks_pass: str,
    key_alias: str,
) -> None:
    tmp_aligned = dst_apk.with_suffix(".aligned.apk")
    run(["zipalign", "-f", "-p", "4", str(src_apk), str(tmp_aligned)])
    run([
        "apksigner", "sign",
        "--ks", str(keystore_path),
        "--ks-pass", f"pass:{ks_pass}",
        "--ks-key-alias", key_alias,
        "--key-pass", f"pass:{ks_pass}",
        "--v1-signing-enabled", "true",
        "--v2-signing-enabled", "true",
        "--v3-signing-enabled", "true",
        "--out", str(dst_apk),
        str(tmp_aligned),
    ])
    tmp_aligned.unlink(missing_ok=True)
    run(["apksigner", "verify", str(dst_apk)])


def main() -> int:
    parser = argparse.ArgumentParser(description="Build patched ReadEra APKS/APK")
    parser.add_argument("--input", type=Path, help="Input .apks/.xapk/.apk (defaults to single file in orig/)")
    parser.add_argument("--orig-dir", type=Path, default=Path("orig"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--out-dir", type=Path, default=Path("out"))
    parser.add_argument("--keystore", type=Path, default=Path("work/mod.keystore"))
    parser.add_argument("--ks-pass", default=os.environ.get("MOD_KEYSTORE_PASS") or "readera_mod_pass")
    parser.add_argument("--key-alias", default=os.environ.get("MOD_KEY_ALIAS") or "readera_mod")
    parser.add_argument("--github-env", type=Path, help="Optional path to $GITHUB_ENV file")
    args = parser.parse_args()

    input_path = args.input or discover_input(args.orig_dir)
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    work_dir = args.work_dir
    unpack_dir = work_dir / "unpacked"
    smali_dir = work_dir / "smali"
    signed_dir = work_dir / "signed"
    for d in (unpack_dir, smali_dir, signed_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)
    args.out_dir.mkdir(parents=True, exist_ok=True)

    is_bundle = input_path.suffix.lower() in {".apks", ".xapk"}
    extra_files: list[Path] = []

    if is_bundle:
        with zipfile.ZipFile(input_path, "r") as zf:
            zf.extractall(unpack_dir)
        # Find base.apk (in .xapk it may be named org.readera.apk)
        apk_files = sorted(unpack_dir.rglob("*.apk"))
        if not apk_files:
            raise RuntimeError(f"No .apk files found inside {input_path}")
        base_candidates = [p for p in apk_files if p.name == "base.apk"]
        if base_candidates:
            base_apk = base_candidates[0]
        else:
            # Fallback for .xapk: largest non-split apk
            non_splits = [p for p in apk_files if not p.name.startswith("split_") and not p.name.startswith("config.")]
            base_apk = non_splits[0] if non_splits else apk_files[0]
        split_apks = [p for p in apk_files if p != base_apk]
        for meta_name in ("info.json", "icon.png"):
            meta_p = unpack_dir / meta_name
            if meta_p.exists():
                extra_files.append(meta_p)
    else:
        base_apk = unpack_dir / "base.apk"
        shutil.copy2(input_path, base_apk)
        split_apks = []

    meta = parse_apk_metadata(base_apk)
    print(f"[meta] {meta}")
    if meta["package_name"] != "org.readera":
        sys.exit(f"ERROR: в orig/ лежит {meta['package_name']} ({meta['app_name']}), а не org.readera (ReadEra)")

    # 1. Decode DEX only (-r keeps resources.arsc and AndroidManifest.xml untouched)
    run(["apktool", "d", "-r", "-f", str(base_apk), "-o", str(smali_dir)])

    # 2. Apply self-adapting smali patch
    patch_script = Path(__file__).resolve().parent / "patch_smali.py"
    run([sys.executable, str(patch_script), "--base-apk", str(base_apk), "--smali-dir", str(smali_dir)])

    # 3. Rebuild base.apk
    rebuilt_base = work_dir / "base_rebuilt.apk"
    run(["apktool", "b", str(smali_dir), "-o", str(rebuilt_base)])

    # 4. Align & sign base.apk and all splits with the same keystore
    ensure_keystore(args.keystore, args.ks_pass, args.key_alias)
    signed_base = signed_dir / base_apk.name
    align_and_sign_apk(rebuilt_base, signed_base, args.keystore, args.ks_pass, args.key_alias)

    signed_splits: list[Path] = []
    for sp in split_apks:
        signed_sp = signed_dir / sp.name
        align_and_sign_apk(sp, signed_sp, args.keystore, args.ks_pass, args.key_alias)
        signed_splits.append(signed_sp)

    # 5. Package output as `<AppName>-<versionName>.apks` (or `.apk`)
    base_out_name = f"{meta['app_name']}-{meta['version_name']}"
    if is_bundle:
        out_file = args.out_dir / f"{base_out_name}.apks"
        with zipfile.ZipFile(out_file, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for ef in extra_files:
                zf.write(ef, arcname=ef.name)
            zf.write(signed_base, arcname="base.apk")
            for sp in signed_splits:
                zf.write(sp, arcname=sp.name)
    else:
        out_file = args.out_dir / f"{base_out_name}.apk"
        shutil.copy2(signed_base, out_file)

    print(f"[done] Built {out_file} ({out_file.stat().st_size:,} bytes)")

    if args.github_env:
        with args.github_env.open("a", encoding="utf-8") as fh:
            fh.write(f"APP_NAME={meta['app_name']}\n")
            fh.write(f"APP_VERSION={meta['version_name']}\n")
            fh.write(f"VERSION_CODE={meta['version_code']}\n")
            fh.write(f"OUT_FILE={out_file}\n")
            fh.write(f"OUT_BASENAME={out_file.name}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
