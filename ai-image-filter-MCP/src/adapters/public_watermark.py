"""공개된 고정 워터마크(Stable Diffusion v1, SDXL, FLUX)를 픽셀에서 찾는다.

invisible-watermark 0.2.0(MIT, ShieldMnt)의 dwtDct 읽기 방식을 NumPy로 옮겼다.
원본 라이브러리는 torch를 요구해 설치가 크므로 필요한 부분만 구현했다.
"""

import io

import numpy as np
from PIL import Image


def _bits(message: int) -> np.ndarray:
    """각 도구의 코드처럼 앞의 0을 뺀 2진수 자릿수를 비트 배열로 바꾼다."""
    return np.array([int(bit) for bit in bin(message)[2:]], dtype=np.uint8)


# 각 도구의 공식 코드가 심는 값
PATTERNS = {
    "Stable Diffusion v1": np.unpackbits(np.frombuffer(b"StableDiffusionV1", dtype=np.uint8)),
    "SDXL": _bits(0b101100111110110010010000011110111011000110011110),
    "FLUX": _bits(0b001010101111111010000111100111001111010100101110),
}
# 라이브러리 기본값: 이 간격으로 나눈 나머지가 절반을 넘으면 1이다.
SCALE = 36
# 비트별 평균과 정답의 상관계수 기준. 가장 짧은 46비트에서도 무작위로 넘을 확률이
# 한 번에 100만분의 1 미만이다. 시험 이미지에 맞춰 고른 값이 아니다.
MIN_CORRELATION = 0.65


def _chroma(rgb: np.ndarray, as_float: bool) -> np.ndarray:
    """OpenCV의 BGR→YUV 변환과 같은 U 채널을 만든다.

    SDXL과 FLUX는 실수 이미지에, SD v1은 정수 이미지에 심는다. 색차의 기준점이
    0.5와 128로 달라서, 심은 쪽과 같은 방식으로 읽지 않으면 비트가 뒤집힌다.
    """
    if as_float:
        red, green, blue = np.moveaxis(rgb.astype(np.float32), 2, 0)
        luma = 0.299 * red + 0.587 * green + 0.114 * blue
        return 0.492 * (blue - luma) + 0.5
    # 정수 변환은 OpenCV처럼 14비트 고정소수점으로 반올림한다.
    red, green, blue = np.moveaxis(rgb.astype(np.int32), 2, 0)
    luma = (4899 * red + 9617 * green + 1868 * blue + 8192) >> 14
    return np.clip(((blue - luma) * 8061 + (128 << 14) + 8192) >> 14, 0, 255).astype(np.float32)


def read_blocks(rgb: np.ndarray, as_float: bool, corrected: bool = False) -> np.ndarray:
    """8×8 픽셀 블록마다 읽은 비트(0 또는 1)를 왼쪽 위부터 순서대로 돌려준다."""
    height, width = (side // 8 * 8 for side in rgb.shape[:2])
    chroma = _chroma(rgb[:height, :width], as_float)
    # Haar 웨이블릿의 저주파 성분은 2×2 픽셀 합의 절반이다.
    low = (chroma[::2, ::2] + chroma[1::2, ::2] + chroma[::2, 1::2] + chroma[1::2, 1::2]) / 2
    if corrected:
        # 네 이웃을 하나씩 더해 큰 임시 배열을 동시에 만들지 않는다.
        neighbors = np.roll(low, 1, axis=0)
        neighbors += np.roll(low, -1, axis=0)
        neighbors += np.roll(low, 1, axis=1)
        neighbors += np.roll(low, -1, axis=1)
        low = low + 0.5 * (low - neighbors / 4)
    blocks = low.reshape(height // 8, 4, width // 8, 4).swapaxes(1, 2).reshape(-1, 16)
    # 첫 칸을 뺀 나머지에서 절댓값이 가장 큰 칸에 비트가 들어 있다.
    strongest = np.abs(blocks[:, 1:]).max(axis=1)
    return (strongest % SCALE > SCALE / 2).astype(np.uint8)


def compare(blocks: np.ndarray, pattern: np.ndarray) -> tuple[float, float]:
    """읽은 비트와 정답의 (상관계수, 비트 일치율)을 돌려준다."""
    # 비트는 블록 순서대로 되풀이해 심으므로 같은 자리의 블록끼리 평균한다.
    positions = np.arange(len(blocks)) % len(pattern)
    means = np.bincount(positions, blocks) / np.bincount(positions)
    match_rate = float(((means * 255 > 127) == pattern).mean())
    # 단색처럼 모든 자리가 같으면 상관관계를 정할 수 없으므로 근거가 없는 것으로 본다.
    if means.std() < 1e-9:
        return 0.0, match_rate
    return float(np.corrcoef(means, pattern)[0, 1]), match_rate


def find_public_watermarks(data: bytes, corrected: bool = False) -> dict:
    """256×256 이상 이미지의 공개 신호를 원본 또는 저주파 보정으로 읽어 점수를 돌려준다."""
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
        rgb = np.asarray(image.convert("RGB"))

    # 어떤 방식으로 심었는지 모르므로 두 방식으로 읽고 상관이 높은 쪽을 쓴다.
    readings = [read_blocks(rgb, as_float, corrected) for as_float in (False, True)]
    scores = {}
    matches = []
    for name, pattern in PATTERNS.items():
        correlation, match_rate = max(compare(blocks, pattern) for blocks in readings)
        scores[name] = {
            "correlation": round(correlation, 3),
            "bit_match_rate": round(match_rate, 3),
        }
        # 원본 판정은 기존 반올림 방식을 보존하고 보정 판정은 실제 점수를 쓴다.
        score = correlation if corrected else scores[name]["correlation"]
        if score >= MIN_CORRELATION:
            matches.append(name)
    return {"matches": matches, "scores": scores}
