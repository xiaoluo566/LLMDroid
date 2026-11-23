"""Exercise screenshot transport, validation, and compatibility without a device."""
from io import BytesIO
import logging
from pathlib import Path
import subprocess
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))

from droidbot.adapter.adb import ADB
from droidbot.device import Device


def png_bytes(color='blue'):
    png = BytesIO()
    Image.new('RGB', (2, 3), color=color).save(png, format='PNG')
    return png.getvalue()


def screenshot_device(tmp_path):
    device = Device.__new__(Device)
    device.logger = Mock(spec=logging.Logger)
    device.output_dir = tmp_path
    device.adb = Mock()
    device.minicap = None
    device.adapters = {device.minicap: False}
    device.pull_file = Mock()
    return device


def test_adb_capture_uses_one_binary_command_for_the_selected_device():
    adb = ADB(SimpleNamespace(serial='test-serial'))
    raw = png_bytes()

    with patch('droidbot.adapter.adb.subprocess.check_output', return_value=raw) as command:
        assert adb.screencap() == raw

    command.assert_called_once_with(
        ['adb', '-s', 'test-serial', 'exec-out', 'screencap', '-p'],
        stderr=subprocess.PIPE, timeout=5, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )


def test_complete_png_is_saved_without_remote_storage(tmp_path):
    device = screenshot_device(tmp_path)
    device.adb.screencap.return_value = png_bytes()

    image_path = Path(device.take_screenshot())

    assert image_path.parent == tmp_path / 'temp'
    assert image_path.suffix == '.png'
    assert image_path.read_bytes() == png_bytes()
    device.adb.screencap.assert_called_once_with()
    device.adb.shell.assert_not_called()
    device.pull_file.assert_not_called()


@pytest.mark.parametrize('error', [
    OSError('missing adb'),
    subprocess.CalledProcessError(1, 'exec-out'),
    subprocess.TimeoutExpired('exec-out', 5),
])
def test_stream_failure_uses_existing_capture_pull_and_cleanup(tmp_path, error):
    device = screenshot_device(tmp_path)
    device.adb.screencap.side_effect = error
    device.pull_file.side_effect = lambda _, path: Path(path).write_bytes(png_bytes('red'))

    image_path = Path(device.take_screenshot())

    assert image_path.read_bytes() == png_bytes('red')
    remote = f'/sdcard/{image_path.name}'
    assert device.adb.shell.call_args_list == [call(f'screencap -p {remote}'), call(f'rm {remote}')]
    device.pull_file.assert_called_once_with(remote, str(image_path))
    device.adb.screencap.assert_called_once_with()


@pytest.mark.parametrize('binary_output', [b'error\n', png_bytes()[:-1], png_bytes()[:45] + png_bytes()[47:]])
def test_corrupt_or_truncated_stream_is_replaced_by_legacy_png(tmp_path, binary_output):
    device = screenshot_device(tmp_path)
    device.adb.screencap.return_value = binary_output
    device.pull_file.side_effect = lambda _, path: Path(path).write_bytes(png_bytes('red'))

    image_path = Path(device.take_screenshot())

    assert image_path.read_bytes() == png_bytes('red')
    assert list((tmp_path / 'temp').iterdir()) == [image_path]
    device.adb.screencap.assert_called_once_with()
    device.pull_file.assert_called_once()


def test_minicap_screenshot_remains_preferred(tmp_path):
    device = screenshot_device(tmp_path)
    device.minicap = Mock()
    device.minicap.last_screen = b'minicap-jpeg'
    device.adapters = {device.minicap: True}

    image_path = Path(device.take_screenshot())

    assert image_path.suffix == '.jpg'
    assert image_path.read_bytes() == b'minicap-jpeg'
    device.adb.screencap.assert_not_called()
    device.adb.shell.assert_not_called()


def test_no_output_directory_does_not_capture(tmp_path):
    device = screenshot_device(tmp_path)
    device.output_dir = None

    assert device.take_screenshot() is None
    device.adb.screencap.assert_not_called()
    assert not (tmp_path / 'temp').exists()


def test_consecutive_snapshots_preserve_distinct_screen_evidence(tmp_path):
    device = screenshot_device(tmp_path)
    before, after = png_bytes('red'), png_bytes('green')
    device.adb.screencap.side_effect = [before, after]

    with patch('droidbot.device.datetime') as clock:
        clock.now.return_value = datetime(2026, 11, 23, 12, 0, 0)
        before_path = Path(device.take_screenshot())
        after_path = Path(device.take_screenshot())

    assert before_path != after_path
    assert before_path.read_bytes() == before
    assert after_path.read_bytes() == after
