"""
network_control.py
Per-application network control for NetCutter with independent Outbound
and Inbound policies:

1. Standard Drop (WFP via fwpuclnt.dll):
   Used when only hard-cutting (no Packet Buffer, Delay, or Loss active).
   Supports independent outbound/inbound blocking and protocol (all/udp/tcp).
2. WinDivert Shaper / Buffer (pydivert):
   Used when Packet Buffer, Artificial Delay (ms), or Packet Loss (%) is
   active on either direction. Maintains independent outbound & inbound
   queues so OUT and IN hotkeys can run and flush independently.
"""

from collections import deque
import ctypes
import os
import random
import socket
import threading
import time
import uuid

import psutil

try:
    from pydivert import Direction, Flag, Param, WinDivert, windivert_dll
except Exception:
    Direction = Flag = Param = WinDivert = windivert_dll = None

WINDIVERT_SHUTDOWN_RECV = 1

_fwpuclnt = ctypes.WinDLL("fwpuclnt.dll")

RPC_C_AUTHN_WINNT = 10
FWPM_SESSION_FLAG_DYNAMIC = 0x00000001
FWP_UINT8 = 1
FWP_BYTE_BLOB_TYPE = 12
FWP_MATCH_EQUAL = 0
FWP_ACTION_BLOCK = 0x00001001  # 0x1 | FWP_ACTION_FLAG_TERMINATING

# Cap per-direction in-memory buffer so long Toggle sessions never exhaust RAM.
# shortcut: 25k packet cap per direction (~30MB max), flushes oldest first if exceeded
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
        return cls.from_buffer_copy(uuid.UUID(s).bytes_le)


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

_LAYERS_OUT = (
    _GUID.from_str("c38d57d1-05a7-4c33-904f-7fbceee60e82"),  # ALE_AUTH_CONNECT_V4
    _GUID.from_str("4a72393b-319f-44bc-84c3-ba54dcb3b6b4"),  # ALE_AUTH_CONNECT_V6
)
_LAYERS_IN = (
    _GUID.from_str("e1cd9fe7-f4b5-4273-96c0-592e487b8650"),  # ALE_AUTH_RECV_ACCEPT_V4
    _GUID.from_str("a3b42c97-9f04-4672-b87e-cee9c483257f"),  # ALE_AUTH_RECV_ACCEPT_V6
)
_COND_ALE_APP_ID = _GUID.from_str("d78e1e87-8644-4ea5-9437-d809ecefc971")
_COND_IP_PROTOCOL = _GUID.from_str("3971ef2b-623e-4f9a-8cb1-6e79b806b9a7")
_SUBLAYER_GUID = _GUID.from_str("9b4e3c21-6f18-4d0a-a2e5-7c1b8e904d31")

_lock = threading.Lock()
_engine = ctypes.c_void_p()
_active_filter_ids: list[int] = []
_wfp_signature: tuple | None = None

# WinDivert shaper/buffer state (independent OUT and IN queues)
_shaper_stop_event = threading.Event()
_shaper_thread: threading.Thread | None = None
_send_lock = threading.Lock()
_recv_lock = threading.Lock()
_active_recv_handle = None
_buf_out: deque = deque()
_buf_in: deque = deque()
_delay_out: deque = deque()
_delay_in: deque = deque()
_shaper_cfg_lock = threading.Lock()
_EMPTY_DIR = {"cut_buffer": False, "cut_drop": False, "delay_s": 0.0, "loss_prob": 0.0}
_shaper_cfg = {
    "norm_paths": frozenset(),
    "protocol": "all",
    "out": dict(_EMPTY_DIR),
    "in": dict(_EMPTY_DIR),
}

# Passive SNIFF traffic monitor state (read-only, never delays packets)
_mon_lock = threading.Lock()
_mon_stop_event = threading.Event()
_mon_thread: threading.Thread | None = None
_mon_recv_lock = threading.Lock()
_mon_recv_handle = None
_mon_cfg_lock = threading.Lock()
_mon_cfg = {"norm_paths": frozenset(), "protocol": "all"}
_mon_stats_lock = threading.Lock()
_mon_cur_out_pkts = 0
_mon_cur_in_pkts = 0
_mon_out_sizes: deque = deque(maxlen=60)
_mon_in_sizes: deque = deque(maxlen=60)


def is_admin() -> bool:
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def buffered_count(direction: str = "both") -> int:
    if direction == "out":
        return len(_buf_out)
    if direction == "in":
        return len(_buf_in)
    return len(_buf_out) + len(_buf_in)


