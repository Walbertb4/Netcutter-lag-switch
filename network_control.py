"""
network_control.py
Per-application network control for NetCutter with two engines:

1. Drop mode (default): Windows Filtering Platform (WFP) directly via
   fwpuclnt.dll using a dynamic session. Applies/removes per-app block
   filters in <1ms and drops packets while active.
2. Packet Buffer mode: WinDivert (pydivert) per-app socket port filter
   that intercepts inbound & outbound packets of the selected .exe(s),
   holds them in memory in FIFO order while active, and flushes/sends
   all held packets in a burst the instant the connection is restored.
"""

from collections import deque
import ctypes
import os
import socket
import threading
import time
import uuid

import psutil

try:
    from pydivert import Direction, Flag, Param, WinDivert
except Exception:
    Direction = Flag = Param = WinDivert = None

_fwpuclnt = ctypes.WinDLL("fwpuclnt.dll")

RPC_C_AUTHN_WINNT = 10
FWPM_SESSION_FLAG_DYNAMIC = 0x00000001
FWP_EMPTY = 0
FWP_UINT8 = 1
FWP_BYTE_BLOB_TYPE = 12
FWP_MATCH_EQUAL = 0
FWP_ACTION_BLOCK = 0x00001001  # 0x1 | FWP_ACTION_FLAG_TERMINATING

# Cap in-memory packet buffer so long Toggle sessions never exhaust RAM.
# shortcut: 25k packet cap (~30MB max), flushes oldest packet first if exceeded
MAX_BUFFERED_PACKETS = 25000
PORT_REFRESH_INTERVAL_S = 0.20
PID_CACHE_TTL_S = 2.0


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]

    @classmethod
    def from_str(cls, s: str):
        u = uuid.UUID(s)
        return cls.from_buffer_copy(u.bytes_le)


class _FWPM_DISPLAY_DATA0(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_wchar_p),
        ("description", ctypes.c_wchar_p),
    ]


class _FWP_BYTE_BLOB(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint32),
        ("data", ctypes.POINTER(ctypes.c_uint8)),
    ]


class _FWP_VALUE0_UNION(ctypes.Union):
    _fields_ = [
        ("uint8", ctypes.c_uint8),
        ("uint64", ctypes.c_uint64),
        ("byteBlob", ctypes.POINTER(_FWP_BYTE_BLOB)),
    ]


class _FWP_VALUE0(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("u", _FWP_VALUE0_UNION),
    ]


class _FWPM_SESSION0(ctypes.Structure):
    _fields_ = [
        ("sessionKey", _GUID),
        ("displayData", _FWPM_DISPLAY_DATA0),
        ("flags", ctypes.c_uint32),
        ("txnWaitTimeoutInMSec", ctypes.c_uint32),
        ("processId", ctypes.c_uint32),
        ("sid", ctypes.c_void_p),
        ("username", ctypes.c_wchar_p),
        ("kernelMode", ctypes.c_int),
    ]


class _FWPM_SUBLAYER0(ctypes.Structure):
    _fields_ = [
        ("subLayerKey", _GUID),
        ("displayData", _FWPM_DISPLAY_DATA0),
        ("flags", ctypes.c_uint32),
        ("providerKey", ctypes.c_void_p),
        ("providerData", _FWP_BYTE_BLOB),
        ("weight", ctypes.c_uint16),
    ]


class _FWPM_FILTER_CONDITION0(ctypes.Structure):
    _fields_ = [
        ("fieldKey", _GUID),
        ("matchType", ctypes.c_uint32),
        ("conditionValue", _FWP_VALUE0),
    ]


class _FWPM_ACTION0(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("filterType", _GUID),
    ]


class _FWPM_CONTEXT_UNION(ctypes.Union):
    _fields_ = [
        ("rawContext", ctypes.c_uint64),
        ("providerContextKey", _GUID),
    ]


class _FWPM_FILTER0(ctypes.Structure):
    _fields_ = [
        ("filterKey", _GUID),
        ("displayData", _FWPM_DISPLAY_DATA0),
        ("flags", ctypes.c_uint32),
        ("providerKey", ctypes.c_void_p),
        ("providerData", _FWP_BYTE_BLOB),
        ("layerKey", _GUID),
        ("subLayerKey", _GUID),
        ("weight", _FWP_VALUE0),
        ("numFilterConditions", ctypes.c_uint32),
        ("filterCondition", ctypes.POINTER(_FWPM_FILTER_CONDITION0)),
        ("action", _FWPM_ACTION0),
        ("context", _FWPM_CONTEXT_UNION),
        ("reserved", ctypes.c_void_p),
        ("filterId", ctypes.c_uint64),
        ("effectiveWeight", _FWP_VALUE0),
    ]


