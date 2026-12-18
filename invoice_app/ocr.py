"""Text from scanned (image-only) PDFs, using the OCR built into Windows.
No extra program to install: only the `winrt-*` Python packages in requirements.txt
and the Spanish OCR language that ships with Spanish Windows."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

import pypdfium2 as pdfium


async def _ocr_image(pil_image, lang="es-ES"):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, BitmapAlphaMode, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    img = pil_image.convert("RGBA")
    w, h = img.size
    writer = DataWriter()
    writer.write_bytes(img.tobytes("raw", "BGRA"))
    bmp = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8, w, h,
                                                 BitmapAlphaMode.PREMULTIPLIED)
    engine = OcrEngine.try_create_from_language(Language(lang)) or OcrEngine.try_create_from_user_profile_languages()
    result = await engine.recognize_async(bmp)
    # The engine reads column by column; rebuild visual rows from word positions
    # so a label and its value end up on the same line, like pdfplumber's text.
    words = []
    for line in result.lines:
        for wd in line.words:
            r = wd.bounding_rect
            words.append((r.y + r.height / 2, r.x, r.height, wd.text))
    words.sort()
    rows, cur, cur_y, cur_h = [], [], None, 0
    for y, x, hgt, txt in words:
        if cur and abs(y - cur_y) > max(cur_h, hgt) * 0.6:
            rows.append(cur)
            cur = []
        if not cur:
            cur_y, cur_h = y, hgt
        cur.append((x, txt))
    if cur:
        rows.append(cur)
    return "\n".join(" ".join(t for _, t in sorted(r)) for r in rows)


def pdf_ocr_region(path, box, scale=3.0, page_no=0) -> str:
    """OCR one area of a page; box = (left, top, right, bottom) as fractions of the page.
    A small area is read more reliably than a crowded full page."""
    pdf = pdfium.PdfDocument(str(path))
    try:
        img = pdf[page_no].render(scale=scale).to_pil()
    finally:
        pdf.close()
    w, h = img.size
    img = img.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))
    with ThreadPoolExecutor(1) as ex:
        return ex.submit(asyncio.run, _ocr_image(img)).result()


def pdf_ocr_text(path, scale=3.0) -> str:
    """OCR every page. Scale 3 (~216 dpi) keeps small print readable within
    the engine's maximum image size."""
    from winrt.windows.media.ocr import OcrEngine
    limit = OcrEngine.max_image_dimension
    pages = []
    pdf = pdfium.PdfDocument(str(path))
    try:
        for page in pdf:
            w, h = page.get_size()
            s = min(scale, limit / max(w, h))
            img = page.render(scale=s).to_pil()
            # Own thread: the caller may already run an event loop (Playwright's sync API does).
            with ThreadPoolExecutor(1) as ex:
                pages.append(ex.submit(asyncio.run, _ocr_image(img)).result())
    finally:
        pdf.close()
    return "\n".join(pages)
