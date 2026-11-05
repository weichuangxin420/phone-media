#!/usr/bin/env python3
"""把仓库根目录的应用图标转换成 Windows 安装包需要的 PNG 与 ICO。

用法：
    python3 make_icon.py <源 PNG> <输出 icon.png> <输出 installer.ico>

不修改源文件；输出目录会自动创建。依赖 Pillow。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageOps

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)


def main() -> int:
    if len(sys.argv) != 4:
        print("用法: make_icon.py <源 PNG> <输出 icon.png> <输出 installer.ico>", file=sys.stderr)
        return 2

    source_path = Path(sys.argv[1])
    png_path = Path(sys.argv[2])
    ico_path = Path(sys.argv[3])

    if not source_path.is_file():
        print(f"找不到应用图标: {source_path}", file=sys.stderr)
        return 1

    try:
        with Image.open(source_path) as source:
            image = source.convert("RGBA")
            # 保持原始比例，必要时补透明留白，避免把非正方形图标裁掉。
            fitted = ImageOps.contain(image, (512, 512), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
            canvas.alpha_composite(
                fitted,
                ((512 - fitted.width) // 2, (512 - fitted.height) // 2),
            )
    except Exception as error:  # noqa: BLE001 - CLI 需要把 Pillow 错误转成中文提示
        print(f"读取应用图标失败: {error}", file=sys.stderr)
        return 1

    png_path.parent.mkdir(parents=True, exist_ok=True)
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(png_path, format="PNG", optimize=True)
    canvas.save(ico_path, format="ICO", sizes=[(size, size) for size in ICON_SIZES])
    print(f"已生成: {png_path} (512x512)")
    print(f"已生成: {ico_path} ({', '.join(str(size) for size in ICON_SIZES)} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
