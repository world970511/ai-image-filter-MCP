"""화면에서 바로 시험해 볼 예시 이미지를 만든다.

직접 그린 그림에 파일 정보만 다르게 넣는다. 실제 AI가 만든 이미지가 아니며,
AI 생성 도구나 편집 도구가 남기는 기록의 모양을 흉내 낸 것이다.
"""

import io
from functools import lru_cache

from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

# Stable Diffusion WebUI가 남기는 형식의 생성 기록
_WEBUI_PARAMETERS = (
    "a quiet lake at sunset, layered hills, warm light\n"
    "Negative prompt: blurry, text, watermark\n"
    "Steps: 28, Sampler: DPM++ 2M, CFG scale: 7, Seed: 1234567890, "
    "Size: 960x640, Model: example-model"
)
# AI로 일부를 바꿨다고 선언하는 XMP(IPTC DigitalSourceType)
_XMP_EDITED = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" '
    'xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
    'Iptc4xmpExt:DigitalSourceType="http://cv.iptc.org/newscodes/digitalsourcetype/'
    'compositeWithTrainedAlgorithmicMedia"/>'
    "</rdf:RDF></x:xmpmeta>"
)

# 예시 이름별 색: (하늘 위, 하늘 아래, 해, 먼 언덕, 가까운 언덕)
SAMPLES = {
    "prompt": ("#27446b", "#f2a65a", "#ffe3a3", "#7a4f63", "#2b2a40"),
    "edited": ("#3f7fa6", "#d9ecec", "#fff6d8", "#6f9d9a", "#24504f"),
    "tool": ("#54407c", "#f0a7a0", "#ffe9d6", "#8b5a80", "#352449"),
    "plain": ("#7f97a3", "#e6e4da", "#ffffff", "#9aa59b", "#4c5a52"),
}


def _draw(colors: tuple[str, str, str, str, str]) -> Image.Image:
    """다섯 가지 색을 받아 언덕과 해가 있는 풍경을 그린다."""
    top, bottom, sun, far, near = colors
    width, height = 960, 640

    # 위아래 두 색을 부드럽게 섞어 하늘을 만든다.
    mask = Image.linear_gradient("L").resize((width, height))
    image = Image.composite(
        Image.new("RGB", (width, height), bottom), Image.new("RGB", (width, height), top), mask
    )

    # 해, 먼 언덕, 가까운 언덕 순서로 겹쳐 그린다.
    draw = ImageDraw.Draw(image)
    draw.ellipse((560, 170, 720, 330), fill=sun)
    draw.ellipse((-260, 360, 620, 1000), fill=far)
    draw.ellipse((420, 390, 1260, 1000), fill=far)
    draw.ellipse((-120, 480, 1200, 1200), fill=near)
    return image


@lru_cache(maxsize=len(SAMPLES))  # 같은 그림을 요청마다 다시 그리지 않는다
def make_sample(name: str) -> bytes:
    """SAMPLES에 있는 이름을 받아 해당 기록이 든 PNG 바이트를 돌려준다."""
    image = _draw(SAMPLES[name])
    info = PngInfo()
    exif = Image.Exif()

    # 이름에 맞는 기록만 넣는다. plain에는 아무것도 넣지 않는다.
    if name == "prompt":
        info.add_text("parameters", _WEBUI_PARAMETERS)
    elif name == "edited":
        info.add_itxt("XML:com.adobe.xmp", _XMP_EDITED)
    elif name == "tool":
        exif[0x0131] = "Adobe Photoshop 26.0 (Windows)"  # EXIF Software 필드

    buffer = io.BytesIO()
    image.save(buffer, "PNG", pnginfo=info, exif=exif)
    return buffer.getvalue()
