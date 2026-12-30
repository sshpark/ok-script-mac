import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from ok.device.capture_methods.mac_capture import MacCaptureMethod, MacCaptureMethodFallback, _cgimage_to_bgr
from ok.device.capture_methods.mac_window import MacWindow
from ok.device.interaction_methods.mac_interaction import (
    MAC_KEY_MAP, MacInteraction, _has_accessibility_permissions,
)
from ok.util.cursor import get_cursor_pos, set_cursor_pos


class TestMacCapture(unittest.TestCase):
    def test_cgimage_to_bgr_conversion(self):
        # Create a mock CGImage with width 10, height 10, bytesPerRow 48 (has 8 bytes padding per row)
        w, h, bpr = 10, 10, 48
        bgra_data = bytearray()
        for y in range(h):
            for x in range(w):
                bgra_data.extend([50, 100, 150, 255])  # B, G, R, A
            bgra_data.extend([0] * (bpr - w * 4))  # padding

        mock_image = Mock()
        with patch('Quartz.CGImageGetWidth', return_value=w), \
             patch('Quartz.CGImageGetHeight', return_value=h), \
             patch('Quartz.CGImageGetBytesPerRow', return_value=bpr), \
             patch('Quartz.CGImageGetDataProvider', return_value=Mock()), \
             patch('Quartz.CGDataProviderCopyData', return_value=bytes(bgra_data)):
            bgr = _cgimage_to_bgr(mock_image)
            self.assertEqual(bgr.shape, (10, 10, 3))
            self.assertEqual(bgr[0, 0, 0], 50)   # Blue
            self.assertEqual(bgr[0, 0, 1], 100)  # Green
            self.assertEqual(bgr[0, 0, 2], 150)  # Red

    def test_mac_capture_method_connected_state(self):
        capture = MacCaptureMethod()
        self.assertFalse(capture.connected())

        mock_window = Mock()
        mock_window.exists = True
        mock_window.hwnd = 12345
        capture.mac_window = mock_window
        self.assertTrue(capture.connected())

        mock_window.exists = False
        self.assertFalse(capture.connected())

    def test_mac_capture_get_frame_returns_bgr_array(self):
        mock_window = Mock()
        mock_window.exists = True
        mock_window.hwnd = 12345
        mock_window.x = 0
        mock_window.y = 0
        mock_window.width = 1920
        mock_window.height = 1080
        mock_window.scaling = 1.0

        capture = MacCaptureMethod(mac_window=mock_window)
        dummy_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        with patch('ok.device.capture_methods.mac_capture._cgimage_to_bgr', return_value=dummy_frame), \
             patch('Quartz.CGWindowListCreateImage', return_value=Mock()):
            frame = capture.get_frame()
            self.assertIsNotNone(frame)
            self.assertEqual(frame.shape, (1080, 1920, 3))


class TestMacWindow(unittest.TestCase):
    def test_mac_window_initialization(self):
        exit_event = Mock()
        with patch('Quartz.CGWindowListCopyWindowInfo', return_value=[]):
            window = MacWindow(exit_event, title="Wuthering Waves")
            self.assertEqual(window.title, "Wuthering Waves")
            self.assertEqual(window.hwnd, 0)
            self.assertFalse(window.exists)
            self.assertEqual(window.scaling, 1.0)

    def test_mac_window_get_abs_cords(self):
        exit_event = Mock()
        window = MacWindow(exit_event, title="Game")
        window.exists = True
        window.x = 100
        window.y = 200
        window.width = 1920
        window.height = 1080
        window.title_bar_height = 0
        window.scaling = 1.0

        screen_x, screen_y = window.get_abs_cords(500, 300)
        self.assertEqual(screen_x, 600)
        self.assertEqual(screen_y, 500)


