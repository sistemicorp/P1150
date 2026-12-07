# -*- coding: utf-8 -*-
"""
MIT License

PXXXX - Python ctypes wrapper around the pxxxx C DLL.

Mirrors the P1150 class API so existing application code requires
only minor changes (import + class name).
"""
import ctypes
import os
import sys
import json
import struct
import platform
import time
from dataclasses import dataclass
from threading import Lock, Event
import array
import collections
import threading
import traceback
import hashlib

# ------------------------------------------------------------------ #
# DLL location                                                         #
# ------------------------------------------------------------------ #
def _find_dll():
    """Locate the compiled pxxxx shared library."""
    here = os.path.dirname(__file__)
    candidates = []
    if sys.platform == "win32":
        names = ["pxxxx.dll"]
    elif sys.platform == "darwin":
        names = ["libpxxxx.dylib", "pxxxx.dylib"]
    else:
        names = ["libpxxxx.so", "pxxxx.so"]

    # Search order: pxxxx/ dir, pxxxx_dll/build, pxxxx_dll/build/Release
    search_dirs = [
        here,
        os.path.join(here, "..", "pxxxx_dll", "build"),
        os.path.join(here, "..", "pxxxx_dll", "build", "Release"),
        os.path.join(here, "..", "pxxxx_dll", "build", "Debug"),
    ]
    for d in search_dirs:
        for n in names:
            p = os.path.normpath(os.path.join(d, n))
            if os.path.isfile(p):
                return p

    raise FileNotFoundError(
        f"pxxxx DLL not found. Build pxxxx_dll with CMake first.\n"
        f"Searched in: {[os.path.normpath(d) for d in search_dirs]}"
    )

_lib = None
def _get_lib():
    global _lib
    if _lib is None:
        _lib = ctypes.CDLL(_find_dll())
        _setup_lib(_lib)
    return _lib

# ------------------------------------------------------------------ #
# ctypes structures                                                    #
# ------------------------------------------------------------------ #
PXXXX_MAX_SAMPLES = 250000   # must match pxxxx.h: sizes PxxxxAcqData
PXXXX_PORT_STR    = 64

