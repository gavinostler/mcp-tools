"""Import files through Roblox Studio's own importer (File > Import), as a person would: meshes
(FBX/OBJ/GLB/GLTF), images, audio and video.

import_many(paths) / import_files(paths) (the mcp-tools `studio_import` tool), or:
    python -m mcp_tools.studio_import <file or folder>... [--window W] [--no-input] [--wait-for-click]
Windows only. `window` picks the Studio window (see studio.pick; needed when several are open),
which must be in Edit mode (not playtesting: the caller checks). wait_for_click: if Windows won't
let Studio be brought to the front, wait up to FOCUS_WAIT s for the user to click it.

It presses Ctrl+M to open the importer, then leaves the real mouse and keyboard alone where
Studio lets it: the file dialog goes through UI Automation, and Import is clicked by posting mouse
messages to the Import Preview. Only if Studio ignores those does it use the real mouse (unless
allow_input=False, which also opens the importer through File > Import where Studio allows it).
It still brings the Studio window to the front, as File > Import works on the active window, and
only presses a key while that window is in front.

Drives: Ctrl+M -> file dialog (Windows' own, or RustyFiles' picker where RustyFiles replaces it)
-> "Import Preview" window -> Import. Several files from one folder are picked together in one
file dialog; Studio lists them in its Import Queue panel instead, where Start Import starts them. A single mesh always gets the Import Preview; another kind of file may go straight from the file dialog to Studio's
Import Queue, and then there's nothing more to click. The importer's settings are left exactly as
they are. Returning means the importer accepted the file; the Import Queue finishes it a few
seconds later, so confirm it arrived (e.g. with the Roblox Studio MCP: workspace:WaitForChild(name,
30)) and check Studio's log for errors.
"""
import argparse
import ctypes
import os
import sys
import time

from pywinauto import findwindows

from . import assets
from .studio import StudioError, StudioWindow, activate, close, find, owner, pick, post_click, uia, user32

# The file dialog's "All Supported Files"
MESHES = {".fbx", ".obj", ".gltf", ".glb"}
MEDIA = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".tga",  # images
         ".ogg", ".mp3", ".flac", ".wav",  # audio
         ".mp4", ".mov"}  # video
EXTENSIONS = MESHES | MEDIA
NO_PREVIEW_AFTER = 15  # s after the file dialog closes: a non-mesh file got no Import Preview
IGNORED_AFTER = 5  # s after a background click on Import with nothing happening: Studio ignored it
BETWEEN = 3  # s between imports, so the Import Queue keeps up
IMPORT_ACTION_ID = "RBXMainWindow.meshImporterAction"  # File > "Import" (older Studio builds)
FILE_DLG_CLASS = "#32770"
FILE_EDIT_ID, FILE_OPEN_ID = "1148", "1"  # standard Win32 file dialog ids
# RustyFiles replaces the Windows file dialog with a window of its own process (not owned by
# Studio's), with a File name Edit (id 1001) and Open (id 1) visible to UI Automation.
PICKER_CLASS, PICKER_TITLE, PICKER_EDIT_ID = "Zed::Window", r".* - rustyfiles$", "1001"
FOCUS_WAIT = 120  # s to wait for the user to click Studio, with wait_for_click
PREVIEW_TITLE = "Import Preview"
# The Import Preview contents are drawn by Roblox (a QEngineWidget), invisible to UI Automation.
# So the Import button is located relative to the window's bottom-right corner and only clicked
# once the pixel there is blue (enabled: ~(51,95,255), lighter under the mouse; disabled is grey).
# ponytail: breaks if Roblox moves the button; re-measure.
IMPORT_BTN_FROM_BR = (85, 40)
# Several files go to the Import Queue panel (a dock panel, id ending "rbxm_Import Queue", or
# floating as a window of that title). Its button is the only wide, tall blue block in its top bar
# (file paths below are blue text): "Start Import" (dim when nothing's enabled), then "Stop Import"
# in the same blue while importing, so a click is seen as taken by the rest of the panel changing.
# ponytail: the button's found by colour; tune BUTTON_MIN_* if Studio restyles it.
QUEUE_TITLE, QUEUE_ID = "Import Queue", "rbxm_Import Queue"
QUEUE_TOP_BAR, BUTTON_MIN_W, BUTTON_MIN_H = 160, 40, 12
BATCH = 20  # files per file dialog: the File name box is one line of quoted paths

