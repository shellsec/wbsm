"""Native rendering for this process's authorized WBSM frame only.

Use SDK winrt/windows.graphics.capture.h and um/d3d11.h directly. The driver
and this fallback use the same window policy. Never read the screen or a
different process, suppress the capture border, or start a desktop session.
"""
import base64
from contextlib import ExitStack
import ctypes as c
from ctypes import wintypes as w
import struct
import sys
import threading
import time
from uuid import UUID
import zlib

import cua_runtime
import cua_session

_P = c.c_void_p
_U = c.c_uint32
_HR = c.c_long
_BGRA = 87  # DXGI_FORMAT_B8G8R8A8_UNORM
_TIMEOUT = 8
_active = threading.Lock()


class _Size(c.Structure):
    _fields_ = [("width", c.c_int32), ("height", c.c_int32)]


class _Texture(c.Structure):
    _fields_ = [(field, _U) for field in
                "width height levels layers format samples quality usage bind access misc".split()]


class _Mapped(c.Structure):
    _fields_ = [("data", _P), ("pitch", _U), ("depth", _U)]


def _iid(value):
    return c.pointer((_U * 4).from_buffer_copy(UUID(value).bytes_le))


def _check(status):
    if status < 0:
        if status & 0xffffffff == 0x80070005:
            raise PermissionError("wbsm-capture-denied")
        raise RuntimeError(f"wbsm-wgc-0x{status & 0xffffffff:08x}")


def _invoke(obj, slot, *args, returns=_HR):
    """SDK COM vtable slot. Every argument is an explicitly typed ABI value."""
    table = c.cast(obj, c.POINTER(c.POINTER(_P))).contents
    method = c.WINFUNCTYPE(returns, _P, *(type(arg) for arg in args))(table[slot])
    return method(obj, *args)


def _own(stack, obj):
    if not obj:
        raise RuntimeError("wbsm-wgc-null-interface")
    stack.callback(_invoke, obj, 2, returns=_U)  # IUnknown::Release
    return obj


def _out(stack, obj, slot, *args):
    value = _P()
    _check(_invoke(obj, slot, *args, c.pointer(value)))
    return _own(stack, value)


def _closeable(stack, obj):
    closer = _out(stack, obj, 0, _iid("30d5a829-7fa4-4026-83bb-d75bae4ea99e"))
    stack.callback(_invoke, closer, 6)  # IClosable::Close, before releasing


def _factory(stack, rt, name, iid):
    name = "Windows.Graphics.Capture." + name
    handle, result = _P(), _P()
    _check(rt.WindowsCreateString(c.c_wchar_p(name), len(name), c.byref(handle)))
    try:
        _check(rt.RoGetActivationFactory(handle, _iid(iid), c.byref(result)))
        return _own(stack, result)
    finally:
        rt.WindowsDeleteString(handle)


