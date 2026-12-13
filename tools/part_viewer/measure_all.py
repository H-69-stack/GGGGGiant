"""批量规范化预处理与测量脚本（离线缓存到 part_viewer_out/_cache/）。

用法示例：
  python tools/part_viewer/measure_all.py H0A3Z2-DT 24TK_2052-2 24TK_1324-1 --algorithms A,B,C
  python tools/part_viewer/measure_all.py --force
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
SAMPLE_DIR = ROOT_DIR / "gnt管件"
DEFAULT_CACHE_DIR = ROOT_DIR / "part_viewer_out" / "_cache"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _json_default(obj):
    import numpy as np

    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, Path):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _resolve_parts(part_args: list[str], sample_dir: Path) -> list[Path]:
    if not part_args:
        return sorted(sample_dir.glob("*.stp")) + sorted(sample_dir.glob("*.step"))
    out: list[Path] = []
    for raw in part_args:
        p = Path(raw)
        if p.is_file():
            out.append(p.resolve())
            continue
        stem = raw[:-4] if raw.lower().endswith(".stp") else (raw[:-5] if raw.lower().endswith(".step") else raw)
        cand_stp = sample_dir / f"{stem}.stp"
        cand_step = sample_dir / f"{stem}.step"
        if cand_stp.is_file():
            out.append(cand_stp.resolve())
        elif cand_step.is_file():
            out.append(cand_step.resolve())
        else:
            raise FileNotFoundError(f"未找到管件 STEP 文件：{raw}（搜索目录：{sample_dir}）")
    return out


def ensure_canonical(stp_path: Path, cache_dir: Path, *, force: bool = False) -> tuple[Path, dict]:
    from core.pp.tube.canonical import canonicalize_step_file

    name = stp_path.stem
    canon_stp = cache_dir / f"{name}_canonical.stp"
    canon_meta_path = cache_dir / f"{name}_canonical_meta.json"
    if not force and canon_stp.is_file() and canon_meta_path.is_file():
        meta = json.loads(canon_meta_path.read_text(encoding="utf-8"))
        return canon_stp, meta

    t0 = time.time()
    print(f"[{name}] 执行规范坐标系预处理 -> {canon_stp.name} ...", flush=True)
    meta = canonicalize_step_file(str(stp_path), str(canon_stp))
    meta_out = dict(meta)
    meta_out["canonical_path"] = str(canon_stp)
    meta_out["created_temp"] = False
    meta_out["elapsed_seconds"] = round(time.time() - t0, 3)
    canon_meta_path.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
    print(
        f"[{name}] 预处理完成 ({meta_out['elapsed_seconds']:.1f}s) | "
        f"弦长={meta_out.get('chord_length_mm')} mm, 最大偏移={meta_out.get('max_lateral_mm')} mm",
        flush=True,
    )
    return canon_stp, meta_out


def measure_part_algorithm(
    stp_path: Path,
    canon_stp: Path,
    canon_meta: dict,
    alg: str,
    cache_dir: Path,
    *,
    force: bool = False,
    trim_large_straight: bool = True,
    use_gpu: bool | None = None,
    profile_reference: str = "shorter",
) -> Path:
    from core.pp.tube import analyze_tube

    name = stp_path.stem
    out_json = cache_dir / f"{name}_alg{alg}_measured.json"
    if not force and out_json.is_file():
        # 缓存必须与本次请求的基准型线一致，否则会静默复用另一种型线算出的结果。
        cached_mode = None
        if alg == "C":
            try:
                cached = json.loads(out_json.read_text(encoding="utf-8"))
                cached_mode = (cached.get("profile_lines") or {}).get("reference_mode")
            except Exception:  # noqa: BLE001
                cached_mode = None
            if cached_mode != profile_reference:
                print(
                    f"[{name}][算法 {alg}] 已有缓存基准型线={cached_mode}，与请求的 {profile_reference} 不一致，重新测量",
                    flush=True,
                )
            else:
                print(f"[{name}][算法 {alg}] 复用已有缓存 {out_json.name}", flush=True)
                return out_json
        else:
            print(f"[{name}][算法 {alg}] 复用已有缓存 {out_json.name}", flush=True)
            return out_json

    t0 = time.time()
    print(
        f"[{name}][算法 {alg}] 开始测量（preprocess_canonical=False, "
        f"trim_large_straight={trim_large_straight}, profile_reference={profile_reference}）...",
        flush=True,
    )
    result = analyze_tube(
        str(canon_stp),
        "stp",
        algorithm=alg,
        sparse_step_mm=25.0,
        preprocess_canonical=False,
        use_gpu=use_gpu,
        trim_large_straight=trim_large_straight,
        profile_reference=profile_reference,
    )
    if not isinstance(result, dict) or result.get("error"):
        raise RuntimeError(f"[{name}][算法 {alg}] 测量失败：{result.get('error') if isinstance(result, dict) else result}")

    result["canonical_preprocessing"] = dict(canon_meta)
    result["part_name"] = name
    result["source_file"] = stp_path.name
    result["measure_wall_seconds"] = round(time.time() - t0, 2)

    out_json.write_text(json.dumps(result, ensure_ascii=False, default=_json_default), encoding="utf-8")
    secs = result.get("sections_full") or []
    straight = (result.get("end_straight_segments") or {}).get("large_end") or {}
    plines = result.get("profile_lines") or {}
    extra = []
    if straight.get("trimmed"):
        extra.append(f"大径直管段={straight.get('length_mm')}mm")
    if alg == "C" and plines.get("reference_side"):
        extra.append(
            f"基准型线={plines.get('reference_mode')}/{plines.get('reference_side')}"
            f"({plines.get('reference_length_mm')}mm, 较短侧={plines.get('shorter_side')}"
            f"{plines.get('shorter_length_mm')}mm)"
        )
    extra_str = (" | " + ", ".join(extra)) if extra else ""
    print(
        f"[{name}][算法 {alg}] 完成 ({result['measure_wall_seconds']:.1f}s) | "
        f"全长={float(result.get('center_line_length') or 0):.2f}mm, 站数={len(secs)}{extra_str}",
        flush=True,
    )
    return out_json


def main() -> int:
    parser = argparse.ArgumentParser(description="批量测量管件并生成离线缓存")
    parser.add_argument("parts", nargs="*", help="管件名（如 H0A3Z2-DT 24TK_2052-2）；留空扫描 gnt管件/")
    parser.add_argument("--algorithms", default="A,B,C", help="逗号分隔的算法列表，默认 A,B,C")
    parser.add_argument("--station-mm", type=float, default=1.0, help="站距 (mm)，默认 1.0")
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR), help="缓存输出目录")
    parser.add_argument("--force", action="store_true", help="强制重新测量并覆盖已有缓存")
    parser.add_argument("--no-trim-straight", action="store_true", help="关闭大径端直管段自动识别切分")
    parser.add_argument("--no-gpu", action="store_true", help="禁用云端 GPU 插件，仅用本地 OCP")
    parser.add_argument(
        "--profile-reference",
        default="shorter",
        choices=("shorter", "upper", "lower"),
        help="算法 C 基准型线：shorter(默认，取较短) / upper(+Y 上型线) / lower(-Y 下型线)",
    )
    args = parser.parse_args()

    os.environ["GTAPP_STATION_MM"] = str(args.station_mm)
    algorithms = [a.strip().upper() for a in args.algorithms.split(",") if a.strip()]
    for alg in algorithms:
        if alg not in ("A", "B", "C"):
            raise ValueError(f"不支持的算法：{alg}（仅支持 A / B / C）")

    cache_dir = Path(args.cache_dir).resolve()
    cache_dir.mkdir(parents=True, exist_ok=True)
    stp_files = _resolve_parts(args.parts, SAMPLE_DIR)
    if not stp_files:
        print("未找到任何待测 STEP 文件", file=sys.stderr)
        return 1

    t_all = time.time()
    print(f"准备测量 {len(stp_files)} 个管件 × 算法 {algorithms}，站距={args.station_mm} mm，缓存目录：{cache_dir}", flush=True)
    failures: list[dict] = []
    for stp in stp_files:
        # 规范坐标系预处理是逐管件的公共前置步骤，失败则整个管件无从测量；
        # 但仍应继续处理其余管件，而不是让整批中止。
        try:
            canon_stp, canon_meta = ensure_canonical(stp, cache_dir, force=args.force)
        except Exception as exc:  # noqa: BLE001
            print(f"[{stp.stem}] 规范坐标系预处理失败，跳过该管件：{exc}", file=sys.stderr, flush=True)
            failures.append({"part": stp.stem, "algorithm": None, "stage": "canonical", "error": str(exc)})
            continue
        for alg in algorithms:
            try:
                measure_part_algorithm(
                    stp,
                    canon_stp,
                    canon_meta,
                    alg,
                    cache_dir,
                    force=args.force,
                    trim_large_straight=not args.no_trim_straight,
                    use_gpu=False if args.no_gpu else None,
                    profile_reference=args.profile_reference,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[{stp.stem}][算法 {alg}] 测量失败，已跳过：{exc}", file=sys.stderr, flush=True)
                failures.append({"part": stp.stem, "algorithm": alg, "stage": "measure", "error": str(exc)})
                continue

    report = cache_dir / "_measure_failures.json"
    if failures:
        report.write_text(json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"共 {len(failures)} 项失败，明细见 {report}", file=sys.stderr, flush=True)
    elif report.is_file():
        report.unlink()

    print(f"全部测量缓存完成，总耗时 {time.time() - t_all:.1f}s", flush=True)
    return 0 if not failures else 2


if __name__ == "__main__":
    raise SystemExit(main())
