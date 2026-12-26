import math
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ok.device.capture_methods import mac_audio
from ok.device.capture_methods.mac_audio import (
    CATAP_MUTED,
    MacAudioMuter,
    _CoreAudioAPI,
    get_mac_mute_state,
    get_mute_state,
    is_aggregate_device_running,
    release_all_mac_mutes,
    set_mac_mute_state,
    set_mute_state,
)
from ok.device.capture_methods.mac_window import MacWindow


class _FakeTapDesc:
    def __init__(self, obj_ids):
        self.obj_ids = obj_ids
        self.private = None
        self.mute_behavior = None
        self.name = None

    def setPrivate_(self, val):
        self.private = val

    def setMuteBehavior_(self, val):
        self.mute_behavior = val

    def setName_(self, val):
        self.name = val


class _FakeTapDescClass:
    def __init__(self):
        self.created = []

    def alloc(self):
        return self

    def initStereoMixdownOfProcesses_(self, ns_ids):
        inst = _FakeTapDesc(list(ns_ids))
        self.created.append(inst)
        return inst


class _FakeFoundation:
    class NSNumber:
        @staticmethod
        def numberWithUnsignedInt_(val):
            return int(val)

    class NSDictionary:
        @staticmethod
        def dictionaryWithDictionary_(d):
            return dict(d)


class _FakeObjc:
    @staticmethod
    def pyobjc_id(obj):
        return id(obj)


def _make_fake_ca():
    events = []
    tap_cls = _FakeTapDescClass()
    next_id = {'tap': 100, 'agg': 500}
    state = {
        'create_tap_status': 0,
        'create_agg_status': 0,
        'start_status': 0,
        'tap_uid': 'tap-uuid-1',
        'tap_uid_status': 0,
        'output_uid': 'BuiltInHeadphoneOutputDevice',
        'obj_ids_by_pid': {10: 42},
    }

    def create_process_tap(desc_ptr, out_ptr):
        events.append(('create_tap',))
        if state['create_tap_status'] != 0:
            return state['create_tap_status']
        next_id['tap'] += 1
        out_ptr._obj.value = next_id['tap']
        return 0

    def destroy_process_tap(tap_id):
        events.append(('destroy_tap', int(tap_id.value)))
        return 0

    def create_aggregate_device(desc_ptr, out_ptr):
        events.append(('create_agg',))
        if state['create_agg_status'] != 0:
            return state['create_agg_status']
        next_id['agg'] += 1
        out_ptr._obj.value = next_id['agg']
        return 0

    def destroy_aggregate_device(agg_id):
        events.append(('destroy_agg', int(agg_id.value)))
        return 0

    def device_start(agg_id, ioproc):
        events.append(('device_start', int(agg_id.value), ioproc))
        return state['start_status']

    def device_stop(agg_id, ioproc):
        events.append(('device_stop', int(agg_id.value), ioproc))
        return 0

    ca = _CoreAudioAPI(
        lib=None,
        cf=None,
        objc_mod=_FakeObjc(),
        foundation=_FakeFoundation(),
        tap_desc_cls=tap_cls,
        get_property_data=None,
        create_process_tap=create_process_tap,
        destroy_process_tap=destroy_process_tap,
        create_aggregate_device=create_aggregate_device,
        destroy_aggregate_device=destroy_aggregate_device,
        device_start=device_start,
        device_stop=device_stop,
        cf_release=None,
        cf_string_get_length=None,
        cf_string_get_max_size=None,
        cf_string_get_cstring=None,
    )
    return ca, events, tap_cls, state


