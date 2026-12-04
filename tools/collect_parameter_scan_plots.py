#!/usr/bin/env python3
"""Collect original LFHCAL parameter-scan PDFs on BNL; no analysis rerun.

Python 3.8+, standard library only. Run with --help for options.
The archive contains source paths, file counts and missing-plot diagnostics.
Supplementary files may come from different production attempts: consult the
manifest before using them together for quantitative comparisons.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import tarfile

BASE = Path("/gpfs01/star/pwg/pnord/eic/2026TBdata")
SCRATCH = Path("/gpfs01/star/scratch/pnord")
RUNS = (298, 300, 302, 304, 306, 308, 310, 329, 331, 333,
        335, 337, 339, 341, 343, 345, 347, 349, 351, 353,
        355, 357, 359, 361, 363)
LAYER_FAMILIES = ("TOA", "Spectra_ADC", "TOT", "TOA_ADC",
                  "TOA_Sample", "TOA_ADC_Signal", "TOA_Sample_Signal",
                  "Waveform", "WaveformSignal")
PREFIXES = sorted(LAYER_FAMILIES + (
    "ToAvsADC_Asic", "Waveform_Asic", "TOAOverlay", "TileTOASpectra",
    "TOACorr", "TOAvsCellID", "TOAPsvsCellID", "SampleTOAvsCellID",
    "NonZeroTOAvsCellID", "NSample", "NonZero", "Waveform1D",
    "Waveform2D", "WaveformGrid",
), key=len, reverse=True)
RUN_RE = re.compile(r"Run_?(\d+)", re.I)
LAYER_RE = re.compile(r"_Layer_?(\d+)(?:_|$)", re.I)
SKIP = {"raw", "converted", ".git", "build", "__pycache__", "pedestal",
        "transfer", "mip", "refine1", "refine2", "refine3"}

def family(path):
    if path.suffix.lower() != ".pdf":
        return None
    name = path.stem.lower()
    for prefix in PREFIXES:
        p = prefix.lower()
        if name == p or name.startswith(p + "_"):
            return prefix
    # A few summary families have a suffix with no underscore.
    for prefix in ("TOACorr", "NSample", "NonZero", "Waveform1D", "Waveform2D"):
        if name.startswith(prefix.lower()):
            return prefix
    return None

def plot_context(path):
    return any("plot" in part.lower() or "waveform" in part.lower()
               for part in path.parts)

def collect(args):
    base, scratch = args.base, args.scratch
    primary = base / "analyzed/plots/waveform"
    candidates = {run: {} for run in RUNS}
    warnings = []

    def warn(message):
        warnings.append(str(message))
        print("WARNING:", message, flush=True)

    def examine(run, directory):
        try:
            if not directory.is_dir():
                return
            resolved = directory.resolve()
            if resolved in candidates[run]:
                return
            files = []
            for p in sorted(directory.rglob("*")):
                kind = family(p)
                if kind and p.is_file():
                    files.append((p, kind))
            if files:
                candidates[run][resolved] = (directory, files)
        except OSError as exc:
            warn("{}: {}".format(directory, exc))

    for run in RUNS:
        for name in ("Run{}".format(run), "Run_{}".format(run)):
            examine(run, primary / name)
    roots = list(dict.fromkeys([base] + list(args.root)
                 + sorted(scratch.glob("ari-rf-recovery-*"))
                 + sorted(scratch.glob("pr101-*"))))
    for root in roots:
        if not root.is_dir():
            warn("Search root not present: {}".format(root))
            continue
        print("Searching:", root, flush=True)
        for current, dirs, _ in os.walk(root, onerror=warn, followlinks=False):
            path = Path(current)
            if len(path.relative_to(root).parts) >= args.max_depth:
                dirs[:] = []
                continue
            for name in dirs[:]:
                if name.lower() in SKIP:
                    dirs.remove(name)
                    continue
                match = RUN_RE.fullmatch(name)
                if match and plot_context(path):
                    run = int(match.group(1))
                    if run in candidates:
                        examine(run, path / name)
                    dirs.remove(name)

    if not any(candidates.values()):
        raise SystemExit("No matching PDFs found. Check --base and --root.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = args.output or scratch / ("ParameterScan_TOA_Plots_" + stamp + ".tar.gz")
    output = output.expanduser().absolute()
    if output.exists():
        raise SystemExit("Refusing to overwrite {}".format(output))
    temporary = output.with_name(output.name + ".partial")
    if temporary.exists():
        raise SystemExit("Refusing to overwrite {}".format(temporary))

    manifest = {"created_utc": stamp, "search_roots": [str(p) for p in roots],
                "note": "Original PDFs; no reprocessing. Supplements may come "
                        "from different production attempts. Counts are file counts, "
                        "not validation of physics or calibration provenance.",
                "runs": {}, "warnings": warnings}
    total = 0
    try:
        with tarfile.open(temporary, "x:gz", compresslevel=3, dereference=True) as tar:
            for run in RUNS:
                options = list(candidates[run].values())
                # Prefer established production tree; otherwise coverage, then path.
                # This is not a certification of calibration or data quality.
                options.sort(key=lambda item: (
                    primary in item[0].parents,
                    len({k for _, k in item[1]}),
                    len(item[1]), str(item[0])), reverse=True)
                records, seen_names = [], set()
                layers = {key: set() for key in LAYER_FAMILIES}
                counts = Counter()
                for index, (directory, files) in enumerate(options):
                    label = "primary" if index == 0 else "supplement_{:02d}".format(index)
                    for path, kind in files:
                        key = path.name.lower()
                        if not args.all_sources and key in seen_names:
                            continue
                        try:
                            with path.open("rb") as f:
                                valid = f.read(5) == b"%PDF-"
                            if not valid:
                                warn("Skipping non-PDF or empty file: {}".format(path))
                                continue
                            name = "Run{}/{}/{}".format(run, label, path.relative_to(directory))
                            tar.add(path, arcname=name, recursive=False)
                        except OSError as exc:
                            # Do not publish an archive if a write/read fails mid-file.
                            raise RuntimeError("Could not archive {}".format(path)) from exc
                        seen_names.add(key)
                        counts[kind] += 1
                        match = LAYER_RE.search(path.stem)
                        if kind in layers and match:
                            layers[kind].add(int(match.group(1)))
                        records.append({"archive": name, "source": str(path),
                                        "family": kind})
                        total += 1
                missing = {key: sorted(set(range(8)) - values)
                           for key, values in layers.items() if len(values & set(range(8))) < 8}
                manifest["runs"][str(run)] = {
                    "candidate_directories": [str(d) for d, _ in options],
                    "counts": dict(counts), "missing_layers": missing,
                    "files": records,
                }
                print("Run {}: {} PDFs; missing layers: {}".format(
                    run, len(records), json.dumps(missing, sort_keys=True)), flush=True)
            if not total:
                raise RuntimeError("No valid PDFs were collected")
            payload = json.dumps(manifest, indent=2, sort_keys=True).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))

        # Check archive structure and manifest before publishing.
        with tarfile.open(temporary, "r:gz") as tar:
            members = tar.getmembers()
            if sum(m.name.lower().endswith(".pdf") for m in members) != total:
                raise RuntimeError("Archive file count mismatch")
            if len({m.name for m in members}) != len(members):
                raise RuntimeError("Archive contains duplicate member names")
            saved = json.load(tar.extractfile("manifest.json"))
            if set(saved["runs"]) != {str(r) for r in RUNS}:
                raise RuntimeError("Archive manifest run count mismatch")
        if output.exists():
            raise RuntimeError("Output appeared during collection; refusing overwrite")
        # Publish without replacing an existing file, even if created concurrently.
        os.link(temporary, output)
        temporary.unlink()
    except BaseException:
        if temporary.exists():
            temporary.unlink()
        raise
    print("\nArchive:", output)
    print("Original PDFs:", total)
    print("Size: {:.1f} MiB".format(output.stat().st_size / 2**20))
    print("Inspect manifest.json for missing layers and original source paths.")
    print("No analysis was rerun. Missing 1D histograms may require ROOT extraction.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--scratch", type=Path, default=SCRATCH)
    parser.add_argument("--root", type=Path, action="append", default=[],
                        help="Additional plot search root; may be repeated")
    parser.add_argument("--output", type=Path, help="New .tar.gz output path")
    parser.add_argument("--max-depth", type=int, default=12)
    parser.add_argument("--all-sources", action="store_true",
                        help="Retain duplicate basenames from all production attempts")
    collect(parser.parse_args())

if __name__ == "__main__":
    main()
