"""Bounded OCR through pinned native libraries; run only in image_text workers."""
import ctypes as C
import os

LIBRARY = "/runtime/lib/libtesseract.so.5"
LEPTONICA = "/runtime/lib/liblept.so.5"
LANGUAGE_DATA = "/runtime/tessdata"


def extract_image(data, content_type):
    if content_type not in {"image/png", "image/jpeg", "image/webp", "image/gif"} or len(data) > 32 * 1024 * 1024:
        raise ValueError("unsupported-image")
    os.environ["OMP_THREAD_LIMIT"] = "1"
    tess, lept = C.CDLL(LIBRARY), C.CDLL(LEPTONICA)
    def bind(lib, name, args, result):
        fn = getattr(lib, name); fn.argtypes = args; fn.restype = result
        return fn
    header = bind(lept, "pixReadHeaderMem", [C.c_void_p, C.c_size_t] + [C.POINTER(C.c_int)] * 6, C.c_int)
    image = C.create_string_buffer(data)
    fields = [C.c_int() for _ in range(6)]
    if header(image, len(data), *(C.byref(value) for value in fields)) != 0:
        raise ValueError("invalid-image")
    width, height = fields[1].value, fields[2].value  # format, width, height, depth, spp, colormap
    if not 0 < width <= 16000 or not 0 < height <= 16000 or width * height > 32_000_000:
        raise ValueError("image-pixel-limit")
    read = bind(lept, "pixReadMem", [C.c_void_p, C.c_size_t], C.c_void_p)
    destroy = bind(lept, "pixDestroy", [C.POINTER(C.c_void_p)], None)
    create = bind(tess, "TessBaseAPICreate", [], C.c_void_p)
    init = bind(tess, "TessBaseAPIInit3", [C.c_void_p, C.c_char_p, C.c_char_p], C.c_int)
    set_image = bind(tess, "TessBaseAPISetImage2", [C.c_void_p, C.c_void_p], None)
    recognize = bind(tess, "TessBaseAPIRecognize", [C.c_void_p, C.c_void_p], C.c_int)
    get_text = bind(tess, "TessBaseAPIGetUTF8Text", [C.c_void_p], C.c_void_p)
    confidence = bind(tess, "TessBaseAPIMeanTextConf", [C.c_void_p], C.c_int)
    delete_text = bind(tess, "TessDeleteText", [C.c_void_p], None)
    delete = bind(tess, "TessBaseAPIDelete", [C.c_void_p], None)
    pix = C.c_void_p(read(image, len(data)))
    if not pix.value: raise ValueError("invalid-image")
    api = create()
    try:
        if not api or init(api, LANGUAGE_DATA.encode(), b"eng") != 0:
            raise ValueError("image-ocr-unavailable")
        set_image(api, pix)
        if recognize(api, None) != 0: raise ValueError("image-ocr-failed")
        text_ptr = get_text(api)
        if not text_ptr: raise ValueError("image-ocr-failed")
        try:
            text = C.string_at(text_ptr)
            if len(text) > 2 * 1024 * 1024: raise ValueError("image-text-limit")
            text = text.decode("utf-8")
        finally:
            delete_text(text_ptr)
        return {"text": text, "language": "eng", "engine": "tesseract",
                "mean_confidence": confidence(api), "width": width, "height": height,
                "limitation": "ocr-accuracy-language-reading-order-unverified"}
    finally:
        if api: delete(api)
        destroy(C.byref(pix))
