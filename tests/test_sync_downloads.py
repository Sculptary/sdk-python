import io
import os
import stat

import httpx
import pytest

from sculptary import Asset, Sculptary


@pytest.fixture(params=["raw", "preview"])
def download(request):
    def run(response, dest):
        transport = httpx.MockTransport(lambda _: response)
        with Sculptary(host="https://example.test", token="", transport=transport) as client:
            if request.param == "raw":
                return client.contents.download("alice/model", "model.glb", dest)
            asset = Asset.from_api({"id": "1", "path": "model.glb", "commit": "abc", "format": "glb", "status": "ready"})
            return client.assets.download_preview("alice/model", asset, dest)

    return run


@pytest.mark.parametrize("existing", [True, False])
def test_interrupted_download_leaves_destination_untouched(download, tmp_path, existing):
    target = tmp_path / "model.glb"
    if existing:
        target.write_bytes(b"previous contents")

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            yield b"partial contents"
            raise httpx.ReadError("interrupted")

    with pytest.raises(httpx.ReadError):
        download(httpx.Response(200, stream=Interrupted()), target)
    if existing:
        assert target.read_bytes() == b"previous contents"
    assert set(tmp_path.iterdir()) == ({target} if existing else set())


@pytest.mark.parametrize("payload", [b"", b"new contents"])
def test_complete_download_replaces_destination(download, tmp_path, payload):
    target = tmp_path / "model.glb"
    target.write_bytes(b"previous contents")
    assert download(httpx.Response(200, content=payload), target) == len(payload)
    assert target.read_bytes() == payload
    assert list(tmp_path.iterdir()) == [target]


def test_short_writes_deliver_all_bytes(download):
    class ShortWriter(io.BytesIO):
        def write(self, data):
            return super().write(data[:2])

    dest = ShortWriter()
    assert download(httpx.Response(200, content=b"complete"), dest) == 8
    assert dest.getvalue() == b"complete"


def test_zero_progress_fails_and_leaves_caller_stream_open(download):
    class Stalled(io.BytesIO):
        def write(self, data):
            return 0

    dest = Stalled()
    with pytest.raises(OSError):
        download(httpx.Response(200, content=b"data"), dest)
    assert not dest.closed


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX file mode bits and symlinks")
def test_sync_download_updates_link_target_and_preserves_permissions(download, tmp_path):
    target = tmp_path / "model.glb"
    target.write_bytes(b"old")
    target.chmod(0o640)
    link = tmp_path / "linked.glb"
    link.symlink_to(target.name)
    assert download(httpx.Response(200, content=b"new"), link) == 3
    assert link.is_symlink() and target.read_bytes() == b"new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="uses a POSIX named pipe")
def test_download_to_named_pipe_preserves_the_pipe(download, tmp_path):
    target = tmp_path / "pipe"
    os.mkfifo(target)
    with os.fdopen(os.open(target, os.O_RDONLY | os.O_NONBLOCK), "rb") as reader:
        assert download(httpx.Response(200, content=b"model"), target) == 5
        assert reader.read() == b"model"
    assert target.is_fifo()


@pytest.mark.skipif(os.name != "posix" or getattr(os, "geteuid", lambda: 0)() == 0, reason="requires an unprivileged POSIX user")
def test_read_only_destination_is_preserved(download, tmp_path):
    target = tmp_path / "locked"
    target.write_bytes(b"original")
    target.chmod(0o444)
    with pytest.raises(PermissionError):
        download(httpx.Response(200, content=b"new"), target)
    assert target.read_bytes() == b"original"


@pytest.mark.skipif(os.name != "posix", reason="POSIX pathname resolution")
@pytest.mark.parametrize("spelling", ["model/", "missing/../model", ""])
def test_invalid_path_spelling_cannot_overwrite_file(download, tmp_path, monkeypatch, spelling):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "model"
    target.write_bytes(b"original")
    with pytest.raises(OSError):
        download(httpx.Response(200, content=b"new"), spelling)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX creation permissions")
def test_new_file_matches_normal_creation_permissions(download, tmp_path):
    reference = tmp_path / "reference"
    reference.touch(mode=0o666)
    target = tmp_path / "model"

    class ObserveStaging(httpx.SyncByteStream):
        def __iter__(self):
            yield b"part one"
            assert not target.exists()
            stage, = tmp_path.glob(".sculptary-*")
            assert stage.is_dir() and stage.stat().st_mode & 0o077 == 0
            yield b"part two"

    download(httpx.Response(200, stream=ObserveStaging()), target)
    assert stat.S_IMODE(target.stat().st_mode) == stat.S_IMODE(reference.stat().st_mode)


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX hard links")
def test_only_the_requested_hard_link_changes(download, tmp_path):
    target = tmp_path / "model"
    target.write_bytes(b"old")
    other = tmp_path / "other"
    os.link(target, other)
    download(httpx.Response(200, content=b"new"), target)
    assert target.read_bytes() == b"new"
    assert other.read_bytes() == b"old"


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX symbolic links")
def test_download_can_create_a_dangling_link_target(download, tmp_path):
    target = tmp_path / "target"
    link = tmp_path / "link"
    link.symlink_to(target.name)
    download(httpx.Response(200, content=b"new"), link)
    assert link.is_symlink()
    assert target.read_bytes() == b"new"
