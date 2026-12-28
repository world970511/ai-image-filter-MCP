"""워터마크 유무를 아는 정답 이미지를 만들고 탐지기를 채점한다.

사진마다 원본(워터마크 없음)과 공개 워터마크를 하나씩 심은 PNG를 만들어 labels.csv에
정답을 적는다. 채점할 때는 PNG를 메모리에서 변형해 탐지율과 오탐률을 함께 구한다.

    python -m scripts.watermark_truth build <사진 폴더> <정답 폴더>
    python -m scripts.watermark_truth evaluate <정답 폴더>
"""

import argparse
import csv
import hashlib
import io
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image

from src.adapters.public_watermark import PATTERNS, SCALE, find_public_watermarks

CLEAN = "none"
# 실제 도구가 심을 때 쓰는 자료형. SDXL과 FLUX는 실수 이미지에 심는다.
FLOAT_TOOLS = ("SDXL", "FLUX")
FIELDS = ("file", "photo", "watermark", "width", "height", "sha256")


def _mark(low: np.ndarray, pattern: np.ndarray) -> np.ndarray:
    """저주파 성분의 4×4 블록마다 비트 하나를 심은 복사본을 돌려준다."""
    rows, cols = low.shape[0] // 4, low.shape[1] // 4
    blocks = low[: rows * 4, : cols * 4].reshape(rows, 4, cols, 4).swapaxes(1, 2).reshape(-1, 16)
    blocks = blocks.copy()
    index = np.arange(len(blocks))
    # 첫 칸을 뺀 가장 큰 칸을, 간격의 1/4(비트 0) 또는 3/4(비트 1) 지점으로 옮긴다.
    place = np.abs(blocks[:, 1:]).argmax(axis=1) + 1
    value = blocks[index, place]
    bit = pattern[index % len(pattern)]
    moved = (np.abs(value) // SCALE + 0.25 + 0.5 * bit) * SCALE
    blocks[index, place] = np.where(value >= 0, moved, -moved)
    result = low.copy()
    result[: rows * 4, : cols * 4] = (
        blocks.reshape(rows, cols, 4, 4).swapaxes(1, 2).reshape(rows * 4, cols * 4)
    )
    return result


def _embed_chroma(chroma: np.ndarray, pattern: np.ndarray) -> np.ndarray:
    """U 채널의 Haar 저주파 성분에만 워터마크를 심는다. 크기는 4의 배수여야 한다."""
    low = (chroma[::2, ::2] + chroma[1::2, ::2] + chroma[::2, 1::2] + chroma[1::2, 1::2]) / 2
    # 저주파 성분의 변화량은 2×2 픽셀에 절반씩 똑같이 나뉜다.
    change = (_mark(low, pattern) - low) / 2
    # 원본 라이브러리는 되돌릴 때 가로·세로 성분을 서로 바꿔 넣는다. 그 결과 2×2 픽셀마다
    # 오른쪽 위와 왼쪽 아래 값이 뒤바뀌므로, 실제 도구의 이미지와 같아지도록 똑같이 한다.
    swapped = chroma.copy()
    swapped[::2, 1::2], swapped[1::2, ::2] = chroma[1::2, ::2], chroma[::2, 1::2]
    return swapped + np.repeat(np.repeat(change, 2, axis=0), 2, axis=1)


def embed(rgb: np.ndarray, name: str) -> np.ndarray:
    """uint8 RGB 이미지에 해당 도구와 같은 방식으로 워터마크를 심어 uint8로 돌려준다."""
    height, width = (side // 4 * 4 for side in rgb.shape[:2])
    pattern = PATTERNS[name]
    if name in FLOAT_TOOLS:
        # OpenCV의 실수 YUV 변환식을 그대로 쓴다.
        red, green, blue = np.moveaxis(rgb.astype(np.float64), 2, 0)
        luma = 0.299 * red + 0.587 * green + 0.114 * blue
        u, v = 0.492 * (blue - luma), 0.877 * (red - luma)
        # 라이브러리의 U에는 0.5가 더해져 있으므로 심을 때만 맞춘다.
        u[:height, :width] = _embed_chroma(u[:height, :width] + 0.5, pattern) - 0.5
        out = np.stack([luma + 1.14 * v, luma - 0.395 * u - 0.581 * v, luma + 2.032 * u], axis=2)
        return np.clip(np.round(out), 0, 255).astype(np.uint8)

    # 정수 이미지는 OpenCV의 14비트 고정소수점 변환을 따른다.
    red, green, blue = np.moveaxis(rgb.astype(np.int64), 2, 0)
    half = 1 << 13
    luma = (4899 * red + 9617 * green + 1868 * blue + half) >> 14
    u = np.clip(((blue - luma) * 8061 + (128 << 14) + half) >> 14, 0, 255)
    v = np.clip(((red - luma) * 14369 + (128 << 14) + half) >> 14, 0, 255)
    # 라이브러리는 결과를 uint8 배열에 넣으면서 소수점을 버린다.
    marked = _embed_chroma(u[:height, :width].astype(np.float64), pattern)
    u[:height, :width] = np.floor(marked + 1e-6).astype(np.int64) % 256
    u, v = u - 128, v - 128
    out = np.stack(
        [
            luma + ((18678 * v + half) >> 14),
            luma + ((-6472 * u - 9519 * v + half) >> 14),
            luma + ((33292 * u + half) >> 14),
        ],
        axis=2,
    )
    return np.clip(out, 0, 255).astype(np.uint8)


def _encode(image: Image.Image, kind: str, **options) -> bytes:
    """이미지를 지정한 형식의 바이트로 만든다."""
    buffer = io.BytesIO()
    image.save(buffer, kind, **options)
    return buffer.getvalue()


# 채점할 때 적용하는 변형. 디스크에 남기지 않는다.
TRANSFORMS: dict[str, Callable[[Image.Image], bytes]] = {
    "PNG 원본": lambda im: _encode(im, "PNG"),
    "JPEG 95 (4:4:4)": lambda im: _encode(im, "JPEG", quality=95, subsampling=0),
    "JPEG 95 (4:2:0)": lambda im: _encode(im, "JPEG", quality=95, subsampling=2),
    "JPEG 75 (4:2:0)": lambda im: _encode(im, "JPEG", quality=75, subsampling=2),
    "WebP 90": lambda im: _encode(im, "WEBP", quality=90),
    "75% 축소": lambda im: _encode(im.resize((im.width * 3 // 4, im.height * 3 // 4)), "PNG"),
    "가장자리 5px 자르기": lambda im: _encode(im.crop((5, 5, im.width, im.height)), "PNG"),
}


def build(photos: Path, output: Path) -> int:
    """사진마다 워터마크 없는 PNG와 심은 PNG를 만들고 정답표를 써서 이미지 수를 돌려준다."""
    files = sorted(
        path for path in photos.iterdir() if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    )
    # 기존 정답을 덮어쓰면 어떤 자료로 잰 결과인지 알 수 없게 되므로 새 폴더만 받는다.
    output.mkdir(parents=True)
    rows = []
    for number, path in enumerate(files, start=1):
        with Image.open(path) as image:
            rgb = np.asarray(image.convert("RGB"))
        if min(rgb.shape[:2]) < 256:
            continue
        for name in (CLEAN, *PATTERNS):
            pixels = rgb if name == CLEAN else embed(rgb, name)
            data = _encode(Image.fromarray(pixels), "PNG")
            file = f"{number:03}-{name.lower().replace(' ', '-')}.png"
            (output / file).write_bytes(data)
            rows.append((file, path.name, name, rgb.shape[1], rgb.shape[0],
                         hashlib.sha256(data).hexdigest()))
    with (output / "labels.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(FIELDS)
        writer.writerows(rows)
    return len(rows)


def evaluate(folder: Path) -> list[dict]:
    """변형별로 정답과 탐지 결과를 비교해 results.csv로 남기고 요약을 돌려준다."""
    with (folder / "labels.csv").open(encoding="utf-8-sig", newline="") as source:
        labels = list(csv.DictReader(source))
    summary = {name: {"transform": name, **{key: [0, 0] for key in (CLEAN, *PATTERNS)},
                      "wrong_name": 0, "clean_max": 0.0} for name in TRANSFORMS}
    for label in labels:
        with Image.open(folder / label["file"]) as opened:
            image = opened.convert("RGB")
        for name, transform in TRANSFORMS.items():
            found = find_public_watermarks(transform(image))
            row, truth = summary[name], label["watermark"]
            # 워터마크가 없는 이미지는 하나라도 찾으면 오탐이다.
            hit = bool(found["matches"]) if truth == CLEAN else truth in found["matches"]
            row[truth][0] += hit
            row[truth][1] += 1
            row["wrong_name"] += any(m != truth for m in found["matches"]) and truth != CLEAN
            if truth == CLEAN:
                best = max(item["correlation"] for item in found["scores"].values())
                row["clean_max"] = max(row["clean_max"], best)
    rows = [{key: f"{v[0]}/{v[1]}" if isinstance(v, list) else v for key, v in row.items()}
            for row in summary.values()]
    with (folder / "results.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main() -> None:
    """명령줄에서 정답 만들기와 채점을 실행한다."""
    parser = argparse.ArgumentParser(description="공개 워터마크 정답 데이터 생성과 채점")
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="사진 폴더로 정답 데이터를 만든다")
    make.add_argument("photos", type=Path)
    make.add_argument("output", type=Path)
    check = commands.add_parser("evaluate", help="정답 데이터로 탐지기를 채점한다")
    check.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        try:
            print(f"정답 이미지 {build(args.photos, args.output)}장을 만들었습니다.")
        except FileExistsError:
            parser.error("이미 있는 폴더에는 쓰지 않습니다. 새 폴더를 지정하세요.")
    else:
        for row in evaluate(args.folder):
            print(row)


if __name__ == "__main__":
    main()