def _dir_active(d: dict) -> bool:
    return bool(
        d["cut_buffer"] or d["cut_drop"] or d["delay_s"] > 0.0 or d["loss_prob"] > 0.0
    )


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


def _clear_wfp_filters_locked():
    global _wfp_signature
    _wfp_signature = None
    if not _engine.value or not _active_filter_ids:
        _active_filter_ids.clear()
        return
    for fid in _active_filter_ids:
        try:
            _fwpuclnt.FwpmFilterDeleteById0(_engine, fid)
        except Exception:
            pass
    _active_filter_ids.clear()


def _apply_wfp_block_locked(
    program_paths, block_out: bool, block_in: bool, protocol: str
):
    global _wfp_signature
    sig = (tuple(sorted(program_paths)), block_out, block_in, protocol)
    if sig == _wfp_signature and _active_filter_ids:
        return
    _clear_wfp_filters_locked()

    layers = ()
    if block_out:
        layers += _LAYERS_OUT
    if block_in:
        layers += _LAYERS_IN
    if not layers:
        return

    proto_num = 6 if protocol == "tcp" else (17 if protocol == "udp" else None)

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
            n_cond = 2 if proto_num is not None else 1
            conds = (_FWPM_FILTER_CONDITION0 * n_cond)()
            conds[0].fieldKey = _COND_ALE_APP_ID
            conds[0].matchType = FWP_MATCH_EQUAL
            conds[0].conditionValue.type = FWP_BYTE_BLOB_TYPE
            conds[0].conditionValue.u.byteBlob = blob_ptr

            if proto_num is not None:
                conds[1].fieldKey = _COND_IP_PROTOCOL
                conds[1].matchType = FWP_MATCH_EQUAL
                conds[1].conditionValue.type = FWP_UINT8
                conds[1].conditionValue.u.uint8 = proto_num

            for layer in layers:
                flt = _FWPM_FILTER0()
                flt.displayData.name = "NetCutter App Block"
                flt.layerKey = layer
                flt.subLayerKey = _SUBLAYER_GUID
                flt.weight.type = FWP_UINT8
                flt.weight.u.uint8 = 15
                flt.numFilterConditions = n_cond
                flt.filterCondition = conds
                flt.action.type = FWP_ACTION_BLOCK

                fid = ctypes.c_uint64(0)
                rc_add = _fwpuclnt.FwpmFilterAdd0(
                    engine, ctypes.byref(flt), None, ctypes.byref(fid)
                )
                if rc_add != 0:
                    raise RuntimeError(f"WFP FwpmFilterAdd0 failed (0x{rc_add:08X})")
                _active_filter_ids.append(fid.value)
        finally:
            _fwpuclnt.FwpmFreeMemory0(ctypes.byref(blob_ptr))
    _wfp_signature = sig


def _get_target_ports(
    norm_paths: frozenset[str],
    pid_cache: dict[int, str | None],
    protocol: str = "all",
) -> tuple[set[int], set[int]]:
    tcp_ports: set[int] = set()
    udp_ports: set[int] = set()
    try:
        conns = psutil.net_connections(kind="inet")
    except Exception:
        return tcp_ports, udp_ports

    want_tcp = protocol in ("all", "tcp")
    want_udp = protocol in ("all", "udp")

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
        if want_tcp and conn.type == socket.SOCK_STREAM:
            tcp_ports.add(port)
        elif want_udp and conn.type == socket.SOCK_DGRAM:
            udp_ports.add(port)

    return tcp_ports, udp_ports


def _build_divert_filter(
    tcp_ports: set[int],
    udp_ports: set[int],
    want_out: bool = True,
    want_in: bool = True,
    protocol: str = "all",
) -> tuple[str | None, bool]:
    if (not tcp_ports and not udp_ports) or (not want_out and not want_in):
        return None, True

    if len(tcp_ports) + len(udp_ports) <= 60:
        clauses = []
        if want_out:
            out_parts = []
            if tcp_ports:
                t_src = " or ".join(f"tcp.SrcPort == {p}" for p in sorted(tcp_ports))
                out_parts.append(f"(tcp and ({t_src}))")
            if udp_ports:
                u_src = " or ".join(f"udp.SrcPort == {p}" for p in sorted(udp_ports))
                out_parts.append(f"(udp and ({u_src}))")
            if out_parts:
                clauses.append(f"(outbound and ({' or '.join(out_parts)}))")

        if want_in:
            in_parts = []
            if tcp_ports:
                t_dst = " or ".join(f"tcp.DstPort == {p}" for p in sorted(tcp_ports))
                in_parts.append(f"(tcp and ({t_dst}))")
            if udp_ports:
                u_dst = " or ".join(f"udp.DstPort == {p}" for p in sorted(udp_ports))
                in_parts.append(f"(udp and ({u_dst}))")
            if in_parts:
                clauses.append(f"((inbound or loopback) and ({' or '.join(in_parts)}))")

        if clauses:
            flt = " or ".join(clauses)
            ok, _, _ = WinDivert.check_filter(flt)
            if ok:
                return flt, True

    if protocol == "tcp":
        return "tcp", False
    if protocol == "udp":
        return "udp", False
    return "tcp or udp", False


