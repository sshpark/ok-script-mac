"""Native macOS per-process background muting via CoreAudio Process Tap API (macOS 14.2+)."""
import atexit
import ctypes
import os
import platform
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)


def _fourcc(code: str) -> int:
    raw = code.encode('ascii')
    if len(raw) != 4:
        raise ValueError(f'Expected 4-character FourCC, got {code!r}')
    return int.from_bytes(raw, 'big')


K_AUDIO_OBJECT_SYSTEM_OBJECT = 1
K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL = _fourcc('glob')
K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN = 0
K_AUDIO_HARDWARE_PROPERTY_DEFAULT_OUTPUT_DEVICE = _fourcc('dOut')
K_AUDIO_DEVICE_PROPERTY_DEVICE_UID = _fourcc('uid ')
K_AUDIO_HARDWARE_PROPERTY_TRANSLATE_PID_TO_PROCESS_OBJECT = _fourcc('id2p')
K_AUDIO_TAP_PROPERTY_UID = _fourcc('tuid')
K_AUDIO_DEVICE_PROPERTY_DEVICE_IS_RUNNING = _fourcc('goin')

CATAP_UNMUTED = 0
CATAP_MUTED = 1
CATAP_MUTED_WHEN_TAPPED = 2

K_CF_STRING_ENCODING_UTF8 = 0x08000100
AUDIO_UNAVAILABLE_RETRY_SECONDS = 60.0
MIN_MACOS_VERSION = (14, 2)


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ('mSelector', ctypes.c_uint32),
        ('mScope', ctypes.c_uint32),
        ('mElement', ctypes.c_uint32),
    ]


@dataclass
class _CoreAudioAPI:
    lib: Any
    cf: Any
    objc_mod: Any
    foundation: Any
    tap_desc_cls: Any
    get_property_data: Any
    create_process_tap: Any
    destroy_process_tap: Any
    create_aggregate_device: Any
    destroy_aggregate_device: Any
    device_start: Any
    device_stop: Any
    cf_release: Any
    cf_string_get_length: Any
    cf_string_get_max_size: Any
    cf_string_get_cstring: Any


@dataclass
class _ActiveMute:
    tap_id: int
    agg_id: int
    object_ids: tuple[int, ...]
    output_uid: str
    tap_desc: Any
    agg_desc: Any


_coreaudio_lock = threading.Lock()
_coreaudio_loaded = False
_coreaudio_api: Optional[_CoreAudioAPI] = None


def _is_macos_tap_supported() -> bool:
    if sys.platform != 'darwin':
        return False
    ver = platform.mac_ver()[0]
    if not ver:
        return False
    parts = []
    for item in ver.split('.')[:2]:
        try:
            parts.append(int(item))
        except ValueError:
            return False
    while len(parts) < 2:
        parts.append(0)
    return tuple(parts) >= MIN_MACOS_VERSION


