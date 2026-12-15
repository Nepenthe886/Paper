#!/usr/bin/env python3
"""Minimal XWD -> PNG converter for headless RViz screenshots.

Usage: xwd2png.py in.xwd out.png [crop_x crop_y crop_w crop_h]

Parses the XWD v7 header (big-endian) directly and handles ZPixmap TrueColor
with 24/32 bits per pixel.  No ImageMagick needed.
"""
import struct
import sys

import numpy as np
from PIL import Image


def load_xwd(path):
    with open(path, 'rb') as stream:
        data = stream.read()
    if len(data) < 100:
        raise ValueError('file too short to be XWD')
    fields = struct.unpack('>25I', data[:100])
    (header_size, file_version, pixmap_format, pixmap_depth, width, height,
     xoffset, byte_order, bitmap_unit, bitmap_bit_order, bitmap_pad,
     bits_per_pixel, bytes_per_line, visual_class, red_mask, green_mask,
     blue_mask, bits_per_rgb, colormap_entries, ncolors, _win_w, _win_h,
     _win_x, _win_y, _bdr) = fields
    if file_version != 7:
        raise ValueError('unsupported XWD version %d' % file_version)
    if pixmap_format != 2:
        raise ValueError('only ZPixmap supported, got %d' % pixmap_format)
    if visual_class not in (4, 5):
        # 4 = TrueColor, 5 = DirectColor (Xvfb switches the root/window visual
        # to DirectColor while a GLX client such as RViz2 is connected).
        raise ValueError('only TrueColor/DirectColor supported, got %d' % visual_class)
    if bits_per_pixel not in (24, 32):
        raise ValueError('unsupported bpp %d' % bits_per_pixel)
    offset = header_size + ncolors * 12
    raw = data[offset:]

    def packed_rows():
        # Xvfb DirectColor XWD: rows are padded to bytes_per_line, but each
        # pixel is packed into 3 bytes (24 bpp), not 4.
        rows = np.frombuffer(raw[:height * bytes_per_line], dtype=np.uint8)
        rows = rows.reshape(height, bytes_per_line)[:, :width * 3]
        b = rows.reshape(height, width, 3).astype(np.uint32)
        if byte_order == 0:
            return b[:, :, 0] | (b[:, :, 1] << 8) | (b[:, :, 2] << 16)
        return (b[:, :, 0] << 16) | (b[:, :, 1] << 8) | b[:, :, 2]

    if bits_per_pixel == 24 and visual_class == 5 and bytes_per_line >= width * 3:
        pixels = packed_rows()
    elif bits_per_pixel == 24 and bytes_per_line == width * 3:
        # packed 3 bytes/pixel, no extra row padding
        b = np.frombuffer(raw[:height * bytes_per_line], dtype=np.uint8)
        b = b.reshape(height, width, 3).astype(np.uint32)
        if byte_order == 0:
            pixels = b[:, :, 0] | (b[:, :, 1] << 8) | (b[:, :, 2] << 16)
        else:
            pixels = (b[:, :, 0] << 16) | (b[:, :, 1] << 8) | b[:, :, 2]
    else:
        # 32 bpp, or 24 bpp stored in 32-bit cells (TrueColor root capture)
        if bytes_per_line % 4 != 0:
            raise ValueError('unsupported bytes_per_line %d' % bytes_per_line)
        dtype = '<u4' if byte_order == 0 else '>u4'
        n = bytes_per_line // 4
        pixels = np.frombuffer(raw[:height * bytes_per_line], dtype=dtype)
        pixels = pixels.reshape(height, n)[:, :width].astype(np.uint32)

    def channel(mask):
        if mask == 0:
            return np.zeros_like(pixels, dtype=np.uint8)
        shift = (mask & -mask).bit_length() - 1
        value = (pixels & mask) >> shift
        max_val = (mask >> shift)
        if max_val == 255:
            return value.astype(np.uint8)
        return ((value.astype(np.float64) * 255.0) / max_val).astype(np.uint8)

    rgb = np.stack([channel(red_mask), channel(green_mask), channel(blue_mask)], axis=-1)
    return Image.fromarray(rgb, 'RGB')


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    image = load_xwd(sys.argv[1])
    if len(sys.argv) >= 7:
        x, y, w, h = (int(v) for v in sys.argv[3:7])
        image = image.crop((x, y, x + w, y + h))
    image.save(sys.argv[2])
    print('saved %s (%dx%d)' % (sys.argv[2], image.width, image.height))


if __name__ == '__main__':
    main()