def _classify_packet(pkt, tcp_ports: set[int], udp_ports: set[int]) -> str | None:
    """Returns 'out', 'in', or None if the packet does not belong to target ports."""
    proto = pkt.protocol[0]
    ports = tcp_ports if proto == 6 else (udp_ports if proto == 17 else None)
    if not ports:
        return None
    if pkt.direction == Direction.OUTBOUND and pkt.src_port in ports:
        return "out"
    if (pkt.direction == Direction.INBOUND or pkt.loopback) and pkt.dst_port in ports:
        return "in"
    return None


def _open_recv_handle(flt: str):
    h = WinDivert(flt, priority=10)
    h.open()
    try:
        h.set_param(Param.QUEUE_LEN, 8192)
        h.set_param(Param.QUEUE_SIZE, 16777216)
    except Exception:
        pass
    return h


def _safe_send(send_handle, pkt):
    with _send_lock:
        if send_handle is None or not getattr(send_handle, "is_open", True):
            return
        try:
            send_handle.send(pkt, recalculate_checksum=False)
        except Exception:
            pass


def _flush_queue(q: deque, send_handle):
    while True:
        try:
            pkt = q.popleft()
        except IndexError:
            break
        _safe_send(send_handle, pkt)


def _flush_delay_queue(dq: deque, send_handle, cutoff: float | None = None):
    while dq:
        try:
            ts, dpkt = dq[0]
        except IndexError:
            break
        if cutoff is not None and ts > cutoff:
            break
        try:
            dq.popleft()
        except IndexError:
            break
        _safe_send(send_handle, dpkt)


def _shutdown_recv_handle(handle):
    """Wakes a thread blocked in synchronous WinDivertRecv without Overlapped/CancelIoEx."""
    if handle is None:
        return
    raw_h = getattr(handle, "_handle", None)
    if raw_h and windivert_dll is not None:
        try:
            windivert_dll.WinDivertShutdown(raw_h, WINDIVERT_SHUTDOWN_RECV)
            return
        except Exception:
            pass
    try:
        handle.close()
    except Exception:
        pass


