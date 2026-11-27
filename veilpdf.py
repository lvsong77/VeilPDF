"""VeilPDF。

打开 PDF，在页面上拖拽框选区域。可以用马赛克、模糊、黑条或白条遮挡，再导出为新文件。
未遮挡的页面会原样复制。整页扫描图在遮挡后会整页重画。
文字页只遮住框内的内容，框外的文字仍保留；被框碰到的字会从正文里去掉。

运行：双击 run.bat，或执行 python veilpdf.py
也可以直接打开文件：python veilpdf.py 扫描件.pdf
"""

from __future__ import annotations

import ctypes
import io
import sys
import traceback
from pathlib import Path
from tkinter import (
    Canvas,
    Label,
    Menu,
    StringVar,
    TclError,
    Tk,
    Toplevel,
    filedialog,
    messagebox,
    simpledialog,
    ttk,
)

try:
    import pymupdf
except ImportError:
    sys.stderr.write("缺少 PyMuPDF。请先运行：python -m pip install -r requirements.txt\n")
    raise

try:
    from PIL import Image, ImageFilter, ImageTk
except ImportError:
    sys.stderr.write("缺少 Pillow。请先运行：python -m pip install -r requirements.txt\n")
    raise


MAX_DPI = 300
MAX_PIXELS = 18_000_000
MAX_DISPLAY_EDGE = 4500
JPEG_QUALITY = 92
MIN_REGION = 3
HANDLE_HIT = 8

UI_FONT = ("Microsoft YaHei UI", 10)
UI_FONT_SM = ("Microsoft YaHei UI", 9)
FIT_ICON = "\uE9A6"
FIT_ICON_FONT = ("Segoe MDL2 Assets", 12)

STYLE_MOSAIC = "mosaic"
STYLE_BLUR = "blur"
STYLE_BLACK = "black"
STYLE_WHITE = "white"
STYLE_LABELS = {
    STYLE_MOSAIC: "马赛克",
    STYLE_BLUR: "模糊",
    STYLE_BLACK: "黑条",
    STYLE_WHITE: "白条",
}
LABEL_TO_STYLE = {label: key for key, label in STYLE_LABELS.items()}
RENDER_FLOOR = 220
RENDER_CAP = 300
MENU_UNDO = 0
MENU_REDO = 1
MENU_DELETE = 3
MENU_UNIFY = 5
MENU_FIND = 7
MENU_COPY = 8
MENU_FULL = 10
MENU_CLEAR = 11
MENU_FIT = 13
SUB_UNIFY_PAGE = 0
SUB_UNIFY_ALL = 1
SUB_COPY_ONE = 0
SUB_COPY_ALL = 1
HANDLE_CURSORS = {
    "nw": "size_nw_se",
    "se": "size_nw_se",
    "ne": "size_ne_sw",
    "sw": "size_ne_sw",
    "n": "size_ns",
    "s": "size_ns",
    "e": "size_we",
    "w": "size_we",
}


class Region:
    """一处遮挡。坐标是当前渲染图上的像素，右下角不包含。"""

    __slots__ = ("x0", "y0", "x1", "y1", "block", "style")

    def __init__(self, x0: int, y0: int, x1: int, y1: int, block: int, style: str = STYLE_MOSAIC) -> None:
        self.x0 = x0
        self.y0 = y0
        self.x1 = x1
        self.y1 = y1
        self.block = block
        self.style = style

    def copy(self) -> Region:
        return Region(self.x0, self.y0, self.x1, self.y1, self.block, self.style)

    def take(self, other: Region) -> None:
        self.x0 = other.x0
        self.y0 = other.y0
        self.x1 = other.x1
        self.y1 = other.y1
        self.block = other.block
        self.style = other.style

    def scale(self, factor: float) -> None:
        self.x0 = int(round(self.x0 * factor))
        self.y0 = int(round(self.y0 * factor))
        self.x1 = int(round(self.x1 * factor))
        self.y1 = int(round(self.y1 * factor))
        self.block = max(2, int(round(self.block * factor)))

    def contains(self, x: float, y: float, slop: float = 0) -> bool:
        return self.x0 - slop <= x < self.x1 + slop and self.y0 - slop <= y < self.y1 + slop

    def geometry(self) -> tuple[int, int, int, int]:
        return self.x0, self.y0, self.x1, self.y1

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Region):
            return NotImplemented
        return (
            self.x0 == other.x0
            and self.y0 == other.y0
            and self.x1 == other.x1
            and self.y1 == other.y1
            and self.block == other.block
            and self.style == other.style
        )


def choose_dpi(page: pymupdf.Page) -> int:
    """文字页按固定清晰度重画；整页大图才沿用图片自己的分辨率。"""
    floor = RENDER_FLOOR
    cap = RENDER_CAP
    page_w = max(float(page.rect.width), 1.0)
    page_h = max(float(page.rect.height), 1.0)
    native = 0.0
    largest = 0
    for image in page.get_images(full=True) or []:
        width = int(image[2] or 0)
        height = int(image[3] or 0)
        if width * height > largest:
            largest = width * height
            native = max(width / page_w, height / page_h) * 72.0
    covers_page = largest >= page_w * page_h * 0.8
    dpi = min(native, cap) if covers_page and native > 0 else float(floor)
    dpi = min(dpi, float(cap))
    pixels = (page_w / 72.0 * dpi) * (page_h / 72.0 * dpi)
    if pixels > MAX_PIXELS and pixels > 0:
        dpi *= (MAX_PIXELS / pixels) ** 0.5
    return int(max(72, min(MAX_DPI, round(dpi))))


def render_page_image(page: pymupdf.Page, dpi: int) -> Image.Image:
    pixmap = page.get_pixmap(dpi=dpi, alpha=False, colorspace=pymupdf.csRGB)
    mode = "RGB" if pixmap.n >= 3 else "L"
    if pixmap.stride == pixmap.width * pixmap.n:
        image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
    else:
        image = Image.frombytes(
            mode,
            (pixmap.width, pixmap.height),
            pixmap.samples,
            "raw",
            mode,
            pixmap.stride,
            1,
        )
    if image.mode != "RGB":
        image = image.convert("RGB")
    return image


def _clipped_box(image: Image.Image, region: Region) -> tuple[int, int, int, int] | None:
    x0 = max(0, min(image.width, region.x0))
    y0 = max(0, min(image.height, region.y0))
    x1 = max(0, min(image.width, region.x1))
    y1 = max(0, min(image.height, region.y1))
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    return x0, y0, x1, y1