class TestMacAudioMuter(unittest.TestCase):
    def setUp(self):
        self.ca, self.events, self.tap_cls, self.state = _make_fake_ca()
        self.muter = MacAudioMuter(loader=lambda: self.ca)
        self.clock = self.enterContext(patch.object(mac_audio.time, 'monotonic', return_value=100.0))
        self.warn = self.enterContext(patch.object(mac_audio.logger, 'warning'))
        self.enterContext(patch.object(
            mac_audio,
            '_collect_process_audio_objects',
            side_effect=lambda _ca, pid: tuple(sorted(
                oid for p, oid in self.state['obj_ids_by_pid'].items() if p == pid and oid
            )),
        ))
        self.enterContext(patch.object(
            mac_audio,
            '_get_default_output_uid',
            side_effect=lambda _ca: self.state['output_uid'],
        ))
        self.enterContext(patch.object(
            mac_audio,
            '_read_cfstring_property',
            side_effect=lambda _ca, _obj_id, _sel: (self.state['tap_uid'], self.state['tap_uid_status']),
        ))

    def test_mute_creates_private_muted_tap_and_null_ioproc_aggregate(self):
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertTrue(self.muter.is_muted(10))
        self.assertEqual(1, len(self.tap_cls.created))
        desc = self.tap_cls.created[0]
        self.assertEqual([42], desc.obj_ids)
        self.assertTrue(desc.private)
        self.assertEqual(CATAP_MUTED, desc.mute_behavior)
        self.assertEqual('ok-script-mute-10', desc.name)
        entry = self.muter._active[10]
        self.assertIs(entry.tap_desc, desc)
        self.assertEqual(self.state['output_uid'], entry.agg_desc['master'])
        self.assertTrue(entry.agg_desc['private'])
        self.assertFalse(entry.agg_desc['stacked'])
        self.assertTrue(entry.agg_desc['tapautostart'])
        self.assertEqual([{'uid': self.state['output_uid']}], entry.agg_desc['subdevices'])
        self.assertEqual([{'uid': 'tap-uuid-1', 'drift': True}], entry.agg_desc['taps'])
        self.assertEqual([('create_tap',), ('create_agg',), ('device_start', 501, None)], self.events)

    def test_mute_is_idempotent_when_audio_objects_and_output_unchanged(self):
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertEqual(1, len(self.tap_cls.created))
        self.assertEqual([('create_tap',), ('create_agg',), ('device_start', 501, None)], self.events)

    def test_output_device_switch_recreates_mute_and_tears_down_old_in_order(self):
        self.assertTrue(self.muter.set_mute(10, 1))
        self.events.clear()
        self.state['output_uid'] = 'ExternalUSBOutputDevice'
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertEqual(
            [
                ('device_stop', 501, None),
                ('destroy_agg', 501),
                ('destroy_tap', 101),
                ('create_tap',),
                ('create_agg',),
                ('device_start', 502, None),
            ],
            self.events,
        )
        self.assertEqual('ExternalUSBOutputDevice', self.muter._active[10].output_uid)

    def test_unmute_tears_down_and_clears_backoff(self):
        self.state['obj_ids_by_pid'] = {}
        self.assertFalse(self.muter.set_mute(10, 1))
        self.assertEqual(1, self.warn.call_count)
        self.assertTrue(self.muter.set_mute(10, 0))
        self.assertFalse(self.muter.set_mute(10, 1))
        self.assertEqual(2, self.warn.call_count)

        self.state['obj_ids_by_pid'] = {10: 42}
        self.assertTrue(self.muter.set_mute(10, 1))
        self.events.clear()
        self.assertTrue(self.muter.set_mute(10, 0))
        self.assertFalse(self.muter.is_muted(10))
        self.assertEqual(
            [('device_stop', 501, None), ('destroy_agg', 501), ('destroy_tap', 101)],
            self.events,
        )

    def test_no_audio_object_throttles_warnings_without_blocking_retry(self):
        self.state['obj_ids_by_pid'] = {}
        for sec in range(0, 50, 2):
            self.clock.return_value = 100.0 + sec
            self.assertFalse(self.muter.set_mute(10, 1))
        self.warn.assert_called_once()
        # Once the process initializes CoreAudio, mute engages immediately.
        self.clock.return_value = 110.0
        self.state['obj_ids_by_pid'] = {10: 77}
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertTrue(self.muter.is_muted(10))

    def test_partial_resource_cleanup_on_aggregate_and_start_failure(self):
        self.state['create_agg_status'] = -50
        self.assertFalse(self.muter.set_mute(10, 1))
        self.assertFalse(self.muter.is_muted(10))
        self.assertEqual([('create_tap',), ('create_agg',), ('destroy_tap', 101)], self.events)

        self.events.clear()
        self.clock.return_value = 200.0
        self.state['create_agg_status'] = 0
        self.state['start_status'] = -51
        self.assertFalse(self.muter.set_mute(10, 1))
        self.assertFalse(self.muter.is_muted(10))
        self.assertEqual(
            [
                ('create_tap',),
                ('create_agg',),
                ('device_start', 501, None),
                ('device_stop', 501, None),
                ('destroy_agg', 501),
                ('destroy_tap', 102),
            ],
            self.events,
        )

    def test_release_all_clears_all_active_mutes(self):
        self.state['obj_ids_by_pid'] = {10: 42, 20: 43}
        self.assertTrue(self.muter.set_mute(10, 1))
        self.assertTrue(self.muter.set_mute(20, 1))
        self.events.clear()
        self.muter.release_all()
        self.assertFalse(self.muter.is_muted(10))
        self.assertFalse(self.muter.is_muted(20))
        self.assertEqual(2, sum(1 for e in self.events if e[0] == 'destroy_tap'))
        self.assertEqual(2, sum(1 for e in self.events if e[0] == 'destroy_agg'))

    def test_unsupported_macos_version_is_noop(self):
        muter = MacAudioMuter(loader=lambda: None)
        self.assertFalse(muter.set_mute(10, 1))
        self.assertFalse(muter.is_muted(10))
        self.assertFalse(muter.set_mute(10, 0))


