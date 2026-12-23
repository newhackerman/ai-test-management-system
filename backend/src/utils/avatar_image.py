"""头像图片校验与重编码（B-09）。

此前头像上传只看客户端自报的 Content-Type，不验文件内容：伪造
类型即可把任意文件落盘到 static 目录。修复为三层：
1. 魔数嗅探：文件头必须与声明类型一致；
2. PIL 完整解码（load），截断/伪造文件在此失败；
3. 统一重编码为 PNG（限边长、剥元数据、动画只取首帧），
   落盘的永远是我们生成的图片字节，内嵌脚本/多义文件被消除。
像素上限防解压炸弹：声明尺寸超限在解码前拒绝。
"""

import io

from PIL import Image, ImageOps

# 解压炸弹上限：单边与总像素。头像最终缩到 512，源图给足余量。
MAX_AVATAR_DIMENSION = 8192
MAX_AVATAR_PIXELS = 16_777_216  # 4096 x 4096
AVATAR_OUTPUT_SIZE = 512
Image.MAX_IMAGE_PIXELS = MAX_AVATAR_PIXELS

_MAGIC = {
    "image/jpeg": (b"\xff\xd8\xff", "JPEG"),
    "image/png": (b"\x89PNG\r\n\x1a\n", "PNG"),
    "image/gif": (b"GIF8", "GIF"),  # GIF87a / GIF89a
    "image/webp": (None, "WEBP"),  # RIFF....WEBP，单独判
}


class AvatarImageError(ValueError):
    """头像内容不合法（调用方转 400，不泄露内部细节）。"""


def _sniff(content: bytes, content_type: str) -> str:
    spec = _MAGIC.get(content_type)
    if spec is None:
        raise AvatarImageError("unsupported type")
    magic, pil_format = spec
    if content_type == "image/webp":
        ok = len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    else:
        ok = content.startswith(magic)
    if not ok:
        raise AvatarImageError("magic mismatch")
    return pil_format


def validate_and_reencode_avatar(content: bytes, content_type: str) -> bytes:
    """校验并重编码头像，返回 PNG 字节；不合法抛 AvatarImageError。"""
    expected_format = _sniff(content, (content_type or "").lower())
    try:
        with Image.open(io.BytesIO(content)) as img:
            if img.format != expected_format:
                raise AvatarImageError("format mismatch")
            width, height = img.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_AVATAR_DIMENSION
                or height > MAX_AVATAR_DIMENSION
                or width * height > MAX_AVATAR_PIXELS
            ):
                raise AvatarImageError("dimensions too large")
            img.seek(0)  # 动画 GIF/WebP 只取首帧
            img.load()  # 完整解码，截断文件在此抛错
            frame = ImageOps.exif_transpose(img)
            frame.thumbnail(
                (AVATAR_OUTPUT_SIZE, AVATAR_OUTPUT_SIZE), Image.LANCZOS
            )
            if frame.mode in ("RGBA", "LA", "P"):
                frame = frame.convert("RGBA")
            else:
                frame = frame.convert("RGB")
            out = io.BytesIO()
            frame.save(out, format="PNG", optimize=True)
            return out.getvalue()
    except AvatarImageError:
        raise
    except Exception as exc:  # PIL 各类解码错误统一为业务 400
        raise AvatarImageError("decode failed") from exc