def _shaper_worker(send_handle, stop_event: threading.Event):
    global _active_recv_handle
    tcp_ports: set[int] = set()
    udp_ports: set[int] = set()
    ports_lock = threading.Lock()
    pid_cache: dict[int, str | None] = {}
    filter_change_ev = threading.Event()
    active_key_box: list = [None]
    last_cache_clear = time.monotonic()

    def _maintenance_loop():
        nonlocal last_cache_clear, tcp_ports, udp_ports
        last_port_scan = 0.0
        while not stop_event.is_set():
            with _shaper_cfg_lock:
                norm_paths = _shaper_cfg["norm_paths"]
                protocol = _shaper_cfg["protocol"]
                out_cfg = dict(_shaper_cfg["out"])
                in_cfg = dict(_shaper_cfg["in"])

            if not out_cfg["cut_buffer"] and _buf_out:
                _flush_queue(_buf_out, send_handle)
            if not in_cfg["cut_buffer"] and _buf_in:
                _flush_queue(_buf_in, send_handle)

            now = time.monotonic()
            _flush_delay_queue(
                _delay_out, send_handle, None if out_cfg["delay_s"] <= 0 else now
            )
            _flush_delay_queue(
                _delay_in, send_handle, None if in_cfg["delay_s"] <= 0 else now
            )

            want_out = _dir_active(out_cfg)
            want_in = _dir_active(in_cfg)

            if now - last_port_scan >= PORT_REFRESH_INTERVAL_S:
                if now - last_cache_clear >= PID_CACHE_TTL_S:
                    pid_cache.clear()
                    last_cache_clear = now
                tp, up = _get_target_ports(norm_paths, pid_cache, protocol)
                with ports_lock:
                    tcp_ports = tp
                    udp_ports = up
                new_key = (
                    frozenset(tp),
                    frozenset(up),
                    want_out,
                    want_in,
                    protocol,
                )
                last_port_scan = now
                if new_key != active_key_box[0]:
                    active_key_box[0] = new_key
                    with _recv_lock:
                        h = _active_recv_handle
                    _shutdown_recv_handle(h)
                    filter_change_ev.set()

            has_delay = bool(
                _delay_out
                or _delay_in
                or out_cfg["delay_s"] > 0.0
                or in_cfg["delay_s"] > 0.0
            )
            stop_event.wait(0.005 if has_delay else 0.025)

    maint_thread = threading.Thread(target=_maintenance_loop, daemon=True)
    maint_thread.start()

    try:
        while not stop_event.is_set():
            filter_change_ev.clear()
            key = active_key_box[0]
            if key is None:
                filter_change_ev.wait(0.05)
                continue

            tp_set, up_set, want_out, want_in, protocol = key
            flt, _ = _build_divert_filter(
                set(tp_set), set(up_set), want_out, want_in, protocol
            )
            if flt is None:
                filter_change_ev.wait(0.05)
                continue

            try:
                recv_handle = _open_recv_handle(flt)
            except Exception:
                stop_event.wait(0.05)
                continue

            with _recv_lock:
                _active_recv_handle = recv_handle
                if stop_event.is_set() or active_key_box[0] != key:
                    _shutdown_recv_handle(recv_handle)

            try:
                while not stop_event.is_set() and active_key_box[0] == key:
                    # Synchronous WinDivertRecv (timeout=None) avoids pydivert 4.0.1's
                    # Overlapped/CancelIoEx use-after-free crash on Windows.
                    try:
                        pkt = recv_handle.recv()
                    except Exception:
                        break

                    with _shaper_cfg_lock:
                        out_cfg = dict(_shaper_cfg["out"])
                        in_cfg = dict(_shaper_cfg["in"])
                    with ports_lock:
                        cur_tp = tcp_ports
                        cur_up = udp_ports

                    side = _classify_packet(pkt, cur_tp, cur_up)
                    if side == "out" and _dir_active(out_cfg):
                        cfg, bq, dq = out_cfg, _buf_out, _delay_out
                    elif side == "in" and _dir_active(in_cfg):
                        cfg, bq, dq = in_cfg, _buf_in, _delay_in
                    else:
                        _safe_send(send_handle, pkt)
                        continue

                    if cfg["cut_drop"]:
                        continue
                    if cfg["cut_buffer"]:
                        if len(bq) >= MAX_BUFFERED_PACKETS:
                            try:
                                _safe_send(send_handle, bq.popleft())
                            except IndexError:
                                pass
                        bq.append(pkt)
                    elif cfg["loss_prob"] > 0.0 and random.random() < cfg["loss_prob"]:
                        continue
                    elif cfg["delay_s"] > 0.0:
                        if len(dq) >= MAX_BUFFERED_PACKETS:
                            try:
                                _safe_send(send_handle, dq.popleft()[1])
                            except IndexError:
                                pass
                        dq.append((time.monotonic() + cfg["delay_s"], pkt))
                    else:
                        _safe_send(send_handle, pkt)
            finally:
                with _recv_lock:
                    if _active_recv_handle is recv_handle:
                        _active_recv_handle = None
                try:
                    recv_handle.close()
                except Exception:
                    pass
    finally:
        stop_event.set()
        filter_change_ev.set()
        maint_thread.join(timeout=1.0)
        # Capture handle is already closed here -> flushing cannot re-capture packets.
        _flush_queue(_buf_out, send_handle)
        _flush_queue(_buf_in, send_handle)
        _flush_delay_queue(_delay_out, send_handle, None)
        _flush_delay_queue(_delay_in, send_handle, None)
        with _send_lock:
            try:
                send_handle.close()
            except Exception:
                pass


def _stop_shaper():
    global _shaper_thread
    thread = _shaper_thread
    if thread is None:
        return
    _shaper_stop_event.set()
    with _recv_lock:
        h = _active_recv_handle
    _shutdown_recv_handle(h)
    _shaper_thread = None
    if thread is not threading.current_thread():
        thread.join(timeout=3.0)


