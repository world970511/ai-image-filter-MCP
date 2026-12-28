"""원본 해상도의 여러 영역에서 반복 주파수와 부분적인 스펙트럼 손실을 찾는다."""

import io

import numpy as np
from PIL import Image

SIDE = 128
_WINDOW = np.outer(np.hanning(SIDE), np.hanning(SIDE))
_Y, _X = np.indices((SIDE, SIDE // 2 + 1))
_FY = np.minimum(_Y, SIDE - _Y)
# 축 방향 경계선, 저주파 내용 및 나이퀴스트 경계를 제외한다.
_BAND = (_FY >= 6) & (_X >= 6) & (np.hypot(_FY, _X) < 57)


def _neighbours(values: np.ndarray, distance: int) -> np.ndarray:
    """중심에서 일정 거리 떨어진 여덟 방향의 진폭을 쌓아 반환한다."""
    return np.stack([
        np.roll(values, (dy * distance, dx * distance), axis=(0, 1))
        for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy
    ])


def measure(data: bytes) -> tuple[tuple[int, int], np.ndarray | None]:
    """크기와 타일별 고주파 진폭을 반환한다. 작은 이미지는 분석을 생략한다."""
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
        width, height = image.size
        if min(image.size) < SIDE * 2:
            return image.size, None
        # 리사이즈로 신호가 바뀌지 않도록 최대 16개의 겹치지 않는 영역만 쓴다.
        spectra = []
        for y in np.linspace(0, height - SIDE, min(4, height // SIDE), dtype=int):
            for x in np.linspace(0, width - SIDE, min(4, width // SIDE), dtype=int):
                tile = image.crop((int(x), int(y), int(x + SIDE), int(y + SIDE)))
                rgb = np.asarray(tile.convert("RGB"), dtype=float)
                # 경계의 불연속을 줄인 뒤 채널별 잔차를 합쳐 색차 신호도 보존한다.
                residual = rgb[1:-1, 1:-1] - (
                    rgb[:-2, 1:-1] + rgb[2:, 1:-1] + rgb[1:-1, :-2] + rgb[1:-1, 2:]
                ) / 4
                if residual.std() < 0.12:
                    continue
                fft = np.fft.rfft2(residual * _WINDOW[1:-1, 1:-1, None],
                                   s=(SIDE, SIDE), axes=(0, 1))
                spectra.append(np.linalg.norm(fft, axis=2))
        return image.size, np.asarray(spectra)


def peaks(spectra: np.ndarray) -> np.ndarray:
    """인접 대역보다 강하고 여러 영역에서 재현되는 국소 극대점만 반환한다."""
    amplitude = np.median(spectra, axis=0)
    background = np.median(_neighbours(amplitude, 4), axis=0)
    ratio = amplitude / np.maximum(background, 1.0)
    repeated = (spectra > 2 * np.maximum(background, 1.0)).mean(axis=0) >= 0.75
    maxima = amplitude > _neighbours(amplitude, 1).max(axis=0)
    return np.where(_BAND & maxima & repeated & (ratio > 3), ratio, 0)


def removal(spectra: np.ndarray, profiles: dict[str, set[int]]) -> dict:
    """검출 실패 후 고립된 좁은 대역의 감쇠가 반복되는지 확인한다."""
    # 완만한 저역 통과나 단순 무신호 구간은 결손으로 세지 않는다.
    amplitude = np.median(spectra, axis=0)
    ring = _neighbours(amplitude, 5)
    baseline = np.median(ring, axis=0)
    trough = amplitude < _neighbours(amplitude, 1).min(axis=0)
    supported = (ring.min(axis=0) > baseline * 0.25) & (baseline > 5)
    repeated = (spectra < baseline * 0.32).mean(axis=0) >= 0.75
    mask = _BAND & trough & supported & repeated & (amplitude < baseline * 0.22)
    # 서로 가까운 여러 최솟값은 하나의 결손으로 취급한다.
    centers = []
    overlaps = dict.fromkeys(profiles, 0)
    for y, x in zip(*np.nonzero(mask)):
        if any((y - a)**2 + (x - b)**2 < 36 for a, b in centers):
            continue
        centers.append((y, x))
        for source, known in profiles.items():
            if any((y - i // 65)**2 + (x - i % 65)**2 <= 4 for i in known):
                overlaps[source] += 1
    # 서로 다른 출처에서 한 번씩 겹친 경우를 합산하지 않는다.
    hits = max(overlaps.values(), default=0)
    return {"status": "suspected" if hits >= 2 else
            "spectral_anomaly" if len(centers) >= 3 else "no_evidence",
            "notches": len(centers), "profile_overlaps": overlaps}