class TestMacInteraction(unittest.TestCase):
    def test_mac_key_map_contains_common_keys(self):
        self.assertIn('f12', MAC_KEY_MAP)
        self.assertIn('space', MAC_KEY_MAP)
        self.assertIn('return', MAC_KEY_MAP)
        self.assertIn('shift', MAC_KEY_MAP)
        self.assertIn('cmd', MAC_KEY_MAP)
        self.assertEqual(MAC_KEY_MAP['space'], 49)
        self.assertEqual(MAC_KEY_MAP['return'], 36)
        self.assertEqual(MAC_KEY_MAP['escape'], 53)
        self.assertEqual(MAC_KEY_MAP['f2'], 120)
        self.assertEqual(MAC_KEY_MAP['a'], 0)
        self.assertEqual(MAC_KEY_MAP['w'], 13)
        self.assertEqual(MAC_KEY_MAP['s'], 1)
        self.assertEqual(MAC_KEY_MAP['d'], 2)
        self.assertEqual(MAC_KEY_MAP['e'], 14)
        self.assertEqual(MAC_KEY_MAP['q'], 12)
        self.assertEqual(MAC_KEY_MAP['r'], 15)
        self.assertEqual(MAC_KEY_MAP['b'], 11)
        self.assertEqual(MAC_KEY_MAP['m'], 46)

    def test_accessibility_check_handling(self):
        with patch('ApplicationServices.AXIsProcessTrusted', return_value=True):
            self.assertTrue(_has_accessibility_permissions())

        with patch('ApplicationServices.AXIsProcessTrusted', return_value=False):
            self.assertFalse(_has_accessibility_permissions())

    def test_mac_interaction_move_calls_quartz(self):
        mock_capture = Mock()
        mock_capture.get_abs_cords = Mock(return_value=(300, 400))
        mock_capture.mac_window = Mock(exists=True, is_frontmost=Mock(return_value=True))

        interaction = MacInteraction(mock_capture)
        with patch('ok.device.interaction_methods.mac_interaction.Quartz.CGEventCreateMouseEvent', return_value=Mock()) as create_event, \
             patch('ok.device.interaction_methods.mac_interaction.Quartz.CGEventPost') as post_event:
            interaction.move(100, 200)
            mock_capture.get_abs_cords.assert_called_once_with(100, 200)
            create_event.assert_called_once()
            post_event.assert_called_once()

    def test_send_key_a_and_f2(self):
        from ok.device.interaction_methods import mac_interaction as mi
        mock_capture = Mock()
        mock_capture.mac_window = Mock(exists=True, is_frontmost=Mock(return_value=True))
        interaction = MacInteraction(mock_capture)

        mock_event = Mock()
        with patch('Quartz.CGEventCreateKeyboardEvent', return_value=mock_event) as mock_create_event, \
             patch('Quartz.CGEventSetFlags') as mock_set_flags, \
             patch('Quartz.CGEventPost'), \
             patch.object(interaction, '_ensure_permissions', return_value=True):
            # 'a' has keycode 0, must NOT be ignored and must clear modifier flags
            interaction.send_key('a')
            mock_create_event.assert_any_call(None, 0, True)
            mock_create_event.assert_any_call(None, 0, False)
            a_flags = [c.args[1] for c in mock_set_flags.call_args_list]
            self.assertEqual(a_flags, [0, 0])

            mock_set_flags.reset_mock()
            # 'f2' has keycode 120 and carries SecondaryFn
            interaction.send_key('f2')
            mock_create_event.assert_any_call(None, 120, True)
            mock_create_event.assert_any_call(None, 120, False)
            f2_flags = [c.args[1] for c in mock_set_flags.call_args_list]
            self.assertEqual(f2_flags, [mi.MODIFIER_FLAGS['fn'], mi.MODIFIER_FLAGS['fn']])

    def test_send_key_combo_fn_f2(self):
        from ok.device.interaction_methods import mac_interaction as mi
        mock_capture = Mock()
        mock_capture.mac_window = Mock(exists=True, is_frontmost=Mock(return_value=True))
        interaction = MacInteraction(mock_capture)

        mock_event = Mock()
        with patch('Quartz.CGEventCreateKeyboardEvent', return_value=mock_event) as mock_create_event, \
             patch('Quartz.CGEventSetFlags') as mock_set_flags, \
             patch('Quartz.CGEventGetFlags', return_value=mi.MODIFIER_FLAGS['fn']), \
             patch('Quartz.CGEventPost'), \
             patch.object(interaction, '_ensure_permissions', return_value=True):
            # 'fn+f2': must NOT emit physical fn (keycode 63); apply SecondaryFn flag to f2 (120)
            interaction.send_key('fn+f2')
            created_keycodes = [c.args[1] for c in mock_create_event.call_args_list]
            self.assertNotIn(63, created_keycodes)
            self.assertEqual(created_keycodes, [120, 120])
            self.assertEqual(
                [c.args[1] for c in mock_set_flags.call_args_list],
                [mi.MODIFIER_FLAGS['fn'], mi.MODIFIER_FLAGS['fn']],
            )

            # Subsequent 'q' (keycode 12) must explicitly clear SecondaryFn so macOS won't open Quick Note
            mock_create_event.reset_mock()
            mock_set_flags.reset_mock()
            interaction.send_key('q')
            self.assertEqual([c.args[1] for c in mock_create_event.call_args_list], [12, 12])
            self.assertEqual([c.args[1] for c in mock_set_flags.call_args_list], [0, 0])

            # Non-fn combo 'ctrl+c' still presses/releases physical ctrl (59) and flags c (8)
            mock_create_event.reset_mock()
            mock_set_flags.reset_mock()
            interaction.send_key('ctrl+c')
            self.assertEqual([c.args[1] for c in mock_create_event.call_args_list], [59, 8, 8, 59])
            self.assertEqual(
                [c.args[1] for c in mock_set_flags.call_args_list],
                [0, mi.MODIFIER_FLAGS['ctrl'], mi.MODIFIER_FLAGS['ctrl'], 0],
            )


class TestCursorHelpers(unittest.TestCase):
    def test_cursor_get_and_set(self):
        if sys.platform == 'darwin':
            pos = get_cursor_pos()
            self.assertIsInstance(pos, tuple)
            self.assertEqual(len(pos), 2)
            self.assertIsInstance(pos[0], int)
            self.assertIsInstance(pos[1], int)