_fwpuclnt.FwpmEngineOpen0.argtypes = [
    ctypes.c_wchar_p,
    ctypes.c_uint32,
    ctypes.c_void_p,
    ctypes.POINTER(_FWPM_SESSION0),
    ctypes.POINTER(ctypes.c_void_p),
]
_fwpuclnt.FwpmEngineOpen0.restype = ctypes.c_uint32

_fwpuclnt.FwpmEngineClose0.argtypes = [ctypes.c_void_p]
_fwpuclnt.FwpmEngineClose0.restype = ctypes.c_uint32

_fwpuclnt.FwpmSubLayerAdd0.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(_FWPM_SUBLAYER0),
    ctypes.c_void_p,
]
_fwpuclnt.FwpmSubLayerAdd0.restype = ctypes.c_uint32

_fwpuclnt.FwpmGetAppIdFromFileName0.argtypes = [
    ctypes.c_wchar_p,
    ctypes.POINTER(ctypes.POINTER(_FWP_BYTE_BLOB)),
]
_fwpuclnt.FwpmGetAppIdFromFileName0.restype = ctypes.c_uint32

_fwpuclnt.FwpmFreeMemory0.argtypes = [ctypes.c_void_p]
_fwpuclnt.FwpmFreeMemory0.restype = None

_fwpuclnt.FwpmFilterAdd0.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(_FWPM_FILTER0),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_uint64),
]
_fwpuclnt.FwpmFilterAdd0.restype = ctypes.c_uint32

_fwpuclnt.FwpmFilterDeleteById0.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
_fwpuclnt.FwpmFilterDeleteById0.restype = ctypes.c_uint32

_LAYERS = (
    _GUID.from_str("c38d57d1-05a7-4c33-904f-7fbceee60e82"),  # ALE_AUTH_CONNECT_V4
    _GUID.from_str("4a72393b-319f-44bc-84c3-ba54dcb3b6b4"),  # ALE_AUTH_CONNECT_V6
    _GUID.from_str("e1cd9fe7-f4b5-4273-96c0-592e487b8650"),  # ALE_AUTH_RECV_ACCEPT_V4
    _GUID.from_str("a3b42c97-9f04-4672-b87e-cee9c483257f"),  # ALE_AUTH_RECV_ACCEPT_V6
)
_COND_ALE_APP_ID = _GUID.from_str("d78e1e87-8644-4ea5-9437-d809ecefc971")
_SUBLAYER_GUID = _GUID.from_str("9b4e3c21-6f18-4d0a-a2e5-7c1b8e904d31")

_lock = threading.Lock()
_engine = ctypes.c_void_p()
_active_filter_ids: list[int] = []

# Packet buffer state
_buf_stop_event = threading.Event()
_buf_thread: threading.Thread | None = None
_buf_queue: deque = deque()


def is_admin() -> bool:
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def buffered_count() -> int:
    return len(_buf_queue)


def _ensure_engine():
    global _engine
    if _engine.value:
        return _engine

    session = _FWPM_SESSION0()
    session.displayData.name = "NetCutter Dynamic Session"
    session.flags = FWPM_SESSION_FLAG_DYNAMIC

    handle = ctypes.c_void_p()
    rc = _fwpuclnt.FwpmEngineOpen0(
        None, RPC_C_AUTHN_WINNT, None, ctypes.byref(session), ctypes.byref(handle)
    )
    if rc != 0:
        raise RuntimeError(f"WFP FwpmEngineOpen0 failed (0x{rc:08X})")

    sublayer = _FWPM_SUBLAYER0()
    sublayer.subLayerKey = _SUBLAYER_GUID
    sublayer.displayData.name = "NetCutter Block Sublayer"
    sublayer.weight = 0xFFFF
    rc_sl = _fwpuclnt.FwpmSubLayerAdd0(handle, ctypes.byref(sublayer), None)
    if rc_sl not in (0, 0x80320009):
        _fwpuclnt.FwpmEngineClose0(handle)
        raise RuntimeError(f"WFP FwpmSubLayerAdd0 failed (0x{rc_sl:08X})")

    _engine = handle
    return _engine


