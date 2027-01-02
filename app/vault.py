"""Keeps Guild Wars 2 keys unreadable on the disk: Windows encrypts them for this Windows account only."""
import base64, functools, os


def _dpapi(data, lock):
    """Windows encryption tied to this Windows account."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    work = ctypes.windll.crypt32.CryptProtectData if lock else ctypes.windll.crypt32.CryptUnprotectData
    if not work(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("Windows could not protect the key")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(out.data, ctypes.c_void_p))


def hide(key):
    if os.name == "nt":
        try:
            sealed = "win:" + base64.b64encode(_dpapi(key.encode(), True)).decode()
            if show(sealed) == key:
                return sealed
        except Exception as e:  # never lose a link over this, the folder is private anyway
            print("Key protection problem:", type(e).__name__)
            pass
    return "raw:" + key


def show(text):
    return _dpapi(base64.b64decode(text[4:]), False).decode() if text.startswith("win:") else text[4:]


@functools.lru_cache(1)
def works():
    """Try it once with a made-up text, so the page can say the truth before a real key is pasted."""
    return hide("only a test").startswith("win:")