class TestMacTitleBar(unittest.TestCase):
    def test_connection_macos_device_label(self):
        from ok.ui.qt.shell.connection import device_label

        mac_device = {
            'address': '',
            'imei': 'mac',
            'device': 'macos',
            'nick': 'Wuthering Waves',
            'connected': False,
            'resolution': '0x0'
        }
        label = device_label(mac_device)
        self.assertIn("Mac", label)
        self.assertIn("Wuthering Waves", label)

    def test_connection_capture_and_interaction_options_macos(self):
        from ok.ui.qt.shell.connection import capture_options, interaction_options

        mac_device = {'device': 'macos'}
        mock_dm = Mock()
        mock_dm.mac_config = {'capture_method': ['MacCapture'], 'interaction': ['Mac']}
        mock_dm.get_preferred_capture.return_value = 'MacCapture'
        mock_dm.get_preferred_interaction.return_value = 'Mac'

        cap_opts, cap_idx, cap_names = capture_options(mock_dm, mac_device)
        self.assertEqual(cap_names, ['MacCapture'])
        self.assertEqual(cap_idx, 0)
        self.assertEqual(cap_opts[0][0], 'MacCapture')

        int_opts, int_idx, int_names = interaction_options(mock_dm, mac_device)
        self.assertEqual(int_names, ['Mac'])
        self.assertEqual(int_idx, 0)
        self.assertEqual(int_opts[0][0], 'Mac')

    def test_run_bar_connection_pill_shows_macos_chips(self):
        from PySide6.QtWidgets import QApplication
        from ok.ui.qt.shell.run_bar import ConnectionPill

        app = QApplication.instance() or QApplication([])
        pill = ConnectionPill()
        mock_dm = Mock()
        mock_dm.get_preferred_device.return_value = {
            'device': 'macos',
            'nick': 'Wuthering Waves',
            'connected': True,
            'resolution': '1920x1080',
        }
        mock_dm.get_preferred_capture.return_value = 'MacCapture'
        mock_dm.get_preferred_interaction.return_value = 'Mac'

        pill.update_from(mock_dm)
        self.assertEqual(pill.capture_chip.text(), 'MacCapture')
        self.assertEqual(pill.interaction_chip.text(), 'Mac')
        self.assertFalse(pill.capture_chip.isHidden())
        self.assertFalse(pill.interaction_chip.isHidden())
        pill.deleteLater()

    def test_run_bar_hotkeys_noop_on_non_windows(self):
        from ok.ui.qt.shell.run_bar import RunBar

        rb = RunBar.__new__(RunBar)
        rb.handler = Mock()
        with patch('ok.ui.qt.shell.run_bar.IS_WINDOWS', False), \
             patch('ok.ui.qt.shell.run_bar.windll', None):
            RunBar._rebind_hotkey('F11')
            rb._check_hotkey()
            rb._release_hotkey()
            rb.handler.stop.assert_called_once()

    def test_main_window_system_accent_returns_none_on_non_windows(self):
        from ok.ui.qt.MainWindow import MainWindow

        mw = MainWindow.__new__(MainWindow)
        with patch('ok.util.os_support.IS_WINDOWS', False):
            self.assertIsNone(mw._system_accent())

    def test_find_game_window_chinese_and_process_names(self):
        import threading
        from ok.device.capture_methods.mac_window import MacWindow
        exit_event = threading.Event()
        window = MacWindow(exit_event=exit_event, title="Wuthering Waves", exe_names=["Wuthering Waves.app"])

        sample_windows = [
            {'kCGWindowNumber': 101, 'kCGWindowOwnerName': '鸣潮', 'kCGWindowName': '',
             'kCGWindowBounds': {'X': 0, 'Y': 0, 'Width': 1920, 'Height': 1080}},
            {'kCGWindowNumber': 102, 'kCGWindowOwnerName': 'Client-Mac-Shipping', 'kCGWindowName': 'Main',
             'kCGWindowBounds': {'X': 0, 'Y': 0, 'Width': 1920, 'Height': 1080}},
            {'kCGWindowNumber': 103, 'kCGWindowOwnerName': 'SystemUIServer', 'kCGWindowName': '',
             'kCGWindowBounds': {'X': 0, 'Y': 0, 'Width': 30, 'Height': 30}},
        ]

        with patch('ok.device.capture_methods.mac_window.Quartz.CGWindowListCopyWindowInfo', return_value=sample_windows):
            wid, bounds, owner = window._find_game_window()
            self.assertEqual(wid, 101)
            self.assertEqual(owner, '鸣潮')

    def test_device_manager_get_mac_app_path(self):
        from ok.device.DeviceManager import DeviceManager
        dm = DeviceManager.__new__(DeviceManager)
        dm.mac_config = {'bundle_id': ['com.kurogame.mingchao']}

        with patch('os.path.exists', side_effect=lambda p: p == '/Applications/鸣潮.app'):
            app_path = dm.get_mac_app_path()
            self.assertEqual(app_path, '/Applications/鸣潮.app')

    def test_device_manager_get_exe_path_macos(self):
        from ok.device.DeviceManager import DeviceManager
        dm = DeviceManager.__new__(DeviceManager)
        dm.get_mac_app_path = Mock(return_value='/Applications/鸣潮.app')
        device = {'device': 'macos', 'full_path': '/Applications/鸣潮.app'}
        self.assertEqual(dm.get_exe_path(device), '/Applications/鸣潮.app')

    def test_process_execute_macos(self):
        from ok.util.process import execute
        with patch('sys.platform', 'darwin'), \
             patch('os.path.exists', return_value=True), \
             patch('subprocess.Popen') as mock_popen:
            success = execute('/Applications/鸣潮.app')
            self.assertTrue(success)
            mock_popen.assert_called_once_with(['open', '/Applications/鸣潮.app'])

    def test_start_controller_check_mac_permissions(self):
        from ok.core.start_controller import StartController
        sc = StartController.__new__(StartController)
        sc.tr = lambda s: s

        mock_quartz = Mock()
        mock_quartz.CGPreflightScreenCaptureAccess.return_value = False

        with patch('sys.platform', 'darwin'), \
             patch.dict('sys.modules', {'Quartz': mock_quartz}):
            # Passive check (request=False) should not prompt
            err_passive = sc.check_mac_permissions(request=False)
            self.assertIn("屏幕录制权限", err_passive)
            mock_quartz.CGRequestScreenCaptureAccess.assert_not_called()

            # Active check (request=True) prompts once
            err = sc.check_mac_permissions(request=True)
            self.assertIn("屏幕录制权限", err)
            mock_quartz.CGRequestScreenCaptureAccess.assert_called_once()

            # Subsequent active check should NOT prompt again
            err2 = sc.check_mac_permissions(request=True)
            self.assertIn("屏幕录制权限", err2)
            mock_quartz.CGRequestScreenCaptureAccess.assert_called_once()

    def test_start_controller_check_mac_accessibility_permissions(self):
        from ok.core.start_controller import StartController
        sc = StartController.__new__(StartController)
        sc.tr = lambda s: s

        mock_quartz = Mock()
        mock_quartz.CGPreflightScreenCaptureAccess.return_value = True

        mock_as = Mock()
        mock_as.AXIsProcessTrusted.return_value = False
        mock_as.kAXTrustedCheckOptionPrompt = 'AXTrustedCheckOptionPrompt'

        with patch('sys.platform', 'darwin'), \
             patch.dict('sys.modules', {'Quartz': mock_quartz, 'ApplicationServices': mock_as}):
            # Passive check should not prompt
            err_passive = sc.check_mac_permissions(request=False)
            self.assertIn("辅助功能权限", err_passive)
            mock_as.AXIsProcessTrustedWithOptions.assert_not_called()

            # Active check should prompt once
            err = sc.check_mac_permissions(request=True)
            self.assertIn("辅助功能权限", err)
            mock_as.AXIsProcessTrustedWithOptions.assert_called_once()

            # Subsequent check should not prompt again
            err2 = sc.check_mac_permissions(request=True)
            self.assertIn("辅助功能权限", err2)
            mock_as.AXIsProcessTrustedWithOptions.assert_called_once()

    def test_capture_method_placeholders_safe_for_isinstance(self):
        from ok.device.capture import BrowserCaptureMethod, BitBltCaptureMethod, DesktopDuplicationCaptureMethod
        self.assertIsNotNone(BrowserCaptureMethod)
        self.assertIsNotNone(BitBltCaptureMethod)
        self.assertFalse(isinstance(object(), BrowserCaptureMethod))
        self.assertFalse(isinstance(MacCaptureMethod(), BrowserCaptureMethod))
        self.assertFalse(isinstance(MacCaptureMethod(), BitBltCaptureMethod))

    def test_get_path_relative_to_exe_finds_bundle_resources(self):
        import tempfile
        from pathlib import Path
        from ok.util.file import get_path_relative_to_exe

        with tempfile.TemporaryDirectory() as tmp_dir:
            bundle_dir = Path(tmp_dir) / "MyApp.app" / "Contents"
            macos_dir = bundle_dir / "MacOS"
            resources_dir = bundle_dir / "Resources"
            macos_dir.mkdir(parents=True)
            resources_dir.mkdir(parents=True)

            mock_exe = macos_dir / "myapp"
            mock_exe.touch()
            target_res = resources_dir / "i18n" / "zh_CN"
            target_res.mkdir(parents=True)

            with patch('sys.frozen', True, create=True), \
                 patch('sys.executable', str(mock_exe)):
                found = get_path_relative_to_exe("i18n", "zh_CN")
                self.assertEqual(found, str(target_res))

    def test_explorer_dispatch_macos(self):
        from pathlib import Path
        from ok.util.explorer import open_explorer_folder, reveal_in_explorer
        with patch('sys.platform', 'darwin'), \
             patch('subprocess.Popen') as mock_popen:
            open_explorer_folder('/tmp')
            mock_popen.assert_called_with(['open', str(Path('/tmp').resolve())])

            test_file = Path('/tmp/test.log')
            with patch('pathlib.Path.exists', return_value=True):
                reveal_in_explorer(str(test_file))
                mock_popen.assert_called_with(['open', '-R', str(test_file.resolve())])

    def test_windows_schedule_safe_on_macos(self):
        from ok.util.windows_schedule import WindowsScheduleManager
        with patch('sys.platform', 'darwin'):
            manager = WindowsScheduleManager(config={"gui_title": "OK-Test"})
            manager._init_com_service()
            self.assertIsNone(manager.SCHEDULE_SERVICE)
            self.assertEqual(manager._query_tasks_via_schtasks(), [])
            self.assertFalse(manager._create_task_via_schtasks("test", 1, Mock(), True, "\\path"))
            self.assertFalse(manager._delete_task_by_path("\\path"))
            self.assertFalse(manager._set_task_enabled("\\path", True))

    def test_mac_window_filters_helper_app(self):
        exit_event = Mock()
        window = MacWindow(exit_event, title=["Wuthering Waves", "鸣潮"])
        mock_window_list = [
            # Helper app window (OK-WW) - must be ignored!
            {
                'kCGWindowNumber': 9999,
                'kCGWindowOwnerName': '鸣潮小助手',
                'kCGWindowName': '',
                'kCGWindowOwnerPID': 18152,
                'kCGWindowBounds': {'X': 100, 'Y': 100, 'Width': 1200, 'Height': 800},
            },
            # Real game window
            {
                'kCGWindowNumber': 5750,
                'kCGWindowOwnerName': '鸣潮',
                'kCGWindowName': '',
                'kCGWindowOwnerPID': 18136,
                'kCGWindowBounds': {'X': 0, 'Y': 0, 'Width': 640, 'Height': 432},
            }
        ]
        with patch('Quartz.CGWindowListCopyWindowInfo', return_value=mock_window_list):
            win_id, bounds, owner = window._find_game_window()
            self.assertEqual(win_id, 5750)
            self.assertEqual(owner, '鸣潮')
            self.assertEqual(window.game_pid, 18136)

    def test_mac_window_bring_to_front_pid_activation(self):
        exit_event = Mock()
        window = MacWindow(exit_event, title="Game")
        window.exists = True
        window.game_pid = 18136

        mock_ns_app = Mock()
        mock_app = Mock()
        mock_ns_app.runningApplicationWithProcessIdentifier_.return_value = mock_app
        with patch('ok.device.capture_methods.mac_window.NSRunningApplication', mock_ns_app):
            success = window.bring_to_front()
            self.assertTrue(success)
            mock_ns_app.runningApplicationWithProcessIdentifier_.assert_called_once_with(18136)
            mock_app.activateWithOptions_.assert_called_once_with(2)

    def test_mac_interaction_permission_throttling(self):
        mock_capture = Mock()
        interaction = MacInteraction(mock_capture)
        with patch('ok.device.interaction_methods.mac_interaction._has_accessibility_permissions', return_value=False), \
             patch('ok.device.interaction_methods.mac_interaction.logger.warning') as mock_log:
            # First call logs warning
            self.assertFalse(interaction._ensure_permissions())
            self.assertEqual(mock_log.call_count, 1)

            # Immediate second call should be throttled (no duplicate log)
            self.assertFalse(interaction._ensure_permissions())
            self.assertEqual(mock_log.call_count, 1)

    def test_calculate_title_bar_height_for_16_10(self):
        exit_event = Mock()
        window = MacWindow(exit_event, title="Game")
        # 640x432 with 32pt title bar gives 640x400 (16:10)
        tb = window._calculate_title_bar_height(640, 432)
        self.assertEqual(tb, 32)

        # Already 16:10 or 16:9 -> no title bar deduction
        self.assertEqual(window._calculate_title_bar_height(640, 400), 0)
        self.assertEqual(window._calculate_title_bar_height(1280, 720), 0)

    def test_mac_window_coordinates_with_title_bar(self):
        exit_event = Mock()
        window = MacWindow(exit_event, title="Game")
        window.x = 100
        window.y = 50
        window.title_bar_height = 32
        window.scaling = 2.0

        # Game-relative (200, 100) -> on Retina 2x: dx = 100, dy = 50
        # Absolute coords should add title_bar_height to Y:
        # X: 100 + 100 = 200, Y: 50 + 32 + 50 = 132
        abs_x, abs_y = window.get_abs_cords(200, 100)
        self.assertEqual(abs_x, 200)
        self.assertEqual(abs_y, 132)

    def test_mac_capture_crops_title_bar_when_window_captured(self):
        mock_window = Mock()
        mock_window.exists = True
        mock_window.visible = True
        mock_window.x = 0
        mock_window.y = 0
        mock_window.width = 640
        mock_window.height = 400
        mock_window.hwnd = 1001
        mock_window.title_bar_height = 32
        mock_window.scaling = 2.0

        capture = MacCaptureMethod(mac_window=mock_window)
        import numpy as np
        # Simulate 1280x864 image (Retina 640x432)
        raw_image = np.zeros((864, 1280, 3), dtype=np.uint8)

        with patch('Quartz.CGWindowListCreateImage', return_value=Mock()), \
             patch('ok.device.capture_methods.mac_capture._cgimage_to_bgr', return_value=raw_image):
            frame = capture.do_get_frame()
            self.assertIsNotNone(frame)
            # 864 - (32 * 2) = 800
            self.assertEqual(frame.shape, (800, 1280, 3))

    def test_multi_aspect_ratio_validation(self):
        from ok.util.window import ratio_text_to_number
        from ok.util.collection import parse_ratio

        # List of string ratios
        ratios = ratio_text_to_number(['16:9', '16:10'])
        self.assertAlmostEqual(ratios[0], 16 / 9, places=3)
        self.assertAlmostEqual(ratios[1], 16 / 10, places=3)

        parsed = parse_ratio(['16:9', '16:10'])
        self.assertEqual(len(parsed), 2)

        # Test TaskExecutor check_frame_and_resolution with 16:10 frame
        from ok.task.TaskExecutor import TaskExecutor
        executor = TaskExecutor.__new__(TaskExecutor)
        executor.current_job = None
        executor.device_manager = Mock()
        import numpy as np
        frame_16_10 = np.zeros((800, 1280, 3), dtype=np.uint8)
        mock_method = Mock()
        mock_method.width = 1280
        mock_method.height = 800
        mock_method.get_frame.return_value = frame_16_10
        executor.device_manager.capture_method = mock_method

        support, res_str = executor.check_frame_and_resolution(['16:9', '16:10'], min_size=(1280, 720))
        self.assertTrue(support)
        self.assertEqual(res_str, '1280x800')

    def test_top_level_lazy_exports(self):
        from ok import (
            MacCaptureMethod as OkMacCaptureMethod,
            MacCaptureMethodFallback as OkMacCaptureMethodFallback,
            MacInteraction as OkMacInteraction,
            MacWindow as OkMacWindow,
        )
        from ok.device.capture_methods import (
            MacCaptureMethod as RealMacCaptureMethod,
            MacCaptureMethodFallback as RealMacCaptureMethodFallback,
            MacWindow as RealMacWindow,
        )
        from ok.device.interaction_methods import MacInteraction as RealMacInteraction

        self.assertIs(OkMacInteraction, RealMacInteraction)
        self.assertIs(OkMacCaptureMethod, RealMacCaptureMethod)
        self.assertIs(OkMacCaptureMethodFallback, RealMacCaptureMethodFallback)
        self.assertIs(OkMacWindow, RealMacWindow)

    def test_title_bar_height_ax_fallback_fullscreen_and_cache(self):
        from types import SimpleNamespace
        import ApplicationServices as app_svc

        exit_event = Mock()
        window = MacWindow(exit_event, title="Game")
        window.hwnd = 1404
        window.game_pid = 84195

        fake_app = object()
        fake_win = object()
        fake_btn = object()
        fullscreen = {'value': False}
        calls = {'count': 0}

        def fake_copy_attr(elem, attr, _out):
            if elem is fake_app and attr == app_svc.kAXWindowsAttribute:
                calls['count'] += 1
                return 0, [fake_win]
            if elem is fake_win and attr == app_svc.kAXSizeAttribute:
                return 0, 'win_sz'
            if elem is fake_win and attr == 'AXFullScreen':
                return 0, fullscreen['value']
            if elem is fake_win and attr == app_svc.kAXPositionAttribute:
                return 0, 'win_pos'
            if elem is fake_win and attr == app_svc.kAXCloseButtonAttribute:
                return 0, fake_btn
            if elem is fake_btn and attr == app_svc.kAXPositionAttribute:
                return 0, 'btn_pos'
            if elem is fake_btn and attr == app_svc.kAXSizeAttribute:
                return 0, 'btn_sz'
            return -1, None

        def fake_get_value(val, _typ, _out):
            mapping = {
                'win_sz': SimpleNamespace(width=756.0, height=523.0),
                'win_pos': SimpleNamespace(x=-89.0, y=-781.0),
                'btn_pos': SimpleNamespace(x=-81.0, y=-773.0),
                'btn_sz': SimpleNamespace(width=16.0, height=16.0),
            }
            return True, mapping[val]

        with patch.object(window, '_get_display_aspect_ratios', return_value=[]), \
                patch.object(app_svc, 'AXUIElementCreateApplication', return_value=fake_app), \
                patch.object(app_svc, 'AXUIElementCopyAttributeValue', side_effect=fake_copy_attr), \
                patch.object(app_svc, 'AXValueGetValue', side_effect=fake_get_value):
            # Non-16:9 / non-16:10 windowed size (756x523) falls back to AX -> 32pt
            self.assertEqual(window._calculate_title_bar_height(756, 523), 32)
            self.assertEqual(calls['count'], 1)
            # Second call with same (hwnd, w, h) hits cache
            self.assertEqual(window._calculate_title_bar_height(756, 523), 32)
            self.assertEqual(calls['count'], 1)
            # Fullscreen window returns 0
            fullscreen['value'] = True
            window._ax_tb_cache = (0, 0, 0, 0)
            self.assertEqual(window._calculate_title_bar_height(756, 523), 0)

    def test_update_mac_device_nick_is_string(self):
        from ok.device.DeviceManager import DeviceManager

        dm = DeviceManager.__new__(DeviceManager)
        dm.mac_config = {'title': ['Wuthering Waves', '鸣潮']}
        dm.mac_window = Mock()
        dm.mac_window.exists = True
        dm.mac_window.title = ['Wuthering Waves', '鸣潮']
        dm.mac_window.hwnds = [(1404, '鸣潮', 0, 0, 0, 0, 0, 0)]
        dm.mac_window.width = 756
        dm.mac_window.height = 491
        dm.device_dict = {}
        dm.get_mac_app_path = Mock(return_value='/Applications/鸣潮.app')

        with patch('ok.device.DeviceManager.sys.platform', 'darwin'):
            imei = dm.update_mac_device()
        self.assertEqual(imei, 'mac')
        self.assertEqual(dm.device_dict['mac']['nick'], '鸣潮')
        self.assertIsInstance(dm.device_dict['mac']['nick'], str)

        dm.mac_window.hwnds = []
        with patch('ok.device.DeviceManager.sys.platform', 'darwin'):
            dm.update_mac_device()
        self.assertEqual(dm.device_dict['mac']['nick'], 'Wuthering Waves')
        self.assertIsInstance(dm.device_dict['mac']['nick'], str)

    def test_cgimage_to_bgr_returns_none_when_data_is_none(self):
        from ok.device.capture_methods.mac_capture import _cgimage_to_bgr

        with patch('Quartz.CGImageGetWidth', return_value=100), \
                patch('Quartz.CGImageGetHeight', return_value=100), \
                patch('Quartz.CGImageGetBytesPerRow', return_value=400), \
                patch('Quartz.CGImageGetDataProvider', return_value=object()), \
                patch('Quartz.CGDataProviderCopyData', return_value=None):
            self.assertIsNone(_cgimage_to_bgr(object()))

        with patch('Quartz.CGImageGetWidth', return_value=100), \
                patch('Quartz.CGImageGetHeight', return_value=100), \
                patch('Quartz.CGImageGetBytesPerRow', return_value=400), \
                patch('Quartz.CGImageGetDataProvider', return_value=None):
            self.assertIsNone(_cgimage_to_bgr(object()))

    def test_mac_interaction_auto_activate_waits_for_focus_handoff(self):
        mock_window = Mock()
        mock_window.exists = True
        # Already frontmost -> no bring_to_front, no sleep
        mock_window.is_frontmost.return_value = True
        mock_capture = Mock(mac_window=mock_window)
        interaction = MacInteraction(mock_capture)
        with patch('ok.device.interaction_methods.mac_interaction.time.sleep') as mock_sleep:
            interaction._auto_activate()
        mock_window.bring_to_front.assert_not_called()
        mock_sleep.assert_not_called()

        # Not frontmost -> calls bring_to_front and waits until frontmost + settle
        mock_window.is_frontmost.side_effect = [False, False, True]
        mock_window.bring_to_front.return_value = True
        with patch('ok.device.interaction_methods.mac_interaction.time.sleep') as mock_sleep:
            interaction._auto_activate()
        mock_window.bring_to_front.assert_called_once()
        self.assertGreaterEqual(mock_sleep.call_count, 2)

    def test_mac_window_title_bar_uses_display_ratio_and_survives_ax_failure(self):
        import ApplicationServices as app_svc

        window = MacWindow(Mock(), title="Game")
        window.hwnd = 1404
        window.game_pid = 84195

        with patch.object(window, '_get_display_aspect_ratios', return_value=[1512 / 982]):
            self.assertEqual(window._calculate_title_bar_height(756, 523), 32)
            self.assertEqual(window._last_known_tb[1404], 32)
            self.assertEqual(window._calculate_title_bar_height(1512, 982), 0)

        fake_app = object()

        def broken_copy_attr(elem, attr, _out):
            if elem is fake_app and attr == app_svc.kAXWindowsAttribute:
                return 0, [fake_app]
            if elem is fake_app and attr == app_svc.kAXRoleAttribute:
                return 0, 'AXApplication'
            return -25205, None

        with patch.object(window, '_get_display_aspect_ratios', return_value=[]), \
                patch.object(app_svc, 'AXUIElementCreateApplication', return_value=fake_app), \
                patch.object(app_svc, 'AXUIElementCopyAttributeValue', side_effect=broken_copy_attr):
            self.assertEqual(window._detect_title_bar_height_via_ax(756, 523), 32)
            self.assertNotEqual(window._ax_tb_cache[:3], (1404, 756, 523))

    def test_mac_interaction_carries_held_modifier_flags_on_click(self):
        from ok.device.interaction_methods import mac_interaction as mi

        mock_capture = Mock(mac_window=Mock(exists=True, is_frontmost=Mock(return_value=True)))
        mock_capture.get_abs_cords.return_value = (100, 100)
        interaction = MacInteraction(mock_capture)

        mock_quartz = Mock()
        mock_quartz.CGEventGetFlags.return_value = 0
        mock_quartz.CGEventCreateKeyboardEvent.side_effect = lambda *_a: object()
        mock_quartz.CGEventCreateMouseEvent.side_effect = lambda *_a: object()
        mock_quartz.kCGHIDEventTap = 0
        mock_quartz.kCGSessionEventTap = 1
        mock_quartz.kCGEventMouseMoved = 5
        mock_quartz.kCGEventLeftMouseDown = 1
        mock_quartz.kCGEventLeftMouseUp = 2
        mock_quartz.kCGMouseButtonLeft = 0

        with patch.object(mi, 'Quartz', mock_quartz), \
                patch.object(mi, '_has_accessibility_permissions', return_value=True), \
                patch.object(mi.time, 'sleep'):
            interaction.send_key_down('alt')
            interaction.click(100, 100)
            interaction.send_key_up('alt')

        alt_flag = mi.MODIFIER_FLAGS['alt']
        self.assertTrue(any((call.args[1] & alt_flag) != 0 for call in mock_quartz.CGEventSetFlags.call_args_list))
        self.assertEqual(interaction._held_modifiers, set())

    def test_mac_window_and_base_task_hwnd_title(self):
        from ok.task.task import BaseTask

        window = MacWindow(Mock(), title="Game")
        window.hwnds = [(1234, '鸣潮', 0, 0, 0, 0, 0, 0)]
        self.assertEqual(window.hwnd_title, '鸣潮')

        task = BaseTask.__new__(BaseTask)
        task._executor = Mock(device_manager=Mock(hwnd_window=None, mac_window=window))
        self.assertEqual(task.hwnd_title, '鸣潮')

    def test_mac_interaction_scroll_uses_scroll_wheel_event(self):
        from ok.device.interaction_methods import mac_interaction as mi

        mock_capture = Mock(mac_window=Mock(exists=True, is_frontmost=Mock(return_value=True)))
        mock_capture.get_abs_cords.return_value = (756, 343)
        interaction = MacInteraction(mock_capture)

        move_event = object()
        wheel_event = object()
        mock_quartz = Mock()
        mock_quartz.CGEventCreateMouseEvent.return_value = move_event
        mock_quartz.CGEventCreateScrollWheelEvent.return_value = wheel_event
        mock_quartz.kCGEventMouseMoved = 5
        mock_quartz.kCGScrollEventUnitLine = 1
        mock_quartz.kCGSessionEventTap = 1

        with patch.object(mi, 'Quartz', mock_quartz), \
                patch.object(mi, '_has_accessibility_permissions', return_value=True), \
                patch.object(mi.time, 'sleep'):
            interaction.scroll(756, 343, -6)

        mock_quartz.CGEventCreateScrollWheelEvent.assert_called_once_with(None, 1, 1, -6)
        self.assertEqual(mock_quartz.CGEventPost.call_count, 2)
        self.assertIs(mock_quartz.CGEventPost.call_args_list[0].args[1], move_event)
        self.assertIs(mock_quartz.CGEventPost.call_args_list[1].args[1], wheel_event)

    def test_allowed_ratio_accepts_windowed_1512x982_while_preserving_out_of_ratio(self):
        import numpy as np
        from types import SimpleNamespace
        from ok.core.start_controller import StartController
        from ok.task.TaskExecutor import TaskExecutor
        from ok.task.task import ExecutorOperation
        from ok.util.collection import parse_ratio
        import ok.core.start_controller as sc_mod

        executor = TaskExecutor.__new__(TaskExecutor)
        executor.current_job = None
        executor.device_manager = Mock()

        ctrl = StartController.__new__(StartController)
        ctrl.config = {
            'supported_resolution': {
                'ratio': ['16:9', '16:10'],
                'allowed_ratio': ['1512:982'],
                'resize_to': [(1920, 1080), (1280, 800)],
                'min_size': (1280, 720),
            }
        }
        ctrl.tr = lambda s: s

        mac_window = Mock()
        fake_dm = SimpleNamespace(
            capture_method=SimpleNamespace(mac_window=mac_window),
            supported_ratio=parse_ratio(['16:9', '16:10']),
        )
        fake_og = SimpleNamespace(device_manager=fake_dm, executor=executor, global_config=Mock())

        with patch.object(sc_mod, 'og', fake_og), \
                patch.object(sc_mod, 'alert_error') as mock_alert:
            # 1) Windowed 1512x982 (1.54:1) passes check_resolution without resize/alert
            frame_win = np.zeros((982, 1512, 3), dtype=np.uint8)
            self.assertIsNone(ctrl.check_resolution(frame=frame_win))
            mac_window.try_resize_to.assert_not_called()
            mock_alert.assert_not_called()

            # 2) Fullscreen 3024x1898 (16:10) and 1920x1080 (16:9) still pass unchanged
            frame_fs = np.zeros((1898, 3024, 3), dtype=np.uint8)
            self.assertIsNone(ctrl.check_resolution(frame=frame_fs))
            frame_16_9 = np.zeros((1080, 1920, 3), dtype=np.uint8)
            self.assertIsNone(ctrl.check_resolution(frame=frame_16_9))
            mock_alert.assert_not_called()

        # 3) out_of_ratio() remains True for 1512x982 (preserving tall-window scaling/variance)
        #    and False for fullscreen 3024x1898 & 1920x1080.
        op = ExecutorOperation.__new__(ExecutorOperation)
        for w, h, expected_oor in ((1512, 982, True), (3024, 1898, False), (1920, 1080, False)):
            op._executor = SimpleNamespace(
                method=SimpleNamespace(width=w, height=h),
                device_manager=fake_dm,
            )
            self.assertEqual(op.out_of_ratio(), expected_oor, f"{w}x{h}")

