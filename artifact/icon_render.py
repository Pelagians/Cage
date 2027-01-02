"""Publisher-only, in-memory decoding of desktop artwork."""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET

from artifact.executable_icon import pe_frames

SIZES = {16, 22, 24, 32, 36, 48, 64, 72, 96, 128, 192, 256, 512}
SVG = "http://www.w3.org/2000/svg"


@dataclass
class Artwork:
    pngs: dict[int, bytes]
    format: str
    dimensions: list[tuple[int, int]]
    svg: bytes | None = None


def _vector(data, spec):
    """Rebuild a static subset. No stylesheets, scripts, embedded images or file references."""
    from defusedxml.ElementTree import fromstring

    if len(data) > 1024**2:
        raise ValueError("SVG exceeds 1 MiB")
    root = fromstring(data, forbid_dtd=True)
    if root.tag not in ("svg", f"{{{SVG}}}svg"):
        raise ValueError("expected an SVG root")
    tags = {"svg", "g", "title", "desc", "defs", "path", "rect", "polygon", "polyline", "circle",
            "line", "ellipse", "linearGradient", "radialGradient", "stop", "clipPath"}
    attributes = set(("id version viewBox width height x y x1 y1 x2 y2 r rx ry cx cy fx fy d points transform "
                      "fill fill-rule fill-opacity stroke stroke-width stroke-linejoin stroke-opacity "
                      "stroke-linecap stroke-miterlimit stroke-dasharray stroke-dashoffset opacity color "
                      "offset stop-color stop-opacity gradientUnits gradientTransform spreadMethod "
                      "clip-path clip-rule clipPathUnits preserveAspectRatio").split())
    for i, node in enumerate(root.iter()):
        node.tag = node.tag.removeprefix("{" + SVG + "}")
        if i >= 4096 or node.tag not in tags:
            raise ValueError(f"unsupported SVG element or node limit: {node.tag}")
        style = node.attrib.pop("style", "")
        for rule in style.split(";"):
            if rule.strip():
                key, value = rule.split(":", 1)
                node.set(key.strip(), value.strip())
        for key, value in node.attrib.items():
            local = re.fullmatch(r"url\(#[a-zA-Z_][-\w.]*\)", value)
            if (key not in attributes or any(c in value for c in "\\@;{}")
                    or (re.search(r"url|/\*|:", value, re.I) and not local)):
                raise ValueError(f"unsupported SVG attribute or external reference: {key}")
    box = root.get("viewBox")
    if box:
        x, y, width, height = map(float, box.replace(",", " ").split())
    else:
        width, height = (float(root.get(k, "").removesuffix("px")) for k in ("width", "height"))
        x = y = 0
    if not all(math.isfinite(v) for v in (x, y, width, height)) or min(width, height) <= 0:
        raise ValueError("invalid SVG viewport")
    outer = ET.Element("svg", xmlns=SVG, width="512", height="512", viewBox="0 0 512 512")
    background = spec.get("background", "transparent")
    if background != "transparent":
        ET.SubElement(outer, "rect", width="512", height="512", fill=background[:7],
                      **{"fill-opacity": str(int(background[7:] or "ff", 16) / 255)})
    # Crop in a square viewport, but keep the source viewport proportional.
    # Otherwise CairoSVG resolves percentages against the fitted square.
    edge = 512 * _padding(spec)
    side = 512 - 2 * edge
    crop = ET.SubElement(outer, "svg", x=str(edge), y=str(edge), width=str(side), height=str(side))
    scale = side / (min(width, height) if spec.get("fit") == "cover" else max(width, height))
    w, h = width * scale, height * scale
    root.attrib.update(x=str((side - w) / 2), y=str((side - h) / 2), width=str(w), height=str(h),
                       viewBox=f"{x} {y} {width} {height}", preserveAspectRatio="none")
    crop.append(root)
    return ET.tostring(outer, encoding="utf-8"), (width, height)


def _padding(spec):
    return int(spec.get("padding", "0%")[:-1]) / 100


def _canvas(image, size, spec):
    from PIL import Image, ImageOps
    padding = min((size - 1) // 2, round(_padding(spec) * size))
    side = size - 2 * padding
    if image.size == (side, side) and not padding and spec.get("background", "transparent") == "transparent":
        return image
    if spec.get("fit") == "cover":
        resized = ImageOps.fit(image, (side, side), method=Image.Resampling.LANCZOS)
    else:
        scale = side / max(image.size)
        shape = tuple(max(1, round(dim * scale)) for dim in image.size)
        resized = image.resize(shape, Image.Resampling.LANCZOS)
    bg = spec.get("background", "transparent")
    canvas = Image.new("RGBA", (size, size), None if bg == "transparent" else bg)
    canvas.alpha_composite(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    return canvas


def render(data, spec):
    """Decode by content. Preserve hand-drawn ICO and PE frames at their native sizes."""
    from PIL import Image, ImageOps

    svg = None
    if data[:2] == b"MZ":
        frames = pe_frames(data, spec.get("index", 0))
        fmt = "PE"
        dimensions = [(s, s) for s in sorted(frames)]
    elif "index" in spec:
        raise ValueError("icon index requires a Windows EXE or DLL")
    elif data[:256].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        from cairosvg import svg2png
        from cairocffi import CairoError
        svg, dims = _vector(data, spec)
        fmt, dimensions, frames = "SVG", [dims], {}
        for size in (64, 128, 256, 512):
            try:
                png = svg2png(bytestring=svg, output_width=size, output_height=size)
            except (CairoError, ArithmeticError, TypeError, AttributeError) as exc:
                raise ValueError("invalid SVG geometry") from exc
            with Image.open(BytesIO(png), formats=["PNG"]) as frame:
                frames[size] = frame.convert("RGBA")
        spec = {}  # Geometry was applied to the vector itself.
    else:
        with Image.open(BytesIO(data), formats=["ICO", "PNG", "JPEG", "WEBP", "BMP", "ICNS"]) as image:
            fmt = image.format
            if max(image.size) > 8192 or image.width * image.height > 16_777_216:
                raise ValueError("artwork exceeds the pixel limit")
            if fmt == "ICO":
                dimensions = sorted(image.info["sizes"])
                frames = {w: image.ico.getimage((w, h)).convert("RGBA") for w, h in dimensions if w == h}
            else:
                dimensions = [image.size]
                frames = {max(image.size): ImageOps.exif_transpose(image).convert("RGBA")}
    if not frames or not frames[max(frames)].getbbox():
        raise ValueError("no visible icon frames")
    pngs = {}
    sizes = {64, 128, 256} | (frames.keys() & SIZES)
    if max(frames) >= 512:
        sizes.add(512)
    for size in sorted(sizes):
        frame = _canvas(frames.get(size, frames[max(frames)]), size, spec)
        frame.info.clear()
        stream = BytesIO()
        frame.save(stream, "PNG")
        pngs[size] = stream.getvalue()
    return Artwork(pngs, fmt, dimensions, svg)
