"""WinMM MIDI backend for Windows without python-rtmidi.

`mido` needs python-rtmidi, which ships no wheel for CPython 3.14 and then wants MSVC to build.
This module talks to winmm.dll through ctypes instead: no compiler, no admin, nothing to install.
Only what the bridge needs: enumerate devices, receive short messages (notes, CC, pitch bend),
send short messages back (LED rings and button lamps).
"""
from __future__ import annotations

import ctypes
import queue
from ctypes import wintypes as w

winmm = ctypes.WinDLL("winmm")

CALLBACK_NULL = 0x00000000
CALLBACK_FUNCTION = 0x00030000
MIM_DATA = 0x3C3
MHDR_DONE = 0x00000001
MHDR_PREPARED = 0x00000002
MMSYSERR_NOERROR = 0


class MIDIHDR(ctypes.Structure):
    pass


MIDIHDR._fields_ = [
    ("lpData", ctypes.c_void_p),
    ("dwBufferLength", w.DWORD),
    ("dwBytesRecorded", w.DWORD),
    ("dwUser", ctypes.c_size_t),
    ("dwFlags", w.DWORD),
    ("dwOffset", w.DWORD),
    ("dwReserved", ctypes.c_size_t * 8),
    ("lpNext", ctypes.c_void_p),
    ("reserved", ctypes.c_size_t),
]

MIDIINPROC = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, w.UINT,
                                ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)


class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [("wMid", w.WORD), ("wPid", w.WORD), ("vDriverVersion", w.UINT),
                ("szPname", w.WCHAR * 32), ("dwSupport", w.DWORD)]


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [("wMid", w.WORD), ("wPid", w.WORD), ("vDriverVersion", w.UINT),
                ("szPname", w.WCHAR * 32), ("wTechnology", w.WORD), ("wVoices", w.WORD),
                ("wNotes", w.WORD), ("wChannelMask", w.WORD), ("dwSupport", w.DWORD)]


def _err(where: str, code: int) -> RuntimeError:
    buf = ctypes.create_unicode_buffer(256)
    winmm.midiInGetErrorTextW(code, buf, 256)
    return RuntimeError(f"{where} failed: {code} {buf.value}")


def list_inputs() -> list[str]:
    n = winmm.midiInGetNumDevs()
    names = []
    for i in range(n):
        caps = MIDIINCAPSW()
        if winmm.midiInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            names.append(caps.szPname)
    return names


def list_outputs() -> list[str]:
    n = winmm.midiOutGetNumDevs()
    names = []
    for i in range(n):
        caps = MIDIOUTCAPSW()
        if winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            names.append(caps.szPname)
    return names


def _parse(packed: int):
    """Packed WinMM short message -> the dict shape the bridge uses."""
    status = packed & 0xF0
    channel = (packed & 0x0F) + 1
    d1 = (packed >> 8) & 0x7F
    d2 = (packed >> 16) & 0x7F
    if status == 0x90:
        return {"type": "note_on" if d2 else "note_off", "channel": channel,
                "note": d1, "velocity": d2}
    if status == 0x80:
        return {"type": "note_off", "channel": channel, "note": d1, "velocity": d2}
    if status == 0xB0:
        return {"type": "control_change", "channel": channel, "control": d1, "value": d2}
    if status == 0xE0:
        pitch = ((d2 << 7) | d1) - 8192
        return {"type": "pitchwheel", "channel": channel, "pitch": pitch}
    return None


class WinMMBackend:
    """Enumerate, receive and send MIDI through winmm, no third-party modules."""

    def __init__(self, input_name: str = "", output_name: str = "",
                 input_index: int | None = None):
        ins, outs = list_inputs(), list_outputs()
        if input_index is not None:
            if not (0 <= int(input_index) < len(ins)):
                raise SystemExit(f"input_index {input_index} out of range; ports: {ins}")
            self.in_index = int(input_index)
            self.port_name = ins[self.in_index]
        else:
            match = [n for n in ins if input_name.lower() in n.lower()] if input_name else ins
            if not match:
                raise SystemExit(f"no MIDI input matching {input_name!r}; ports: {ins}")
            self.port_name = match[0]
            self.in_index = ins.index(match[0])

        self.queue: queue.Queue = queue.Queue()
        self.callbacks = 0          # every MIM_* delivered, data or not (diagnostics)
        self.raw_sink = None        # optional: called with (msg, param1, param2) for every callback
        self.handle = ctypes.c_void_p()
        self.callback = MIDIINPROC(self._on_message)      # keep the reference alive
        err = winmm.midiInOpen(ctypes.byref(self.handle), self.in_index,
                               self.callback, 0, CALLBACK_FUNCTION)
        if err:
            raise _err("midiInOpen", err)

        self.buffer = ctypes.create_string_buffer(4096)
        self.header = MIDIHDR()
        self.header.lpData = ctypes.cast(self.buffer, ctypes.c_void_p)
        self.header.dwBufferLength = len(self.buffer)
        self.header.dwFlags = 0
        size = ctypes.sizeof(MIDIHDR)
        err = winmm.midiInPrepareHeader(self.handle, ctypes.byref(self.header), size)
        if err:
            raise _err("midiInPrepareHeader", err)
        err = winmm.midiInAddBuffer(self.handle, ctypes.byref(self.header), size)
        if err:
            raise _err("midiInAddBuffer", err)
        err = winmm.midiInStart(self.handle)
        if err:
            raise _err("midiInStart", err)

        self.out = ctypes.c_void_p()
        self.has_out = False
        omatch = [n for n in outs if output_name.lower() in n.lower()] if output_name else outs
        if omatch:
            err = winmm.midiOutOpen(ctypes.byref(self.out), outs.index(omatch[0]),
                                    0, 0, CALLBACK_NULL)
            self.has_out = err == MMSYSERR_NOERROR

    def _on_message(self, handle, msg, instance, param1, param2):
        self.callbacks += 1
        if self.raw_sink is not None:
            self.raw_sink(msg, param1, param2)
        if msg == MIM_DATA:
            parsed = _parse(param1)
            if parsed:
                self.queue.put(parsed)

    def poll(self):
        try:
            return self.queue.get_nowait()
        except queue.Empty:
            return None

    def _short(self, status: int, data1: int, data2: int) -> None:
        if not self.has_out:
            return
        packed = (status & 0xFF) | ((data1 & 0x7F) << 8) | ((data2 & 0x7F) << 16)
        winmm.midiOutShortMsg(self.out, packed)

    def send_cc(self, channel: int, control: int, value: int) -> None:
        self._short(0xB0 | (channel - 1 & 0x0F), control, max(0, min(127, int(value))))

    def send_note(self, channel: int, note: int, value: int) -> None:
        self._short(0x90 | (channel - 1 & 0x0F), note, max(0, min(127, int(value))))

    def close(self) -> None:
        try:
            winmm.midiInStop(self.handle)
            winmm.midiInReset(self.handle)
            size = ctypes.sizeof(MIDIHDR)
            winmm.midiInUnprepareHeader(self.handle, ctypes.byref(self.header), size)
            winmm.midiInClose(self.handle)
        except Exception:
            pass
        if self.has_out:
            try:
                winmm.midiOutClose(self.out)
            except Exception:
                pass


if __name__ == "__main__":
    print("inputs :", list_inputs())
    print("outputs:", list_outputs())
