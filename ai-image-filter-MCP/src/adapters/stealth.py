"""PNG 알파 LSB의 공개 스텔스 메타데이터를 제한된 크기로 읽는다."""

import io
import json
import zlib

from PIL import Image


MAX_PAYLOAD_BYTES = 1024 * 1024
SIGNATURE = b"stealth_pngcomp"
TOOLS = ("NovelAI", "ComfyUI", "AUTOMATIC1111")


def find_stealth(data: bytes) -> dict | None:
    """PNG 바이트에서 유효한 압축 JSON 객체를 찾으면 형식과 고정 도구명만 반환한다."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("PNG",)) as image:
            # 알파가 없는 이미지는 후보가 아니며, 팔레트 투명도만 필요한 경우 변환한다.
            if image.mode not in ("RGBA", "LA"):
                if "transparency" not in image.info:
                    return None
                image = image.convert("RGBA")
            width, height = image.size
            pixels = image.load()
            position = 0

            def read_bytes(count: int) -> bytes:
                """요청한 바이트만 열 우선 알파 비트에서 최상위 비트부터 조립한다."""
                nonlocal position
                if count * 8 > width * height - position:
                    raise ValueError("스텔스 길이 초과")
                output = bytearray(count)
                for index in range(count):
                    value = 0
                    for _ in range(8):
                        x, y = divmod(position, height)
                        value = (value << 1) | (pixels[x, y][-1] & 1)
                        position += 1
                    output[index] = value
                return bytes(output)

            if read_bytes(len(SIGNATURE)) != SIGNATURE:
                return None
            bit_count = int.from_bytes(read_bytes(4), "big")
            if not bit_count or bit_count % 8 or bit_count > MAX_PAYLOAD_BYTES * 8:
                return None
            compressed = read_bytes(bit_count // 8)

        # gzip 헤더·체크섬·종료를 확인하고, 이어 붙인 스트림이나 꼬리 데이터는 거절한다.
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        payload = decoder.decompress(compressed, MAX_PAYLOAD_BYTES + 1)
        if (len(payload) > MAX_PAYLOAD_BYTES or not decoder.eof
                or decoder.unconsumed_tail or decoder.unused_data):
            return None
        record = json.loads(payload.decode("utf-8"))
        if not isinstance(record, dict):
            return None
        # 이미지 문자열은 내보내지 않고 알려진 정확한 이름만 고정값으로 치환한다.
        software = record.get("Software")
        tool = next((name for name in TOOLS if software == name), None)
        return {"format": "stealth_pngcomp", "tool": tool}
    except (OSError, ValueError, SyntaxError, OverflowError, RuntimeError, zlib.error):
        return None