STRAY_MENU, STRAY = "RBX::Studio::detail::Menu", {"RBX::Studio::detail::Menu", "SysShadow"}
# ^ a menu left open by the last import (SysShadow is its drop shadow)


class ImportFailed(StudioError):
    pass


def fail(msg):
    raise ImportFailed(msg)


def find_child(el, **want):
    for c in el.children():
        ei = c.element_info
        if all(getattr(ei, k) == v for k, v in want.items()):
            return c
    return None


def child(el, **want):
    return find_child(el, **want) or fail(f"control not found: {want} under {el.element_info.name!r}")


def press(target, keys, focus):
    """Press `keys` on the real keyboard, only once `target` is the foreground window, so no key
    lands in another window (such as Studio's start page)."""
    from pywinauto.keyboard import send_keys

    activate(target, focus)
    if user32.GetForegroundWindow() != target.handle:
        fail(f"{target} lost the focus before {keys!r} could be pressed; nothing was pressed")
    send_keys(keys)


def open_importer(studio, target, allow_input, focus):
    """Import's shortcut, Ctrl+M (the real keyboard). Without input, File > Import through UI
    Automation, which only older Studio builds allow: newer ones draw the menu themselves."""
    if allow_input:
        press(target, "^m", focus)  # Import applies to the place in Studio's active window
        return
    activate(target, focus)
    # Walk children explicitly: a descendant search crawls the whole Explorer tree.
    topbar = child(studio, automation_id="RBXMainWindow.studioTopBar")
    menubar = find_child(topbar, control_type="MenuBar")
    file_menu = menubar and find_child(menubar, name="File", control_type="MenuItem")
    if file_menu:
        file_menu.expand()
        popup = wait_for("File menu", 5, lambda: file_menu.children())[0]
        item = find_child(popup, automation_id=IMPORT_ACTION_ID)
        if item:
            item.invoke()
            return
        file_menu.collapse()
    fail("this Studio's File menu can't be used without the real keyboard (for Ctrl+M); "
         "allow input to import")


def wait_for(what, timeout, fn):
    end = time.time() + timeout
    while time.time() < end:
        r = fn()
        if r:
            return r
        time.sleep(0.25)
    fail(f"timed out after {timeout}s waiting for {what}")


