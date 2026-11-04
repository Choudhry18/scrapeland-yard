"""Access to an iPhone over USB with Apple ImageCaptureCore.

ImageCaptureCore sends its callbacks to the main run loop of the process. Thus the server runs
this module as a child process, and sends one JSON line for each request. The child process
gets previews from the phone and never copies the full photos.
"""

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout

LOCKED = "Unlock your iPhone and tap Trust, then try again."
NOT_PLUGGED_IN = "No iPhone is plugged in."
RESTRICTED_WAIT = 15  # seconds that a request waits for a locked phone
STILLS = {"public.image", "public.heic", "public.heif", "public.jpeg", "public.png"}  # iOS 26 sends "public.image"


class PhoneError(Exception):
    pass


class Helper:
    """The server side: start the child process and wait for its replies."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._next = 0

    def call(self, op: str, timeout: float = 60, **args) -> dict:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = subprocess.Popen(
                    [sys.executable, "-m", __name__], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
                )
                self._proc.pending = {}
                threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
            proc = self._proc
            self._next += 1
            rid = self._next
            future = proc.pending[rid] = Future()
            proc.stdin.write(json.dumps({"id": rid, "op": op, **args}) + "\n")
            proc.stdin.flush()
        try:
            reply = future.result(timeout)
        except FutureTimeout:
            raise PhoneError("The phone did not answer in time.") from None
        finally:
            proc.pending.pop(rid, None)
        if "error" in reply:
            raise PhoneError(reply["error"])
        return reply

    @staticmethod
    def _read(proc):
        for line in proc.stdout:
            msg = json.loads(line)
            if future := proc.pending.get(msg["id"]):
                future.set_result(msg)
        for future in list(proc.pending.values()):
            future.set_result({"error": "The phone helper stopped. Try again."})


def file_key(asset_id: str | None, folder: str, name: str, taken: float | None, size: int) -> str:
    """Return a key for one file that stays the same when the phone connects again."""
    # File names can repeat after a restore of the phone, so the key also uses the asset ID or the date and size.
    if asset_id:
        return f"{asset_id}/{name}"
    return hashlib.sha1(f"{folder}/{name}|{taken}|{size}".encode()).hexdigest()


def main():
    """The child process: run ImageCaptureCore on the main thread."""
    import ImageCaptureCore as IC
    import objc
    from Foundation import NSObject
    from PyObjCTools import AppHelper

    out = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)  # framework messages go to stderr, so that they do not mix with the replies
    out_lock = threading.Lock()
    state = {"camera": None, "ready": False, "files": {}, "waiting": []}

    def reply(rid, **kw):
        with out_lock:
            out.write(json.dumps({"id": rid, **kw}) + "\n")
            out.flush()

    def seconds(date):
        return date.timeIntervalSince1970() if date is not None else None

    def describe(f) -> dict:
        folder = f.parentFolder().name() if f.parentFolder() else ""
        taken = seconds(f.exifCreationDate()) or seconds(f.creationDate())
        asset = f.originatingAssetID()
        return {
            "key": file_key(asset and str(asset), str(folder), str(f.name()), taken, int(f.fileSize())),
            "asset": asset and str(asset),
            "folder": str(folder),
            "name": str(f.name()),
            "uti": str(f.UTI() or ""),
            "taken": taken,
            "camera_date": f.exifCreationDate() is not None,
            "burst": f.burstUUID() and str(f.burstUUID()),
            "burst_picked": bool(f.burstPicked() or f.burstFavorite()),
        }

    def catalog() -> list[dict]:
        files, found = {}, []
        for f in state["camera"].mediaFiles() or []:
            d = describe(f)
            files[d["key"]] = f
            found.append(d)
        state["files"] = files
        return found

    def reset():
        state.update(ready=False, files={})
        for msg in state["waiting"]:
            reply(msg["id"], error=NOT_PLUGGED_IN)
        state["waiting"] = []

    def give_up(msg):
        if msg in state["waiting"]:
            state["waiting"].remove(msg)
            reply(msg["id"], error=LOCKED)

    def handle(msg):
        rid, op, cam = msg["id"], msg["op"], state["camera"]
        if op == "status":
            serial = cam and (cam.serialNumberString() or cam.persistentIDString() or cam.name())
            return reply(rid, name=cam and str(cam.name()), serial=serial and str(serial))
        if cam is None:
            return reply(rid, error=NOT_PLUGGED_IN)
        if cam.isAccessRestrictedAppleDevice() or not state["ready"]:
            # Each request waits until the phone sends its whole catalog.
            # A trusted, unlocked phone also stays restricted until the session opens.
            state["waiting"].append(msg)
            if not cam.hasOpenSession():
                cam.requestOpenSession()  # a phone that is not trusted shows "Trust This Computer?"
            if cam.isAccessRestrictedAppleDevice():
                AppHelper.callLater(RESTRICTED_WAIT, give_up, msg)
            return
        if op == "list":
            return reply(rid, files=catalog())
        if op == "thumb":
            f = state["files"].get(msg["key"])
            if f is None:
                return reply(rid, error="The photo is not on the phone.")

            def done(data, error):
                if data is None:
                    return reply(rid, error=f"The phone sent no preview: {error}")
                reply(rid, jpeg=base64.b64encode(bytes(data)).decode())

            f.requestThumbnailDataWithOptions_completion_({IC.ICImageSourceThumbnailMaxPixelSize: msg["size"]}, done)
            return
        if op == "delete":
            if IC.ICCameraDeviceCanDeleteOneFile not in (cam.capabilities() or []):
                return reply(rid, error="The phone does not allow deletes over USB.")
            items = {k: state["files"][k] for k in msg["keys"] if k in state["files"]}
            missing = [k for k in msg["keys"] if k not in items]
            failed_names = set()

            def failed(result):
                failed_names.update(str(item.name()) for item in (result or {}).values())

            def done(result, error):
                failed_keys = [k for k, f in items.items() if str(f.name()) in failed_names]
                deleted = [k for k in items if k not in failed_keys]
                reply(rid, deleted=deleted, missing=missing, failed=failed_keys, note=error and str(error))

            cam.requestDeleteFiles_deleteFailed_completion_(list(items.values()), failed, done)
            return
        reply(rid, error=f"Unknown operation {op}.")

    class Delegate(
        NSObject,
        protocols=[objc.protocolNamed("ICDeviceBrowserDelegate"), objc.protocolNamed("ICCameraDeviceDelegate")],
    ):
        @objc.typedSelector(b"v@:@@B")  # the protocol uses a C bool, not BOOL
        def deviceBrowser_didAddDevice_moreComing_(self, browser, device, more):
            if state["camera"] is None and device.type() & IC.ICDeviceTypeMaskCamera:
                state["camera"] = device
                device.setDelegate_(self)

        @objc.typedSelector(b"v@:@@B")
        def deviceBrowser_didRemoveDevice_moreGoing_(self, browser, device, more):
            if device == state["camera"]:
                state["camera"] = None
                reset()

        def deviceDidBecomeReadyWithCompleteContentCatalog_(self, device):
            state["ready"] = True
            catalog()
            waiting, state["waiting"] = state["waiting"], []
            for msg in waiting:
                handle(msg)

        def device_didOpenSessionWithError_(self, device, error):
            if error is not None and device.isAccessRestrictedAppleDevice() and state["waiting"]:
                # The first try often fails on an unlocked phone. give_up() stops the tries after RESTRICTED_WAIT.
                AppHelper.callLater(2, lambda: state["waiting"] and not device.hasOpenSession() and device.requestOpenSession())
                return
            if error is not None:
                for msg in state["waiting"]:
                    reply(msg["id"], error=f"The phone did not open a session: {error}")
                state["waiting"] = []

        def device_didCloseSessionWithError_(self, device, error):
            reset()

        def didRemoveDevice_(self, device):
            pass

        def cameraDevice_didAddItems_(self, camera, items):
            if state["ready"]:
                catalog()

        def cameraDevice_didRemoveItems_(self, camera, items):
            if state["ready"]:
                catalog()

        def cameraDevice_didReceiveThumbnail_forItem_error_(self, camera, thumbnail, item, error):
            pass

        def cameraDevice_didReceiveMetadata_forItem_error_(self, camera, metadata, item, error):
            pass

        def cameraDevice_didRenameItems_(self, camera, items):
            pass

        def cameraDeviceDidChangeCapability_(self, camera):
            pass

        def cameraDevice_didReceivePTPEvent_(self, camera, event):
            pass

        def cameraDeviceDidRemoveAccessRestriction_(self, device):
            waiting, state["waiting"] = state["waiting"], []
            for msg in waiting:
                handle(msg)

        def cameraDeviceDidEnableAccessRestriction_(self, device):
            reset()

    delegate = Delegate.alloc().init()
    browser = IC.ICDeviceBrowser.alloc().init()
    browser.setDelegate_(delegate)
    browser.setBrowsedDeviceTypeMask_(IC.ICDeviceTypeMaskCamera | IC.ICDeviceLocationTypeMaskLocal)
    browser.start()

    def read_requests():
        for line in sys.stdin:
            AppHelper.callAfter(handle, json.loads(line))
        os._exit(0)  # the server stopped

    threading.Thread(target=read_requests, daemon=True).start()
    AppHelper.runConsoleEventLoop(installInterrupt=True)


if __name__ == "__main__":
    main()