def _ensure_shaper_started_locked():
    global _shaper_thread
    if _shaper_thread is not None and _shaper_thread.is_alive():
        return
    if WinDivert is None:
        raise RuntimeError(
            "pydivert (WinDivert) is not available. Install pydivert to use Packet Buffer, Delay, or Loss."
        )
    send_handle = WinDivert("false", priority=-10, flags=Flag.SEND_ONLY)
    send_handle.open()
    _buf_out.clear()
    _buf_in.clear()
    _delay_out.clear()
    _delay_in.clear()
    _shaper_stop_event.clear()
    _shaper_thread = threading.Thread(
        target=_shaper_worker,
        args=(send_handle, _shaper_stop_event),
        daemon=True,
    )
    _shaper_thread.start()


def _normalize_dir_spec(spec: dict | None) -> dict:
    if not spec:
        return dict(_EMPTY_DIR)
    cut = bool(spec.get("cut", False))
    buf = bool(spec.get("buffer", False))
    delay_ms = max(0, int(spec.get("delay_ms", 0)))
    loss_pct = max(0.0, min(100.0, float(spec.get("loss_pct", 0.0))))
    return {
        "cut_buffer": cut and buf,
        "cut_drop": cut and not buf,
        "delay_s": delay_ms / 1000.0,
        "loss_prob": loss_pct / 100.0,
    }


def apply_state(
    program_paths,
    *,
    out_spec: dict | None = None,
    in_spec: dict | None = None,
    protocol: str = "all",
):
    """Applies independent outbound & inbound network policies."""
    out_d = _normalize_dir_spec(out_spec)
    in_d = _normalize_dir_spec(in_spec)
    protocol = protocol if protocol in ("all", "udp", "tcp") else "all"

    need_divert = any(
        d["cut_buffer"] or d["delay_s"] > 0.0 or d["loss_prob"] > 0.0
        for d in (out_d, in_d)
    )
    need_wfp = (out_d["cut_drop"] or in_d["cut_drop"]) and not need_divert

    if not need_divert and not need_wfp:
        restore_apps()
        return

    norm_paths = set()
    for p in program_paths:
        ap = os.path.normpath(os.path.abspath(p))
        if not os.path.isfile(ap):
            raise RuntimeError(f"Target executable not found: {ap}")
        norm_paths.add(os.path.normcase(ap))
        norm_paths.add(os.path.normcase(os.path.realpath(ap)))

    if need_divert:
        with _lock:
            _clear_wfp_filters_locked()
            with _shaper_cfg_lock:
                _shaper_cfg["norm_paths"] = frozenset(norm_paths)
                _shaper_cfg["protocol"] = protocol
                _shaper_cfg["out"] = out_d
                _shaper_cfg["in"] = in_d
            _ensure_shaper_started_locked()
    else:
        with _lock:
            has_shaper = _shaper_thread is not None
        if has_shaper:
            _stop_shaper()
        with _lock:
            _apply_wfp_block_locked(
                program_paths, out_d["cut_drop"], in_d["cut_drop"], protocol
            )


def restore_apps():
    """Restores all traffic: stops/flushes WinDivert shaper and clears WFP filters."""
    with _lock:
        has_shaper = _shaper_thread is not None
    if has_shaper:
        _stop_shaper()
    with _lock:
        _clear_wfp_filters_locked()