def _get_target_ports(
    norm_paths: set[str], pid_cache: dict[int, str | None]
) -> tuple[set[int], set[int]]:
    tcp_ports: set[int] = set()
    udp_ports: set[int] = set()
    try:
        conns = psutil.net_connections(kind="inet")
    except Exception:
        return tcp_ports, udp_ports

    for conn in conns:
        pid = conn.pid
        if not pid or not conn.laddr:
            continue
        if pid not in pid_cache:
            try:
                exe = psutil.Process(pid).exe()
                pid_cache[pid] = (
                    os.path.normcase(os.path.realpath(exe)) if exe else None
                )
            except Exception:
                pid_cache[pid] = None
        if pid_cache[pid] not in norm_paths:
            continue
        port = conn.laddr.port
        if not port:
            continue
        if conn.type == socket.SOCK_STREAM:
            tcp_ports.add(port)
        elif conn.type == socket.SOCK_DGRAM:
            udp_ports.add(port)

    return tcp_ports, udp_ports


def _build_divert_filter(
    tcp_ports: set[int], udp_ports: set[int]
) -> tuple[str | None, bool]:
    if not tcp_ports and not udp_ports:
        return None, True

    if len(tcp_ports) + len(udp_ports) <= 60:
        out_parts = []
        in_parts = []
        if tcp_ports:
            t_src = " or ".join(f"tcp.SrcPort == {p}" for p in sorted(tcp_ports))
            t_dst = " or ".join(f"tcp.DstPort == {p}" for p in sorted(tcp_ports))
            out_parts.append(f"(tcp and ({t_src}))")
            in_parts.append(f"(tcp and ({t_dst}))")
        if udp_ports:
            u_src = " or ".join(f"udp.SrcPort == {p}" for p in sorted(udp_ports))
            u_dst = " or ".join(f"udp.DstPort == {p}" for p in sorted(udp_ports))
            out_parts.append(f"(udp and ({u_src}))")
            in_parts.append(f"(udp and ({u_dst}))")

        flt = (
            f"(outbound and ({' or '.join(out_parts)})) or "
            f"((inbound or loopback) and ({' or '.join(in_parts)}))"
        )
        ok, _, _ = WinDivert.check_filter(flt)
        if ok:
            return flt, True

    return "tcp or udp", False


def _packet_matches_ports(pkt, tcp_ports: set[int], udp_ports: set[int]) -> bool:
    proto = pkt.protocol[0]
    ports = tcp_ports if proto == 6 else (udp_ports if proto == 17 else None)
    if not ports:
        return False
    if pkt.direction == Direction.OUTBOUND and pkt.src_port in ports:
        return True
    if (pkt.direction == Direction.INBOUND or pkt.loopback) and pkt.dst_port in ports:
        return True
    return False


def _open_recv_handle(flt: str):
    h = WinDivert(flt)
    h.open()
    try:
        h.set_param(Param.QUEUE_LEN, 8192)
        h.set_param(Param.QUEUE_SIZE, 16777216)
    except Exception:
        pass
    return h


def _buffer_worker(norm_paths: set[str], send_handle, stop_event: threading.Event):
    recv_handle = None
    active_ports: tuple[frozenset[int], frozenset[int]] = (frozenset(), frozenset())
    kernel_filtered = True
    tcp_ports: set[int] = set()
    udp_ports: set[int] = set()
    pid_cache: dict[int, str | None] = {}
    last_port_scan = 0.0
    last_cache_clear = time.monotonic()

    try:
        while not stop_event.is_set():
            now = time.monotonic()
            if now - last_port_scan >= PORT_REFRESH_INTERVAL_S:
                if now - last_cache_clear >= PID_CACHE_TTL_S:
                    pid_cache.clear()
                    last_cache_clear = now
                tcp_ports, udp_ports = _get_target_ports(norm_paths, pid_cache)
                new_key = (frozenset(tcp_ports), frozenset(udp_ports))
                last_port_scan = now

                if new_key != active_ports:
                    if recv_handle is not None:
                        try:
                            recv_handle.close()
                        except Exception:
                            pass
                        recv_handle = None
                    active_ports = new_key
                    flt, kernel_filtered = _build_divert_filter(tcp_ports, udp_ports)
                    if flt is not None:
                        try:
                            recv_handle = _open_recv_handle(flt)
                        except Exception:
                            recv_handle = None

            if recv_handle is None:
                stop_event.wait(0.05)
                continue

            try:
                pkt = recv_handle.recv(timeout=0.02)
            except TimeoutError:
                continue
            except Exception:
                continue

            if kernel_filtered or _packet_matches_ports(pkt, tcp_ports, udp_ports):
                if len(_buf_queue) >= MAX_BUFFERED_PACKETS:
                    oldest = _buf_queue.popleft()
                    try:
                        send_handle.send(oldest, recalculate_checksum=False)
                    except Exception:
                        pass
                _buf_queue.append(pkt)
            else:
                try:
                    send_handle.send(pkt, recalculate_checksum=False)
                except Exception:
                    pass
    finally:
        # Close capture filter BEFORE re-injecting so flushed packets cannot be re-captured.
        if recv_handle is not None:
            try:
                recv_handle.close()
            except Exception:
                pass
        while _buf_queue:
            pkt = _buf_queue.popleft()
            try:
                send_handle.send(pkt, recalculate_checksum=False)
            except Exception:
                pass
        try:
            send_handle.close()
        except Exception:
            pass