class TestMacAudioHelpers(unittest.TestCase):
    def test_collect_process_audio_objects_includes_recursive_children(self):
        ca, _, _, _ = _make_fake_ca()
        mapping = {10: 1001, 11: 0, 12: 1002, 13: 1002}
        fake_proc = MagicMock()
        fake_proc.children.return_value = [SimpleNamespace(pid=11), SimpleNamespace(pid=12), SimpleNamespace(pid=13)]
        with patch('psutil.Process', return_value=fake_proc), patch.object(
            mac_audio,
            '_read_u32_property',
            side_effect=lambda _ca, _obj, _sel, qualifier_pid=None: (mapping.get(qualifier_pid, 0), 0),
        ):
            result = mac_audio._collect_process_audio_objects(ca, 10)
        self.assertEqual((1001, 1002), result)

    def test_public_wrappers_accept_mac_window_cgwindowid_and_pid(self):
        fake_quartz = SimpleNamespace(
            kCGWindowListOptionIncludingWindow=8,
            CGWindowListCopyWindowInfo=MagicMock(return_value=[{'kCGWindowOwnerPID': 321}]),
        )
        with patch.object(mac_audio, 'set_mac_mute_state', return_value=True) as mock_set, \
                patch.object(mac_audio, 'get_mac_mute_state', return_value=1) as mock_get, \
                patch.dict(sys.modules, {'Quartz': fake_quartz}):
            win = SimpleNamespace(game_pid=123)
            self.assertTrue(set_mute_state(win, 1))
            self.assertEqual(1, get_mute_state(win))
            mock_set.assert_called_with(123, 1)
            mock_get.assert_called_with(123)

            self.assertTrue(set_mute_state(9999, 1))
            self.assertEqual(1, get_mute_state(9999))
            mock_set.assert_called_with(321, 1)
            mock_get.assert_called_with(321)

            fake_quartz.CGWindowListCopyWindowInfo.return_value = []
            self.assertTrue(set_mute_state(456, 0))
            mock_set.assert_called_with(456, 0)

    def test_package_exports(self):
        import ok.device.capture_methods as cm
        self.assertTrue(callable(cm.set_mute_state))
        self.assertTrue(callable(cm.get_mute_state))
        if sys.platform == 'darwin':
            self.assertIs(cm.set_mac_mute_state, set_mac_mute_state)
            self.assertIs(cm.get_mac_mute_state, get_mac_mute_state)
            self.assertIs(cm.release_all_mac_mutes, release_all_mac_mutes)


class _FakeConfig:
    def __init__(self, values):
        self.values = values
        self.validator = None

    def get(self, key, default=None):
        return self.values.get(key, default)


class _FakeGlobalConfig:
    def __init__(self, mute=True):
        self.cfg = _FakeConfig({'Mute Game while in Background': mute})

    def get_config(self, _option):
        return self.cfg