def settles(timeout, fn):
    """Whether fn() turns true within `timeout` s (wait_for without failing)."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.25)
    return False


def windows(pid):
    return findwindows.find_windows(process=pid, backend="win32", top_level_only=True, visible_only=True)


def titles(pid, skip):
    infos = [uia(h).element_info for h in windows(pid) if h not in skip]
    return [ei.name or ei.class_name for ei in infos]


def pixel(x, y):
    dc = ctypes.windll.user32.GetDC(0)
    c = ctypes.windll.gdi32.GetPixel(dc, x, y)
    ctypes.windll.user32.ReleaseDC(0, dc)
    return c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF


def blue(c):
    r, g, b = c
    return b > 200 and b - r > 90 and b - g > 50


def button_in(im):
    """Centre (x, y) of the widest run of blue pixels in image `im` that's at least BUTTON_MIN_H
    rows tall (a button, not a focus outline or link text), or None."""
    px, best = im.load(), None
    for y in range(im.height - BUTTON_MIN_H):
        run = 0
        for x in range(im.width):
            run = run + 1 if blue(px[x, y]) else 0
            if run >= BUTTON_MIN_W and (best is None or run > best[0]):
                cx = x - run // 2
                if all(blue(px[cx, y + d]) for d in range(BUTTON_MIN_H)):
                    best = (run, cx, y + BUTTON_MIN_H // 2)
    return best and best[1:]


def grab(r):
    from PIL import ImageGrab

    return ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True).convert("RGB")


def blue_button(r):
    """Screen centre of the enabled (blue) button in the top bar of the queue at rect `r`, or None."""
    im = grab(r)
    xy = button_in(im.crop((0, 0, im.width, min(QUEUE_TOP_BAR, im.height))))
    return xy and (r.left + xy[0], r.top + xy[1])


def rows(r, by):
    """The queue at rect `r` as on screen, below its top bar (whose button is at height `by`)."""
    im = grab(r)
    return im.crop((0, by - r.top + 30, im.width, im.height)).tobytes()


def find_queue(studio, pid, skip):
    """The Import Queue panel: (UIA element, the top-level window it's in), or None."""
    for h in windows(pid):  # floating
        if h not in skip and uia(h).element_info.name == QUEUE_TITLE:
            return uia(h), h
    stack = [(studio, 0)]  # docked; skip the Explorer tree and drawn widgets, which are big or opaque
    while stack:
        el, d = stack.pop()
        for c in el.children():
            ei = c.element_info
            aid = ei.automation_id or ""
            if aid.endswith(QUEUE_ID):
                return c, studio.handle
            if d < 6 and ei.class_name != "RBX::Studio::QEngineWidget" and "Explorer" not in aid:
                stack.append((c, d + 1))
    return None


def check_file(path: str) -> str:
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        fail(f"no such file: {path}")
    if os.path.splitext(path)[1].lower() not in EXTENSIONS:
        fail(f"Studio's importer takes {' '.join(sorted(EXTENSIONS))} files, not {path}")
    return path


def import_many(paths: list[str], window: str = "", allow_input: bool = True, on_file=None,
                wait_for_click: bool = False) -> str:
    """Import every file `paths` names (see assets.expand) into the Studio window `window` picks:
    the files of each folder together (up to BATCH per file dialog), stopping at the first failure.
    on_file(index, count, names) is called before each file dialog. Returns a line per dialog;
    raises StudioError, saying what got imported before it."""
    try:  # all checked before Studio is touched
        files = assets.expand(paths, EXTENSIONS)
    except ValueError as e:
        fail(str(e))
    folders = {}
    for f in files:
        folders.setdefault(os.path.dirname(f), []).append(f)
    groups = [fs[i:i + BATCH] for fs in folders.values() for i in range(0, len(fs), BATCH)]
    done, n = [], 0
    for i, group in enumerate(groups):
        names = ", ".join(map(os.path.basename, group))
        if on_file:
            on_file(n, len(files), names)
        if i:
            time.sleep(BETWEEN)
        try:
            done.append(import_files(group, window, allow_input, wait_for_click))
        except StudioError as e:
            if not done:
                raise
            left = [f for g in groups[i + 1:] for f in g]
            msg = f"imported {n} of {len(files)}, then {names} failed: {e}\n" + "\n".join(done)
            if left:
                msg += "\nnot tried: " + ", ".join(left)
            raise ImportFailed(msg) from None
        n += len(group)
    return "\n".join(done)


def import_files(paths: list[str], window: str = "", allow_input: bool = True,
                 wait_for_click: bool = False) -> str:
    """Import `paths` (several must share a folder) through one file dialog of the importer of
    the Studio window `window` picks; returns a summary, raises StudioError (ImportFailed once it's
    started). allow_input: fall back to the real mouse and keyboard if Studio ignores the
    background ones. wait_for_click: wait up to FOCUS_WAIT s for the user to click Studio when
    Windows won't bring it to the front."""
    paths = [check_file(p) for p in paths]
    if len({os.path.dirname(p) for p in paths}) != 1:
        fail("files picked together must share a folder")
    path = paths[0]
    focus = FOCUS_WAIT if wait_for_click else 5
    ext = os.path.splitext(path)[1].lower()
    t0 = time.time()

    found = find()
    target = pick(window, found)
    main_h, pid = target.handle, target.pid
    # Other places' main windows in the same process aren't in the way.
    mains = {w.handle for w in found if w.pid == pid}
    mains |= {h for h in windows(pid) if uia(h).element_info.name == QUEUE_TITLE}  # a floating queue
    others = {w.handle: w for w in found if w.handle != main_h}

    def check_owner(h, what):
        """Fail (cancelling it) if Studio opened `h` for another place's window."""
        wrong = others.get(owner(h))
        if wrong:
            close(h)
            fail(f"Studio opened the {what} for {wrong} instead of {target}, so it was cancelled; "
                 "try again")
    studio = uia(main_h)
    extra = titles(pid, mains)
    if extra and set(extra) <= STRAY:  # close it and carry on
        for h in windows(pid):
            ei = uia(h).element_info
            if h not in mains and (ei.name or ei.class_name) == STRAY_MENU:
                close(h)
        if not settles(1, lambda: not titles(pid, mains)) and allow_input:
            press(target, "{ESC}", focus)  # to this window, not whichever Studio has the focus
            time.sleep(0.5)
        extra = titles(pid, mains)
    if extra:
        fail(f"Studio already has another window open (close it first): {extra}")

    def pickers():
        return findwindows.find_windows(backend="win32", class_name=PICKER_CLASS, title_re=PICKER_TITLE,
                                        top_level_only=True, visible_only=True)
    old_pickers = set(pickers())

    if len(paths) > 1:  # its button would import what's waiting there too, or stop a running import
        activate(target, focus)  # on screen, to read the button
        q = find_queue(studio, pid, mains)
        if q and blue_button(q[0].rectangle()):
            fail("Studio's Import Queue already has files waiting or importing; let it finish or "
                 "clear it first")

    open_importer(studio, target, allow_input, focus)

    dlg_h = wait_for("the importer's file dialog", 15, lambda: findwindows.find_windows(
        process=pid, backend="win32", class_name=FILE_DLG_CLASS, visible_only=True)
        + [h for h in pickers() if h not in old_pickers])[0]
    check_owner(dlg_h, "file dialog")
    dlg = uia(dlg_h)
    combo = find_child(dlg, automation_id=FILE_EDIT_ID, control_type="ComboBox")
    edit = child(combo, control_type="Edit") if combo else child(dlg, automation_id=PICKER_EDIT_ID)
    edit.set_edit_text(path if len(paths) == 1 else " ".join(f'"{p}"' for p in paths))
    child(dlg, automation_id=FILE_OPEN_ID).invoke()
    if len(paths) > 1:
        return queue_import(paths, target, studio, pid, mains, dlg_h, allow_input, focus, t0)

    no_preview = object()
    dlg_closed = None

    def preview_or_error():
        nonlocal dlg_closed
        hs = [h for h in windows(pid) if h not in mains]
        for h in hs:
            if uia(h).element_info.name == PREVIEW_TITLE:
                return h
        if user32.IsWindowVisible(dlg_h):  # the file dialog is still open
            return None
        if hs:  # dialog gone, something other than the importer came up
            fail(f"Studio showed {titles(pid, mains)} instead of the Import Preview "
                 "(see it with studio_screenshot)")
        if ext in MEDIA:  # may have gone straight to the Import Queue
            dlg_closed = dlg_closed or time.time()
            if time.time() - dlg_closed > NO_PREVIEW_AFTER:
                return no_preview
        return None

    prev_h = wait_for("the Import Preview window", 60, preview_or_error)
    if prev_h is no_preview:
        return (f"handed {path} to {target}'s importer in {time.time() - t0:.1f}s; Studio showed no "
                "Import Preview for it, so its Import Queue takes it from here")
    check_owner(prev_h, "Import Preview")
    prev = uia(prev_h)
    # In front, as the Import button's state is read off the screen (no mouse involved).
    activate(StudioWindow(prev_h, pid, PREVIEW_TITLE), focus)
    r = prev.rectangle()
    bx, by = r.right - IMPORT_BTN_FROM_BR[0], r.bottom - IMPORT_BTN_FROM_BR[1]
    # The button greys out while the file loads (and stays grey if it can't be imported).
    wait_for("the Import button to be enabled", 60, lambda: blue(pixel(bx, by)))
    t_click = time.time()
    post_click(prev_h, bx, by)
    how = "in the background"
    # Taken: the preview closes, or the button greys out. Neither within a few seconds: ignored.
    if not settles(IGNORED_AFTER, lambda: prev_h not in windows(pid) or not blue(pixel(bx, by))):
        if not allow_input:
            close(prev_h)
            fail("Studio ignored the background click on Import, so the import was cancelled; "
                 "allow the real mouse to import this")
        prev.set_focus()
        prev.click_input(coords=(bx - r.left, by - r.top))
        how = "with the mouse (Studio ignored the background click)"

    def closed():
        hs = [h for h in windows(pid) if h not in mains]
        if prev_h in hs:
            return False
        if hs:
            fail(f"importer closed but Studio showed: {titles(pid, mains)}")
        return True

    wait_for("the import to finish (Import Preview to close)", 180, closed)
    return (f"imported {path} into {target} in {time.time() - t0:.1f}s "
            f"(import itself {time.time() - t_click:.1f}s; clicked Import {how})")


def queue_import(paths, target, studio, pid, mains, dlg_h, allow_input, focus, t0):
    """After the file dialog took several files: click Import in the Import Queue."""
    wait_for("the file dialog to take the files", 30, lambda: not user32.IsWindowVisible(dlg_h))
    el, top_h = wait_for("the Import Queue", 30, lambda: find_queue(studio, pid, mains))
    # In front, as the button is found by its colour on screen (no mouse involved).
    activate(target if top_h == target.handle else StudioWindow(top_h, pid, QUEUE_TITLE), focus)
    r = el.rectangle()
    # The button greys out while the files load.
    bx, by = wait_for("the Import Queue's Start Import button to be enabled", 60, lambda: blue_button(r))
    time.sleep(1)  # the rows settle
    before = rows(r, by)
    post_click(top_h, bx, by)
    how = "in the background"
    # Taken: the rows start importing (status, progress bar). The button turns into Stop Import, in
    # the same blue, so it can't tell; and it mustn't be clicked again.
    if not settles(IGNORED_AFTER, lambda: rows(r, by) != before):
        if not allow_input:
            fail("Studio ignored the background click on the Import Queue's Import; the files are "
                 "waiting there. Click Import, or allow the real mouse")
        top = uia(top_h)
        top.set_focus()
        tr = top.rectangle()
        top.click_input(coords=(bx - tr.left, by - tr.top))
        how = "with the mouse (Studio ignored the background click)"
    return (f"started importing {len(paths)} files from {os.path.dirname(paths[0])} into {target} in "
            f"{time.time() - t0:.1f}s through the Import Queue (clicked Start Import {how}); it "
            "finishes them from here")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="python -m mcp_tools.studio_import",
                                 description="Import files through Roblox Studio's importer.")
    ap.add_argument("paths", nargs="+", help="files, or folders to import every supported file in")
    ap.add_argument("--window", default="", help="which Studio window: place name, part of a title, or pid")
    ap.add_argument("--no-input", action="store_true",
                    help="never use the real mouse or keyboard (fail instead)")
    ap.add_argument("--wait-for-click", action="store_true",
                    help=f"if Studio can't be brought to the front, wait up to {FOCUS_WAIT}s for you to click it")
    args = ap.parse_args()
    try:
        print(import_many(args.paths, args.window, not args.no_input,
                          lambda i, n, f: print(f"[{i + 1}/{n}] {f}", file=sys.stderr), args.wait_for_click))
    except StudioError as e:
        sys.exit(f"import failed: {e}")
