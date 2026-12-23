import pytest

from govorilka import updates, version

RELEASE = {
    "tag_name": "v0.3.3",
    "html_url": "https://github.com/fedintsevqq/govorilka/releases/tag/v0.3.3",
    "body": "Что нового\n" + "строка\n" * 200,
    "draft": False,
    "prerelease": False,
    "assets": [
        {"name": "Govorilka-0.3.3-windows-x64.exe", "browser_download_url": "https://example/win.exe", "size": 175_000_000, "digest": "sha256:aa11"},
        {"name": "Govorilka-0.3.3-macos-apple-silicon.dmg", "browser_download_url": "https://example/arm.dmg", "size": 157_000_000, "digest": "sha256:bb22"},
        {"name": "Govorilka-0.3.3-macos-intel.dmg", "browser_download_url": "https://example/intel.dmg", "size": 173_000_000, "digest": "sha256:cc33"},
    ],
}


def test_versions_are_compared_by_numbers_not_as_text():
    assert version.parse("v0.3.10") == (0, 3, 10) and version.parse("0.3.2") == (0, 3, 2)
    assert version.is_newer("0.3.10", "0.3.9") and not version.is_newer("0.3.9", "0.3.10")  # как числа, не как строки
    assert not version.is_newer("0.3.2", "0.3.2") and version.is_newer("1.0.0", "0.9.9")
    assert version.parse("latest") is None and not version.is_newer("мусор", "0.1.0")
    assert version.is_newer("0.0.1", "dev")  # из исходников любая версия новее


def test_the_right_file_is_picked_for_each_system():
    assert updates.asset_suffix("win32", "AMD64") == "windows-x64.exe"
    assert updates.asset_suffix("darwin", "arm64") == "macos-apple-silicon.dmg"
    assert updates.asset_suffix("darwin", "x86_64") == "macos-intel.dmg"
    for suffix, url, digest in (("windows-x64.exe", "https://example/win.exe", "aa11"), ("macos-intel.dmg", "https://example/intel.dmg", "cc33")):
        info = updates.parse_release(RELEASE, suffix)
        assert info.asset_url == url and info.sha256 == digest and info.version == "0.3.3"


def test_digest_prefix_case_and_bool_size_are_normalised():
    release = {**RELEASE, "assets": [{**RELEASE["assets"][0], "digest": "SHA256:AA11", "size": True}]}
    info = updates.parse_release(release, "windows-x64.exe")
    assert info.sha256 == "aa11" and info.size == 0


def test_release_notes_are_cut_and_unfit_releases_are_ignored():
    info = updates.parse_release(RELEASE, "windows-x64.exe")
    assert len(info.notes) <= updates.NOTES_LIMIT + 1 and info.notes.endswith("…")
    assert updates.parse_release({**RELEASE, "prerelease": True}) is None
    assert updates.parse_release({**RELEASE, "draft": True}) is None
    assert updates.parse_release({**RELEASE, "tag_name": "nightly"}) is None


def test_a_release_without_a_file_for_this_system_is_still_announced():
    info = updates.parse_release({**RELEASE, "assets": []}, "windows-x64.exe")
    assert info.version == "0.3.3" and info.asset_url == "" and info.page_url.endswith("v0.3.3")


def test_check_reports_only_a_newer_version():
    assert updates.check("0.3.2", fetch=lambda: RELEASE, suffix="windows-x64.exe").version == "0.3.3"
    assert updates.check("0.3.3", fetch=lambda: RELEASE, suffix="windows-x64.exe") is None  # последняя
    assert updates.check("0.4.0", fetch=lambda: RELEASE, suffix="windows-x64.exe") is None  # у вас даже новее
    with pytest.raises(updates.UpdateError):
        updates.check("0.3.2", fetch=lambda: {"tag_name": "странное"})


def test_network_failures_become_update_errors(monkeypatch):
    import urllib.error

    def offline(*a, **k):
        raise OSError("нет сети")

    monkeypatch.setattr(updates.urllib.request, "urlopen", offline)
    with pytest.raises(updates.UpdateError, match="нет связи"):
        updates.fetch_latest()

    def refused(*a, **k):
        raise urllib.error.HTTPError("u", 403, "rate limit", {}, None)

    monkeypatch.setattr(updates.urllib.request, "urlopen", refused)
    with pytest.raises(updates.UpdateError, match="403"):
        updates.fetch_latest()


