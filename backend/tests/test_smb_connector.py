"""The SMB connector uses only a fake pinned share; no network or live documents."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.core.exceptions import BadRequestError
from app.core.secret_kinds import SmbAccountSecret
from app.services.network_connections.protocol import SmbEntry
from app.services.network_connections.smb import SmbTarget
from app.services.rag.connectors import RemoteFile
from app.services.rag.connectors.smb import SmbConfig, SmbConnector
from app.services.rag.remote_limits import DownloadAllowance

pytestmark = pytest.mark.anyio


class FakeShare:
    def __init__(self) -> None:
        self.entries: dict[str, list[SmbEntry]] = {}
        self.contents: dict[str, list[bytes]] = {}
        self.listed: list[str] = []
        self.truncated = False
        self.closed = False
        self.fail_open = False
        self.fail_read = False
        self.list_delay = 0.0
        self.authorize: Callable[[], Awaitable[None]] | None = None

    async def open(self) -> None:
        if self.fail_open:
            raise BadRequestError(message="Share unavailable.")

    async def close(self) -> None:
        self.closed = True

    async def list(self, path: str) -> tuple[list[SmbEntry], bool]:
        self.listed.append(path)
        await asyncio.sleep(self.list_delay)
        return self.entries.get(path, []), self.truncated

    async def check_authority(self) -> None:
        if self.authorize is not None:
            await self.authorize()

    async def read(self, path: str, *, max_bytes: int, sink: Callable[[bytes], None]) -> None:
        assert max_bytes > 0
        for chunk in self.contents[path]:
            sink(chunk)
            if self.fail_read:
                raise BadRequestError(message="Share read failed.")


def entry(name: str, *, directory: bool = False, reparse: bool = False) -> SmbEntry:
    return SmbEntry(
        name=name, dir=directory, reparse=reparse, size=4, modified_ns=1_700_000_000_000_000_000
    )


@pytest.fixture
def config() -> dict[str, object]:
    return {
        "connection_id": str(uuid4()),
        "peer_id": "node123",
        "share": "Public",
    }


@pytest.fixture
def share(monkeypatch: pytest.MonkeyPatch, config: dict[str, object]) -> FakeShare:
    fake = FakeShare()

    def factory(
        *,
        organization_id: UUID,
        connection_id: UUID,
        target: SmbTarget,
        authorize: Callable[[], Awaitable[None]] | None = None,
    ) -> FakeShare:
        assert organization_id != connection_id
        assert target.share == config["share"]
        fake.authorize = authorize
        return fake

    monkeypatch.setattr("app.services.rag.connectors.smb.SmbShare", factory)
    return fake


async def bound(config: dict[str, object]) -> SmbConnector:
    connector = SmbConnector()
    await connector.bind(
        uuid4(), config, SmbAccountSecret(username="reader", password=SecretStr("test-only"))
    )
    return connector


def test_source_path_for_share_root_omits_file_component(config: dict[str, object]) -> None:
    parsed = SmbConfig.model_validate(config)
    assert SmbConnector._source_path(parsed, "") == f"smb://{parsed.connection_id}/node123/Public"


@pytest.mark.security
def test_smb_account_secret_hint_does_not_expose_credentials() -> None:
    secret = SmbAccountSecret(username="reader", password=SecretStr("test-only"))

    assert secret.hint == ""


async def test_listing_starts_at_share_root_and_skips_reported_reparse_points_and_backups(
    config: dict[str, object], share: FakeShare
) -> None:
    share.entries = {
        "": [
            entry("Docs", directory=True),
            entry("#recycle", directory=True),
            entry("archive.ZIP"),
            entry("linked", directory=True, reparse=True),
            entry("Video.MP4"),
            entry("Daily Backup Folder 1", directory=True),
            entry("Database Backup", directory=True),
        ],
        "Docs": [entry("report.txt")],
    }
    connector = await bound(config)
    listing = await connector.list_files(config, None)
    assert share.listed == ["", "Docs"]
    assert listing.complete
    assert len(listing.files) == 1
    file = listing.files[0]
    assert file.id == "Docs/report.txt"
    assert file.name == "report.txt"
    assert file.size == 4
    assert file.modified_at is not None
    assert file.modified_at.timestamp() == 1_700_000_000
    assert file.source_path == f"smb://{config['connection_id']}/node123/Public/Docs/report.txt"
    await connector.aclose()
    assert share.closed


@pytest.mark.security
@pytest.mark.parametrize(
    "field,value",
    [
        ("share", "../other"),
        ("share", "C:share"),
        ("share", "\\\\server\\share"),
        ("prefix", "../other"),
        ("prefix", "/root"),
        ("prefix", "a//b"),
        ("prefix", "a\\b"),
        ("prefix", "a/../b"),
        ("organization_id", "00000000-0000-4000-8000-000000000001"),
        ("password", "forbidden"),
    ],
)
async def test_configuration_refuses_paths_and_embedded_authority(
    config: dict[str, object], field: str, value: object
) -> None:
    config[field] = value
    refusal = await SmbConnector().validate_config(config)
    assert refusal is not None
    assert refusal.field == field


@pytest.mark.security
async def test_unbound_and_retargeted_sessions_are_refused(
    config: dict[str, object], share: FakeShare
) -> None:
    connector = SmbConnector()
    with pytest.raises(BadRequestError, match="authorized session"):
        await connector.list_files(config, None)
    connector = await bound(config)
    config["peer_id"] = "another-node"
    with pytest.raises(BadRequestError, match="authorized session"):
        await connector.list_files(config, None)
    assert share.listed == []


@pytest.mark.security
@pytest.mark.parametrize(
    "names",
    [
        ["../bad"],
        ["a\\b"],
        ["C:ads"],
        ["trailing."],
        ["control\x01"],
        ["a.txt", "A.txt"],
        ["café.txt", "cafe\u0301.txt"],
    ],
)
async def test_unsafe_and_normalized_colliding_names_are_skipped_and_reported(
    config: dict[str, object], share: FakeShare, names: list[str]
) -> None:
    share.entries[""] = [entry(name) for name in names] + [entry("keep.txt")]
    connector = await bound(config)
    listing = await connector.list_files(config, None)
    # The good file still syncs; every bad entry (both sides of a collision)
    # is reported, and the listing is incomplete so removals are held.
    assert [file.name for file in listing.files] == ["keep.txt"]
    assert not listing.complete
    assert len(listing.problems) == len(names)
    assert all(problem.startswith("Skipped ") for problem in listing.problems)
    assert connector.skipped_unsafe_count == len(names)
    assert len(connector.skipped_unsafe_sample) == len(names)


async def test_unsafe_folder_is_not_descended_and_sample_is_sanitized(
    config: dict[str, object], share: FakeShare
) -> None:
    share.entries = {
        "": [entry("bad\x01dir", directory=True), entry("keep.txt")],
        "bad\x01dir": [entry("hidden.txt")],
    }
    connector = await bound(config)
    listing = await connector.list_files(config, None)
    assert share.listed == [""]
    assert [file.name for file in listing.files] == ["keep.txt"]
    assert connector.skipped_unsafe_sample == ["bad�dir"]
    assert "\x01" not in listing.problems[0]


async def test_skipped_sample_is_bounded_but_count_is_exact(
    config: dict[str, object], share: FakeShare
) -> None:
    share.entries[""] = [entry(f"bad:{index}.txt") for index in range(7)]
    connector = await bound(config)
    listing = await connector.list_files(config, None)
    assert listing.files == []
    assert len(listing.problems) == 7
    assert connector.skipped_unsafe_count == 7
    assert len(connector.skipped_unsafe_sample) == 5


async def test_truncated_listing_does_not_claim_missing_files_were_deleted(
    config: dict[str, object], share: FakeShare
) -> None:
    share.truncated = True
    connector = await bound(config)
    with pytest.raises(BadRequestError, match="incomplete"):
        await connector.list_files(config, None)


async def test_listing_limits_count_skipped_entries(
    config: dict[str, object], share: FakeShare, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.rag.remote_limits.MAX_SYNC_ITEMS", 1)
    share.entries[""] = [entry("one.zip"), entry("two.zip")]
    connector = await bound(config)
    with pytest.raises(BadRequestError, match="entries"):
        await connector.list_files(config, None)


async def test_same_basenames_have_distinct_confined_downloads(
    config: dict[str, object], share: FakeShare, tmp_path: Path
) -> None:
    share.entries = {
        "": [entry("a", directory=True), entry("b", directory=True)],
        "a": [entry("same.txt")],
        "b": [entry("same.txt")],
    }
    share.contents = {"a/same.txt": [b"one!"], "b/same.txt": [b"two!"]}
    connector = await bound(config)
    files = (await connector.list_files(config, None)).files
    paths = [await connector.download_file(file, tmp_path, config) for file in files]
    assert paths[0] != paths[1]
    assert {path.read_bytes() for path in paths} == {b"one!", b"two!"}
    assert all(path.parent == tmp_path.resolve() and path.suffix == ".txt" for path in paths)
    assert all(file.name == "same.txt" for file in files)


async def test_streaming_allowance_removes_partial_download(
    config: dict[str, object], share: FakeShare, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share.entries[""] = [entry("one.txt")]
    share.contents["one.txt"] = [b"one", b"two"]
    connector = await bound(config)
    file = (await connector.list_files(config, None)).files[0]
    monkeypatch.setattr(
        connector, "_allowance", lambda file: DownloadAllowance(max_bytes=4, sync_limited=False)
    )
    with pytest.raises(BadRequestError, match="larger"):
        await connector.download_file(file, tmp_path, config)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.security
async def test_download_refuses_a_file_from_another_source(
    config: dict[str, object], share: FakeShare, tmp_path: Path
) -> None:
    connector = await bound(config)
    file = RemoteFile(id="one.txt", name="one.txt", source_path="smb://another/share/one.txt")
    with pytest.raises(BadRequestError, match="does not belong"):
        await connector.download_file(file, tmp_path, config)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.security
async def test_download_refuses_a_traversing_id_without_writing_outside_sync_dir(
    config: dict[str, object], share: FakeShare, tmp_path: Path
) -> None:
    sync_dir = tmp_path / "sync"
    sync_dir.mkdir()
    connector = await bound(config)
    file = RemoteFile(
        id="../outside.txt",
        name="../outside.txt",
        source_path=f"smb://{config['connection_id']}/node123/Public/../outside.txt",
    )

    with pytest.raises(BadRequestError, match="path is not allowed"):
        await connector.download_file(file, sync_dir, config)

    assert list(sync_dir.iterdir()) == []
    assert not (tmp_path / "outside.txt").exists()


async def test_failed_open_releases_the_share(config: dict[str, object], share: FakeShare) -> None:
    share.fail_open = True
    with pytest.raises(BadRequestError, match="unavailable"):
        await bound(config)
    assert share.closed


@pytest.mark.security
async def test_missing_credential_does_not_open_a_share(
    config: dict[str, object], share: FakeShare
) -> None:
    with pytest.raises(BadRequestError, match="Vault"):
        await SmbConnector().bind(uuid4(), config, None)
    assert share.listed == []


async def test_list_request_timeout_does_not_return_a_complete_listing(
    config: dict[str, object], share: FakeShare, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.rag.connectors.smb.MAX_LISTING_SECONDS", 0.001)
    share.list_delay = 1
    connector = await bound(config)
    with pytest.raises(TimeoutError):
        await connector.list_files(config, None)


async def test_directory_limit_stops_traversal(
    config: dict[str, object], share: FakeShare, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.rag.remote_limits.MAX_SYNC_PAGES", 1)
    share.entries[""] = [entry("next", directory=True)]
    connector = await bound(config)
    with pytest.raises(BadRequestError, match="pages"):
        await connector.list_files(config, None)
    assert share.listed == [""]


async def test_declared_aggregate_download_size_stops_listing(
    config: dict[str, object], share: FakeShare, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.rag.remote_limits.MAX_SYNC_BYTES", 7)
    share.entries[""] = [entry("one.txt"), entry("two.txt")]
    connector = await bound(config)
    with pytest.raises(BadRequestError, match="one sync may download"):
        await connector.list_files(config, None)


async def test_stream_error_removes_partial_download(
    config: dict[str, object], share: FakeShare, tmp_path: Path
) -> None:
    share.entries[""] = [entry("one.txt")]
    share.contents["one.txt"] = [b"one", b"two"]
    share.fail_read = True
    connector = await bound(config)
    file = (await connector.list_files(config, None)).files[0]
    with pytest.raises(BadRequestError, match="read failed"):
        await connector.download_file(file, tmp_path, config)
    assert list(tmp_path.iterdir()) == []
    assert connector._downloads().used_bytes == 3


@pytest.mark.security
async def test_authority_recheck_can_refuse_a_revoked_source(
    config: dict[str, object], share: FakeShare
) -> None:
    async def revoked() -> None:
        raise BadRequestError(message="Source access was revoked.")

    connector = SmbConnector()
    await connector.bind(
        uuid4(),
        config,
        SmbAccountSecret(username="reader", password=SecretStr("test-only")),
        authorize=revoked,
    )
    with pytest.raises(BadRequestError, match="revoked"):
        await connector.check_authority()
    await connector.aclose()
    with pytest.raises(BadRequestError, match="authorized session"):
        await connector.check_authority()


@pytest.mark.security
def test_config_validation_hides_submitted_extra_credentials(config: dict[str, object]) -> None:
    config["password"] = "private-input-must-stay-hidden"
    with pytest.raises(ValidationError) as raised:
        SmbConfig.model_validate(config)
    assert "private-input-must-stay-hidden" not in str(raised.value)


@pytest.mark.security
@pytest.mark.parametrize("prefix", ["", "docs", "x" * 4097, "/".join(["x"] * 65)])
async def test_config_refuses_any_prefix_even_empty_or_safe(config, prefix):
    refusal = await SmbConnector().validate_config({**config, "prefix": prefix})
    assert refusal is not None and refusal.field == "prefix"


@pytest.mark.parametrize("patterns", [[""], ["x" * 257]])
async def test_skip_patterns_are_bounded(config, patterns):
    refusal = await SmbConnector().validate_config({**config, "skip_globs": patterns})
    assert refusal is not None and refusal.field == "skip_globs"


async def test_whole_share_and_custom_skip_patterns_are_valid(config, share):
    config.update(skip_globs=["*.tmp"])
    assert await SmbConnector().validate_config(config) is None
    share.entries[""] = [entry("keep.txt"), entry("skip.tmp")]
    connector = await bound(config)
    assert [file.name for file in (await connector.list_files(config, None)).files] == ["keep.txt"]


async def test_remote_directory_depth_is_bounded(config, share):
    for depth in range(65):
        share.entries["/".join(["x"] * depth)] = [entry("x", directory=True)]
    connector = await bound(config)
    listing = await connector.list_files(config, None)
    # One stray over-deep branch must not block the whole share (#310): the
    # entry past the depth limit is skipped and reported, and the listing
    # reads incomplete so nothing under it is removed by the sync.
    assert listing.files == []
    assert listing.complete is False
    assert connector.skipped_unsafe_count == 1
    assert len(listing.problems) == 1
    assert "path beyond the supported limits" in listing.problems[0]


@pytest.mark.security
async def test_file_paths_are_checked_again_before_fetch(config, share, tmp_path):
    connector = await bound(config)
    for path in ["../escape.txt", ""]:
        file = RemoteFile(id=path, name="safe.txt", size=0, source_path="smb://untrusted")
        with pytest.raises(BadRequestError, match=r"not allowed|does not belong"):
            await connector.download_file(file, tmp_path, config)
        assert list(tmp_path.iterdir()) == []