def _devices(stack):
    d3d = c.WinDLL("d3d11.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    device, context, wrapped = _P(), _P(), _P()
    # Hardware or WARP, BGRA support and D3D11_SDK_VERSION.
    for kind in (1, 5):
        result = d3d.D3D11CreateDevice(None, kind, None, 0x20, None, 0, 7,
                                       c.byref(device), None, c.byref(context))
        if result >= 0:
            break
        if result & 0xffffffff == 0x80070005:
            _check(result)
    _check(result)
    _own(stack, device)
    _own(stack, context)
    dxgi = _out(stack, device, 0, _iid("54ec77fa-1377-44e6-8c32-88fd5f44c84c"))
    _check(d3d.CreateDirect3D11DeviceFromDXGIDevice(dxgi, c.byref(wrapped)))
    return device, context, _own(stack, wrapped)


def _read_texture(stack, frame, size, device, context, check_time):
    actual = _Size()
    _check(_invoke(frame, 8, c.pointer(actual)))  # get_ContentSize
    if (actual.width, actual.height) != (size.width, size.height):
        raise RuntimeError("wbsm-window-resized")
    surface = _out(stack, frame, 6)
    access = _out(stack, surface, 0, _iid("a9b3d012-3df2-4ee3-b8d1-8695f457d3c1"))
    texture = _out(stack, access, 3, _iid("6f15aaf2-d208-4e89-9ab4-489535d34f9c"))
    desc = _Texture()
    _invoke(texture, 10, c.pointer(desc), returns=None)  # GetDesc
    if ((desc.width, desc.height, desc.format) != (size.width, size.height, _BGRA)
            or desc.levels != 1 or desc.layers != 1 or desc.samples != 1):
        raise RuntimeError("wbsm-wgc-texture")
    desc.usage, desc.bind, desc.access, desc.misc = 3, 0, 0x20000, 0  # staging, CPU read
    staging = _out(stack, device, 5, c.pointer(desc), _P())  # CreateTexture2D
    _invoke(context, 47, staging, texture, returns=None)  # CopyResource
    _invoke(context, 111, returns=None)  # Flush the single copy before polling DO_NOT_WAIT.
    mapped = _Mapped()
    while True:
        check_time()
        # Map for read without stalling the management worker on a busy GPU.
        result = _invoke(context, 14, staging, _U(0), _U(1), _U(0x100000), c.pointer(mapped))
        if result & 0xffffffff != 0x887A000A:  # DXGI_ERROR_WAS_STILL_DRAWING
            _check(result)
            break
        time.sleep(.01)
    try:
        if not mapped.data or not size.width * 4 <= mapped.pitch <= 65536:
            raise RuntimeError("wbsm-wgc-row")
        return b"".join(c.string_at(mapped.data + i * mapped.pitch, size.width * 4)
                        for i in range(size.height))
    finally:
        _invoke(context, 15, staging, _U(0), returns=None)  # Unmap


def _frame(widget, hwnd, authorize, deadline):
    """Called inside an MTA, only with the local GUI's Tk root identifier."""
    def check_time():
        if time.monotonic() >= deadline:
            raise TimeoutError("wbsm-wgc-timeout")

    def verify():
        check_time()
        authorize()
        current = cua_session._main_window(widget)
        if current != hwnd:
            raise PermissionError("wbsm-window-changed")
        protected = w.DWORD()
        if (not cua_session.user.GetWindowDisplayAffinity(w.HWND(current), c.byref(protected))
                or protected.value != 0):
            raise PermissionError("wbsm-window-protected")
        check_time()

    verify()
    rt = c.WinDLL("combase.dll", winmode=0x800)
    with ExitStack() as stack:
        _check(rt.RoInitialize(1))
        stack.callback(rt.RoUninitialize)
        support = _factory(stack, rt, "GraphicsCaptureSession", "2224a540-5974-49aa-b232-0882536f4cb5")
        enabled = c.c_ubyte()
        _check(_invoke(support, 6, c.pointer(enabled)))
        if not enabled.value:
            raise RuntimeError("wbsm-wgc-unsupported")
        interop = _factory(stack, rt, "GraphicsCaptureItem", "3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
        verify()
        item = _out(stack, interop, 3, w.HWND(hwnd), _iid("79c3f95b-31f7-4ec2-a464-632ef5d30760"))
        size = _Size()
        _check(_invoke(item, 7, c.pointer(size)))
        if not (200 <= size.width <= 8192 and 100 <= size.height <= 8192
                and size.width * size.height <= 16_777_216):
            raise RuntimeError("wbsm-window-size")
        device, context, wrapped = _devices(stack)
        factory = _factory(stack, rt, "Direct3D11CaptureFramePool", "589b103f-6bbc-5df5-a991-02e28b3b66d5")
        # CreateFreeThreaded allows frame polling without a UI dispatcher.
        pool = _out(stack, factory, 6, wrapped, _U(_BGRA), _U(1), size)
        _closeable(stack, pool)
        session = _out(stack, pool, 10, item)
        _closeable(stack, session)
        verify()
        _check(_invoke(session, 6))  # StartCapture
        frame = _P()
        recheck = time.monotonic() + .25
        while not frame:
            check_time()
            if time.monotonic() >= recheck:
                verify()
                recheck = time.monotonic() + .25
            _check(_invoke(pool, 7, c.pointer(frame)))  # TryGetNextFrame
            if not frame:
                time.sleep(.02)
        _closeable(stack, _own(stack, frame))
        verify()
        pixels = _read_texture(stack, frame, size, device, context, check_time)
    verify()
    data = _encode(pixels, size.width, size.height)
    verify()
    return data


def _encode(pixels, width, height):
    """Encode just the WGC frame as 8-bit RGB. Respect existing API size limits."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # Downsample oversized desktops uniformly, without clipping the frame.
    step = max((width + 2559) // 2560, (height + 4095) // 4096)
    wout, hout = (width + step - 1) // step, (height + step - 1) // step
    rows = bytearray()
    opaque = False
    for y in range(0, height, step):
        offset = y * width * 4
        row = pixels[offset:offset + width * 4]
        rgb = bytearray(wout * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = row[2::step*4], row[1::step*4], row[0::step*4]
        opaque = opaque or b"\xff" in row[3::step*4]
        rows.append(0)  # PNG filter None
        rows.extend(rgb)
    if not opaque:
        raise RuntimeError("wbsm-wgc-empty")
    header = struct.pack(">IIBBBBB", wout, hout, 8, 2, 0, 0, 0)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    if len(data) > 3_750_000:
        raise RuntimeError("wbsm-window-too-large")
    cua_runtime._check_png_frame({"content": [{"type": "image", "data": base64.b64encode(data).decode("ascii")}]},
                                 2560, 4096)
    return data


def supported():
    return sys.platform == "win32" and sys.getwindowsversion().build >= 18362 and c.sizeof(_P) == 8


def _paint_own_frame(widget, hwnd, authorize, deadline):
    """Ask our own Tk frame to paint into a private, top-down DIB on older Windows.

    No screen DC, foreign HWND, desktop switch, activation or user input.
    PrintWindow is synchronous. Only call it on the bounded capture thread.
    """
    user = cua_session.user
    target = w.HWND(hwnd)

    def verify():
        if time.monotonic() >= deadline:
            raise TimeoutError("wbsm-render-timeout")
        if authorize() is False or cua_session._main_window(widget) != hwnd:
            raise PermissionError("wbsm-window-changed")
        protected = w.DWORD()
        if not user.GetWindowDisplayAffinity(target, c.byref(protected)) or protected.value:
            raise PermissionError("wbsm-window-protected")
        bounds = w.RECT()
        if not user.GetWindowRect(target, c.byref(bounds)):
            raise RuntimeError("wbsm-window-size")
        return bounds.right-bounds.left, bounds.bottom-bounds.top

    width, height = verify()
    if not (200 <= width <= 8192 and 100 <= height <= 8192 and width*height <= 16_777_216):
        raise RuntimeError("wbsm-window-size")
    gdi = c.WinDLL("gdi32.dll", winmode=0x800)
    for name in ("CreateCompatibleDC", "CreateDIBSection", "SelectObject"):
        getattr(gdi, name).restype = _P
    with ExitStack() as stack:
        dc = _P(gdi.CreateCompatibleDC(None))
        if not dc:
            raise RuntimeError("wbsm-render-dc")
        stack.callback(gdi.DeleteDC, dc)
        # BITMAPINFOHEADER, BI_RGB. Negative height puts the first row at the top.
        header = c.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height,
                                                   1, 32, 0, 0, 0, 0, 0, 0))
        bits = _P()
        bitmap = _P(gdi.CreateDIBSection(dc, header, 0, c.byref(bits), None, 0))
        if not bitmap:
            raise RuntimeError("wbsm-render-bitmap")
        stack.callback(gdi.DeleteObject, bitmap)
        previous = _P(gdi.SelectObject(dc, bitmap))
        if not previous or not bits:
            raise RuntimeError("wbsm-render-bitmap")
        stack.callback(gdi.SelectObject, dc, previous)
        if verify() != (width, height):
            raise RuntimeError("wbsm-window-resized")
        if not user.PrintWindow(target, dc, 0) or not gdi.GdiFlush():
            raise RuntimeError("wbsm-render-failed")
        if verify() != (width, height):
            raise RuntimeError("wbsm-window-resized")
        pixels = bytearray(c.string_at(bits, width*height*4))
    # GDI has no alpha channel. Reject a painted title bar over an empty client.
    pixels[3::4] = b"\xff" * (width*height)
    x = width // 8
    sample = (height//5*width + x)*4
    solid = pixels[sample:sample+4] * (width-2*x)
    if all(pixels[(y*width+x)*4:((y+1)*width-x)*4] == solid
           for y in range(height//5, height*9//10)):
        raise cua_runtime.DriverFrameError("blank-image")
    data = _encode(pixels, width, height)
    if verify() != (width, height):
        raise RuntimeError("wbsm-window-resized")
    return data


def capture_main(widget, authorize, *, paint=False):
    """Return the approved WBSM frame as PNG bytes. No file or session is retained."""
    if not supported():
        raise RuntimeError("wbsm-wgc-unsupported")
    if authorize() is False:
        raise PermissionError("wbsm-window-revoked")
    hwnd = cua_session._main_window(widget)
    if not _active.acquire(blocking=False):
        raise RuntimeError("wbsm-wgc-busy")
    deadline = time.monotonic() + _TIMEOUT
    answer = []

    def worker():
        try:
            renderer = _paint_own_frame if paint else _frame
            answer.append(renderer(widget, hwnd, authorize, deadline))
        except Exception as exc:
            answer.append(exc)
        finally:
            _active.release()

    try:
        thread = threading.Thread(target=worker, name="WBSM window capture", daemon=True)
        thread.start()
    except BaseException:
        _active.release()
        raise
    thread.join(_TIMEOUT)
    if thread.is_alive() or time.monotonic() >= deadline:
        raise TimeoutError("wbsm-render-timeout" if paint else "wbsm-wgc-timeout")
    if not answer:
        raise RuntimeError("wbsm-wgc-failed")
    result = answer.pop()
    if isinstance(result, (RuntimeError, OSError, ValueError)):
        raise result
    if not isinstance(result, bytes):
        raise RuntimeError("wbsm-wgc-failed") from result
    if authorize() is False:
        raise PermissionError("wbsm-window-revoked")
    if cua_session._main_window(widget) != hwnd:
        raise PermissionError("wbsm-window-changed")
    return result