class TestMacWindowMuteIntegration(unittest.TestCase):
    def _make_window(self, mute=True):
        gc = _FakeGlobalConfig(mute=mute)
        exit_event = threading.Event()
        with patch.object(MacWindow, 'update_window', return_value=None), \
                patch.object(threading.Thread, 'start', return_value=None):
            win = MacWindow(exit_event=exit_event, title='Wuthering Waves', global_config=gc)
        win.thread = None
        return win, gc

    def test_validate_mute_config_and_focus_transitions(self):
        win, gc = self._make_window(mute=True)
        calls = []

        def fake_set(pid, m):
            calls.append((pid, m))
            return True

        bounds = {'X': 0, 'Y': 0, 'Width': 1280, 'Height': 720}
        with patch.object(mac_audio, 'set_mac_mute_state', side_effect=fake_set), \
                patch.object(win, '_find_game_window') as mock_find, \
                patch.object(win, 'is_foreground', return_value=True), \
                patch.object(win, 'is_frontmost') as mock_front, \
                patch('ok.device.capture_methods.mac_window.os.kill') as mock_kill:
            def set_win(wid, pid):
                def _inner():
                    win.game_pid = pid
                    return (wid, bounds, '鸣潮') if wid else (None, None, None)
                return _inner

            # 1. Window found and frontmost -> unmuted
            mock_find.side_effect = set_win(101, 500)
            mock_front.return_value = True
            win.do_update_window_size()
            self.assertEqual([(500, 0)], calls)

            # 2. Switch to background (still visible on screen) -> muted
            calls.clear()
            mock_front.return_value = False
            win.do_update_window_size()
            self.assertEqual([(500, 1)], calls)
            self.assertEqual(500, win._muted_pid)

            # 3. Minimized / hidden while alive -> stays muted even if app stays frontmost (Cmd+M)
            calls.clear()
            mock_find.side_effect = set_win(None, 500)
            mock_front.return_value = True
            mock_kill.return_value = None
            win.do_update_window_size()
            self.assertFalse(win.visible)
            self.assertEqual([(500, 1)], calls)

            # 4. Restored and frontmost -> unmuted
            calls.clear()
            mock_find.side_effect = set_win(101, 500)
            mock_front.return_value = True
            win.do_update_window_size()
            self.assertEqual([(500, 0)], calls)
            self.assertEqual(0, win._muted_pid)

            # 5. PID changed while background -> unmute old, mute new
            calls.clear()
            mock_front.return_value = False
            win.do_update_window_size()
            self.assertEqual([(500, 1)], calls)
            calls.clear()
            mock_find.side_effect = set_win(202, 600)
            win.do_update_window_size()
            self.assertEqual([(500, 0), (600, 1)], calls)
            self.assertEqual(600, win._muted_pid)

            # 6. Toggle config off -> immediate unmute
            calls.clear()
            gc.cfg.values['Mute Game while in Background'] = False
            win.validate_mute_config('Mute Game while in Background', False)
            self.assertEqual([(600, 0)], calls)
            self.assertEqual(0, win._muted_pid)

            # 7. Toggle config on while background -> immediate mute
            calls.clear()
            gc.cfg.values['Mute Game while in Background'] = True
            win.validate_mute_config('Mute Game while in Background', True)
            self.assertEqual([(600, 1)], calls)
            self.assertEqual(600, win._muted_pid)

            # 8. Process exit -> unmute and reset pid
            calls.clear()
            mock_find.side_effect = set_win(None, 600)
            mock_kill.side_effect = OSError('no such process')
            win.do_update_window_size()
            self.assertEqual(0, win.game_pid)
            self.assertEqual([(600, 0)], calls)

    def test_stop_unmutes_active_pid(self):
        win, _ = self._make_window(mute=True)
        win.game_pid = 777
        win._muted_pid = 777
        with patch.object(mac_audio, 'set_mac_mute_state', return_value=True) as mock_set:
            win.stop()
        mock_set.assert_called_once_with(777, 0)
        self.assertEqual(0, win._muted_pid)


@unittest.skipUnless(sys.platform == 'darwin', 'CoreAudio Process Tap requires macOS')
class TestMacAudioLiveCoreAudio(unittest.TestCase):
    def test_live_afplay_process_tap_mute_and_unmute(self):
        import os
        import time

        ca = mac_audio._load_coreaudio()
        self.assertIsNotNone(ca, 'CoreAudio Process Tap API should load on macOS 14.2+')
        if mac_audio._get_default_output_uid(ca) is None:
            self.skipTest('No default CoreAudio output device available')

        sample_rate = 44100
        duration_sec = 8.0
        n_frames = int(sample_rate * duration_sec)
        fd, wav_path = tempfile.mkstemp(suffix='.wav', prefix='ok_script_mute_test_')
        os.close(fd)
        proc = None
        try:
            with wave.open(wav_path, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                frames = bytearray()
                for i in range(n_frames):
                    sample = int(8000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
                    frames.extend(struct.pack('<h', sample))
                wf.writeframes(frames)

            proc = subprocess.Popen(
                ['afplay', '-v', '0.005', wav_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            deadline = time.monotonic() + 3.0
            object_ids = ()
            while time.monotonic() < deadline:
                object_ids = mac_audio._collect_process_audio_objects(ca, proc.pid)
                if object_ids:
                    break
                time.sleep(0.05)
            self.assertTrue(object_ids, 'afplay should register a CoreAudio process object')

            self.assertTrue(set_mac_mute_state(proc.pid, 1))
            self.assertEqual(1, get_mac_mute_state(proc.pid))
            running_deadline = time.monotonic() + 1.0
            while not is_aggregate_device_running(proc.pid) and time.monotonic() < running_deadline:
                time.sleep(0.02)
            self.assertTrue(is_aggregate_device_running(proc.pid))

            self.assertTrue(set_mac_mute_state(proc.pid, 0))
            self.assertEqual(0, get_mac_mute_state(proc.pid))
            self.assertFalse(is_aggregate_device_running(proc.pid))
        finally:
            if proc is not None:
                try:
                    set_mac_mute_state(proc.pid, 0)
                except Exception:
                    pass
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            release_all_mac_mutes()
            if os.path.exists(wav_path):
                os.unlink(wav_path)


if __name__ == '__main__':
    unittest.main()
