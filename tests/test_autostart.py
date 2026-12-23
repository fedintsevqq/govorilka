"""Автозапуск при входе в систему: записи XDG, LaunchAgent и починка старого пути после обновления."""

import plistlib
import sys
import pytest

from govorilka import autostart


@pytest.fixture()
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def test_launch_command_runs_background(monkeypatch):
    monkeypatch.setattr(autostart, "FROZEN", False)
    command = autostart.launch_command()
    assert command[1:] == ["-m", "govorilka", "--background"]


def test_frozen_app_starts_itself_with_background_flag(monkeypatch):
    monkeypatch.setattr(autostart, "FROZEN", True)
    assert autostart.launch_command() == [sys.executable, "--background"]


def test_unstable_location_is_recognised():
    # из образа диска и из временной копии macOS автозапуск после перезагрузки не нашёл бы программу
    assert autostart.unstable_location("/Volumes/Govorilka/Govorilka.app/Contents/MacOS/Govorilka")
    assert autostart.unstable_location("/private/var/folders/xy/AppTranslocation/123/d/Govorilka.app")
    assert not autostart.unstable_location("/Applications/Govorilka.app/Contents/MacOS/Govorilka")


def test_linux_autostart_entry_round_trip(linux, monkeypatch):
    command = ["/usr/local/bin/govorilka", "--background"]
    monkeypatch.setattr(autostart, "launch_command", lambda: command)
    assert not autostart.is_enabled()

    autostart.set_enabled(True)
    path = autostart.xdg_autostart_path()
    assert path == linux / "config" / "autostart" / "govorilka.desktop"
    text = path.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in text and "Type=Application" in text
    assert "Exec=/usr/local/bin/govorilka --background" in text
    assert "X-GNOME-Autostart-enabled=true" in text
    assert autostart.is_enabled()
    assert autostart.registered_command() == "/usr/local/bin/govorilka --background"

    autostart.set_enabled(False)
    assert not path.exists()
    assert not autostart.is_enabled()
    assert autostart.registered_command() is None


def test_exec_with_spaces_stays_one_command(linux, monkeypatch):
    command = ["/home/user/Мои программы/govorilka", "--background"]
    monkeypatch.setattr(autostart, "launch_command", lambda: command)
    autostart.set_enabled(True)
    entry = autostart.registered_command()
    assert "Мои программы" in entry and entry.endswith("--background")
    # формат .desktop понимает двойные кавычки XDG, а не shell-одинарные от shlex
    assert entry == '"/home/user/Мои программы/govorilka" --background'


def test_exec_line_doubles_percents_and_escapes_quotes():
    assert autostart._linux_exec_line(["/путь/100%/gov", "--background"]) == '"/путь/100%%/gov" --background'
    assert autostart._linux_exec_line(['/путь/"x"/gov']) == '"/путь/\\"x\\"/gov"'
    assert autostart._linux_exec_line(["/usr/bin/gov"]) == "/usr/bin/gov"


def test_refresh_repairs_a_stale_path(linux, monkeypatch):
    # файлы релизов называются по версии: после обновления запись вела бы на удалённый файл
    autostart.set_enabled(True, ["/opt/Govorilka-0.6.0/govorilka", "--background"])
    monkeypatch.setattr(autostart, "launch_command", lambda: ["/opt/Govorilka-0.7.0/govorilka", "--background"])
    assert autostart.refresh() is True
    assert "0.7.0" in (autostart.registered_command() or "")
    assert autostart.refresh() is False  # второй раз чинить нечего


def test_refresh_does_nothing_when_autostart_is_off(linux, monkeypatch):
    monkeypatch.setattr(autostart, "launch_command", lambda: ["/opt/govorilka", "--background"])
    assert autostart.refresh() is False
    assert not autostart.xdg_autostart_path().exists()


def test_mac_launch_agent_plist(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    command = ["/Applications/Govorilka.app/Contents/MacOS/Govorilka", "--background"]
    data = plistlib.loads(autostart.launch_agent_plist(command))
    assert data["Label"] == autostart.LAUNCH_AGENT_ID
    assert data["ProgramArguments"] == command
    assert data["RunAtLoad"] is True
    assert data["AssociatedBundleIdentifiers"] == [autostart.BUNDLE_ID]  # «Объекты входа» показывают значок


def test_mac_entry_is_written_and_removed(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    agent = tmp_path / "agent.plist"
    autostart.set_enabled(True, ["/Applications/Govorilka.app/Contents/MacOS/Govorilka", "--background"], agent_path=agent)
    assert autostart.is_enabled(agent_path=agent)
    assert "Govorilka.app" in (autostart.registered_command(agent_path=agent) or "")
    autostart.set_enabled(False, agent_path=agent)
    assert not agent.exists()


def test_autostart_from_dmg_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(OSError) as caught:
        autostart.set_enabled(True, ["/Volumes/Govorilka/Govorilka.app/Contents/MacOS/Govorilka", "--background"],
                              agent_path=tmp_path / "agent.plist")
    assert "Программы" in str(caught.value)


def test_unknown_platform_is_refused(monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd")
    with pytest.raises(OSError):
        autostart.set_enabled(True, ["/usr/local/bin/govorilka"])
    assert autostart.is_enabled() is False
    assert autostart.registered_command() is None


def test_registered_command_tolerates_a_broken_launch_agent(tmp_path, monkeypatch):
    # руками правленный LaunchAgent: корень plist — массив, а ProgramArguments — строка.
    # Раньше: AttributeError (ронял проверку автозапуска), а строка превращалась в «/ b i n /…»
    import plistlib

    monkeypatch.setattr(autostart.sys, "platform", "darwin")
    broken = tmp_path / "broken.plist"
    broken.write_bytes(plistlib.dumps(["Не словарь"]))
    assert autostart.registered_command(agent_path=broken) is None
    broken.write_bytes(plistlib.dumps({"ProgramArguments": "/bin/echo"}))
    assert autostart.registered_command(agent_path=broken) is None


def test_exec_line_escapes_newline_inside_argument():
    # перевод строки в аргументе рвал файл .desktop на две строки: вторая могла стать своей директивой
    line = autostart._linux_exec_line(["govorilka", "первая\nExec=чужая программа"])
    assert "\n" not in line and "\\n" in line


def test_autostart_helpers_survive_garbage():
    # None вместо пути/команды — «не из образа» и пустой plist, а не TypeError
    assert autostart.unstable_location(None) is False
    assert autostart.unstable_location(123) is False
    assert autostart.launch_agent_plist(None) == autostart.launch_agent_plist([])


def test_launch_agent_plist_survives_garbage_command():
    # команда мусором: пустой список аргументов, а не TypeError и не буквы строки в plist
    assert autostart.launch_agent_plist(123) == autostart.launch_agent_plist([])
    assert autostart.launch_agent_plist("строка") == autostart.launch_agent_plist([])
