"""정답 파일과 고정 합성 음성군으로 실제 보정 경로를 메모리에서 평가한다."""

import argparse
import csv
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from scripts.watermark_truth import CLEAN, TRANSFORMS
from src.adapters.detection_engine import detect_watermark
from src.adapters.public_watermark import PATTERNS


def _bucket() -> dict:
    """원본·보정 포함 판독의 분자와 분모를 담을 새 집계를 반환한다."""
    return {"samples": 0, "status": Counter(), "fallback_runs": 0,
            **{mode: {"true_hits": {tool: 0 for tool in PATTERNS},
                      "positives": {tool: 0 for tool in PATTERNS},
                      "clean_fp": 0, "clean_total": 0,
                      "wrong_tool": 0, "marked_total": 0}
               for mode in ("raw", "combined")}}


def _score(bucket: dict, data: bytes, truth: str) -> None:
    """실제 탐지 결과의 상태를 확인하고 원본과 보정 합집합을 정답에 대조한다."""
    result = detect_watermark(data)
    bucket["samples"] += 1
    bucket["status"][result.status] += 1
    if result.status != "ok":
        raise ValueError(f"평가 대상 판독 상태가 ok가 아닙니다: {result.status}")
    details = result.details
    if "public_watermark" not in details:
        raise ValueError("공개 워터마크 판독 결과가 없습니다.")
    raw = set(details["public_watermark"]["matches"])
    corrected = set(details.get("corrected_watermark", {}).get("matches", []))
    bucket["fallback_runs"] += "corrected_watermark" in details
    for mode, found in (("raw", raw), ("combined", raw | corrected)):
        count = bucket[mode]
        if truth == CLEAN:
            count["clean_total"] += 1
            count["clean_fp"] += bool(found)
        else:
            count["positives"][truth] += 1
            count["true_hits"][truth] += truth in found
            count["marked_total"] += 1
            count["wrong_tool"] += bool(found - {truth})


def _labels(folder: Path) -> list[dict]:
    """기존 정답표의 필수 필드와 SHA256을 검증한 행들을 반환한다."""
    with (folder / "labels.csv").open(encoding="utf-8-sig", newline="") as source:
        labels = list(csv.DictReader(source))
    if not labels:
        raise ValueError("정답표가 비어 있습니다.")
    seen = set()
    for row in labels:
        name = row["file"]
        if Path(name).name != name or name in seen:
            raise ValueError("정답 파일 이름이 중복되거나 경로를 포함합니다.")
        seen.add(name)
        if row["watermark"] not in (CLEAN, *PATTERNS):
            raise ValueError("지원하지 않는 정답 도구입니다.")
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError("정답 파일 SHA256 불일치")
    return labels


def _synthetic():
    """고정 시드로 네 부류 각 25장의 512×512 워터마크 없는 RGB 영상을 만든다."""
    rng = np.random.default_rng(20261228)
    y, x = np.mgrid[:512, :512]
    for kind in ("noise", "gradients", "periodic", "document"):
        for index in range(25):
            if kind == "noise":
                pixels = rng.integers(0, 256, (512, 512, 3), dtype=np.uint8)
            elif kind == "gradients":
                slopes = rng.uniform(-0.5, 0.5, (3, 2))
                pixels = np.stack([np.clip(128 + a * (x - 256) + b * (y - 256), 0, 255)
                                   for a, b in slopes], axis=2).astype(np.uint8)
            elif kind == "periodic":
                periods = rng.integers(5, 65, 3)
                pixels = np.stack([128 + 100 * np.sin(2 * np.pi * (x + y * (i % 3)) / p)
                                   for i, p in enumerate(periods)], axis=2).astype(np.uint8)
            else:
                image = Image.new("RGB", (512, 512), "white")
                draw = ImageDraw.Draw(image)
                # 문서의 글자·선·색상 블록을 함께 넣어 평탄한 사진 외 음성군도 확인한다.
                for line in range(22):
                    draw.text((20, 15 + line * 21), f"Document {index:02d} / row {line:02d}: ABC 12345", fill="black")
                for _ in range(10):
                    left, top = rng.integers(0, 450, 2).tolist()
                    color = tuple(rng.integers(0, 256, 3).tolist())
                    draw.rectangle((left, top, left + 40, top + 20), outline=color, width=2)
                yield kind, image
                continue
            yield kind, Image.fromarray(pixels)


def evaluate(folder: Path) -> dict:
    """정답 7변형과 합성 음성군 PNG·JPEG95를 채점하고 집계만 반환한다."""
    if os.environ.get("WATERMARK_PROFILE_DIR"):
        raise ValueError("재현 평가에서는 WATERMARK_PROFILE_DIR를 해제해야 합니다.")
    labels = _labels(folder)
    report = {"seed": 20261228, "labels": len(labels),
              "truth": {name: _bucket() for name in TRANSFORMS},
              "synthetic": {kind: {fmt: _bucket() for fmt in ("PNG 원본", "JPEG 95 (4:2:0)")}
                            for kind in ("noise", "gradients", "periodic", "document")}}
    # 원본 파일을 수정하지 않고 기존 변형 정의를 그대로 재사용한다.
    for label in labels:
        with Image.open(folder / label["file"]) as opened:
            image = opened.convert("RGB")
        if image.size != (int(label["width"]), int(label["height"])):
            raise ValueError("정답 이미지 크기 불일치")
        for name, transform in TRANSFORMS.items():
            _score(report["truth"][name], transform(image), label["watermark"])
    for kind, image in _synthetic():
        for name, bucket in report["synthetic"][kind].items():
            _score(bucket, TRANSFORMS[name](image), CLEAN)
    return report


def main() -> None:
    """폴더 인자를 받아 집계 JSON만 표준 출력하며 잘못된 정답은 실패 처리한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        report = evaluate(args.folder)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