def _load_coreaudio() -> Optional[_CoreAudioAPI]:
    global _coreaudio_loaded, _coreaudio_api
    with _coreaudio_lock:
        if _coreaudio_loaded:
            return _coreaudio_api
        _coreaudio_loaded = True
        if not _is_macos_tap_supported():
            logger.info('CoreAudio Process Tap requires macOS 14.2+; per-process mute disabled')
            return None
        try:
            import Foundation
            import objc

            objc.loadBundle(
                'CoreAudio',
                globals(),
                bundle_path='/System/Library/Frameworks/CoreAudio.framework',
            )
            tap_desc_cls = objc.lookUpClass('CATapDescription')
            ca_lib = ctypes.CDLL('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')
            cf_lib = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')

            get_property_data = ca_lib.AudioObjectGetPropertyData
            get_property_data.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(_AudioObjectPropertyAddress),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.c_void_p,
            ]
            get_property_data.restype = ctypes.c_int32

            create_process_tap = ca_lib.AudioHardwareCreateProcessTap
            create_process_tap.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            create_process_tap.restype = ctypes.c_int32

            destroy_process_tap = ca_lib.AudioHardwareDestroyProcessTap
            destroy_process_tap.argtypes = [ctypes.c_uint32]
            destroy_process_tap.restype = ctypes.c_int32

            create_aggregate_device = ca_lib.AudioHardwareCreateAggregateDevice
            create_aggregate_device.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            create_aggregate_device.restype = ctypes.c_int32

            destroy_aggregate_device = ca_lib.AudioHardwareDestroyAggregateDevice
            destroy_aggregate_device.argtypes = [ctypes.c_uint32]
            destroy_aggregate_device.restype = ctypes.c_int32

            device_start = ca_lib.AudioDeviceStart
            device_start.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            device_start.restype = ctypes.c_int32

            device_stop = ca_lib.AudioDeviceStop
            device_stop.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            device_stop.restype = ctypes.c_int32

            cf_release = cf_lib.CFRelease
            cf_release.argtypes = [ctypes.c_void_p]
            cf_release.restype = None

            cf_string_get_length = cf_lib.CFStringGetLength
            cf_string_get_length.argtypes = [ctypes.c_void_p]
            cf_string_get_length.restype = ctypes.c_long

            cf_string_get_max_size = cf_lib.CFStringGetMaximumSizeForEncoding
            cf_string_get_max_size.argtypes = [ctypes.c_long, ctypes.c_uint32]
            cf_string_get_max_size.restype = ctypes.c_long

            cf_string_get_cstring = cf_lib.CFStringGetCString
            cf_string_get_cstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
            cf_string_get_cstring.restype = ctypes.c_bool

            _coreaudio_api = _CoreAudioAPI(
                lib=ca_lib,
                cf=cf_lib,
                objc_mod=objc,
                foundation=Foundation,
                tap_desc_cls=tap_desc_cls,
                get_property_data=get_property_data,
                create_process_tap=create_process_tap,
                destroy_process_tap=destroy_process_tap,
                create_aggregate_device=create_aggregate_device,
                destroy_aggregate_device=destroy_aggregate_device,
                device_start=device_start,
                device_stop=device_stop,
                cf_release=cf_release,
                cf_string_get_length=cf_string_get_length,
                cf_string_get_max_size=cf_string_get_max_size,
                cf_string_get_cstring=cf_string_get_cstring,
            )
        except Exception as e:
            logger.warning(f'Failed to initialize CoreAudio Process Tap API: {e}')
            _coreaudio_api = None
        return _coreaudio_api


def _read_u32_property(ca: _CoreAudioAPI, obj_id: int, selector: int, qualifier_pid: Optional[int] = None) -> tuple[int, int]:
    addr = _AudioObjectPropertyAddress(
        selector,
        K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
        K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
    )
    out = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(out))
    if qualifier_pid is not None:
        q_pid = ctypes.c_int32(int(qualifier_pid))
        status = ca.get_property_data(
            ctypes.c_uint32(obj_id),
            ctypes.byref(addr),
            ctypes.sizeof(q_pid),
            ctypes.byref(q_pid),
            ctypes.byref(size),
            ctypes.byref(out),
        )
    else:
        status = ca.get_property_data(
            ctypes.c_uint32(obj_id),
            ctypes.byref(addr),
            0,
            None,
            ctypes.byref(size),
            ctypes.byref(out),
        )
    return int(out.value), int(status)


def _read_cfstring_property(ca: _CoreAudioAPI, obj_id: int, selector: int) -> tuple[Optional[str], int]:
    addr = _AudioObjectPropertyAddress(
        selector,
        K_AUDIO_OBJECT_PROPERTY_SCOPE_GLOBAL,
        K_AUDIO_OBJECT_PROPERTY_ELEMENT_MAIN,
    )
    cf_ptr = ctypes.c_void_p()
    size = ctypes.c_uint32(ctypes.sizeof(cf_ptr))
    status = ca.get_property_data(
        ctypes.c_uint32(obj_id),
        ctypes.byref(addr),
        0,
        None,
        ctypes.byref(size),
        ctypes.byref(cf_ptr),
    )
    if status != 0 or not cf_ptr.value:
        return None, int(status)
    try:
        length = ca.cf_string_get_length(cf_ptr)
        max_bytes = max(1, ca.cf_string_get_max_size(length, K_CF_STRING_ENCODING_UTF8) + 1)
        buf = ctypes.create_string_buffer(max_bytes)
        if not ca.cf_string_get_cstring(cf_ptr, buf, max_bytes, K_CF_STRING_ENCODING_UTF8):
            return None, -1
        return buf.value.decode('utf-8'), 0
    finally:
        # AudioObjectGetPropertyData follows the Create Rule (+1 retained CFStringRef).
        ca.cf_release(cf_ptr)


def _get_default_output_uid(ca: _CoreAudioAPI) -> Optional[str]:
    device_id, status = _read_u32_property(
        ca, K_AUDIO_OBJECT_SYSTEM_OBJECT, K_AUDIO_HARDWARE_PROPERTY_DEFAULT_OUTPUT_DEVICE
    )
    if status != 0 or device_id == 0:
        return None
    uid, status = _read_cfstring_property(ca, device_id, K_AUDIO_DEVICE_PROPERTY_DEVICE_UID)
    if status != 0 or not uid:
        return None
    return uid


