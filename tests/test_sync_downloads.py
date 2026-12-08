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