def _monitor_worker(stop_event: threading.Event):
    global _mon_recv_handle, _mon_cur_out_pkts, _mon_cur_in_pkts
    tcp_ports: set[int] = set()
    udp_ports: set[int] = set()
    ports_lock = threading.Lock()
    pid_cache: dict[int, str | None] = {}
    filter_change_ev = threading.Event()
    active_key_box: list = [None]
    last_cache_clear = time.monotonic()

    def _port_loop():
        nonlocal last_cache_clear, tcp_ports, udp_ports
        while not stop_event.is_set():
            with _mon_cfg_lock:
                norm_paths = _mon_cfg["norm_paths"]
                protocol = _mon_cfg["protocol"]
            now = time.monotonic()
            if now - last_cache_clear >= PID_CACHE_TTL_S:
                pid_cache.clear()
                last_cache_clear = now
            tp, up = (
                _get_target_ports(norm_paths, pid_cache, protocol)
                if norm_paths
                else (set(), set())
            )
            with ports_lock:
                tcp_ports = tp
                udp_ports = up
            new_key = (frozenset(tp), frozenset(up), protocol)
            if new_key != active_key_box[0]:
                active_key_box[0] = new_key
                with _mon_recv_lock:
                    h = _mon_recv_handle
                _shutdown_recv_handle(h)
                filter_change_ev.set()
            stop_event.wait(0.25)

    pt = threading.Thread(target=_port_loop, daemon=True)
    pt.start()

    try:
        while not stop_event.is_set():
            filter_change_ev.clear()
            key = active_key_box[0]
            if key is None:
                filter_change_ev.wait(0.1)
                continue
            tp_set, up_set, protocol = key
            flt, _ = _build_divert_filter(set(tp_set), set(up_set), True, True, protocol)
            if flt is None:
                filter_change_ev.wait(0.1)
                continue

            try:
                h = WinDivert(flt, priority=30, flags=Flag.SNIFF | Flag.RECV_ONLY)
                h.open()
            except Exception:
                stop_event.wait(0.2)
                continue

            with _mon_recv_lock:
                _mon_recv_handle = h
                if stop_event.is_set() or active_key_box[0] != key:
                    _shutdown_recv_handle(h)

            try:
                while not stop_event.is_set() and active_key_box[0] == key:
                    try:
                        pkt = h.recv()
                    except Exception:
                        break
                    with ports_lock:
                        cur_tp, cur_up = tcp_ports, udp_ports
                    side = _classify_packet(pkt, cur_tp, cur_up)
                    if side is None:
                        continue
                    pkt_len = len(pkt.raw)
                    with _mon_stats_lock:
                        if side == "out":
                            _mon_cur_out_pkts += 1
                            _mon_out_sizes.append(pkt_len)
                        else:
                            _mon_cur_in_pkts += 1
                            _mon_in_sizes.append(pkt_len)
            finally:
                with _mon_recv_lock:
                    if _mon_recv_handle is h:
                        _mon_recv_handle = None
                try:
                    h.close()
                except Exception:
                    pass
    finally:
        stop_event.set()
        filter_change_ev.set()
        pt.join(timeout=1.0)


def start_monitor(program_paths, protocol: str = "all"):
    """Starts passive SNIFF packet monitoring for the selected executables."""
    global _mon_thread
    if WinDivert is None:
        return
    update_monitor_targets(program_paths, protocol)
    with _mon_lock:
        if _mon_thread is not None and _mon_thread.is_alive():
            return
        _mon_stop_event.clear()
        _mon_thread = threading.Thread(
            target=_monitor_worker, args=(_mon_stop_event,), daemon=True
        )
        _mon_thread.start()


def update_monitor_targets(program_paths, protocol: str = "all"):
    norm_paths = set()
    for p in program_paths or ():
        try:
            ap = os.path.normpath(os.path.abspath(p))
            norm_paths.add(os.path.normcase(ap))
            norm_paths.add(os.path.normcase(os.path.realpath(ap)))
        except Exception:
            continue
    protocol = protocol if protocol in ("all", "udp", "tcp") else "all"
    with _mon_cfg_lock:
        _mon_cfg["norm_paths"] = frozenset(norm_paths)
        _mon_cfg["protocol"] = protocol


def stop_monitor():
    global _mon_thread, _mon_cur_out_pkts, _mon_cur_in_pkts
    with _mon_lock:
        thread = _mon_thread
        _mon_thread = None
    if thread is not None:
        _mon_stop_event.set()
        with _mon_recv_lock:
            h = _mon_recv_handle
        _shutdown_recv_handle(h)
        if thread is not threading.current_thread():
            thread.join(timeout=2.0)
    with _mon_stats_lock:
        _mon_cur_out_pkts = 0
        _mon_cur_in_pkts = 0
        _mon_out_sizes.clear()
        _mon_in_sizes.clear()


def consume_monitor_tick() -> tuple[int, int, list[int], list[int]]:
    """Returns (out_pkts_since_last_tick, in_pkts_since_last_tick, recent_out_bytes, recent_in_bytes)."""
    global _mon_cur_out_pkts, _mon_cur_in_pkts
    with _mon_stats_lock:
        op = _mon_cur_out_pkts
        ip = _mon_cur_in_pkts
        _mon_cur_out_pkts = 0
        _mon_cur_in_pkts = 0
        osizes = list(_mon_out_sizes)
        isizes = list(_mon_in_sizes)
    return op, ip, osizes, isizes


def force_clean():
    """Stops all shaping/blocking/monitoring and closes the dynamic WFP session."""
    global _engine
    stop_monitor()
    restore_apps()
    with _lock:
        if _engine.value:
            try:
                _fwpuclnt.FwpmEngineClose0(_engine)
            except Exception:
                pass
            _engine = ctypes.c_void_p()