def _collect_process_audio_objects(ca: _CoreAudioAPI, pid: int) -> tuple[int, ...]:
    pids = {int(pid)}
    try:
        import psutil
        proc = psutil.Process(int(pid))
        for child in proc.children(recursive=True):
            pids.add(int(child.pid))
    except Exception:
        pass

    obj_ids = set()
    for candidate_pid in pids:
        if candidate_pid <= 0:
            continue
        obj_id, status = _read_u32_property(
            ca,
            K_AUDIO_OBJECT_SYSTEM_OBJECT,
            K_AUDIO_HARDWARE_PROPERTY_TRANSLATE_PID_TO_PROCESS_OBJECT,
            qualifier_pid=candidate_pid,
        )
        if status == 0 and obj_id != 0:
            obj_ids.add(obj_id)
    return tuple(sorted(obj_ids))


def _teardown_resources(ca: _CoreAudioAPI, agg_id: int, tap_id: int) -> None:
    if agg_id:
        try:
            ca.device_stop(ctypes.c_uint32(agg_id), None)
        except Exception as e:
            logger.debug(f'AudioDeviceStop failed for agg_id={agg_id}: {e}')
        try:
            ca.destroy_aggregate_device(ctypes.c_uint32(agg_id))
        except Exception as e:
            logger.debug(f'AudioHardwareDestroyAggregateDevice failed for agg_id={agg_id}: {e}')
    if tap_id:
        try:
            ca.destroy_process_tap(ctypes.c_uint32(tap_id))
        except Exception as e:
            logger.debug(f'AudioHardwareDestroyProcessTap failed for tap_id={tap_id}: {e}')


