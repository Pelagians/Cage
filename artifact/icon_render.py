"""Publisher-only, in-memory decoding of desktop artwork."""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import math
import re
from xml.etree import ElementTree as ET

from artifact.executable_icon import ico_frames, pe_frames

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
        x, y, bw, bh = map(float, box.replace(",", " ").split())
        if not all(math.isfinite(v) for v in (x, y, bw, bh)) or min(bw, bh) <= 0:
            raise ValueError("invalid SVG viewBox")
    lengths = [root.get(k, "100%").strip() for k in ("width", "height")]
    width, height = (float(v[:-1] if v.endswith("%") else v.removesuffix("px")) for v in lengths)
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        raise ValueError("invalid SVG viewport")
    # Relative dimensions alone have no intrinsic size. Use the viewBox ratio.
    if any(v.endswith("%") for v in lengths):
        if not box:
            raise ValueError("relative SVG viewport requires a viewBox")
        width, height = bw, bh
    if box and width * bh != height * bw:
        # CairoSVG otherwise resolves child percentages against the letterbox.
        content = ET.Element("svg", width=str(bw), height=str(bh), overflow="visible")
        content.extend(root)
        root[:] = [content]
    outer = ET.Element("svg", xmlns=SVG, width="512", height="512", viewBox="0 0 512 512")
    # Fit the source viewport, leaving its own viewBox and alignment intact.
    edge = 512 * _padding(spec)
    side = str(512 - 2 * edge)
    fit = "slice" if spec.get("fit") == "cover" else "meet"
    crop = ET.SubElement(outer, "svg", x=str(edge), y=str(edge), width=side, height=side,
                         viewBox=f"0 0 {width} {height}", preserveAspectRatio=f"xMidYMid {fit}")
    # CairoSVG would otherwise inherit the outer slice for an implicit meet.
    root.attrib.setdefault("preserveAspectRatio", "xMidYMid meet")
    root.attrib.update(x="0", y="0", width=str(width), height=str(height))
    crop.append(root)
    return outer, (width, height)


def _padding(spec):
    return int(spec.get("padding", "0%")[:-1]) / 100


def _canvas(image, size, spec):
    from PIL import Image, ImageOps
    padding = min((size - 1) // 2, round(_padding(spec) * size))
    side = size - 2 * padding
    if image.size == (side, side):
        resized = image
    elif spec.get("fit") == "cover":
        resized = ImageOps.fit(image, (side, side), method=Image.Resampling.LANCZOS)
    else:
        scale = side / max(image.size)
        shape = tuple(max(1, round(dim * scale)) for dim in image.size)
        resized = image.resize(shape, Image.Resampling.LANCZOS)
    # Test the actual output at every size, before a background can hide an empty crop.
    if resized.getbbox() is None:
        raise ValueError(f"no visible artwork at {size}x{size} after fitting")
    bg = spec.get("background", "transparent")
    if resized.size == (size, size) and bg == "transparent":
        return resized
    canvas = Image.new("RGBA", (size, size), None if bg == "transparent" else bg)
    canvas.alpha_composite(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    return canvas


def render(data, spec):
    """Decode by content. Preserve hand-drawn ICO and PE frames at their native sizes."""
    from PIL import Image, ImageOps

    svg = None
    if data.startswith(b"MZ"):
        frames = pe_frames(data, spec.get("index", 0))
        fmt = "PE"
    elif "index" in spec:
        raise ValueError("icon index requires a Windows EXE or DLL")
    elif data.startswith(b"\0\0\1\0"):
        frames = ico_frames(data)
        fmt = "ICO"
    elif data[:256].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
        from cairosvg import svg2png
        from cairocffi import CairoError
        outer, dims = _vector(data, spec)
        svg = ET.tostring(outer, encoding="utf-8")
        fmt, dimensions, frames = "SVG", [dims], {}
        for size in (64, 128, 256, 512):
            try:
                png = svg2png(bytestring=svg, output_width=size, output_height=size)
            except (CairoError, ArithmeticError, TypeError, AttributeError) as exc:
                raise ValueError("invalid SVG geometry") from exc
            with Image.open(BytesIO(png), formats=["PNG"]) as frame:
                frames[size] = frame.convert("RGBA")
        # Geometry is already applied. Composite the same background behind both outputs.
        background = spec.get("background", "transparent")
        spec = {"background": background}
        if background != "transparent":
            outer.insert(0, ET.Element("rect", width="512", height="512", fill=background[:7],
                                       **{"fill-opacity": str(int(background[7:] or "ff", 16) / 255)}))
            svg = ET.tostring(outer, encoding="utf-8")
    else:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP", "BMP", "ICNS"]) as image:
            fmt = image.format
            if max(image.size) > 8192 or image.width * image.height > 16_777_216:
                raise ValueError("artwork exceeds the pixel limit")
            dimensions = [image.size]
            frames = {max(image.size): ImageOps.exif_transpose(image).convert("RGBA")}
    if fmt in ("PE", "ICO"):
        dimensions = [(s, s) for s in sorted(frames)]
    if not frames:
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