def apply_region(image: Image.Image, region: Region) -> None:
    """按样式改写区域内的像素。直接改传入的图片。"""
    box = _clipped_box(image, region)
    if box is None:
        return
    x0, y0, x1, y1 = box
    if region.style == STYLE_BLACK:
        image.paste((0, 0, 0), box)
        return
    if region.style == STYLE_WHITE:
        image.paste((255, 255, 255), box)
        return
    crop = image.crop(box)
    if region.style == STYLE_BLUR:
        radius = max(1.0, region.block / 2)
        image.paste(crop.filter(ImageFilter.GaussianBlur(radius)), (x0, y0))
        return
    block = max(2, int(region.block))
    reduced = crop.resize((max(1, crop.width // block), max(1, crop.height // block)), Image.Resampling.BOX)
    image.paste(reduced.resize(crop.size, Image.Resampling.NEAREST), (x0, y0))


def compose(image: Image.Image, regions: list[Region]) -> Image.Image:
    if not regions:
        return image
    painted = image.copy()
    for region in regions:
        apply_region(painted, region)
    return painted


def jpeg_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, subsampling=0)
    return buffer.getvalue()


def png_bytes(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def is_full_page_image(page: pymupdf.Page) -> bool:
    """整页几乎被一张图占满时，按扫描件整页重画。"""
    page_w = max(float(page.rect.width), 1.0)
    page_h = max(float(page.rect.height), 1.0)
    largest = 0
    for image in page.get_images(full=True) or []:
        width = int(image[2] or 0)
        height = int(image[3] or 0)
        largest = max(largest, width * height)
    return largest >= page_w * page_h * 0.8


def _pdf_rect(region: Region, dpi: int) -> pymupdf.Rect:
    scale = 72.0 / float(max(dpi, 1))
    x0, x1 = sorted((region.x0 * scale, region.x1 * scale))
    y0, y1 = sorted((region.y0 * scale, region.y1 * scale))
    return pymupdf.Rect(x0, y0, x1, y1)


def _region_from_pdf(rect: pymupdf.Rect, dpi: int, block: int, style: str, page_rect: pymupdf.Rect) -> Region | None:
    clipped = pymupdf.Rect(rect) & pymupdf.Rect(page_rect)
    if clipped.width < 1 or clipped.height < 1:
        return None
    scale = float(dpi) / 72.0
    x0 = int(round(clipped.x0 * scale))
    y0 = int(round(clipped.y0 * scale))
    x1 = int(round(clipped.x1 * scale))
    y1 = int(round(clipped.y1 * scale))
    if x1 - x0 < MIN_REGION or y1 - y0 < MIN_REGION:
        return None
    return Region(x0, y0, x1, y1, max(2, block), style)


def _iter_chars(page: pymupdf.Page):
    data = page.get_text("rawdict") or {}
    for block in data.get("blocks") or []:
        if block.get("type") != 0:
            continue
        for line in block.get("lines") or []:
            for span in line.get("spans") or []:
                for char in span.get("chars") or []:
                    text = char.get("c") or ""
                    box = pymupdf.Rect(char.get("bbox") or (0, 0, 0, 0))
                    if not text.strip() or box.is_empty or box.width < 0.2 or box.height < 0.2:
                        continue
                    yield text, box


def _subtract_rect(rect: pymupdf.Rect, mask: pymupdf.Rect) -> list[pymupdf.Rect]:
    overlap = rect & mask
    if overlap.is_empty or overlap.width < 0.2 or overlap.height < 0.2:
        return [rect]
    if mask.contains(rect):
        return []
    pieces = []
    if overlap.x0 > rect.x0 + 0.2:
        pieces.append(pymupdf.Rect(rect.x0, rect.y0, overlap.x0, rect.y1))
    if overlap.x1 < rect.x1 - 0.2:
        pieces.append(pymupdf.Rect(overlap.x1, rect.y0, rect.x1, rect.y1))
    if overlap.y0 > rect.y0 + 0.2:
        pieces.append(pymupdf.Rect(overlap.x0, rect.y0, overlap.x1, overlap.y0))
    if overlap.y1 < rect.y1 - 0.2:
        pieces.append(pymupdf.Rect(overlap.x0, overlap.y1, overlap.x1, rect.y1))
    return [piece for piece in pieces if piece.width > 0.3 and piece.height > 0.3]


def _outside_pieces(box: pymupdf.Rect, masks: list[pymupdf.Rect]) -> list[pymupdf.Rect]:
    pieces = [pymupdf.Rect(box)]
    for mask in masks:
        remaining = []
        for piece in pieces:
            remaining.extend(_subtract_rect(piece, mask))
        pieces = remaining
    return pieces


def _crop_pdf_rect(image: Image.Image, rect: pymupdf.Rect, dpi: int) -> Image.Image | None:
    scale = float(dpi) / 72.0
    x0 = max(0, min(image.width, int(round(rect.x0 * scale))))
    y0 = max(0, min(image.height, int(round(rect.y0 * scale))))
    x1 = max(0, min(image.width, int(round(rect.x1 * scale))))
    y1 = max(0, min(image.height, int(round(rect.y1 * scale))))
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    return image.crop((x0, y0, x1, y1))


def _outside_fragments(
    page: pymupdf.Page,
    rendered: Image.Image,
    masks: list[pymupdf.Rect],
    dpi: int,
) -> list[tuple[Image.Image, pymupdf.Rect]]:
    """框边切到的字：框外的笔画留成图片，字本身从正文里删除。"""
    fragments = []
    for _text, box in _iter_chars(page):
        if not any(box.intersects(mask) for mask in masks):
            continue
        if any(mask.contains(box) for mask in masks):
            continue
        for piece in _outside_pieces(box, masks):
            crop = _crop_pdf_rect(rendered, piece, dpi)
            if crop is not None:
                fragments.append((crop, piece))
    return fragments


def _find_rects(page: pymupdf.Page, query: str) -> list[pymupdf.Rect]:
    found = []
    for rect in page.search_for(query) or []:
        box = pymupdf.Rect(rect)
        box.x0 -= 0.6
        box.y0 -= 0.4
        box.x1 += 0.6
        box.y1 += 0.4
        found.append(box)
    return found


def _has_widgets(page: pymupdf.Page) -> bool:
    widgets = page.widgets()
    if not widgets:
        return False
    if isinstance(widgets, (list, tuple)):
        return bool(widgets)
    try:
        next(widgets)
    except StopIteration:
        return False
    return True


def _page_without_widgets(source: pymupdf.Document, index: int) -> tuple[pymupdf.Document, int]:
    """没有表单栏时用原页。有表单栏时复制这一页，并把栏收成普通文字。"""
    if not _has_widgets(source[index]):
        return source, index
    baked = pymupdf.open()
    try:
        baked.insert_pdf(source, from_page=index, to_page=index)
        baked.bake(annots=False, widgets=True)
    except Exception:
        baked.close()
        raise
    return baked, 0


def _flatten_masked_page(output: pymupdf.Document, page: pymupdf.Page, regions: list[Region], dpi: int) -> None:
    new_page = output.new_page(width=page.rect.width, height=page.rect.height)
    image = compose(render_page_image(page, dpi), regions)
    new_page.insert_image(new_page.rect, stream=jpeg_bytes(image), keep_proportion=False)


def _stamp_masked_page(
    output: pymupdf.Document,
    source: pymupdf.Document,
    index: int,
    regions: list[Region],
    dpi: int,
) -> None:
    """保留页面原文，只盖住框内，并把切到的字在框外的部分贴回去。"""
    output.insert_pdf(source, from_page=index, to_page=index)
    stamped = output[-1]
    source_page = source[index]
    rendered = render_page_image(source_page, dpi)
    masks: list[tuple[Region, pymupdf.Rect]] = []
    for region in regions:
        rect = _pdf_rect(region, dpi) & stamped.rect
        if rect.width < 0.4 or rect.height < 0.4:
            continue
        masks.append((region, rect))
    if not masks:
        return
    fragments = _outside_fragments(source_page, rendered, [rect for _region, rect in masks], dpi)
    for _region, rect in masks:
        stamped.add_redact_annot(rect, fill=(1, 1, 1))
    stamped.apply_redactions(images=2, graphics=1, text=0)
    for region, rect in masks:
        painted = rendered.copy()
        apply_region(painted, region)
        crop = _crop_pdf_rect(painted, rect, dpi)
        if crop is None:
            continue
        stamped.insert_image(rect, stream=jpeg_bytes(crop), keep_proportion=False)
    for image, rect in fragments:
        stamped.insert_image(rect, stream=png_bytes(image), keep_proportion=False)


def export_pdf(
    source: pymupdf.Document,
    dest: str,
    regions_by_page: dict[int, list[Region]],
    dpi_by_page: dict[int, int],
    on_progress=None,
) -> tuple[int, int]:
    """导出新 PDF。返回 (处理页数, 遮挡处数)。"""
    output = pymupdf.open()
    changed_pages = 0
    region_count = 0
    try:
        total = source.page_count
        for index in range(total):
            if on_progress is not None:
                on_progress(index, total)
            regions = regions_by_page.get(index) or []
            prepared, prep_index = _page_without_widgets(source, index)
            try:
                page = prepared[prep_index]
                if not regions:
                    output.insert_pdf(prepared, from_page=prep_index, to_page=prep_index)
                    if prepared is not source:
                        changed_pages += 1
                    continue
                dpi = dpi_by_page.get(index) or choose_dpi(page)
                if is_full_page_image(page):
                    _flatten_masked_page(output, page, regions, dpi)
                else:
                    _stamp_masked_page(output, prepared, prep_index, regions, dpi)
                changed_pages += 1
                region_count += len(regions)
            finally:
                if prepared is not source:
                    prepared.close()
        output.save(dest, garbage=4, deflate=True)
    finally:
        output.close()
    return changed_pages, region_count


class HoverTip:
    """鼠标停在控件上时，在它上方显示一行说明。"""

    def __init__(self, widget, text: str, delay_ms: int = 400) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.tip: Toplevel | None = None
        self._job: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._cancel, add="+")
        widget.bind("<ButtonPress>", self._cancel, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._job = self.widget.after(self.delay_ms, self._show)

    def _cancel(self, _event=None) -> None:
        if self._job is not None:
            self.widget.after_cancel(self._job)
            self._job = None
        self._hide()

    def _show(self) -> None:
        self._job = None
        if self.tip is not None or not self.widget.winfo_viewable():
            return
        tip = Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except TclError:
            pass
        label = Label(
            tip,
            text=self.text,
            bg="#ffffe1",
            fg="#1a1a1a",
            relief="solid",
            borderwidth=1,
            font=UI_FONT_SM,
            padx=6,
            pady=2,
        )
        label.pack()
        tip.update_idletasks()
        width = tip.winfo_reqwidth()
        height = tip.winfo_reqheight()
        x = self.widget.winfo_rootx() + (self.widget.winfo_width() - width) // 2
        y = self.widget.winfo_rooty() - height - 6
        if y < 0:
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        x = max(0, min(x, tip.winfo_screenwidth() - width))
        tip.geometry(f"+{x}+{y}")
        self.tip = tip

    def _hide(self) -> None:
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


def asset_path(name: str) -> Path:
    """源码运行时从项目目录取，打包后从解压目录取。"""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root / "assets" / name


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VeilPDF")
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _is_text_widget(widget: object) -> bool:
    return isinstance(widget, (ttk.Entry, ttk.Spinbox, ttk.Combobox))


class MosaicApp(Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("VeilPDF")
        self._icon_images: list[ImageTk.PhotoImage] = []
        self._apply_window_icon()
        self.geometry("1180x800")
        self.minsize(980, 620)
        self.option_add("*Font", UI_FONT)

        self.doc: pymupdf.Document | None = None
        self.path: Path | None = None
        self.folder = str(Path.home())
        self.page_index = 0
        self.regions: dict[int, list[Region]] = {}
        self.dpis: dict[int, int] = {}
        self.cache: dict[int, Image.Image] = {}
        self.history: list[tuple] = []
        self.redo_stack: list[tuple] = []
        self.busy = False

        self.fit_mode = True
        self.user_scale = 1.0
        self.scale = 0.0
        self.origin_x = 0
        self.origin_y = 0
        self.page_image_size = (0, 0)
        self.photo: ImageTk.PhotoImage | None = None
        self.composed_key: tuple | None = None
        self.composed_image: Image.Image | None = None
        self.drag_origin: tuple[float, float] | None = None
        self.press_xy: tuple[int, int] | None = None
        self.dragging = False
        self.drag_mode: str | None = None
        self.resize_handle: str | None = None
        self.edit_before: Region | None = None
        self.block_before: Region | None = None
        self.selected: int | None = None
        self.default_style = STYLE_MOSAIC
        self.saved_signature: tuple = ()
        self._syncing_controls = False
        self._canvas_size = (0, 0)

        self.page_var = StringVar(value="1")
        self.block_var = StringVar(value="24")
        self.style_var = StringVar(value=STYLE_LABELS[STYLE_MOSAIC])
        self.zoom_var = StringVar(value="100%")
        self.status_var = StringVar(value="打开一个 PDF，在页面上拖拽即可遮挡")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<Control-o>", self._open_shortcut)
        self.bind_all("<Control-O>", self._open_shortcut)
        self.bind_all("<Control-s>", self._export_shortcut)
        self.bind_all("<Control-S>", self._export_shortcut)
        self.bind_all("<Control-z>", self._undo_shortcut)
        self.bind_all("<Control-Z>", self._undo_shortcut)
        self.bind_all("<Control-y>", self._redo_shortcut)
        self.bind_all("<Control-Y>", self._redo_shortcut)
        self.bind_all("<Control-0>", lambda _event: self.fit_window())
        self.bind_all("<Control-equal>", lambda _event: self.zoom_step(1.25))
        self.bind_all("<Control-minus>", lambda _event: self.zoom_step(1 / 1.25))
        self.bind_all("<Control-plus>", lambda _event: self.zoom_step(1.25))
        self.bind_all("<Left>", self._prev_key)
        self.bind_all("<Right>", self._next_key)
        self.bind_all("<Prior>", self._prev_key)
        self.bind_all("<Next>", self._next_key)
        self.bind_all("<Escape>", self._cancel_drag)
        self.bind_all("<Delete>", self._delete_key)
        self.bind_all("<BackSpace>", self._delete_key)
        self.after(60, self.redraw)
        self.after_idle(self._apply_window_icon)

    def _apply_window_icon(self) -> None:
        ico = asset_path("icon.ico")
        if sys.platform == "win32" and ico.is_file():
            path = ico.as_posix()
            try:
                self.iconbitmap(default=path)
                self.iconbitmap(path)
            except TclError:
                pass
            return
        png = asset_path("icon.png")
        if not png.is_file():
            return
        try:
            image = Image.open(png)
            self._icon_images = [
                ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))
                for size in (16, 32, 48, 256)
            ]
            self.iconphoto(True, *self._icon_images)
        except (TclError, OSError):
            self._icon_images = []

    def _build(self) -> None:
        self._build_menu()

        bar = ttk.Frame(self, padding=(10, 8, 10, 2))
        bar.pack(side="top", fill="x")

        self.open_btn = ttk.Button(bar, text="打开 PDF", command=self.open_pdf)
        self.open_btn.pack(side="left")
        self.export_btn = ttk.Button(bar, text="导出", command=self.export_pdf)
        self.export_btn.pack(side="left", padx=(6, 0))

        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10, pady=2)

        self.prev_btn = ttk.Button(bar, text="上一页", command=lambda: self.change_page(-1), width=8)
        self.prev_btn.pack(side="left")
        self.page_entry = ttk.Entry(bar, textvariable=self.page_var, width=5, justify="center")
        self.page_entry.pack(side="left", padx=6)
        self.page_entry.bind("<Return>", self._commit_page)
        self.page_entry.bind("<FocusOut>", self._commit_page)
        self.total_label = ttk.Label(bar, text="/ 0")
        self.total_label.pack(side="left")
        self.next_btn = ttk.Button(bar, text="下一页", command=lambda: self.change_page(1), width=8)
        self.next_btn.pack(side="left", padx=(6, 0))

        tools = ttk.Frame(self, padding=(10, 4, 10, 8))
        tools.pack(side="top", fill="x")

        ttk.Label(tools, text="样式").pack(side="left")
        self.style_box = ttk.Combobox(
            tools,
            textvariable=self.style_var,
            values=tuple(STYLE_LABELS.values()),
            width=6,
            state="readonly",
        )
        self.style_box.pack(side="left", padx=(6, 8))
        self.style_box.bind("<<ComboboxSelected>>", self._on_style)

        self.strength_caption = ttk.Label(tools, text="块大小", width=6)
        self.strength_caption.pack(side="left")
        self.block_label = ttk.Label(tools, text="24 px", width=7)
        self.block_scale = ttk.Scale(
            tools,
            from_=4,
            to=160,
            orient="horizontal",
            length=140,
            command=self._on_block_scale,
        )
        self.block_scale.set(24)
        self.block_scale.pack(side="left", padx=(6, 4))
        self.block_label.pack(side="left")

        ttk.Separator(tools, orient="vertical").pack(side="left", fill="y", padx=10, pady=2)

        self.undo_btn = ttk.Button(tools, text="撤销", command=self.undo)
        self.undo_btn.pack(side="left")
        self.redo_btn = ttk.Button(tools, text="重做", command=self.redo)
        self.redo_btn.pack(side="left", padx=(6, 0))

        status = ttk.Frame(self, padding=(10, 3, 8, 3))
        status.pack(side="bottom", fill="x")
        zoom_box = ttk.Frame(status)
        zoom_box.pack(side="right")
        fit_style = ttk.Style(self)
        fit_style.configure("Fit.TButton", font=FIT_ICON_FONT)
        self.fit_btn = ttk.Button(
            zoom_box,
            text=FIT_ICON,
            width=3,
            command=self.fit_window,
            style="Fit.TButton",
        )
        self.fit_btn.pack(side="right")
        HoverTip(self.fit_btn, "适应窗口")
        self.zoom_in_btn = ttk.Button(zoom_box, text="＋", width=3, command=lambda: self.zoom_step(1.25))
        self.zoom_in_btn.pack(side="right", padx=(6, 6))
        ttk.Label(zoom_box, textvariable=self.zoom_var, width=6, anchor="center").pack(side="right")
        self.zoom_out_btn = ttk.Button(zoom_box, text="－", width=3, command=lambda: self.zoom_step(1 / 1.25))
        self.zoom_out_btn.pack(side="right", padx=(0, 6))
        ttk.Label(status, textvariable=self.status_var, font=UI_FONT_SM).pack(side="left")

        viewport = ttk.Frame(self)
        viewport.pack(side="top", fill="both", expand=True)
        self.canvas = Canvas(viewport, bg="#e4e4e7", highlightthickness=0, cursor="arrow")
        self.hbar = ttk.Scrollbar(viewport, orient="horizontal", command=self.canvas.xview)
        self.vbar = ttk.Scrollbar(viewport, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=self.hbar.set, yscrollcommand=self.vbar.set)
        self.hbar.pack(side="bottom", fill="x")
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonPress-3>", self._on_right_click)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._on_shift_wheel)
        self.canvas.bind("<ButtonPress-2>", self._pan_start)
        self.canvas.bind("<B2-Motion>", self._pan_move)
        self.canvas.bind("<Motion>", self._on_motion)
        self.block_scale.bind("<ButtonPress-1>", self._on_scale_press)
        self.block_scale.bind("<ButtonRelease-1>", self._snap_block)

        self._sync_buttons()

    def _build_menu(self) -> None:
        menu = Menu(self)
        file_menu = Menu(menu, tearoff=0)
        file_menu.add_command(label="打开…", command=self.open_pdf, accelerator="Ctrl+O")
        file_menu.add_command(label="导出…", command=self.export_pdf, accelerator="Ctrl+S")
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self.on_close)
        menu.add_cascade(label="文件", menu=file_menu)

        edit_menu = Menu(menu, tearoff=0, postcommand=self._sync_edit_menu)
        edit_menu.add_command(label="撤销", command=self.undo, accelerator="Ctrl+Z")
        edit_menu.add_command(label="重做", command=self.redo, accelerator="Ctrl+Y")
        edit_menu.add_separator()
        edit_menu.add_command(label="删除选中", command=self.delete_selected, accelerator="右键 / Delete")
        edit_menu.add_separator()
        unify_menu = Menu(edit_menu, tearoff=0, postcommand=self._sync_edit_menu)
        unify_menu.add_command(label="当前页面", command=self.unify_page)
        unify_menu.add_command(label="全部文件", command=self.unify_document)
        edit_menu.add_cascade(label="统一样式", menu=unify_menu)
        edit_menu.add_separator()
        edit_menu.add_command(label="按文字查找…", command=self.find_text)
        copy_menu = Menu(edit_menu, tearoff=0, postcommand=self._sync_edit_menu)
        copy_menu.add_command(label="选中的框", command=self.copy_selected)
        copy_menu.add_command(label="本页全部", command=self.copy_page)
        edit_menu.add_cascade(label="复制到其他页", menu=copy_menu)
        edit_menu.add_separator()
        edit_menu.add_command(label="整页打码", command=self.mosaic_page)
        edit_menu.add_command(label="清除本页", command=self.clear_page)
        edit_menu.add_separator()
        edit_menu.add_command(label="适应窗口", command=self.fit_window, accelerator="Ctrl+0")
        menu.add_cascade(label="编辑", menu=edit_menu)
        self.edit_menu = edit_menu
        self.unify_menu = unify_menu
        self.copy_menu = copy_menu
        self.config(menu=menu)

    def _sync_buttons(self) -> None:
        opened = self.doc is not None and not self.busy
        page_count = self.doc.page_count if self.doc is not None else 0
        states = {
            self.export_btn: opened,
            self.prev_btn: opened and self.page_index > 0,
            self.next_btn: opened and self.page_index < page_count - 1,
            self.undo_btn: opened and bool(self.history),
            self.redo_btn: opened and bool(self.redo_stack),
            self.fit_btn: opened,
            self.zoom_in_btn: opened,
            self.zoom_out_btn: opened,
            self.block_scale: opened and self._style_uses_strength(self._active_style()),
        }
        for widget, enabled in states.items():
            widget.state(["!disabled"] if enabled else ["disabled"])
        self.page_entry.state(["!disabled"] if opened else ["disabled"])
        self._sync_edit_menu()

    def _sync_edit_menu(self) -> None:
        menu = getattr(self, "edit_menu", None)
        submenu = getattr(self, "unify_menu", None)
        copy_menu = getattr(self, "copy_menu", None)
        if menu is None or submenu is None or copy_menu is None:
            return
        opened = self.doc is not None and not self.busy
        has_page = bool(self.regions.get(self.page_index))
        has_any = any(self.regions.values())
        selected = self._selected_region() is not None
        page_count = self.doc.page_count if self.doc is not None else 0
        can_copy = opened and page_count > 1
        flags = {
            MENU_UNDO: opened and bool(self.history),
            MENU_REDO: opened and bool(self.redo_stack),
            MENU_DELETE: opened and selected,
            MENU_UNIFY: opened and has_any,
            MENU_FIND: opened,
            MENU_COPY: can_copy and has_page,
            MENU_FULL: opened,
            MENU_CLEAR: opened and has_page,
            MENU_FIT: opened,
        }
        for index, enabled in flags.items():
            menu.entryconfigure(index, state="normal" if enabled else "disabled")
        submenu.entryconfigure(SUB_UNIFY_PAGE, state="normal" if opened and has_page else "disabled")
        submenu.entryconfigure(SUB_UNIFY_ALL, state="normal" if opened and has_any else "disabled")
        copy_menu.entryconfigure(SUB_COPY_ONE, state="normal" if can_copy and selected else "disabled")
        copy_menu.entryconfigure(SUB_COPY_ALL, state="normal" if can_copy and has_page else "disabled")

    def _style_uses_strength(self, style: str) -> bool:
        return style in (STYLE_MOSAIC, STYLE_BLUR)

    def _active_style(self) -> str:
        region = self._selected_region()
        if region is not None:
            return region.style
        return LABEL_TO_STYLE.get(self.style_var.get(), self.default_style)

    def _selected_region(self) -> Region | None:
        if self.selected is None:
            return None
        regions = self.regions.get(self.page_index) or []
        if self.selected < 0 or self.selected >= len(regions):
            self.selected = None
            return None
        return regions[self.selected]

    def _sync_style_controls(self) -> None:
        self._syncing_controls = True
        try:
            region = self._selected_region()
            style = region.style if region is not None else LABEL_TO_STYLE.get(self.style_var.get(), self.default_style)
            self.default_style = style
            self.style_var.set(STYLE_LABELS[style])
            if self._style_uses_strength(style):
                size = region.block if region is not None else self.block_size()
                self.strength_caption.configure(text="块大小" if style == STYLE_MOSAIC else "模糊")
                self.block_scale.set(size)
                self.block_label.configure(text=f"{int(round(size))} px")
            else:
                self.strength_caption.configure(text="强度")
                self.block_label.configure(text="—")
        finally:
            self._syncing_controls = False
        self._sync_buttons()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        cursor = "watch" if busy else ("crosshair" if self.doc is not None else "arrow")
        self.configure(cursor="watch" if busy else "")
        self.canvas.configure(cursor=cursor)
        self._sync_buttons()
        self.update_idletasks()

    def _on_scale_press(self, event) -> str | None:
        """点击滑槽时直接落到该位置。拖动滑块仍走系统原来的行为。"""
        scale = self.block_scale
        if "disabled" in scale.state():
            return None
        element = ""
        try:
            element = str(scale.identify(event.x, event.y) or "")
        except Exception:
            element = ""
        on_slider = "slider" in element
        if not on_slider:
            try:
                current_x = float(scale.coords()[0])
                if abs(event.x - current_x) <= 10:
                    on_slider = True
            except Exception:
                pass
        if on_slider:
            return None
        start = float(scale.cget("from"))
        end = float(scale.cget("to"))
        try:
            x0 = float(scale.coords(start)[0])
            x1 = float(scale.coords(end)[0])
        except Exception:
            return None
        if x1 == x0:
            value = start
        else:
            ratio = min(1.0, max(0.0, (event.x - x0) / (x1 - x0)))
            value = start + (end - start) * ratio
        snapped = int(max(start, min(end, round(value))))
        scale.set(snapped)
        return "break"

    def _on_block_scale(self, value: str) -> None:
        size = max(4, int(round(float(value))))
        self.block_var.set(str(size))
        if self._style_uses_strength(self._active_style()):
            self.block_label.configure(text=f"{size} px")
        if self._syncing_controls:
            return
        region = self._selected_region()
        if region is None or not self._style_uses_strength(region.style):
            return
        if self.block_before is None:
            self.block_before = region.copy()
        region.block = size
        self.redraw(fast=True)

    def _snap_block(self, _event=None) -> None:
        if self._style_uses_strength(self._active_style()):
            self.block_scale.set(self.block_size())
        before = self.block_before
        self.block_before = None
        region = self._selected_region()
        if before is not None and region is not None and region != before:
            self._push_history(("edit", self.page_index, self.selected, before))
        if before is not None:
            self.redraw()

    def _on_style(self, _event=None) -> None:
        style = LABEL_TO_STYLE.get(self.style_var.get(), STYLE_MOSAIC)
        self.default_style = style
        region = self._selected_region()
        if region is not None and region.style != style:
            before = region.copy()
            region.style = style
            self._push_history(("edit", self.page_index, self.selected, before))
            self.redraw()
        self._sync_style_controls()

    def block_size(self) -> int:
        try:
            size = int(round(float(self.block_scale.get())))
        except (TypeError, ValueError):
            size = 24
        return max(4, min(160, size))

    def open_pdf(self) -> None:
        if self.busy:
            return
        if not self._confirm_discard("open"):
            return
        selected = filedialog.askopenfilename(
            title="打开 PDF",
            initialdir=self.folder,
            filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")],
        )
        if not selected:
            return
        self.open_path(Path(selected))

    def open_path(self, path: Path) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.status_var.set("正在打开…")
        try:
            document = pymupdf.open(path)
            if document.needs_pass:
                self._set_busy(False)
                password = simpledialog.askstring("需要密码", "此 PDF 已加密，请输入打开密码：", show="*", parent=self)
                self._set_busy(True)
                if not password or not document.authenticate(password):
                    document.close()
                    messagebox.showerror("无法打开", "密码错误，或没有输入密码。", parent=self)
                    return
            if document.page_count < 1:
                document.close()
                messagebox.showerror("无法打开", "这个 PDF 里没有页面。", parent=self)
                return
            self._close_doc()
            self.doc = document
            self.path = path
            self.folder = str(path.parent)
            self.page_index = 0
            self.page_var.set("1")
            self.fit_mode = True
            self.title(f"VeilPDF - {path.name}")
            self.canvas.configure(cursor="crosshair")
            self.redraw(reset_view=True)
        except Exception as exc:  # noqa: BLE001 - show any open failure to the user
            traceback.print_exc()
            messagebox.showerror("无法打开", str(exc), parent=self)
        finally:
            self._set_busy(False)
            self._refresh_status()

    def export_pdf(self) -> None:
        if self.busy or self.doc is None or self.path is None:
            return
        suggested = f"{self.path.stem}_veiled.pdf"
        selected = filedialog.asksaveasfilename(
            title="导出 PDF",
            initialdir=self.folder,
            initialfile=suggested,
            defaultextension=".pdf",
            filetypes=[("PDF 文件", "*.pdf")],
        )
        if not selected:
            return
        dest = Path(selected)
        if dest.resolve() == self.path.resolve():
            messagebox.showerror("无法导出", "请另存为一个新文件，不能覆盖正在打开的 PDF。", parent=self)
            return

        for index, regions in self.regions.items():
            if regions:
                self._ensure_dpi(index)
        self._set_busy(True)
        try:
            changed, count = export_pdf(
                self.doc,
                str(dest),
                self.regions,
                self.dpis,
                on_progress=self._export_progress,
            )
        except Exception as exc:  # noqa: BLE001 - show any export failure to the user
            traceback.print_exc()
            self._set_busy(False)
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        self._set_busy(False)

        self.folder = str(dest.parent)
        self.saved_signature = self._regions_signature()
        if changed == 0:
            detail = "没有框选区域，已按原样保存。"
        elif count == 0:
            detail = "表单已收成页面上的文字，不能再填写。"
        else:
            detail = f"共处理 {changed} 页、{count} 处遮挡。"
        self.status_var.set(f"已导出：{dest.name}")
        messagebox.showinfo("导出完成", f"已保存到\n{dest}\n\n{detail}", parent=self)

    def _export_progress(self, index: int, total: int) -> None:
        self.status_var.set(f"正在导出 {index + 1}/{total}…")
        self.update_idletasks()

    def find_text(self) -> None:
        if self.busy or self.doc is None:
            return
        choice = self._ask_find()
        if choice is None:
            return
        query, scope = choice
        pages = [self.page_index] if scope == "page" else range(self.doc.page_count)
        added: list[tuple[int, int, Region]] = []
        block = self.block_size()
        style = self.default_style
        for index in pages:
            page = self.doc[index]
            dpi = self._ensure_dpi(index)
            for rect in _find_rects(page, query):
                region = _region_from_pdf(rect, dpi, block, style, page.rect)
                if region is None:
                    continue
                bucket = self.regions.setdefault(index, [])
                bucket.append(region)
                added.append((index, len(bucket) - 1, region.copy()))
        if not added:
            self.status_var.set("没有找到匹配的文字")
            return
        self._push_history(("paste", added, self.page_index))
        on_this_page = [index for page, index, _region in added if page == self.page_index]
        switched = False
        if on_this_page:
            self.selected = on_this_page[0]
        else:
            first_page = min(page for page, _index, _region in added)
            self.page_index = first_page
            self.page_var.set(str(first_page + 1))
            self.selected = added[0][1]
            switched = True
        self._sync_style_controls()
        self.redraw(reset_view=switched)
        self.status_var.set(f"已框选 {len(added)} 处")

    def copy_selected(self) -> None:
        region = self._selected_region()
        if region is None:
            self.status_var.set("请先选中一处遮挡")
            return
        others = self.doc.page_count - 1 if self.doc is not None else 0
        self._copy_regions([region], f"把选中的这处遮挡复制到其余 {others} 页的同一位置？")

    def copy_page(self) -> None:
        current = list(self.regions.get(self.page_index) or [])
        if not current:
            self.status_var.set("本页没有遮挡")
            return
        others = self.doc.page_count - 1 if self.doc is not None else 0
        self._copy_regions(current, f"把本页的 {len(current)} 处遮挡复制到其余 {others} 页的同一位置？")

    def _copy_regions(self, current: list[Region], prompt: str) -> None:
        if self.busy or self.doc is None or self.doc.page_count < 2 or not current:
            return
        agreed = messagebox.askyesno("复制到其他页", prompt, parent=self)
        if not agreed:
            return
        source_dpi = self._ensure_dpi(self.page_index)
        added: list[tuple[int, int, Region]] = []
        for index in range(self.doc.page_count):
            if index == self.page_index:
                continue
            target_dpi = self._ensure_dpi(index)
            factor = target_dpi / float(source_dpi or 1)
            for region in current:
                rect = _pdf_rect(region, source_dpi)
                copied = _region_from_pdf(
                    rect,
                    target_dpi,
                    max(2, int(round(region.block * factor))),
                    region.style,
                    self.doc[index].rect,
                )
                if copied is None:
                    continue
                bucket = self.regions.setdefault(index, [])
                bucket.append(copied)
                added.append((index, len(bucket) - 1, copied.copy()))
        if not added:
            self.status_var.set("其他页放不下这些遮挡")
            return
        self._push_history(("paste", added, self.page_index))
        self._sync_style_controls()
        self.redraw()
        self.status_var.set(f"已复制 {len(added)} 处到其他页")

    def _ask_find(self) -> tuple[str, str] | None:
        dialog = Toplevel(self)
        dialog.title("按文字查找")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.geometry(f"+{self.winfo_rootx() + 120}+{self.winfo_rooty() + 120}")
        result: dict[str, tuple[str, str]] = {}
        scope = StringVar(value="page")
        query = StringVar()

        body = ttk.Frame(dialog, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="范围").grid(row=0, column=0, sticky="w")
        scope_box = ttk.Frame(body)
        scope_box.grid(row=0, column=1, sticky="w", pady=(0, 8))
        ttk.Radiobutton(scope_box, text="当前页面", variable=scope, value="page").pack(side="left")
        ttk.Radiobutton(scope_box, text="全部文件", variable=scope, value="all").pack(side="left", padx=(12, 0))

        ttk.Label(body, text="文字").grid(row=1, column=0, sticky="w", padx=(0, 8))
        query_entry = ttk.Entry(body, textvariable=query, width=28)
        query_entry.grid(row=1, column=1, sticky="ew")

        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(12, 0))

        def confirm() -> None:
            text = query.get().strip()
            if not text:
                messagebox.showinfo("按文字查找", "请输入要查找的文字。", parent=dialog)
                return
            result["value"] = (text, scope.get())
            dialog.destroy()

        def cancel() -> None:
            dialog.destroy()

        ttk.Button(buttons, text="取消", command=cancel).pack(side="right")
        ttk.Button(buttons, text="查找并框选", command=confirm).pack(side="right", padx=(0, 8))
        dialog.bind("<Return>", lambda _event: confirm())
        dialog.bind("<Escape>", lambda _event: cancel())
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.grab_set()
        query_entry.focus_set()
        self.wait_window(dialog)
        return result.get("value")

    def mosaic_page(self) -> None:
        if self.busy or self.doc is None:
            return
        original = self._load_original(self.page_index)
        region = Region(0, 0, original.width, original.height, self.block_size(), self.default_style)
        self._add_region(region)

    def clear_page(self) -> None:
        if self.busy or self.doc is None:
            return
        current = self.regions.get(self.page_index) or []
        if not current:
            self.status_var.set("本页没有遮挡")
            return
        if not messagebox.askyesno("清除本页", "移除本页的全部遮挡？", parent=self):
            return
        self._push_history(("clear", self.page_index, [item.copy() for item in current]))
        self.regions[self.page_index] = []
        self.selected = None
        self._sync_style_controls()
        self.redraw()

    def delete_selected(self) -> None:
        if self.busy or self.selected is None or self._selected_region() is None:
            return
        self._delete_at(self.selected)

    def unify_page(self) -> None:
        if self.busy or self.doc is None:
            return
        self._unify_styles({self.page_index}, confirm=False)

    def unify_document(self) -> None:
        if self.busy or self.doc is None:
            return
        self._unify_styles(None, confirm=True)

    def _shown_style(self) -> str:
        return LABEL_TO_STYLE.get(self.style_var.get(), self.default_style)

    def _unify_styles(self, pages: set[int] | None, confirm: bool) -> None:
        style = self._shown_style()
        targets = self._style_pages(pages)
        if not targets:
            self.status_var.set("没有可修改的遮挡")
            return
        if not any(
            region.style != style
            for index in targets
            for region in self.regions.get(index) or []
        ):
            self.status_var.set("这些选框已经是当前样式")
            return
        if confirm:
            label = STYLE_LABELS[style]
            agreed = messagebox.askyesno(
                "全部文件统一为当前样式",
                f"把这个文件里每一页已有的选框都改成「{label}」？\n块大小保持不变。",
                parent=self,
            )
            if not agreed:
                return
        changes: dict[int, list[tuple[int, str]]] = {}
        for index in targets:
            items: list[tuple[int, str]] = []
            for region_index, region in enumerate(self.regions.get(index) or []):
                if region.style == style:
                    continue
                items.append((region_index, region.style))
                region.style = style
            if items:
                changes[index] = items
        if not changes:
            self.status_var.set("这些选框已经是当前样式")
            return
        self._push_history(("restyle", changes))
        self._sync_style_controls()
        self.redraw()

    def _style_pages(self, pages: set[int] | None) -> list[int]:
        if pages is None:
            found = [index for index, regions in self.regions.items() if regions]
        else:
            found = [index for index in pages if self.regions.get(index)]
        return sorted(found)

    def undo(self) -> None:
        if self.busy or not self.history or self.doc is None:
            return
        action = self.history.pop()
        inverse, page = self._revert(action)
        self.redo_stack.append(inverse)
        self._after_history(page)

    def redo(self) -> None:
        if self.busy or not self.redo_stack or self.doc is None:
            return
        action = self.redo_stack.pop()
        inverse, page = self._revert(action)
        self.history.append(inverse)
        self._trim_history()
        self._after_history(page)

    def _after_history(self, page: int) -> None:
        same_page = page == self.page_index
        self.selected = None
        self.page_index = page
        self.page_var.set(str(page + 1))
        self._sync_style_controls()
        self.redraw(reset_view=not same_page)

    def _revert(self, action: tuple) -> tuple[tuple, int]:
        """把一步操作退回去，并返回可以再做回来的那一步。"""
        kind = action[0]
        if kind == "add":
            page, index, region = action[1], action[2], action[3]
            regions = self.regions.get(page, [])
            removed = regions.pop(index) if 0 <= index < len(regions) else region
            return ("remove", page, index, removed.copy()), page
        if kind == "remove":
            page, index, region = action[1], action[2], action[3]
            self.regions.setdefault(page, []).insert(index, region.copy())
            return ("add", page, index, region.copy()), page
        if kind == "clear":
            page, previous = action[1], action[2]
            current = [item.copy() for item in (self.regions.get(page) or [])]
            self.regions[page] = [item.copy() for item in previous]
            return ("clear", page, current), page
        if kind == "edit":
            page, index, snapshot = action[1], action[2], action[3]
            regions = self.regions.get(page, [])
            if 0 <= index < len(regions):
                current = regions[index].copy()
                regions[index].take(snapshot)
                return ("edit", page, index, current), page
            return ("edit", page, index, snapshot.copy()), page
        if kind == "restyle":
            changes = action[1]
            inverse: dict[int, list[tuple[int, str]]] = {}
            for page, items in changes.items():
                regions = self.regions.get(page) or []
                restored: list[tuple[int, str]] = []
                for index, style in items:
                    if 0 <= index < len(regions):
                        restored.append((index, regions[index].style))
                        regions[index].style = style
                if restored:
                    inverse[page] = restored
            if self.page_index in changes:
                target = self.page_index
            elif changes:
                target = min(changes)
            else:
                target = self.page_index
            return ("restyle", inverse), target
        if kind == "paste":
            items = action[1]
            origin = action[2]
            for page, index, _region in reversed(items):
                regions = self.regions.get(page, [])
                if 0 <= index < len(regions):
                    regions.pop(index)
            return ("restore", [(page, index, region.copy()) for page, index, region in items], origin), origin
        if kind == "restore":
            items = action[1]
            origin = action[2]
            for page, index, region in items:
                self.regions.setdefault(page, []).insert(index, region.copy())
            return ("paste", [(page, index, region.copy()) for page, index, region in items], origin), origin
        return action, self.page_index

    def _push_history(self, action: tuple) -> None:
        self.history.append(action)
        self.redo_stack.clear()
        self._trim_history()

    def fit_window(self) -> None:
        if self.doc is None:
            return
        self.fit_mode = True
        self.redraw(reset_view=True)

    def zoom_step(self, factor: float) -> None:
        if self.doc is None or self.busy:
            return
        self.fit_mode = False
        self.user_scale = min(8.0, max(0.05, (self.scale or 1.0) * factor))
        self.redraw()

    def change_page(self, delta: int) -> None:
        if self.doc is None or self.busy:
            return
        self.go_to(self.page_index + delta)

    def go_to(self, index: int) -> None:
        if self.doc is None:
            return
        index = max(0, min(self.doc.page_count - 1, index))
        if index == self.page_index and self.photo is not None:
            self.page_var.set(str(index + 1))
            return
        self.page_index = index
        self.page_var.set(str(index + 1))
        self.selected = None
        self._reset_drag()
        self._sync_style_controls()
        self.redraw(reset_view=True)

    def redraw(self, reset_view: bool = False, anchor: tuple[float, float, float, float] | None = None, fast: bool = False) -> None:
        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        if anchor is None and not reset_view and not fast and self.scale:
            center_x = self.canvas.canvasx(canvas_w / 2)
            center_y = self.canvas.canvasy(canvas_h / 2)
            anchor = (
                (center_x - self.origin_x) / self.scale,
                (center_y - self.origin_y) / self.scale,
                canvas_w / 2,
                canvas_h / 2,
            )

        self.canvas.delete("all")
        if self.doc is None:
            self._draw_empty(canvas_w, canvas_h)
            self.zoom_var.set("—")
            self._sync_buttons()
            return

        original = self._load_original(self.page_index)
        self.page_image_size = original.size
        composed = self._composed(self.page_index, original)
        image_w, image_h = composed.size
        scale = self._compute_scale(image_w, image_h, canvas_w, canvas_h)
        self.scale = scale
        display_w = max(1, int(round(image_w * scale)))
        display_h = max(1, int(round(image_h * scale)))
        resample = Image.Resampling.NEAREST if scale >= 1 else (
            Image.Resampling.BILINEAR if fast else Image.Resampling.LANCZOS
        )
        shown = composed if (display_w, display_h) == (image_w, image_h) else composed.resize(
            (display_w, display_h), resample
        )
        self.photo = ImageTk.PhotoImage(shown)

        total_w = max(canvas_w, display_w)
        total_h = max(canvas_h, display_h)
        self.origin_x = (total_w - display_w) // 2
        self.origin_y = (total_h - display_h) // 2
        self.canvas.configure(scrollregion=(0, 0, total_w, total_h))
        self.canvas.create_rectangle(
            self.origin_x - 1,
            self.origin_y - 1,
            self.origin_x + display_w + 1,
            self.origin_y + display_h + 1,
            outline="#a1a1aa",
            fill="#ffffff",
        )
        self.canvas.create_image(self.origin_x, self.origin_y, anchor="nw", image=self.photo)
        self._draw_region_outlines()
        self.zoom_var.set(f"{round(scale * 100)}%")
        self.total_label.configure(text=f"/ {self.doc.page_count}")
        if anchor is not None and not reset_view and not fast:
            self._scroll_to_anchor(anchor, total_w, total_h)
        elif reset_view:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)
        self._refresh_status()
        self._sync_buttons()

    def _draw_empty(self, width: int, height: int) -> None:
        self.canvas.create_text(
            width / 2,
            height / 2,
            text="打开 PDF\n在页面上按住左键拖拽，框选要遮挡的区域",
            fill="#3f3f46",
            font=UI_FONT,
            justify="center",
        )

    def _compute_scale(self, image_w: int, image_h: int, canvas_w: int, canvas_h: int) -> float:
        fit = min((canvas_w - 32) / image_w, (canvas_h - 32) / image_h)
        fit = max(fit, 0.01)
        scale = fit if self.fit_mode else self.user_scale
        scale = min(scale, MAX_DISPLAY_EDGE / image_w, MAX_DISPLAY_EDGE / image_h)
        return max(0.02, scale)

    def _scroll_to_anchor(self, anchor: tuple[float, float, float, float], total_w: int, total_h: int) -> None:
        image_x, image_y, widget_x, widget_y = anchor
        left = self.origin_x + image_x * self.scale - widget_x
        top = self.origin_y + image_y * self.scale - widget_y
        self.canvas.xview_moveto(0 if total_w <= 0 else left / total_w)
        self.canvas.yview_moveto(0 if total_h <= 0 else top / total_h)

    def _refresh_status(self, message: str | None = None) -> None:
        if message:
            self.status_var.set(message)
            return
        if self.doc is None:
            self.status_var.set("打开一个 PDF，在页面上拖拽即可遮挡")
            self.total_label.configure(text="/ 0")
            return
        count = len(self.regions.get(self.page_index) or [])
        selected = ""
        region = self._selected_region()
        if region is not None:
            selected = f" · 已选中{STYLE_LABELS[region.style]}"
        self.status_var.set(f"本页 {count} 处遮挡{selected}")

    def _load_original(self, index: int) -> Image.Image:
        cached = self.cache.get(index)
        if cached is not None:
            return cached
        if self.doc is None:
            raise RuntimeError("没有打开的 PDF")
        image = render_page_image(self.doc[index], self._ensure_dpi(index))
        self.cache[index] = image
        keep = {index - 1, index, index + 1}
        for key in list(self.cache):
            if key not in keep:
                del self.cache[key]
        return image

    def _composed(self, index: int, original: Image.Image) -> Image.Image:
        regions = self.regions.get(index) or []
        key = (
            index,
            id(original),
            tuple((item.x0, item.y0, item.x1, item.y1, item.block, item.style) for item in regions),
        )
        if key == self.composed_key and self.composed_image is not None:
            return self.composed_image
        image = compose(original, regions)
        self.composed_key = key
        self.composed_image = image
        return image

    def _ensure_dpi(self, index: int) -> int:
        if index not in self.dpis:
            if self.doc is None:
                return RENDER_FLOOR
            self.dpis[index] = choose_dpi(self.doc[index])
        return self.dpis[index]

    def _add_region(self, region: Region) -> None:
        regions = self.regions.setdefault(self.page_index, [])
        regions.append(region)
        self.selected = len(regions) - 1
        self._push_history(("add", self.page_index, self.selected, region.copy()))
        self._sync_style_controls()
        self.redraw()

    def _delete_at(self, index: int) -> None:
        regions = self.regions.get(self.page_index) or []
        if index < 0 or index >= len(regions):
            return
        removed = regions.pop(index)
        self._push_history(("remove", self.page_index, index, removed.copy()))
        if self.selected is not None:
            if self.selected == index:
                self.selected = None
            elif self.selected > index:
                self.selected -= 1
        self._sync_style_controls()
        self.redraw()

    def _trim_history(self) -> None:
        if len(self.history) > 200:
            del self.history[:-200]

    def _canvas_point(self, event) -> tuple[float, float]:
        return self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

    def _to_image(self, canvas_x: float, canvas_y: float) -> tuple[float, float]:
        if not self.scale:
            return 0.0, 0.0
        return (canvas_x - self.origin_x) / self.scale, (canvas_y - self.origin_y) / self.scale

    def _clamp_image(self, x: float, y: float) -> tuple[float, float]:
        width, height = self.page_image_size
        return min(max(x, 0.0), float(width)), min(max(y, 0.0), float(height))

    def _inside_image(self, x: float, y: float) -> bool:
        width, height = self.page_image_size
        return 0 <= x < width and 0 <= y < height

    def _handle_points(self, region: Region) -> dict[str, tuple[float, float]]:
        x0, y0, x1, y1 = region.x0, region.y0, region.x1, region.y1
        middle_x = (x0 + x1) / 2
        middle_y = (y0 + y1) / 2
        return {
            "nw": (x0, y0),
            "n": (middle_x, y0),
            "ne": (x1, y0),
            "e": (x1, middle_y),
            "se": (x1, y1),
            "s": (middle_x, y1),
            "sw": (x0, y1),
            "w": (x0, middle_y),
        }

    def _hit_handle(self, canvas_x: float, canvas_y: float) -> str | None:
        region = self._selected_region()
        if region is None:
            return None
        for name, (image_x, image_y) in self._handle_points(region).items():
            handle_x, handle_y = self._image_to_canvas(image_x, image_y)
            if abs(handle_x - canvas_x) <= HANDLE_HIT and abs(handle_y - canvas_y) <= HANDLE_HIT:
                return name
        return None

    def _region_at(self, image_x: float, image_y: float) -> int | None:
        regions = self.regions.get(self.page_index) or []
        slop = 4 / self.scale if self.scale else 0
        for index in range(len(regions) - 1, -1, -1):
            if regions[index].contains(image_x, image_y, slop):
                return index
        return None

    def _draw_region_outlines(self) -> None:
        regions = self.regions.get(self.page_index) or []
        for index, region in enumerate(regions):
            x0, y0 = self._image_to_canvas(region.x0, region.y0)
            x1, y1 = self._image_to_canvas(region.x1, region.y1)
            selected = index == self.selected
            self.canvas.create_rectangle(
                x0,
                y0,
                x1,
                y1,
                outline="#2563eb",
                width=2 if selected else 1,
                dash=() if selected else (3, 2),
            )
            if not selected:
                continue
            for _name, (image_x, image_y) in self._handle_points(region).items():
                handle_x, handle_y = self._image_to_canvas(image_x, image_y)
                self.canvas.create_rectangle(
                    handle_x - 4,
                    handle_y - 4,
                    handle_x + 4,
                    handle_y + 4,
                    fill="#ffffff",
                    outline="#2563eb",
                )

    def _place_moved(self, before: Region, dx: float, dy: float) -> None:
        region = self._selected_region()
        if region is None:
            return
        width, height = self.page_image_size
        box_w = before.x1 - before.x0
        box_h = before.y1 - before.y0
        x0 = int(round(before.x0 + dx))
        y0 = int(round(before.y0 + dy))
        x0 = max(0, min(max(0, width - box_w), x0))
        y0 = max(0, min(max(0, height - box_h), y0))
        region.x0, region.y0 = x0, y0
        region.x1, region.y1 = x0 + box_w, y0 + box_h

    def _place_resized(self, before: Region, handle: str, x: float, y: float) -> None:
        region = self._selected_region()
        if region is None:
            return
        x0, y0, x1, y1 = float(before.x0), float(before.y0), float(before.x1), float(before.y1)
        if "w" in handle:
            x0 = x
        if "e" in handle:
            x1 = x
        if "n" in handle:
            y0 = y
        if "s" in handle:
            y1 = y
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        width, height = self.page_image_size
        x0 = max(0.0, min(float(width), x0))
        y0 = max(0.0, min(float(height), y0))
        x1 = max(0.0, min(float(width), x1))
        y1 = max(0.0, min(float(height), y1))
        if x1 - x0 < MIN_REGION or y1 - y0 < MIN_REGION:
            return
        region.x0, region.y0 = int(round(x0)), int(round(y0))
        region.x1, region.y1 = int(round(x1)), int(round(y1))

    def _on_press(self, event) -> None:
        self.canvas.focus_set()
        if self.busy or self.doc is None:
            return
        canvas_x, canvas_y = self._canvas_point(event)
        image_x, image_y = self._to_image(canvas_x, canvas_y)
        self.press_xy = (event.x, event.y)
        self.dragging = False
        handle = self._hit_handle(canvas_x, canvas_y)
        if handle is not None and self._selected_region() is not None:
            self.drag_mode = "resize"
            self.resize_handle = handle
            self.edit_before = self._selected_region().copy()
            self.drag_origin = (image_x, image_y)
            return
        if self._inside_image(image_x, image_y):
            hit = self._region_at(image_x, image_y)
            if hit is not None:
                self.selected = hit
                self.drag_mode = "move"
                self.edit_before = self._selected_region().copy()
                self.drag_origin = (image_x, image_y)
                self._sync_style_controls()
                self.redraw()
                return
            selection_changed = self.selected is not None
            self.selected = None
            self.drag_mode = "create"
            self.drag_origin = (image_x, image_y)
            if selection_changed:
                self._sync_style_controls()
                self.redraw()
            return
        if self.selected is not None:
            self.selected = None
            self._sync_style_controls()
            self.redraw()
        self.drag_mode = None
        self.drag_origin = None

    def _on_drag(self, event) -> None:
        if self.drag_mode is None or self.doc is None or self.drag_origin is None:
            return
        image_x, image_y = self._clamp_image(*self._to_image(*self._canvas_point(event)))
        press_x, press_y = self.press_xy or (event.x, event.y)
        if abs(event.x - press_x) >= 4 or abs(event.y - press_y) >= 4:
            self.dragging = True
        if not self.dragging:
            return
        if self.drag_mode == "create":
            self._draw_rubber(self.drag_origin, (image_x, image_y))
            box_w = abs(int(round(image_x)) - int(round(self.drag_origin[0])))
            box_h = abs(int(round(image_y)) - int(round(self.drag_origin[1])))
            self.status_var.set(f"框选 {box_w} × {box_h} 像素 · {STYLE_LABELS[self.default_style]}")
            return
        if self.edit_before is None:
            return
        if self.drag_mode == "move":
            self._place_moved(self.edit_before, image_x - self.drag_origin[0], image_y - self.drag_origin[1])
        elif self.drag_mode == "resize" and self.resize_handle:
            self._place_resized(self.edit_before, self.resize_handle, image_x, image_y)
        self.redraw(fast=True)

    def _draw_rubber(self, start: tuple[float, float], end: tuple[float, float]) -> None:
        self.canvas.delete("rubber")
        x0, y0 = self._image_to_canvas(*start)
        x1, y1 = self._image_to_canvas(*end)
        self.canvas.create_rectangle(x0, y0, x1, y1, outline="#dc2626", width=2, dash=(4, 2), tags="rubber")

    def _image_to_canvas(self, image_x: float, image_y: float) -> tuple[float, float]:
        return self.origin_x + image_x * self.scale, self.origin_y + image_y * self.scale

    def _on_release(self, event) -> None:
        mode = self.drag_mode
        origin = self.drag_origin
        moved = self.dragging
        before = self.edit_before
        self._reset_drag()
        self.canvas.delete("rubber")
        if self.doc is None or mode is None:
            self._refresh_status()
            return
        if mode == "create":
            if origin is None or not moved:
                self._refresh_status()
                return
            end = self._clamp_image(*self._to_image(*self._canvas_point(event)))
            width, height = self.page_image_size
            x0 = int(round(min(origin[0], end[0])))
            y0 = int(round(min(origin[1], end[1])))
            x1 = int(round(max(origin[0], end[0])))
            y1 = int(round(max(origin[1], end[1])))
            x0 = max(0, min(width, x0))
            y0 = max(0, min(height, y0))
            x1 = max(0, min(width, x1))
            y1 = max(0, min(height, y1))
            if x1 - x0 < MIN_REGION or y1 - y0 < MIN_REGION:
                self._refresh_status()
                return
            self._add_region(Region(x0, y0, x1, y1, self.block_size(), self.default_style))
            return
        region = self._selected_region()
        if moved and before is not None and region is not None and region.geometry() != before.geometry():
            self._push_history(("edit", self.page_index, self.selected, before))
        self.redraw()

    def _on_right_click(self, event) -> None:
        if self.busy or self.doc is None:
            return
        image_x, image_y = self._to_image(*self._canvas_point(event))
        hit = self._region_at(image_x, image_y)
        if hit is None:
            self.status_var.set("这里没有遮挡")
            return
        self._delete_at(hit)

    def _on_motion(self, event) -> None:
        if self.busy or self.doc is None or self.drag_mode:
            return
        canvas_x, canvas_y = self._canvas_point(event)
        handle = self._hit_handle(canvas_x, canvas_y)
        if handle is not None:
            self.canvas.configure(cursor=HANDLE_CURSORS[handle])
            return
        image_x, image_y = self._to_image(canvas_x, canvas_y)
        if self._region_at(image_x, image_y) is not None:
            self.canvas.configure(cursor="fleur")
        else:
            self.canvas.configure(cursor="crosshair")

    def _reset_drag(self) -> None:
        self.drag_origin = None
        self.press_xy = None
        self.dragging = False
        self.drag_mode = None
        self.resize_handle = None
        self.edit_before = None

    def _on_wheel(self, event) -> str:
        if self.doc is None:
            return "break"
        if event.state & 0x4:
            factor = 1.1 if event.delta > 0 else 1 / 1.1
            image_x, image_y = self._to_image(*self._canvas_point(event))
            self.fit_mode = False
            self.user_scale = min(8.0, max(0.05, (self.scale or 1.0) * factor))
            self.redraw(anchor=(image_x, image_y, float(event.x), float(event.y)))
            return "break"
        if self._page_is_scrollable():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        else:
            self.change_page(-1 if event.delta > 0 else 1)
        return "break"

    def _page_is_scrollable(self) -> bool:
        region = self.canvas.cget("scrollregion")
        if not region:
            return False
        _x0, _y0, _x1, y1 = (float(part) for part in str(region).split())
        return y1 > self.canvas.winfo_height() + 2

    def _on_shift_wheel(self, event) -> str:
        steps = -1 if event.delta > 0 else 1
        self.canvas.xview_scroll(steps, "units")
        return "break"

    def _pan_start(self, event) -> None:
        self.canvas.scan_mark(event.x, event.y)

    def _pan_move(self, event) -> None:
        self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _on_canvas_configure(self, event) -> None:
        size = (event.width, event.height)
        if size == self._canvas_size or event.width < 20 or event.height < 20:
            return
        self._canvas_size = size
        self.redraw()

    def _commit_page(self, _event=None) -> None:
        if self.doc is None:
            return
        try:
            number = int(self.page_var.get().strip())
        except ValueError:
            self.page_var.set(str(self.page_index + 1))
            return
        self.go_to(number - 1)

    def _open_shortcut(self, _event=None):
        self.open_pdf()
        return "break"

    def _export_shortcut(self, _event=None):
        self.export_pdf()
        return "break"

    def _undo_shortcut(self, event):
        if _is_text_widget(event.widget):
            return None
        self.undo()
        return "break"

    def _redo_shortcut(self, event):
        if _is_text_widget(event.widget):
            return None
        self.redo()
        return "break"

    def _prev_key(self, event):
        if _is_text_widget(event.widget):
            return None
        self.change_page(-1)
        return "break"

    def _next_key(self, event):
        if _is_text_widget(event.widget):
            return None
        self.change_page(1)
        return "break"

    def _delete_key(self, event) -> str | None:
        if _is_text_widget(event.widget) or self._selected_region() is None:
            return None
        self._delete_at(self.selected)
        return "break"

    def _cancel_drag(self, _event=None):
        if self.drag_mode in ("move", "resize") and self.edit_before is not None:
            region = self._selected_region()
            if region is not None:
                region.take(self.edit_before)
        self._reset_drag()
        self.canvas.delete("rubber")
        self.redraw()
        return "break"

    def _close_doc(self) -> None:
        if self.doc is not None:
            self.doc.close()
        self.doc = None
        self.path = None
        self.regions.clear()
        self.dpis.clear()
        self.cache.clear()
        self.history.clear()
        self.redo_stack.clear()
        self.saved_signature = ()
        self.selected = None
        self.block_before = None
        self._reset_drag()
        self.photo = None
        self.composed_key = None
        self.composed_image = None
        self.scale = 0.0

    def on_close(self) -> None:
        if self.busy:
            return
        if not self._confirm_discard("close"):
            return
        self._close_doc()
        self.destroy()

    def _regions_signature(self) -> tuple:
        pages = []
        for page in sorted(self.regions):
            regions = self.regions[page]
            if not regions:
                continue
            pages.append((
                page,
                tuple((item.x0, item.y0, item.x1, item.y1, item.block, item.style) for item in regions),
            ))
        return tuple(pages)

    def _confirm_discard(self, action: str) -> bool:
        """有未导出的遮挡时，先问是否离开。没有遮挡，或与上次导出一致，则直接离开。"""
        if not any(self.regions.values()):
            return True
        if self._regions_signature() == self.saved_signature:
            return True
        if action == "close":
            title = "关闭"
            message = "这些遮挡还没导出，关闭后会丢掉。确定关闭？"
        else:
            title = "打开另一个文件"
            message = "这些遮挡还没导出，打开另一个文件后会丢掉。确定打开？"
        return bool(messagebox.askyesno(title, message, parent=self))


def main() -> None:
    enable_dpi_awareness()
    app = MosaicApp()
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
        app.after(200, lambda: app.open_path(path))
    app.mainloop()


if __name__ == "__main__":
    main()