class MacAudioMuter:
    """Thread-safe per-PID muter backed by CoreAudio Process Taps."""

    def __init__(self, loader=None):
        self._loader = loader or _load_coreaudio
        self._lock = threading.Lock()
        self._active: dict[int, _ActiveMute] = {}
        self._retry_after: dict[int, float] = {}

    def _warn_throttled(self, pid: int, reason: str, message: str) -> None:
        now = time.monotonic()
        if self._retry_after.get(pid, 0) > now:
            return
        self._retry_after[pid] = now + AUDIO_UNAVAILABLE_RETRY_SECONDS
        logger.warning(f'mac_audio ({reason}) for pid={pid}: {message}')

    def _create_mute(self, ca: _CoreAudioAPI, pid: int, object_ids: tuple[int, ...], output_uid: str) -> Optional[_ActiveMute]:
        tap_id = 0
        agg_id = 0
        try:
            ns_ids = [ca.foundation.NSNumber.numberWithUnsignedInt_(oid) for oid in object_ids]
            tap_desc = ca.tap_desc_cls.alloc().initStereoMixdownOfProcesses_(ns_ids)
            tap_desc.setPrivate_(True)
            tap_desc.setMuteBehavior_(CATAP_MUTED)
            tap_desc.setName_(f'ok-script-mute-{pid}')

            tap_out = ctypes.c_uint32(0)
            status = ca.create_process_tap(
                ctypes.c_void_p(ca.objc_mod.pyobjc_id(tap_desc)),
                ctypes.byref(tap_out),
            )
            if status != 0 or not tap_out.value:
                self._warn_throttled(pid, 'create_tap', f'AudioHardwareCreateProcessTap failed (status={status})')
                return None
            tap_id = int(tap_out.value)

            tap_uid, status = _read_cfstring_property(ca, tap_id, K_AUDIO_TAP_PROPERTY_UID)
            if status != 0 or not tap_uid:
                self._warn_throttled(pid, 'tap_uid', f'Failed to read kAudioTapPropertyUID (status={status})')
                _teardown_resources(ca, 0, tap_id)
                return None

            agg_uid = f'com.okscript.mute.{pid}.{uuid.uuid4()}'
            agg_desc = ca.foundation.NSDictionary.dictionaryWithDictionary_({
                'name': f'ok-script-mute-agg-{pid}',
                'uid': agg_uid,
                'master': output_uid,
                'private': True,
                'stacked': False,
                'tapautostart': True,
                'subdevices': [{'uid': output_uid}],
                'taps': [{'uid': tap_uid, 'drift': True}],
            })

            agg_out = ctypes.c_uint32(0)
            status = ca.create_aggregate_device(
                ctypes.c_void_p(ca.objc_mod.pyobjc_id(agg_desc)),
                ctypes.byref(agg_out),
            )
            if status != 0 or not agg_out.value:
                self._warn_throttled(
                    pid, 'create_agg', f'AudioHardwareCreateAggregateDevice failed (status={status})'
                )
                _teardown_resources(ca, 0, tap_id)
                return None
            agg_id = int(agg_out.value)

            # NULL IOProc: zero Python callbacks and zero GIL contention.
            status = ca.device_start(ctypes.c_uint32(agg_id), None)
            if status != 0:
                self._warn_throttled(pid, 'start_agg', f'AudioDeviceStart failed (status={status})')
                _teardown_resources(ca, agg_id, tap_id)
                return None

            return _ActiveMute(
                tap_id=tap_id,
                agg_id=agg_id,
                object_ids=object_ids,
                output_uid=output_uid,
                tap_desc=tap_desc,
                agg_desc=agg_desc,
            )
        except Exception as e:
            self._warn_throttled(pid, 'exception', str(e))
            _teardown_resources(ca, agg_id, tap_id)
            return None

    def set_mute(self, pid: int, mute: bool | int) -> bool:
        pid = int(pid or 0)
        if pid <= 0:
            return False
        want_mute = bool(mute)
        with self._lock:
            ca = self._loader()
            if ca is None:
                if not want_mute:
                    self._retry_after.pop(pid, None)
                    self._active.pop(pid, None)
                return False

            if not want_mute:
                self._retry_after.pop(pid, None)
                entry = self._active.pop(pid, None)
                if entry is not None:
                    _teardown_resources(ca, entry.agg_id, entry.tap_id)
                return True

            object_ids = _collect_process_audio_objects(ca, pid)
            if not object_ids:
                # Do not block future polls once the game initializes CoreAudio.
                self._warn_throttled(pid, 'no_audio_object', 'process has no active CoreAudio object yet')
                return False

            output_uid = _get_default_output_uid(ca)
            if not output_uid:
                self._warn_throttled(pid, 'no_output', 'no default CoreAudio output device')
                return False

            existing = self._active.get(pid)
            if existing is not None and existing.object_ids == object_ids and existing.output_uid == output_uid:
                self._retry_after.pop(pid, None)
                return True

            if existing is not None:
                self._active.pop(pid, None)
                _teardown_resources(ca, existing.agg_id, existing.tap_id)

            new_entry = self._create_mute(ca, pid, object_ids, output_uid)
            if new_entry is None:
                return False
            self._active[pid] = new_entry
            self._retry_after.pop(pid, None)
            return True

    def is_muted(self, pid: int) -> bool:
        pid = int(pid or 0)
        with self._lock:
            return pid in self._active

    def get_active_aggregate_device_id(self, pid: int) -> int:
        pid = int(pid or 0)
        with self._lock:
            entry = self._active.get(pid)
            return entry.agg_id if entry is not None else 0

    def release_all(self) -> None:
        with self._lock:
            entries = list(self._active.values())
            self._active.clear()
            self._retry_after.clear()
            ca = self._loader() if entries else None
        if ca is not None:
            for entry in entries:
                _teardown_resources(ca, entry.agg_id, entry.tap_id)


_muter = MacAudioMuter()
atexit.register(_muter.release_all)


def _resolve_target_pid(target) -> int:
    if target is None:
        return 0
    if hasattr(target, 'game_pid'):
        return int(getattr(target, 'game_pid') or 0)
    try:
        tid = int(target)
    except (TypeError, ValueError):
        return 0
    if tid <= 0:
        return 0
    try:
        import Quartz
        info_list = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionIncludingWindow,
            tid,
        )
        if info_list:
            owner_pid = int(info_list[0].get('kCGWindowOwnerPID', 0) or 0)
            if owner_pid > 0:
                return owner_pid
    except Exception:
        pass
    return tid


def set_mac_mute_state(pid: int, mute: bool | int) -> bool:
    return _muter.set_mute(pid, mute)


def get_mac_mute_state(pid: int) -> int:
    return 1 if _muter.is_muted(pid) else 0


def release_all_mac_mutes() -> None:
    _muter.release_all()


def set_mute_state(target, mute: bool | int) -> bool:
    pid = _resolve_target_pid(target)
    return set_mac_mute_state(pid, mute)


def get_mute_state(target) -> int:
    pid = _resolve_target_pid(target)
    return get_mac_mute_state(pid)


def is_aggregate_device_running(pid: int) -> bool:
    agg_id = _muter.get_active_aggregate_device_id(pid)
    if not agg_id:
        return False
    ca = _load_coreaudio()
    if ca is None:
        return False
    running, status = _read_u32_property(ca, agg_id, K_AUDIO_DEVICE_PROPERTY_DEVICE_IS_RUNNING)
    return status == 0 and running != 0
