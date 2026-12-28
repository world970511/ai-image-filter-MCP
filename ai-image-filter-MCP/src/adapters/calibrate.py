"""로컬 기준 이미지에서 반복되는 주파수 좌표만 JSON으로 내보낸다."""

import argparse
import json
from pathlib import Path
from typing import Iterable, BinaryIO

import numpy as np

from src.pipeline.loader import MAX_BYTES, inspect_image
from .detection_engine import SOURCES
from .spectrum import measure, peaks


def build(source: str, files: Iterable[BinaryIO]) -> dict:
    """같은 크기의 서로 다른 원본에서 일관된 피크를 최대 64개 선택한다."""
    if source not in SOURCES:
        raise ValueError("지원하지 않는 출처입니다.")
    size = None
    seen = set()
    votes = np.zeros((128, 65), dtype=int)
    for file in files:
        # 서버와 같은 크기 제한을 적용하고 원본·경로는 출력하지 않는다.
        with file:
            data = file.read(MAX_BYTES + 1)
        inspect_image(data)
        shape, spectra = measure(data)
        if size is not None and shape != size:
            raise ValueError("해상도별로 따로 등록하세요.")
        size = shape
        if spectra is None or len(spectra) < 4:
            raise ValueError("해상도 또는 질감이 부족한 기준 이미지입니다.")
        fingerprint = hash(spectra.tobytes())
        if fingerprint not in seen:
            seen.add(fingerprint)
            votes += peaks(spectra) > 0
    if len(seen) < 5:
        raise ValueError("서로 다른 원본이 5장 이상 필요합니다.")
    indices = np.flatnonzero(votes >= 0.8 * len(seen))
    if len(indices) < 4:
        raise ValueError("공통 신호가 부족해 기준 파일을 생성하지 않았습니다.")
    strongest = indices[np.argsort(votes.flat[indices])[-64:]]
    return {"version": 1, "source": source, "size": list(size), "bins": strongest.tolist()}


def main() -> None:
    """출처, 원본 폴더, 출력 폴더를 받아 새 기준만 작성한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("images", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        files = [p for p in sorted(args.images.iterdir()) if p.is_file()
                 and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
        record = build(args.source, (path.open("rb") for path in files))
        width, height = record["size"]
        args.output.mkdir(parents=True, exist_ok=True)
        path = args.output / f"{args.source}-{width}x{height}.json"
        with path.open("x", encoding="utf-8") as out:
            json.dump(record, out)
    except ValueError as error:
        parser.error(str(error))
    except OSError:
        parser.error("기준 파일을 읽거나 새로 만들 수 없습니다. 기존 파일은 덮어쓰지 않습니다.")


if __name__ == "__main__":
    main()
