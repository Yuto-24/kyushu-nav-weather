"""Locate hours and sustained winds in the same recognized JMA table column."""
from functools import lru_cache
from importlib import import_module
import unicodedata


def _http_errors():
    errors = []
    for module in ("httpx", "httpx2"):
        try:
            errors.append(import_module(module).HTTPError)
        except ModuleNotFoundError as exc:
            if exc.name != module:
                raise
    return tuple(errors)


@lru_cache(maxsize=1)
def analyzer():
    from yomitoku import DocumentAnalyzer
    try:
        detector = DocumentAnalyzer(device="cpu", visualize=False, configs={"ocr": {
            "text_detector": {"infer_onnx": True},
            "text_recognizer": {"model_name": "parseq-tiny-dynw-v5", "source_downscale": True},
        }})
    except (RuntimeError, OSError, ValueError, *_http_errors()) as exc:
        # Do not repeat all model initialization/network work for each image.
        return None, type(exc).__name__
    return detector, None


def _cell(tables, box):
    x0, y0, x1, y1 = box
    x, y = (x0 + x1) // 2, (y0 + y1) // 2
    matches = [(i, c) for i, table in enumerate(tables) for c in table.cells
               if c.box[0] <= x < c.box[2] and c.box[1] <= y < c.box[3]]
    if len(matches) != 1:
        raise ValueError("YomiToku did not find an unambiguous table cell")
    _, cell = matches[0]
    if cell.col_span != 1 or cell.row_span != 1 or not cell.contents:
        raise ValueError("YomiToku table cell was merged or empty")
    return matches[0]


def _value(cell):
    return "".join(unicodedata.normalize("NFKC", cell.contents).split())


def column_reader(tables):
    seen = set()
    def read_pair(hour_box, wind_box):
        ht, hour = _cell(tables, hour_box)
        wt, wind = _cell(tables, wind_box)
        key = (ht, hour.col)
        if ht != wt or hour.col != wind.col or hour.row >= wind.row or key in seen:
            raise ValueError("YomiToku hour and wind do not identify one unused column")
        seen.add(key)
        return _value(hour), _value(wind)
    return read_pair


def read_table(path):
    import cv2

    image = cv2.imread(str(path))
    if image is None:
        raise ValueError("YomiToku image could not be loaded")
    detector, error = analyzer()
    if detector is None:
        raise ValueError("YomiToku initialization failed: " + error)
    try:
        result, _, _ = detector(image)
    except (RuntimeError, OSError, ValueError) as exc:
        raise ValueError("YomiToku recognition failed: " + type(exc).__name__) from exc
    return column_reader(result.tables)