class PxxxxAcqData(ctypes.Structure):
    _fields_ = [
        ("t",        ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("i",        ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("isnk",     ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("a0",       ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("d0",       ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("d1",       ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("d0s",      ctypes.c_uint8 * PXXXX_MAX_SAMPLES),
        ("n_samples",ctypes.c_int),
        # Optional extra current streams (e.g. P3260). Valid only when the
        # matching has_* flag is set; not low-pass filtered. Appended to match
        # the C struct's field order exactly.
        ("i2",       ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("i3",       ctypes.c_float * PXXXX_MAX_SAMPLES),
        ("has_i2",   ctypes.c_int),
        ("has_i3",   ctypes.c_int),
    ]

class PxxxxPing(ctypes.Structure):
    _fields_ = [
        ("app",         ctypes.c_char * 8),
        ("version",     ctypes.c_char * 64),
        ("serial",      ctypes.c_char * 32),
        ("serial_hash", ctypes.c_char * 16),
        ("model",       ctypes.c_char * 16),
        ("hwver",       ctypes.c_uint32),
        ("hs",          ctypes.c_int),
    ]

class PxxxxStatus(ctypes.Structure):
    _fields_ = [
        ("t_degc",    ctypes.c_float),
        ("acquiring", ctypes.c_int),
        ("vout",      ctypes.c_int),
        ("cal_done",  ctypes.c_int),
        ("probe",     ctypes.c_int),
        ("ovc_ma",    ctypes.c_int),
        ("err",       ctypes.c_uint32),
        ("err_act",   ctypes.c_uint32),
    ]

class PxxxxCalStatus(ctypes.Structure):
    _fields_ = [
        ("cal_done",  ctypes.c_int),
        ("progress",  ctypes.c_int),
        ("vout_set",  ctypes.c_int),
        ("vout",      ctypes.c_int),
        ("dacc",      ctypes.c_int),
        ("err",       ctypes.c_uint32),
        ("err_act",   ctypes.c_uint32),
        ("running",   ctypes.c_int),
    ]

MAX_CHANNELS = 6

class PxxxxError(ctypes.Structure):
    _fields_ = [
        ("err",        ctypes.c_uint32),
        ("err_act",    ctypes.c_uint32),
        ("err_ch",     ctypes.c_uint32 * MAX_CHANNELS),
        ("has_err_ch", ctypes.c_int),
    ]

class PxxxxVoutMetrics(ctypes.Structure):
    _fields_ = [
        ("max",  ctypes.c_int),
        ("min",  ctypes.c_int),
        ("step", ctypes.c_int),
        ("num_ch", ctypes.c_int),
    ]

PROBE_SEQ_STEPS = 3

class PxxxxProbeSeq(ctypes.Structure):
    _fields_ = [
        ("en",    ctypes.c_int),
        ("valid", ctypes.c_int),
        ("busy",  ctypes.c_int),
        ("seq",   ctypes.c_int * PROBE_SEQ_STEPS),
        ("ms",    ctypes.c_int * PROBE_SEQ_STEPS),
    ]

class PxxxxConnectResult(ctypes.Structure):
    # Keep in sync with pxxxx_connect_result_t in pxxxx.h
    _fields_ = [
        ("ping",   PxxxxPing),
        ("status", PxxxxStatus),
        ("uclog",  ctypes.c_char * 64),
    ]

# ------------------------------------------------------------------ #
# Callback types                                                       #
# ------------------------------------------------------------------ #
CB_ACQ_T      = ctypes.CFUNCTYPE(None, ctypes.POINTER(PxxxxAcqData), ctypes.c_void_p)
CB_ASYNC_T    = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_void_p)
CB_PROGRESS_T = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
CB_LOG_T      = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
CB_SHELL_T    = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_char), ctypes.c_int, ctypes.c_void_p)

# ------------------------------------------------------------------ #
# Library function signatures                                          #
# ------------------------------------------------------------------ #
def _setup_lib(lib):
    void_p = ctypes.c_void_p
    int_t  = ctypes.c_int

    lib.pxxxx_create.restype  = void_p
    lib.pxxxx_create.argtypes = []

    lib.pxxxx_destroy.restype  = None
    lib.pxxxx_destroy.argtypes = [void_p]

    lib.pxxxx_set_cb_acq.restype  = None
    lib.pxxxx_set_cb_acq.argtypes = [void_p, CB_ACQ_T, void_p]

    lib.pxxxx_set_cb_async.restype  = None
    lib.pxxxx_set_cb_async.argtypes = [void_p, CB_ASYNC_T, void_p]

    lib.pxxxx_set_cb_log.restype  = None
    lib.pxxxx_set_cb_log.argtypes = [void_p, CB_LOG_T, void_p]

    lib.pxxxx_set_cb_shell.restype  = None
    lib.pxxxx_set_cb_shell.argtypes = [void_p, CB_SHELL_T, void_p]

    lib.pxxxx_find_port.restype  = int_t
    lib.pxxxx_find_port.argtypes = [ctypes.c_char_p, ctypes.c_char_p, int_t]

    # ports is a char[max][PXXXX_PORT_STR] block; ctypes passes the buffer as a
    # plain pointer, so c_char_p is the right declaration for the array param.
    if hasattr(lib, "pxxxx_list_ports"):
        lib.pxxxx_list_ports.restype  = int_t
        lib.pxxxx_list_ports.argtypes = [ctypes.c_char_p, int_t]

    # Ethernet symbols. pxxxx/ is vendored into consuming repos by copying, so
    # a stale libpxxxx.so can end up beside a current PXXXX.py. Declaring these
    # unguarded would raise AttributeError here and break the entire module for
    # serial users too; degrade to "no network support" instead. Callers see it
    # as AttributeError from list_net_devices / set_log_callback.
    if hasattr(lib, "pxxxx_set_cb_log_global"):
        lib.pxxxx_set_cb_log_global.restype  = None
        lib.pxxxx_set_cb_log_global.argtypes = [CB_LOG_T, void_p]

    # devs is a char[max][PXXXX_PORT_STR] block; ctypes passes the buffer as a
    # plain pointer, so c_char_p is the right declaration for the array param.
    if hasattr(lib, "pxxxx_list_net_devices"):
        lib.pxxxx_list_net_devices.restype  = int_t
        lib.pxxxx_list_net_devices.argtypes = [ctypes.c_char_p, int_t, int_t]

    lib.pxxxx_connect.restype  = int_t
    lib.pxxxx_connect.argtypes = [void_p, ctypes.c_char_p]

    lib.pxxxx_ez_connect.restype  = int_t
    lib.pxxxx_ez_connect.argtypes = [
        void_p, ctypes.c_char_p, int_t,
        CB_PROGRESS_T, void_p,
        ctypes.POINTER(PxxxxConnectResult)
    ]

    lib.pxxxx_close.restype  = int_t
    lib.pxxxx_close.argtypes = [void_p]

    lib.pxxxx_is_connected.restype  = int_t
    lib.pxxxx_is_connected.argtypes = [void_p]

    lib.pxxxx_ping.restype  = int_t
    lib.pxxxx_ping.argtypes = [void_p, ctypes.POINTER(PxxxxPing)]

    lib.pxxxx_status.restype  = int_t
    lib.pxxxx_status.argtypes = [void_p, int_t, ctypes.POINTER(PxxxxStatus)]

    lib.pxxxx_vout_metrics.restype  = int_t
    lib.pxxxx_vout_metrics.argtypes = [void_p, int_t, ctypes.POINTER(PxxxxVoutMetrics)]

    lib.pxxxx_temperature_update.restype  = int_t
    lib.pxxxx_temperature_update.argtypes = [void_p]

    lib.pxxxx_set_vout.restype  = int_t
    lib.pxxxx_set_vout.argtypes = [void_p, int_t, int_t]

    lib.pxxxx_set_vout_rs.restype  = int_t
    lib.pxxxx_set_vout_rs.argtypes = [void_p, int_t, int_t]

    lib.pxxxx_set_vout_hard_connect.restype  = int_t
    lib.pxxxx_set_vout_hard_connect.argtypes = [void_p, int_t, int_t]

    lib.pxxxx_set_ovc.restype  = int_t
    lib.pxxxx_set_ovc.argtypes = [void_p, int_t, int_t]

    lib.pxxxx_set_cal_load.restype  = int_t
    lib.pxxxx_set_cal_load.argtypes = [void_p, ctypes.c_uint32]

    lib.pxxxx_set_cal_sweep.restype  = int_t
    lib.pxxxx_set_cal_sweep.argtypes = [void_p, int_t]

    lib.pxxxx_probe.restype  = int_t
    lib.pxxxx_probe.argtypes = [void_p, int_t, int_t, int_t, int_t]

    steps_t = ctypes.POINTER(int_t)
    lib.pxxxx_probe_seq_set.restype  = int_t
    lib.pxxxx_probe_seq_set.argtypes = [void_p, int_t, steps_t, steps_t]

    lib.pxxxx_probe_seq_get.restype  = int_t
    lib.pxxxx_probe_seq_get.argtypes = [void_p, ctypes.POINTER(PxxxxProbeSeq)]

    lib.pxxxx_probe_seq_run.restype  = int_t
    lib.pxxxx_probe_seq_run.argtypes = [void_p, int_t]

    lib.pxxxx_clear_error.restype  = int_t
    lib.pxxxx_clear_error.argtypes = [void_p]

    lib.pxxxx_led_blink.restype  = int_t
    lib.pxxxx_led_blink.argtypes = [void_p]

    lib.pxxxx_error_status.restype  = int_t
    lib.pxxxx_error_status.argtypes = [void_p, ctypes.POINTER(PxxxxError)]

    lib.pxxxx_cal_status.restype  = int_t
    lib.pxxxx_cal_status.argtypes = [void_p, ctypes.POINTER(PxxxxCalStatus)]

    lib.pxxxx_calibrate.restype  = int_t
    lib.pxxxx_calibrate.argtypes = [void_p, int_t, int_t]

    lib.pxxxx_set_timebase.restype  = int_t
    lib.pxxxx_set_timebase.argtypes = [void_p, int_t]

    lib.pxxxx_adc_sample_rate.restype  = int_t
    lib.pxxxx_adc_sample_rate.argtypes = [void_p]

    lib.pxxxx_set_trigger.restype  = int_t
    lib.pxxxx_set_trigger.argtypes = [void_p, int_t, int_t, int_t, ctypes.c_float]

    lib.pxxxx_acquisition_start.restype  = int_t
    lib.pxxxx_acquisition_start.argtypes = [void_p, int_t]

    lib.pxxxx_acquisition_stop.restype  = int_t
    lib.pxxxx_acquisition_stop.argtypes = [void_p]

    lib.pxxxx_acquisition_complete.restype  = int_t
    lib.pxxxx_acquisition_complete.argtypes = [void_p, ctypes.POINTER(int_t)]

    lib.pxxxx_acquisition_get_data.restype  = int_t
    lib.pxxxx_acquisition_get_data.argtypes = [void_p, ctypes.POINTER(PxxxxAcqData)]

    lib.pxxxx_bootloader_init.restype  = int_t
    lib.pxxxx_bootloader_init.argtypes = [void_p, ctypes.POINTER(int_t)]

    lib.pxxxx_bootloader_block.restype  = int_t
    lib.pxxxx_bootloader_block.argtypes = [void_p, ctypes.c_char_p, int_t]

    lib.pxxxx_bootloader_done.restype  = int_t
    lib.pxxxx_bootloader_done.argtypes = [void_p]

    lib.pxxxx_reset.restype  = int_t
    lib.pxxxx_reset.argtypes = [void_p, int_t]

    lib.pxxxx_cmd.restype  = int_t
    lib.pxxxx_cmd.argtypes = [void_p, ctypes.c_char_p, ctypes.c_char_p, int_t]

    lib.pxxxx_shell_write.restype  = int_t
    lib.pxxxx_shell_write.argtypes = [void_p, ctypes.c_char_p, int_t]

    lib.pxxxx_uclog_load.restype  = int_t
    lib.pxxxx_uclog_load.argtypes = [void_p, ctypes.c_char_p, int_t]

    lib.pxxxx_version.restype  = ctypes.c_char_p
    lib.pxxxx_version.argtypes = []


# ------------------------------------------------------------------ #
# Port discovery (standalone, no device needed)                        #
# ------------------------------------------------------------------ #
def list_ports(max_ports: int = 16) -> list[str]:
    """List every serial port with a PXXXX device attached.

    Uses the DLL's own USB enumeration, so no pyserial is required. Falls back
    to pyserial only for a stale DLL that predates pxxxx_list_ports.
    """
    lib = _get_lib()

    if hasattr(lib, "pxxxx_list_ports"):
        buf = ctypes.create_string_buffer(max_ports * PXXXX_PORT_STR)
        n = lib.pxxxx_list_ports(buf, max_ports)
        if n <= 0:
            return []
        raw = buf.raw
        return [raw[i * PXXXX_PORT_STR:(i + 1) * PXXXX_PORT_STR]
                   .split(b"\0", 1)[0].decode(errors="replace")
                for i in range(n)]

    try:
        import serial.tools.list_ports as lp
    except ImportError:
        return []
    return [p.device for p in lp.comports()
            if p.vid == PXXXX_USB_VID and p.pid == PXXXX_USB_PID]


def get_port_from_sn(sn: str | None = None, list_all: bool = False):
    """Find COM/tty port for a P1150 device by serial number."""
    lib = _get_lib()
    port_buf = ctypes.create_string_buffer(PXXXX_PORT_STR)

    if list_all:
        return list_ports()

    if sn is None:
        raise ValueError("sn must be provided")

    rc = lib.pxxxx_find_port(sn.encode(), port_buf, PXXXX_PORT_STR)
    return port_buf.value.decode() if rc == 0 else None


def list_net_devices(timeout_ms: int = 1500, max_devs: int = 16) -> list[str]:
    """Discover Ethernet devices on the local network via mDNS/DNS-SD.

    Browses for "_uclog._tcp" and "_uclog._udp" for up to timeout_ms and returns
    a list of "tcp://<ip>:<port>" / "udp://<ip>:<port>" strings, each directly
    usable as PXXXX(port=...). The scheme reflects the service the device
    announced on - the P1150 family uses TCP, the P3260 uses UDP - so pass the
    string through unchanged rather than reconstructing it.

    Discovery queries every local IPv4 interface, so a device on a second NIC
    or a USB-Ethernet dongle is found too. Call set_log_callback() first (or
    set PXXXX_DEBUG=1) to see per-interface tracing when nothing turns up.
    Always returns [] in the WASM build, which is serial-only.
    """
    lib = _get_lib()
    buf = ctypes.create_string_buffer(max_devs * PXXXX_PORT_STR)
    n = lib.pxxxx_list_net_devices(buf, max_devs, int(timeout_ms))
    if n <= 0:
        return []
    raw = buf.raw
    return [raw[i * PXXXX_PORT_STR:(i + 1) * PXXXX_PORT_STR]
               .split(b"\0", 1)[0].decode(errors="replace")
            for i in range(n)]


# The C side keeps a bare function pointer, so the trampoline must outlive this
# call or ctypes will free it and the DLL will jump into freed memory.
_global_log_cb = None

def set_log_callback(logger=None) -> None:
    """Route the DLL's handle-less log output into a Python logger.

    Discovery (list_net_devices) runs before any PXXXX instance exists, so it
    cannot use the per-instance logger passed to PXXXX(logger=...). This
    installs a process-wide sink for it. Pass logger=None to detach.
    """
    global _global_log_cb
    lib = _get_lib()

    if logger is None:
        lib.pxxxx_set_cb_log_global(CB_LOG_T(0), None)
        _global_log_cb = None
        return

    def _on_log(level, msg_bytes, _user):
        if not msg_bytes:
            return
        msg = msg_bytes.decode("utf-8", errors="replace")
        if level == 0:   logger.info(msg)
        elif level == 1: logger.warning(msg)
        else:            logger.error(msg)

    _global_log_cb = CB_LOG_T(_on_log)
    lib.pxxxx_set_cb_log_global(_global_log_cb, None)


def version() -> str:
    """Return the DLL's own version string, e.g. "0.1-main"
    (git describe --tags + branch, baked in at build time)."""
    v = _get_lib().pxxxx_version()
    return v.decode() if isinstance(v, bytes) else v


PXXXX_USB_VID = 0x0483
PXXXX_USB_PID = 0xa430


# ------------------------------------------------------------------ #
# API constants dataclass (mirrors P1150API)                           #
# ------------------------------------------------------------------ #
@dataclass(frozen=True)
class PxxxxAPI:
    # Channel selection. Every channel-addressed call takes a 1-based ch,
    # default 1, which is what single-channel hardware (P1150/P1150D) is; the
    # DLL puts it on the wire. vout_metrics()["num_ch"] says how many there are.
    # PROBE_ALL_CHANNELS tells probe() to act on every channel at once, on
    # firmware that supports it.
    PROBE_ALL_CHANNELS = 0

    ACQUIRE_MODE_RUN    = "ACQUIRE_MODE_RUN"
    ACQUIRE_MODE_SINGLE = "ACQUIRE_MODE_SINGLE"
    ACQUIRE_MODE_LOGGER = "ACQUIRE_MODE_LOGGER"
    ACQUIRE_MODE_LIST   = [ACQUIRE_MODE_RUN, ACQUIRE_MODE_SINGLE, ACQUIRE_MODE_LOGGER]

    TRIG_SRC_NONE = "TRIG_SRC_NONE"
    TRIG_SRC_CUR  = "TRIG_SRC_CUR"
    TRIG_SRC_D0   = "TRIG_SRC_D0"
    TRIG_SRC_D0S  = "TRIG_SRC_D0S"
    TRIG_SRC_D1   = "TRIG_SRC_D1"
    TRIG_SRC_A0A  = "TRIG_SRC_A0A"
    TRIG_SRC_CUR2 = "TRIG_SRC_CUR2"   # optional extra current stream i2
    TRIG_SRC_CUR3 = "TRIG_SRC_CUR3"   # optional extra current stream i3
    TRIG_SRC_LIST = [TRIG_SRC_NONE, TRIG_SRC_CUR, TRIG_SRC_D0, TRIG_SRC_D0S,
                     TRIG_SRC_D1, TRIG_SRC_A0A, TRIG_SRC_CUR2, TRIG_SRC_CUR3]

    TRIG_POS_CENTER = "TRIG_POS_CENTER"
    TRIG_POS_LEFT   = "TRIG_POS_LEFT"
    TRIG_POS_RIGHT  = "TRIG_POS_RIGHT"
    TRIG_POS_LIST   = [TRIG_POS_CENTER, TRIG_POS_LEFT, TRIG_POS_RIGHT]

    TRIG_SLOPE_RISE   = "TRIG_SLOPE_RISE"
    TRIG_SLOPE_FALL   = "TRIG_SLOPE_FALL"
    TRIG_SLOPE_EITHER = "TRIG_SLOPE_EITHER"
    TRIG_SLOPE_LIST   = [TRIG_SLOPE_RISE, TRIG_SLOPE_FALL, TRIG_SLOPE_EITHER]

    TBASE_SPAN_10MS  = "TBASE_SPAN_10MS"
    TBASE_SPAN_20MS  = "TBASE_SPAN_20MS"
    TBASE_SPAN_50MS  = "TBASE_SPAN_50MS"
    TBASE_SPAN_100MS = "TBASE_SPAN_100MS"
    TBASE_SPAN_200MS = "TBASE_SPAN_200MS"
    TBASE_SPAN_500MS = "TBASE_SPAN_500MS"
    TBASE_SPAN_1S    = "TBASE_SPAN_1S"
    TBASE_SPAN_2S    = "TBASE_SPAN_2S"
    TBASE_SPAN_5S    = "TBASE_SPAN_5S"
    TBASE_SPAN_10S   = "TBASE_SPAN_10S"
    TBASE_SPAN_LIST  = [TBASE_SPAN_10MS, TBASE_SPAN_20MS, TBASE_SPAN_50MS,
                        TBASE_SPAN_100MS, TBASE_SPAN_200MS, TBASE_SPAN_500MS,
                        TBASE_SPAN_1S, TBASE_SPAN_2S, TBASE_SPAN_5S, TBASE_SPAN_10S]

    DEMO_CAL_LOAD_NONE = "DEMO_CAL_LOAD_NONE"
    DEMO_CAL_LOAD_2M   = "DEMO_CAL_LOAD_2M_"
    DEMO_CAL_LOAD_200K = "DEMO_CAL_LOAD_200K_"
    DEMO_CAL_LOAD_20K  = "DEMO_CAL_LOAD_20K_"
    DEMO_CAL_LOAD_2K   = "DEMO_CAL_LOAD_2K_"
    DEMO_CAL_LOAD_400  = "DEMO_CAL_LOAD_400_"
    DEMO_CAL_LOAD_200  = "DEMO_CAL_LOAD_200_"
    DEMO_CAL_LOAD_100  = "DEMO_CAL_LOAD_100_"
    DEMO_CAL_LOAD_40   = "DEMO_CAL_LOAD_40_"
    DEMO_CAL_LOAD_20   = "DEMO_CAL_LOAD_20_"
    DEMO_CAL_LOAD_10   = "DEMO_CAL_LOAD_10_"

    ERROR_NONE          = 0
    ERROR_I2C           = (1 << 0)
    ERROR_HAL           = (1 << 1)
    ERROR_INIT          = (1 << 2)
    ERROR_INIT_TMP      = (1 << 3)
    ERROR_INIT_VMAIN    = (1 << 4)
    ERROR_INIT_ADC      = (1 << 5)
    ERROR_INIT_USBPD    = (1 << 6)
    ERROR_TEMPERATURE   = (1 << 8)
    ERROR_VOUT_FAILURE  = (1 << 9)
    ERROR_CAL           = (1 << 10)
    ERROR_PROBE_CON     = (1 << 11)
    ERROR_SRC_CURRENT   = (1 << 12)
    ERROR_SNK_CURRENT   = (1 << 13)

    ERROR_ACT_DISCONNECT = (1 << 0)
    ERROR_ACT_RESET      = (1 << 1)
    ERROR_ACT_LOCKOUT    = (1 << 2)
    ERROR_ACT_SENDLOG    = (1 << 3)


# ------------------------------------------------------------------ #
# String ↔ integer mapping helpers                                     #
# ------------------------------------------------------------------ #
_TBASE_MAP = {
    "TBASE_SPAN_10MS":  0, "TBASE_SPAN_20MS":  1, "TBASE_SPAN_50MS":  2,
    "TBASE_SPAN_100MS": 3, "TBASE_SPAN_200MS": 4, "TBASE_SPAN_500MS": 5,
    "TBASE_SPAN_1S":    6, "TBASE_SPAN_2S":    7, "TBASE_SPAN_5S":    8,
    "TBASE_SPAN_10S":   9,
}
_TRIG_SRC_MAP = {
    "TRIG_SRC_NONE": 0, "TRIG_SRC_CUR": 1, "TRIG_SRC_D0": 2,
    "TRIG_SRC_D0S":  3, "TRIG_SRC_D1":  4, "TRIG_SRC_A0A": 5,
    "TRIG_SRC_CUR2": 6, "TRIG_SRC_CUR3": 7,
}
_TRIG_POS_MAP = {
    "TRIG_POS_CENTER": 0, "TRIG_POS_LEFT": 1, "TRIG_POS_RIGHT": 2,
}
_TRIG_SLOPE_MAP = {
    "TRIG_SLOPE_RISE": 0, "TRIG_SLOPE_FALL": 1, "TRIG_SLOPE_EITHER": 2,
}
_ACQUIRE_MAP = {
    "ACQUIRE_MODE_RUN": 0, "ACQUIRE_MODE_SINGLE": 1, "ACQUIRE_MODE_LOGGER": 2,
}
_LOAD_MAP = {
    "DEMO_CAL_LOAD_NONE":  0x000,
    "DEMO_CAL_LOAD_10_":   0x001,
    "DEMO_CAL_LOAD_20_":   0x002,
    "DEMO_CAL_LOAD_40_":   0x004,
    "DEMO_CAL_LOAD_100_":  0x100,
    "DEMO_CAL_LOAD_200_":  0x008,
    "DEMO_CAL_LOAD_400_":  0x200,
    "DEMO_CAL_LOAD_2K_":   0x010,
    "DEMO_CAL_LOAD_20K_":  0x020,
    "DEMO_CAL_LOAD_200K_": 0x040,
    "DEMO_CAL_LOAD_2M_":   0x080,
}


# ------------------------------------------------------------------ #
# Acquisition data return formats                                      #
# ------------------------------------------------------------------ #
# ACQ_FORMAT_LIST  - channels are Python lists of float (the default,
#                    matches the original P1150 contract, no numpy needed).
# ACQ_FORMAT_NUMPY - channels are float32 numpy arrays (zero per-element
#                    boxing; requires numpy to be installed).
ACQ_FORMAT_LIST  = "list"
ACQ_FORMAT_NUMPY = "numpy"
ACQ_FORMAT_LIST_ALL = [ACQ_FORMAT_LIST, ACQ_FORMAT_NUMPY]


# pxxxx_cmd's answer to an s:false reply, which it still hands back
_ERR_PROTOCOL = -4


# ------------------------------------------------------------------ #
# CRC-32C, for a Pulse Capture script's script_crc                     #
# ------------------------------------------------------------------ #
def _crc32c_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC32C = _crc32c_table()


def crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli, reflected, init and final XOR 0xFFFFFFFF): what a P3260
    reports as script_crc for a script of these bytes. crc32c(b"123456789") is
    0xE3069283."""
    c = 0xFFFFFFFF
    for b in data:
        c = (c >> 8) ^ _CRC32C[(c ^ b) & 0xFF]
    return c ^ 0xFFFFFFFF


# ------------------------------------------------------------------ #
# Helper: convert C acq struct → Python dict                           #
# ------------------------------------------------------------------ #
_ACQ_FLOAT_CHANNELS = ("t", "i", "isnk", "a0", "d0", "d1")


def _acq_snapshot(c_data: PxxxxAcqData) -> dict:
    """Copy the first n_samples of every channel out of the C struct as raw
    bytes: one memcpy per channel, ~1 ms at 250 000 samples. This is the only
    part of a capture's delivery that runs on the DLL's serial reader thread
    (see _AcqDelivery); the per-element conversion is left to _snap_to_dict.

    bytearray, not bytes, so numpy can wrap it writable without a second copy.
    The C buffer is reused once the callback returns, so it must be copied here.
    """
    n = c_data.n_samples

    def raw(field, width):
        return bytearray(memoryview(field).cast("B")[:n * width])

    ch = {k: raw(getattr(c_data, k), 4) for k in _ACQ_FLOAT_CHANNELS}
    # Optional extra current streams: include only when the device actually
    # streamed them (has_i2/has_i3), so clients can distinguish "no i2" from
    # "i2 == 0". Absent -> key omitted entirely.
    if c_data.has_i2:
        ch["i2"] = raw(c_data.i2, 4)
    if c_data.has_i3:
        ch["i3"] = raw(c_data.i3, 4)
    return {"ch": ch, "d0s": raw(c_data.d0s, 1)}


def _snap_to_dict(snap: dict, fmt: str = ACQ_FORMAT_LIST) -> dict:
    """The callback's dict, from an _acq_snapshot. Float channels are float32
    numpy arrays (ACQ_FORMAT_NUMPY) or lists of Python floats (ACQ_FORMAT_LIST);
    d0s is a list of single-character strings either way, matching the P1150
    contract."""
    if fmt == ACQ_FORMAT_NUMPY:
        import numpy as np  # deferred: only numpy clients pay the dependency
        # Wraps the snapshot's own bytearray: writable, and nothing else holds it
        conv = lambda b: np.frombuffer(b, dtype=np.float32)
    else:
        conv = lambda b: array.array("f", b).tolist()
    out = {k: conv(b) for k, b in snap["ch"].items()}
    out["d0s"] = list(snap["d0s"].decode("latin-1"))
    return out


def _acq_to_dict(c_data: PxxxxAcqData, fmt: str = ACQ_FORMAT_LIST) -> dict:
    return _snap_to_dict(_acq_snapshot(c_data), fmt)


# Captures queued for a callback that has not kept up. Past this the oldest is
# dropped (and logged): 8 full-length captures is ~70 MB.
_ACQ_QUEUE_MAX = 8


class _AcqDelivery:
    """Runs the acquisition callback on its own thread, not the DLL's reader.

    The DLL calls cb_acq on the thread that reads the serial port, and that
    thread reads nothing until the callback returns, while the device streams
    on at 2500 frames/s. Converting a 250 000-sample capture to lists alone
    took 112 ms (2026-11-30), which is most of the device's TX ring, before the
    application's own callback had done anything. So the reader thread now only
    snapshots the bytes and queues them; one worker thread, started on the
    first capture, converts them and calls the application in order.

    The callback therefore runs on the worker thread. It was never on the
    caller's thread before either, and from here it may also issue commands,
    which from the reader thread could never be answered.
    """

    def __init__(self, warn):
        self._warn = warn              # str -> None, called with the GIL only
        self._cv = threading.Condition()
        self._q = collections.deque()
        self._thread = None
        self._stop = False
        self.dropped = 0
        self._warned_at = 0.0

    def put(self, cb, fmt, snap) -> None:
        """Queue one capture. Called on the DLL's reader thread: never blocks."""
        drop = False
        with self._cv:
            if len(self._q) >= _ACQ_QUEUE_MAX:
                self._q.popleft()
                self.dropped += 1
                drop = True
            self._q.append((cb, fmt, snap))
            self._stop = False
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="pxxxx-acq",
                                                daemon=True)
                self._thread.start()
            self._cv.notify()
        now = time.monotonic()
        if drop and now - self._warned_at >= 1.0:
            self._warned_at = now
            self._warn(f"acquisition callback is not keeping up: {self.dropped} "
                       f"capture(s) dropped so far (queue holds {_ACQ_QUEUE_MAX})")

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._q and not self._stop:
                    self._cv.wait()
                if not self._q:
                    # Cleared under the lock, so a put() racing this exit
                    # starts a new worker instead of queueing behind this one
                    self._thread = None
                    return
                cb, fmt, snap = self._q.popleft()
            try:
                cb(_snap_to_dict(snap, fmt))
            except Exception:
                # What ctypes did when the callback ran on the reader thread
                traceback.print_exc()

    def stop(self, timeout: float = 5.0) -> None:
        """Deliver what is queued, then end the worker. Waits for it unless
        called from the callback itself."""
        with self._cv:
            self._stop = True
            self._cv.notify()
            t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)


# ------------------------------------------------------------------ #
# PXXXX - main class                                                   #
# ------------------------------------------------------------------ #
class PXXXX:
    """
    Drop-in replacement for P1150.P1150, backed by the pxxxx C DLL.

    `port` selects the transport by its form:
      - a serial device path: "COM7", "/dev/ttyACM0"
      - an Ethernet URI: "tcp://192.168.1.50:9000" or "udp://192.168.1.16:9000"
        (default port 9000). Use list_net_devices() to get these; the scheme is
        the device's choice, not a preference.

    Usage example::

        from pxxxx import PXXXX, PxxxxAPI, get_port_from_sn

        port = get_port_from_sn(sn="XXXX")
        dev  = PXXXX(port=port,
                     cb_uclog_async=my_async_cb,
                     cb_acquisition_get_data=my_acq_cb)
        success, details = dev.ez_connect(calibrate=True)

    The methods at the end of the class, from the "P3260 only" banner on, are
    for the P3260 and are not supported on a P1150 or P1150D.
    """

    @staticmethod
    def get_port_from_sn(sn=None, list_all=False):
        return get_port_from_sn(sn=sn, list_all=list_all)

    @staticmethod
    def list_ports(max_ports: int = 16) -> list[str]:
        """List every serial port with a PXXXX device attached."""
        return list_ports(max_ports=max_ports)

    @staticmethod
    def list_net_devices(timeout_ms: int = 1500, max_devs: int = 16) -> list[str]:
        """Discover Ethernet devices via mDNS; returns "tcp://" / "udp://" URIs."""
        return list_net_devices(timeout_ms=timeout_ms, max_devs=max_devs)

    @staticmethod
    def set_log_callback(logger=None) -> None:
        """Route the DLL's handle-less log output (discovery) into a logger."""
        set_log_callback(logger)

    @staticmethod
    def version() -> str:
        """Return the DLL's own version string, e.g. "0.1-main"."""
        return version()

    def __init__(self,
                 port: str = "COM1",
                 cb_uclog_async=None,
                 cb_acquisition_get_data=None,
                 logger=None,
                 acq_format: str = ACQ_FORMAT_LIST,
                 **_kw):
        # acq_format selects how acquisition channels are returned:
        #   ACQ_FORMAT_LIST  -> Python lists of float (default, no numpy)
        #   ACQ_FORMAT_NUMPY -> float32 numpy arrays (requires numpy)
        if acq_format not in ACQ_FORMAT_LIST_ALL:
            raise ValueError(
                f"acq_format must be one of {ACQ_FORMAT_LIST_ALL}, "
                f"got {acq_format!r}")

        self._lib  = _get_lib()
        self._lock = Lock()
        self._port = port
        self.connected = False
        self.logger    = logger
        self._acq_format = acq_format

        self._user_cb_async = cb_uclog_async
        self._user_cb_acq   = cb_acquisition_get_data
        self._acq_delivery  = _AcqDelivery(self._acq_warn)

        # Create native device handle
        self._dev = self._lib.pxxxx_create()
        if not self._dev:
            raise MemoryError("pxxxx_create() returned NULL")

        # Wire up callbacks — keep references so GC doesn't collect them
        self._c_acq = CB_ACQ_T(self._on_acq)
        self._lib.pxxxx_set_cb_acq(self._dev, self._c_acq, None)

        self._c_async = CB_ASYNC_T(self._on_async)
        self._lib.pxxxx_set_cb_async(self._dev, self._c_async, None)

        self._user_cb_shell = None
        self._c_shell = CB_SHELL_T(self._on_shell)
        self._lib.pxxxx_set_cb_shell(self._dev, self._c_shell, None)

        if logger:
            self._c_log = CB_LOG_T(self._on_log)
            self._lib.pxxxx_set_cb_log(self._dev, self._c_log, None)
        else:
            self._c_log = None

        # Connect immediately if port provided
        rc = self._lib.pxxxx_connect(self._dev, port.encode())
        self.connected = (rc == 0)

    # ---- internal callbacks ---------------------------------------- #

    def _on_acq(self, c_data_ptr, _user):
        # The DLL's serial reader thread: copy and hand off, nothing more
        cb = self._user_cb_acq
        if c_data_ptr and cb:
            self._acq_delivery.put(cb, self._acq_format,
                                   _acq_snapshot(c_data_ptr.contents))

    def _acq_warn(self, msg):
        if self.logger:
            self.logger.warning(msg)
        else:
            print(f"pxxxx: {msg}", file=sys.stderr)

    def _on_async(self, json_bytes, _user):
        if json_bytes and self._user_cb_async:
            try:
                data = json.loads(json_bytes.decode("utf-8", errors="replace"))
                self._user_cb_async(data)
            except Exception:
                pass

    def _on_shell(self, data_ptr, length, _user):
        if data_ptr and length > 0 and self._user_cb_shell:
            try:
                self._user_cb_shell(ctypes.string_at(data_ptr, length))
            except Exception:
                pass

    def _on_log(self, level, msg_bytes, _user):
        if msg_bytes and self.logger:
            msg = msg_bytes.decode("utf-8", errors="replace")
            if level == 0:   self.logger.info(msg)
            elif level == 1: self.logger.warning(msg)
            else:            self.logger.error(msg)

    # ---- public API ------------------------------------------------ #

    def is_connected(self) -> bool:
        return bool(self._lib.pxxxx_is_connected(self._dev))

    def set_callbacks(self,
                      cb_acquisition_get_data=None,
                      cb_uclog_async=None,
                      acq_format: str = None) -> None:
        """Attach or replace the callbacks and data format after construction.

        This exists so a caller that opened a connection to identify a device
        can keep that same connection for the session instead of closing it and
        opening a new one. Over Ethernet the handover is not free: the device
        serves one client at a time and will not re-learn its peer for about a
        second, so reopening inside that window leaves it still answering the
        socket that just went away.

        The native callbacks are registered once in __init__ and dispatch
        through the attributes set here, so there is nothing to re-register.
        An argument left as None keeps its current value.
        """
        if acq_format is not None:
            if acq_format not in ACQ_FORMAT_LIST_ALL:
                raise ValueError(
                    f"acq_format must be one of {ACQ_FORMAT_LIST_ALL}, "
                    f"got {acq_format!r}")
            self._acq_format = acq_format
        if cb_acquisition_get_data is not None:
            self._user_cb_acq = cb_acquisition_get_data
        if cb_uclog_async is not None:
            self._user_cb_async = cb_uclog_async

    def close(self) -> None:
        with self._lock:
            if self._dev:
                self._lib.pxxxx_close(self._dev)
                self.connected = False
        # After the DLL has stopped producing captures: deliver what is queued,
        # so no callback runs once close() has returned
        self._acq_delivery.stop()

    def __del__(self):
        if hasattr(self, '_acq_delivery'):
            self._acq_delivery.stop(timeout=0)
        if hasattr(self, '_dev') and self._dev:
            self._lib.pxxxx_destroy(self._dev)
            self._dev = None

    # ---- ez_connect ------------------------------------------------ #

    def ez_connect(self, calibrate=True, progress_callback=None):
        """Connect, auto-download firmware if needed, calibrate.

        Signature intentionally mirrors the old P1150.ez_connect so an
        application ports with an import change and nothing else. That is why
        the first parameter is positional and any truthy value means True:
        callers written against the old driver passed a serial number here, and
        they must keep working.
        """
        result = PxxxxConnectResult()
        prog_c = None
        if progress_callback:
            def _prog(pct, msg_bytes, _u):
                progress_callback(pct, msg_bytes.decode() if msg_bytes else "")
            prog_c = CB_PROGRESS_T(_prog)

        with self._lock:
            rc = self._lib.pxxxx_ez_connect(
                self._dev,
                self._port.encode(),
                int(bool(calibrate)),
                prog_c or CB_PROGRESS_T(0),
                None,
                ctypes.byref(result)
            )

        if rc != 0:
            return False, {"ERROR": f"ez_connect failed (rc={rc})"}

        self.connected = True
        ping = result.ping
        st   = result.status
        details = {
            "app":         ping.app.decode(),
            "version":     ping.version.decode(),
            "serial":      ping.serial.decode(),
            "serial_hash": ping.serial_hash.decode(),
            "model":       ping.model.decode(),
            "hwver":       ping.hwver,
            "hs":          bool(ping.hs),
            "t_degc":      st.t_degc,
            "acquiring":   bool(st.acquiring),
            "vout":        st.vout,
            "cal_done":    bool(st.cal_done),
            "probe":       bool(st.probe),
            "ovc_ma":      st.ovc_ma,
            "err":         st.err,
            "err_act":     st.err_act,
            "uclog":       result.uclog.decode(),
        }
        return True, details

    # ---- adc_sample_rate ------------------------------------------- #

    def adc_sample_rate(self):
        """The device's ADC rate in samples/s, from its last ping (125000 for a
        device that does not report one, e.g. a P1150). Never a constant: a
        P3260 on a61 0.4+ streams 250000."""
        with self._lock:
            return int(self._lib.pxxxx_adc_sample_rate(self._dev))

    # ---- ping ------------------------------------------------------ #

    def ping(self):
        with self._lock:
            p = PxxxxPing()
            rc = self._lib.pxxxx_ping(self._dev, ctypes.byref(p))
            if rc != 0: return False, None
            d = {
                "f":           "cmd_ping",
                "s":           True,
                "app":         p.app.decode(),
                "version":     p.version.decode(),
                "serial":      p.serial.decode(),
                "serial_hash": p.serial_hash.decode(),
                "model":       p.model.decode(),
                "hwver":       p.hwver,
                "hs":          bool(p.hs),
            }
            return True, [d]

    # ---- status ---------------------------------------------------- #

    def status(self, ch: int = 1):
        # vout, probe and ovc_ma are ch's; the rest is device-wide
        with self._lock:
            s = PxxxxStatus()
            rc = self._lib.pxxxx_status(self._dev, int(ch), ctypes.byref(s))
            if rc != 0: return False, None
            d = {
                "f": "cmd_status", "s": True,
                "t_degc": s.t_degc, "acquiring": bool(s.acquiring),
                "vout": s.vout, "cal_done": bool(s.cal_done),
                "probe": bool(s.probe), "ovc_ma": s.ovc_ma,
                "err": s.err, "err_act": s.err_act,
            }
            return True, [d]

    # ---- vout_metrics ---------------------------------------------- #

    def vout_metrics(self, ch: int = 1):
        # ch's range; the device may report one for all channels or one each
        with self._lock:
            m = PxxxxVoutMetrics()
            rc = self._lib.pxxxx_vout_metrics(self._dev, int(ch), ctypes.byref(m))
            if rc != 0: return False, None
            return True, [{"f": "cmd_vout_metrics", "s": True, "num_ch": m.num_ch,
                           "max": m.max, "min": m.min, "step": m.step}]

    # ---- temperature_update ---------------------------------------- #

    def temperature_update(self):
        with self._lock:
            rc = self._lib.pxxxx_temperature_update(self._dev)
            return rc == 0, [{"f": "cmd_temp102_trigger", "s": rc == 0}]

    # ---- set_vout -------------------------------------------------- #

    def set_vout(self, value_mv: int, ch: int = 1):
        with self._lock:
            rc = self._lib.pxxxx_set_vout(self._dev, int(ch), int(value_mv))
            return rc == 0, [{"f": "cmd_vout", "s": rc == 0}]

    # ---- set_vout_remote_sense ------------------------------------- #

    def set_vout_remote_sense(self, en: bool = False, ch: int = 1):
        with self._lock:
            rc = self._lib.pxxxx_set_vout_rs(self._dev, int(ch), int(bool(en)))
            return rc == 0, [{"f": "cmd_vout_rs", "s": rc == 0}]

    # ---- set_ovc --------------------------------------------------- #

    def set_ovc(self, value_ma: int, ch: int = 1):
        with self._lock:
            rc = self._lib.pxxxx_set_ovc(self._dev, int(ch), int(value_ma))
            return rc == 0, [{"f": "cmd_ovrcur", "s": rc == 0}]

    # ---- set_cal_load ---------------------------------------------- #

    def set_cal_load(self, loads: list = None):
        if loads is None:
            loads = [PxxxxAPI.DEMO_CAL_LOAD_NONE]
        mask = 0
        for load in loads:
            mask |= _LOAD_MAP.get(load, 0)
        with self._lock:
            rc = self._lib.pxxxx_set_cal_load(self._dev, ctypes.c_uint32(mask))
            return rc == 0, [{"f": "cmd_iload", "s": rc == 0}]

    # ---- set_cal_sweep --------------------------------------------- #

    def set_cal_sweep(self, sweep: bool = False):
        with self._lock:
            rc = self._lib.pxxxx_set_cal_sweep(self._dev, int(sweep))
            return rc == 0, [{"f": "cmd_iload_sweep", "s": rc == 0}]

    # ---- probe ----------------------------------------------------- #

    def probe(self, connect: bool = True, hard_connect: bool = False,
              rs_comp: bool = False, ch: int = 1):
        # ch: 1-based channel (default 1), or PxxxxAPI.PROBE_ALL_CHANNELS.
        with self._lock:
            rc = self._lib.pxxxx_probe(self._dev, int(ch), int(bool(connect)),
                                       int(bool(hard_connect)), int(bool(rs_comp)))
            return rc == 0, [{"f": "cmd_probe", "s": rc == 0}]

    # ---- error_status ---------------------------------------------- #

    def error_status(self):
        # err_ch[n] is channel n+1's; empty when the device sends none (a43)
        with self._lock:
            e = PxxxxError()
            rc = self._lib.pxxxx_error_status(self._dev, ctypes.byref(e))
            if rc != 0: return False, None
            return True, [{"f": "cmd_status", "s": True,
                           "err": e.err, "err_act": e.err_act,
                           "err_ch": list(e.err_ch) if e.has_err_ch else []}]

    # ---- clear_error ----------------------------------------------- #

    def clear_error(self):
        with self._lock:
            rc = self._lib.pxxxx_clear_error(self._dev)
            return rc == 0, [{"f": "cmd_error_clear", "s": rc == 0}]

    # ---- led_blink ------------------------------------------------- #

    def led_blink(self):
        with self._lock:
            rc = self._lib.pxxxx_led_blink(self._dev)
            return rc == 0, [{"f": "cmd_led_blink", "s": rc == 0}]

    # ---- cal_status ------------------------------------------------ #

    def cal_status(self):
        with self._lock:
            cs = PxxxxCalStatus()
            rc = self._lib.pxxxx_cal_status(self._dev, ctypes.byref(cs))
            if rc != 0: return False, None
            d = {
                "f": "cmd_cal_status", "s": True,
                "cal_done": bool(cs.cal_done), "progress": cs.progress,
                "vout_set": cs.vout_set, "vout": cs.vout, "dacc": cs.dacc,
                "err": cs.err, "err_act": cs.err_act,
                "running": bool(cs.running),
            }
            return True, [d]

    # ---- calibrate ------------------------------------------------- #

    def calibrate(self, force: bool = False, blocking: bool = True):
        with self._lock:
            rc = self._lib.pxxxx_calibrate(self._dev, int(force), int(blocking))
            return rc == 0, [{"f": "cmd_cal", "s": rc == 0}]

    # ---- set_timebase ---------------------------------------------- #

    def set_timebase(self, span: str):
        span_int = _TBASE_MAP.get(span)
        if span_int is None:
            return False, None
        with self._lock:
            rc = self._lib.pxxxx_set_timebase(self._dev, span_int)
            return rc == 0, None

    # ---- set_trigger ----------------------------------------------- #

    def set_trigger(self,
                    src: str = PxxxxAPI.TRIG_SRC_NONE,
                    pos: str = PxxxxAPI.TRIG_POS_LEFT,
                    slope: str = PxxxxAPI.TRIG_SLOPE_RISE,
                    level = 1,
                    ch: int = 1):
        # ch: 1-based channel (default 1). NOTE: the trigger is applied
        # client-side inside the DLL (pxxxx_set_trigger sends nothing to the
        # device), so ch is accepted for API uniformity/forward-compat but has
        # no effect yet. Per-channel triggering needs multi-channel ADC state
        # in the DLL once P3260 support lands.
        src_i   = _TRIG_SRC_MAP.get(src, 0)
        pos_i   = _TRIG_POS_MAP.get(pos, 1)
        slope_i = _TRIG_SLOPE_MAP.get(slope, 0)
        # D0S triggers on a character: the P1150 convention is level="A",
        # and the DLL takes it as its code in the float level.
        if isinstance(level, (str, bytes)):
            if len(level) != 1:
                return False, None
            level = ord(level)
        with self._lock:
            rc = self._lib.pxxxx_set_trigger(
                self._dev, src_i, pos_i, slope_i, ctypes.c_float(float(level)))
            return rc == 0, None

    # ---- acquisition_start ----------------------------------------- #

    def acquisition_start(self, mode: str):
        mode_i = _ACQUIRE_MAP.get(mode, 0)
        with self._lock:
            rc = self._lib.pxxxx_acquisition_start(self._dev, mode_i)
            return rc == 0, [{"f": "cmd_adc", "s": rc == 0}]

    # ---- acquisition_stop ------------------------------------------ #

    def acquisition_stop(self):
        with self._lock:
            rc = self._lib.pxxxx_acquisition_stop(self._dev)
            return rc == 0, [{"f": "cmd_adc", "s": rc == 0}]

    # ---- acquisition_complete -------------------------------------- #

    def acquisition_complete(self):
        trig = ctypes.c_int(0)
        rc = self._lib.pxxxx_acquisition_complete(self._dev, ctypes.byref(trig))
        return rc == 0, [{"triggered": bool(trig.value)}]

    # ---- acquisition_get_data -------------------------------------- #

    def acquisition_get_data(self):
        data = PxxxxAcqData()
        rc = self._lib.pxxxx_acquisition_get_data(self._dev, ctypes.byref(data))
        if rc != 0:
            return False, {"ERROR": "No data"}
        return True, _acq_to_dict(data, self._acq_format)

    # ---- bootloader ------------------------------------------------ #

    def bootloader_init(self):
        mtu = ctypes.c_int(256)
        rc = self._lib.pxxxx_bootloader_init(self._dev, ctypes.byref(mtu))
        return rc == 0, [{"f": "bl_init", "s": rc == 0, "mtu": mtu.value}]

    def bootloader_block(self, data: bytes):
        rc = self._lib.pxxxx_bootloader_block(self._dev, data, len(data))
        return rc == 0, [{"f": "bl_block", "s": rc == 0}]

    def bootloader_done(self):
        rc = self._lib.pxxxx_bootloader_done(self._dev)
        return rc == 0, [{"f": "bl_done", "s": rc == 0}]

    # ---- reset ----------------------------------------------------- #

    def reset(self, to_a70loader: bool = False) -> bool:
        """Reset the device; it reboots and re-enumerates over USB.

        to_a70loader=True reboots a P1150D into its a70 fallback loader, and a
        P3260 into its a74 fw_loader (same flag; a61 keeps the a70 name).
        The connection is always closed (the device does not reply).
        """
        with self._lock:
            rc = self._lib.pxxxx_reset(self._dev, int(bool(to_a70loader)))
            self.connected = False
        return rc == 0

    # ---- ucLog symbol table ---------------------------------------- #

    def uclog_load(self, data) -> int:
        """Decode this device's ucLog with the .logdata table ``data`` (bytes,
        or a path to read) — for firmware whose table is not embedded, e.g. a
        P3260 development build. Nothing checks it against the firmware: a table from
        another build decodes into the wrong messages.

        :return: formats loaded (> 0), or a negative error code
        """
        if isinstance(data, (str, os.PathLike)):
            with open(data, 'rb') as f:
                data = f.read()
        data = bytes(data)
        return self._lib.pxxxx_uclog_load(self._dev, data, len(data))

    # ---- cmd ------------------------------------------------------- #

    def cmd(self, cmd: dict) -> tuple[bool, list[dict] | None]:
        """Send raw command to target.

        :param cmd: {'f': 'cmd_*', 'key': value, ...}  (str, int, float, bool
                    and None values; no lists or dicts)
        :return: success <True/False>, result <list[dict]|None>

        A reply of s:false is (False, [reply]), with the device's reason in
        reply["error"] and reply["errno"]. (False, None) is no reply at all: a
        timeout, a lost link, or a command that could not be encoded. True means
        s:true, which is not always success: some commands (a61's Pulse Capture)
        reply s:true with "err" and "errno" when they ran and could not do what
        was asked.
        """
        json_cmd = json.dumps(cmd)
        rsp_buf = ctypes.create_string_buffer(16384)
        with self._lock:
            rc = self._lib.pxxxx_cmd(
                self._dev, json_cmd.encode(), rsp_buf, len(rsp_buf))
        if rc not in (0, _ERR_PROTOCOL):
            return False, None
        try:
            data = json.loads(rsp_buf.value.decode("utf-8"))
        except Exception:
            return False, None
        if rc != 0:
            return False, [data] if data else None
        return True, [data]


    # ================================================================== #
    # P3260 only (multi-channel, a61 firmware)                            #
    # ================================================================== #
    #
    # Everything below this point is for the P3260 and does nothing useful
    # on a P1150 or P1150D (a43 firmware). Methods above it work on every
    # PXXXX model; on a P1150 the channel argument they take is always 1.
    #
    # What a P1150 does when asked anyway:
    #   set_vout_hard_connect, probe_seq_*  - a43 has no such command: ok False
    #   set_shell_callback, shell_write     - a43 has no shell on port 61. The
    #                                         write is sent and returns True, a43
    #                                         logs "invalid port: 61", and the
    #                                         callback is never called
    #   capture_*                           - a43 has no Pulse Capture: ok False
    #
    # Kept together so a P1150 user can see where the shared API ends, and
    # so a new P3260-only method has an obvious place to go: add it here,
    # not among the shared methods above.


    # ---- set_vout_hard_connect ------------------------------------- #

    def set_vout_hard_connect(self, en: bool = False, ch: int = 1):
        # Multi-channel (P3xxx) devices only; P1xxx does not support it.
        # Stores ch's Hard Connect for its next connect that does not say -
        # a probe_seq_run, or the front panel. probe() always says, so this is
        # how Hard Connect is set on a probe-sequence member.
        with self._lock:
            rc = self._lib.pxxxx_set_vout_hard_connect(self._dev, int(ch), int(bool(en)))
            return rc == 0, [{"f": "cmd_vout_hard_connect", "s": rc == 0}]

    # ---- probe sequence (multi-channel only) ----------------------- #
    # probe_seq_set / probe_seq_get / probe_seq_run are only valid on
    # multi-channel PXXXX devices: P3xxx (e.g. P3260) supports them, P1xxx
    # (P1150, P1150D) does not, and they return False there.

    def probe_seq_set(self, en: bool = None, seq: list = None, ms: list = None):
        # Multi-channel (P3xxx) devices only; P1xxx does not support it.
        # Stores the sequence the front panel edits. None leaves that part as
        # it is; seq and ms are PROBE_SEQ_STEPS entries each, seq 1-based with
        # 0 for an unused step, ms the delay before each step (ms[0] is always
        # stored as 0). The device refuses duplicates, bad channels, delays
        # over 100 ms, and en=True against a sequence that is not valid.
        def steps(v):
            if v is None: return None
            if len(v) != PROBE_SEQ_STEPS:
                raise ValueError(f"expected {PROBE_SEQ_STEPS} steps, got {len(v)}")
            return (ctypes.c_int * PROBE_SEQ_STEPS)(*[int(x) for x in v])
        c_seq, c_ms = steps(seq), steps(ms)
        with self._lock:
            rc = self._lib.pxxxx_probe_seq_set(self._dev, -1 if en is None else int(bool(en)),
                                               c_seq, c_ms)
            return rc == 0, [{"f": "cmd_probe_seq_set", "s": rc == 0}]

    def probe_seq_get(self):
        # Multi-channel (P3xxx) devices only; P1xxx does not support it.
        # en: enabled; valid: would run; busy: a sequence is running now.
        with self._lock:
            q = PxxxxProbeSeq()
            rc = self._lib.pxxxx_probe_seq_get(self._dev, ctypes.byref(q))
            if rc != 0: return False, None
            return True, [{"f": "cmd_probe_seq_get", "s": True,
                           "en": bool(q.en), "valid": bool(q.valid), "busy": bool(q.busy),
                           "seq": list(q.seq), "ms": list(q.ms)}]

    def probe_seq_run(self, connect: bool = True):
        # Multi-channel (P3xxx) devices only; P1xxx does not support it.
        # True once queued, not once done: the outcome arrives through
        # cb_uclog_async as {"f": "asc_probe_seq", "s", "v", "step", "err"}.
        with self._lock:
            rc = self._lib.pxxxx_probe_seq_run(self._dev, int(bool(connect)))
            return rc == 0, [{"f": "cmd_probe_seq_run", "s": rc == 0}]

    # ---- shell (ucLog port 61) ------------------------------------- #

    def set_shell_callback(self, cb) -> None:
        """Receive the device shell's output as ``cb(data: bytes)``, in the
        chunks the firmware sent. None detaches. Called from the reader thread.
        """
        self._user_cb_shell = cb

    def shell_write(self, text) -> bool:
        """Send text to the device shell (P3260 / a61; the P1150 has none).

        Sent as given — a command line needs its own ``\\r``. Returns
        immediately; the reply arrives through ``set_shell_callback``.
        """
        data = text.encode() if isinstance(text, str) else bytes(text)
        rc = self._lib.pxxxx_shell_write(self._dev, data, len(data))
        return rc == 0

    # ---- Pulse Capture (P3260, a61) -------------------------------- #
    #
    # A 20 ms capture into device RAM (5000 samples at 250 kSPS, 1250 before
    # the trigger; a61 before 0.4 ran 125 kSPS: 2500 and 625), measured on the
    # device by a Lua script the test system uploads.
    # The script is held in RAM. Upload it after every power-up, unless it was
    # written to flash with capture_script_save (a61 769eff1), which loads it
    # at boot; and upload it again whenever a result's script_crc is not the
    # one capture_script_load returned.
    # Design, commands and the script's `cap` API: a61-P3260Z
    # docs/Pulse Capture.md; the measurement template is pulseCapture/lua/.
    #
    # Every method returns (ok, [reply]) like cmd(), and the reply is there
    # whenever the device sent one. ok is False for a command the device could
    # not take (s:false, with reply["error"] and reply["errno"]) and for one it
    # took and could not do (s:true, with reply["err"] and reply["errno"]):
    # busy, no capture, no script, a script that does not compile.

    CAPTURE_SCRIPT_CHUNK = 127      # script bytes per upload command: the firmware takes 254 hex chars
    CAPTURE_SCRIPT_MAX   = 32768
    CAPTURE_READ_BYTES   = 640      # most sample bytes in one cmd_adc_internal_read reply
    # numpy dtype per stream: currents float32 mA (nA before a61 0.5-1, issue #9; the same units
    # as acquisition data now), a0 uint16 mV, d01 uint8 (D0 bit 0, D1 bit 1)
    CAPTURE_DTYPE = {"i": "<f4", "i2": "<f4", "i3": "<f4", "a0": "<u2", "d01": "u1"}
    _CAPTURE_BYTES = {"i": 4, "i2": 4, "i3": 4, "a0": 2, "d01": 1}
    _CAPTURE_RUNNING = ("filling", "armed", "triggered", "measuring")

    def _capture_cmd(self, f: str, allow_err: bool = False, **kw):
        ok, rsp = self.cmd({"f": f, **kw})
        if rsp is None:
            return False, None
        return ok and (allow_err or not rsp[0].get("err")), rsp

    def capture_trigger(self, src: str = "none", level: float = None, edge: str = "rise"):
        """Set the trigger for the next captures (it persists, in RAM, until power-off).

        :param src: "none", "i", "i2", "i3", "a0", "d0" or "d1"
        :param level: mA for i/i2/i3 and mV for a0, a float; not used for d0/d1.
                      a61 before 0.5-1 (issue #9) took an integer in uA, and
                      would read this mA value as uA
        :param edge: "rise" or "fall"
        """
        kw = {"src": src}
        if src != "none":
            kw["edge"] = edge
            if level is not None:
                kw["level"] = float(level)
        return self._capture_cmd("cmd_adc_internal_trigger", **kw)

    def capture_start(self, to_ms: int = None):
        """Start a capture. With a trigger set, to_ms ends a capture that never
        triggers as "timeout"; without it, the capture waits until aborted.
        Refused while cmd_adc streaming is on (acquisition_start), and that in turn
        is refused while a capture runs."""
        kw = {"en": True}
        if to_ms is not None:
            kw["to_ms"] = int(to_ms)
        return self._capture_cmd("cmd_adc_internal", **kw)

    def capture_abort(self):
        return self._capture_cmd("cmd_adc_internal", en=False)

    def capture_status(self):
        """state (idle, filling, armed, triggered, done, timeout, measuring,
        measured, error), trig (625, or -1 for none), n, pre, and the trigger.

        "error" is a capture that finished with a dropped ADC block in its
        buffer, a firmware fault: its samples are discarded, the script does not
        run on it, and read and meas refuse with err "gap". The status reply
        carries that err too; here it describes the state rather than refusing
        the command, so it does not make ok False (capture_wait does)."""
        return self._capture_cmd("cmd_adc_internal_status", allow_err=True)

    def capture_wait(self, timeout_s: float = 10.0, poll_s: float = 0.02):
        """Poll capture_status until the capture and its measurement are over:
        "measured", or "done"/"timeout" when no script is loaded, or "idle" after
        an abort. ok is False, with the last status, if timeout_s passes first;
        the capture is left running (capture_abort ends it). ok is also False
        for "error", a capture with a gap, which is over but has nothing to
        read or measure."""
        t_end = time.monotonic() + timeout_s
        while True:
            ok, rsp = self.capture_status()
            if not ok:
                return ok, rsp
            state = rsp[0].get("state")
            if state == "error":
                return False, rsp
            if state not in self._CAPTURE_RUNNING:
                return True, rsp
            if time.monotonic() >= t_end:
                return False, rsp
            time.sleep(poll_s)

    def capture_read(self, src: str, off: int = 0, n: int = None):
        """One cmd_adc_internal_read: n samples of stream src from sample off, at
        most CAPTURE_READ_BYTES of them. The reply's "d" is the device's lowercase
        hex; capture_read_stream reads a whole stream and decodes it."""
        if n is None:
            n = self.CAPTURE_READ_BYTES // self._CAPTURE_BYTES[src]
        return self._capture_cmd("cmd_adc_internal_read", src=src, off=int(off), n=int(n))

    def capture_read_stream(self, src: str, n: int = None):
        """Read stream src of the last capture and decode it.

        :param src: "i", "i2", "i3" (float32, mA), "a0" (uint16, mV) or "d01"
                    (uint8, D0 bit 0, D1 bit 1)
        :param n: samples to read; default the capture's own count
        :return: (True, [{"f", "s", "src", "off": 0, "n", "data": numpy array}]),
                 or (False, [the reply that failed])
        """
        import numpy as np  # deferred: only numpy clients pay the dependency
        if n is None:
            ok, rsp = self.capture_status()
            if not ok:
                return ok, rsp
            n = int(rsp[0].get("n", 0))
            if n == 0:
                # No capture to read, or an aborted one: a read is how the
                # device says which ("no capture"), not an empty success
                ok, rsp = self.capture_read(src)
                if not ok:
                    return ok, rsp
        dtype = np.dtype(self.CAPTURE_DTYPE[src])
        per_read = self.CAPTURE_READ_BYTES // dtype.itemsize
        chunks, off = [], 0
        while off < n:
            ok, rsp = self.capture_read(src, off, min(per_read, n - off))
            if not ok:
                return ok, rsp
            r = rsp[0]
            d = bytes.fromhex(r.get("d", ""))
            if r.get("off") != off or not r.get("n") or len(d) != r["n"] * dtype.itemsize:
                return False, rsp
            chunks.append(np.frombuffer(d, dtype=dtype))
            off += r["n"]
        data = np.concatenate(chunks) if chunks else np.zeros(0, dtype=dtype)
        return True, [{"f": "cmd_adc_internal_read", "s": True, "src": src,
                       "off": 0, "n": len(data), "data": data}]

    def capture_script_load(self, script):
        """Upload a Lua measurement script, which replaces the one loaded.

        :param script: the script's text (str or bytes), or a path to it (a str
                       naming an existing file, or a path-like)
        :return: (ok, [the last reply]). It carries the device's script_crc and
                 len, and script_crc_expected, the CRC-32C of the text sent; ok
                 is False if the two differ. A script that does not compile
                 gives ok False with Lua's message in reply["err"], and the
                 previous script stays loaded.

        Sent as hex, CAPTURE_SCRIPT_CHUNK bytes a command, in order from offset 0;
        the chunk that reaches the end compiles it. Refused while measuring.
        """
        if isinstance(script, os.PathLike) or (
                isinstance(script, str) and "\n" not in script and os.path.isfile(script)):
            with open(script, "rb") as f:
                src = f.read()
        elif isinstance(script, str):
            src = script.encode("utf-8")
        else:
            src = bytes(script)
        if not src or len(src) > self.CAPTURE_SCRIPT_MAX:
            raise ValueError(f"script is {len(src)} bytes, must be 1..{self.CAPTURE_SCRIPT_MAX}")
        for off in range(0, len(src), self.CAPTURE_SCRIPT_CHUNK):
            chunk = src[off:off + self.CAPTURE_SCRIPT_CHUNK]
            ok, rsp = self._capture_cmd("cmd_adc_internal_script",
                                        off=off, len=len(src), hex=chunk.hex())
            if not ok:
                return ok, rsp
            nxt = off + len(chunk)
            # A middle chunk's reply names the offset the device expects next
            if nxt < len(src) and rsp[0].get("off", nxt) != nxt:
                return False, rsp
        expected = crc32c(src)
        rsp[0]["script_crc_expected"] = expected
        return rsp[0].get("script_crc") == expected, rsp

    def capture_script_info(self):
        """script_crc, script_ver, len, api, and the last run's cost (open_us,
        load_us, run_us, cpu_us, close_us, insns, lua_heap_b, heap_b,
        heap_size_b, stack_b). saved is True when the loaded script is the one
        saved in flash; saved_crc and saved_len describe what is in the flash
        (0 for nothing), whether it loaded or not. Its err is the last run's
        error, kept as information, so it does not make ok False."""
        return self._capture_cmd("cmd_adc_internal_script_info", allow_err=True)

    def capture_script_save(self):
        """Write the loaded script to the device's flash, so it is loaded at
        every boot without an upload (a61 769eff1). The reply carries
        script_crc, script_ver and len, like an upload's. Saving the script
        that is already saved writes nothing. ok is False, with err, for
        "no script", "measuring" or "flash write failed"; a failed save leaves
        nothing saved."""
        return self._capture_cmd("cmd_adc_internal_script_save")

    def capture_script_erase(self):
        """Remove the saved script, so the next boot comes up with none. The
        loaded script stays until then."""
        return self._capture_cmd("cmd_adc_internal_script_erase")

    def capture_meas(self, rerun: bool = False):
        """The script's results on the last capture: script_crc, script_ver,
        and each metric the script returns as [CH1, CH2, CH3], None for NaN.

        rerun=True runs the script again on the same capture and returns at
        once: capture_wait() until "measured", then capture_meas()."""
        if rerun:
            return self._capture_cmd("cmd_adc_internal_meas", rerun=True)
        return self._capture_cmd("cmd_adc_internal_meas")