def _start_packet_buffer(program_paths):
    global _buf_thread
    if WinDivert is None:
        raise RuntimeError(
            "pydivert (WinDivert) is not available. Install pydivert to use Packet Buffer mode."
        )

    norm_paths = set()
    for p in program_paths:
        ap = os.path.normpath(os.path.abspath(p))
        if not os.path.isfile(ap):
            raise RuntimeError(f"Target executable not found: {ap}")
        norm_paths.add(os.path.normcase(ap))
        norm_paths.add(os.path.normcase(os.path.realpath(ap)))

    # Open SEND_ONLY handle synchronously so Administrator/driver errors surface immediately.
    send_handle = WinDivert("false", flags=Flag.SEND_ONLY)
    send_handle.open()

    _buf_queue.clear()
    _buf_stop_event.clear()
    _buf_thread = threading.Thread(
        target=_buffer_worker,
        args=(norm_paths, send_handle, _buf_stop_event),
        daemon=True,
    )
    _buf_thread.start()


def _stop_packet_buffer():
    global _buf_thread
    thread = _buf_thread
    if thread is None:
        return
    _buf_stop_event.set()
    _buf_thread = None
    if thread is not threading.current_thread():
        thread.join(timeout=3.0)


def cut_apps(program_paths, buffer_packets: bool = False):
    """Cuts or buffers traffic for each given .exe."""
    if buffer_packets:
        with _lock:
            if _buf_thread is not None:
                return
            _start_packet_buffer(program_paths)
        return

    with _lock:
        engine = _ensure_engine()
        for path in program_paths:
            norm_path = os.path.normpath(os.path.abspath(path))
            blob_ptr = ctypes.POINTER(_FWP_BYTE_BLOB)()
            rc = _fwpuclnt.FwpmGetAppIdFromFileName0(norm_path, ctypes.byref(blob_ptr))
            if rc != 0:
                raise RuntimeError(
                    f"WFP FwpmGetAppIdFromFileName0 failed for {norm_path} (0x{rc:08X})"
                )
            try:
                cond = _FWPM_FILTER_CONDITION0()
                cond.fieldKey = _COND_ALE_APP_ID
                cond.matchType = FWP_MATCH_EQUAL
                cond.conditionValue.type = FWP_BYTE_BLOB_TYPE
                cond.conditionValue.u.byteBlob = blob_ptr

                for layer in _LAYERS:
                    flt = _FWPM_FILTER0()
                    flt.displayData.name = "NetCutter App Block"
                    flt.layerKey = layer
                    flt.subLayerKey = _SUBLAYER_GUID
                    flt.weight.type = FWP_UINT8
                    flt.weight.u.uint8 = 15
                    flt.numFilterConditions = 1
                    flt.filterCondition = ctypes.pointer(cond)
                    flt.action.type = FWP_ACTION_BLOCK

                    fid = ctypes.c_uint64(0)
                    rc_add = _fwpuclnt.FwpmFilterAdd0(
                        engine, ctypes.byref(flt), None, ctypes.byref(fid)
                    )
                    if rc_add != 0:
                        raise RuntimeError(
                            f"WFP FwpmFilterAdd0 failed (0x{rc_add:08X})"
                        )
                    _active_filter_ids.append(fid.value)
            finally:
                _fwpuclnt.FwpmFreeMemory0(ctypes.byref(blob_ptr))


def restore_apps():
    """Restores traffic: flushes any buffered packets and removes any WFP filters."""
    with _lock:
        has_buf = _buf_thread is not None
    if has_buf:
        _stop_packet_buffer()

    with _lock:
        if not _engine.value or not _active_filter_ids:
            _active_filter_ids.clear()
            return
        for fid in _active_filter_ids:
            try:
                _fwpuclnt.FwpmFilterDeleteById0(_engine, fid)
            except Exception:
                pass
        _active_filter_ids.clear()


def force_clean():
    """Flushes/stops packet buffer, removes WFP filters, and closes WFP session."""
    global _engine
    restore_apps()
    with _lock:
        if _engine.value:
            try:
                _fwpuclnt.FwpmEngineClose0(_engine)
            except Exception:
                pass
            _engine = ctypes.c_void_p()