def test_broken_release_shapes_do_not_crash_the_parser():
    # зеркало или прокси может отдать не объект и не тот список файлов: это «не наш формат», а не падение проверки
    assert updates.parse_release(None) is None  # type: ignore[arg-type]
    assert updates.parse_release([]) is None  # type: ignore[arg-type]
    assert updates.parse_release("релиз") is None  # type: ignore[arg-type]
    assert updates.parse_release({**RELEASE, "assets": "не список"}, "windows-x64.exe") is not None
    info = updates.parse_release(
        {**RELEASE, "assets": [42, {**RELEASE["assets"][0], "size": "большой"}]}, "windows-x64.exe"
    )
    assert info is not None and info.size == 0
    info = updates.parse_release(
        {**RELEASE, "assets": [{**RELEASE["assets"][0], "size": -5}]}, "windows-x64.exe"
    )
    assert info is not None and info.size == 0  # отрицательный размер не бывает: в UI он выглядел бы дико


def test_the_real_github_answers_in_the_format_we_expect():
    """Живой запрос: если GitHub недоступен, тест пропускается, а не падает."""
    try:
        data = updates.fetch_latest(timeout=10)
    except updates.UpdateError as exc:
        pytest.skip(f"GitHub недоступен: {exc}")
    info = updates.parse_release(data, "windows-x64.exe")
    assert info is not None and version.parse(info.version) is not None
    assert info.asset_name.endswith("windows-x64.exe") and info.asset_url.startswith("https://github.com/")
    assert len(info.sha256) == 64 and info.size > 1_000_000


def test_fetch_latest_outage_is_explained_without_english(monkeypatch):
    # «нет связи с GitHub ([Errno 111] Connection refused)» в окне обновлений человек не поймёт
    import urllib.error
    import urllib.request

    def refused(*_args, **_kwargs):
        raise urllib.error.URLError(ConnectionRefusedError("Connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(updates.UpdateError) as caught:
        updates.fetch_latest()
    assert "Connection refused" not in str(caught.value)
    assert "нет связи с GitHub" in str(caught.value)


def test_version_parse_survives_none():
    # None вместо строки версии — «не версия», а не AttributeError
    assert version.parse(None) is None
    assert version.parse(123) is None


def test_asset_suffix_survives_garbage_types(monkeypatch):
    # система/машина не строкой: берём настоящую платформу, а не падаем на startswith/lower
    monkeypatch.setattr(updates.platform, "machine", lambda: "ARM64")
    assert updates.asset_suffix(123, None) == updates.asset_suffix(None, None)
    assert updates.asset_suffix("darwin", 123) == "macos-apple-silicon.dmg"  # машина — настоящая (ARM64 замокали)
    assert updates.asset_suffix("darwin", []) == "macos-apple-silicon.dmg"


def test_fetch_latest_survives_garbage_url():
    # адрес не строкой: русская UpdateError, а не ValueError из конструктора Request вне try
    with pytest.raises(updates.UpdateError):
        updates.fetch_latest(123, timeout=1)
    with pytest.raises(updates.UpdateError):
        updates.fetch_latest(None, timeout=1)


def test_asset_helpers_survive_garbage(monkeypatch):
    # суффикс мусором: файл не подбираем, а не TypeError на endswith; размер мусором — ноль
    assert updates.pick_asset([{"name": "x.dmg"}], 123) is None
    info = updates.parse_release({**RELEASE, "assets": [{"name": "a.dmg", "browser_download_url": "https://x/a.dmg"}]},
                                  suffix=123)
    assert info is not None and info.asset_url == ""
    assert updates._asset_size(None) == 0
    assert updates._asset_size({"size": "мусор"}) == 0
    # таймаут мусором: обычный, а не TypeError из urllib ещё до запроса
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        raise OSError("сети нет")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(updates.UpdateError):
        updates.fetch_latest(timeout="мусор")
    assert seen["timeout"] == updates.TIMEOUT_S


def test_check_wraps_fetch_failures_in_update_error():
    # fetch мусором/падает: русский UpdateError, а не сырой RuntimeError/TypeError наружу
    with pytest.raises(updates.UpdateError, match="Не получилось проверить обновления"):
        updates.check(fetch=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(updates.UpdateError, match="Не получилось проверить обновления"):
        updates.check(fetch=123)
